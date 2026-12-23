"""Generate candidate actor portraits from a description through Imagination Studio."""

import hashlib
import json
import re
import shutil
from pathlib import Path
from urllib.error import HTTPError
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator

from http_guards import require_marker
from local_store import metadata_lock, sibling_root, write_atomic
from media import IMAGE_TYPES
from provider_http import TRANSPORT_ERRORS, PermanentEditError, relative_parts
from studio_client import studio_errors
from studio_edits import ScoutNotSubmitted

KEEP_TERMINAL = 32
TERMINAL = {'done', 'failed'}
UNCONFIRMED = 'Submission is not confirmed. Check Imagination Studio before starting another generation.'
POLL_ERROR = 'Could not check Imagination Studio. Try again shortly.'
NO_IMAGE = 'Imagination Studio finished without a usable actor image.'
# Numbered scout takes only; the contact sheet and anything else are ignored.
_TAKE = re.compile(r'_s([0-3])\.[A-Za-z]+$')


class GenerationInput(BaseModel):
    id: UUID
    description: str = Field(max_length=4000)

    @field_validator('description')
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError('Enter a character description.')
        return value.strip()


def takes(outputs):
    """Numbered scout images in index order. Raises ValueError for unsafe or duplicated outputs."""
    found = {}
    for path in outputs if isinstance(outputs, list) else ():
        parts = relative_parts(path, NO_IMAGE)
        match = _TAKE.search(parts[-1])
        if not match or Path(parts[-1]).suffix.lower() not in IMAGE_TYPES:
            continue
        if int(match[1]) in found:
            raise ValueError(NO_IMAGE)
        found[int(match[1])] = path
    if not found:
        raise ValueError(NO_IMAGE)
    return [found[index] for index in sorted(found)]


def actor_generation_routes(library, editor) -> APIRouter:
    router = APIRouter(prefix='/api/actor-generations')
    root = sibling_root(library, 'actor-generations')
    origin = hashlib.sha256(editor.config.url.encode()).hexdigest()

    def read(ident):
        try:
            return json.loads((root / ident / 'job.json').read_bytes())
        except (FileNotFoundError, ValueError) as error:
            raise HTTPException(404, 'Actor generation not found.') from error

    def write(job, **fields):
        job = job | fields
        write_atomic(root / job['id'] / 'job.json', json.dumps(job).encode())
        return job

    def public(job, error=None):
        status, message = job['status'], job.get('error')
        if status in {'submitting', 'unknown'}:
            status, message = 'unknown', UNCONFIRMED
        count = len(job.get('outputs', ())) if status == 'done' else 0
        return {'id': job['id'], 'status': status, 'error': error or message,
                'images': [f'/api/actor-generations/{job["id"]}/images/{index}' for index in range(count)]}

    def commit(ident, observed, **fields):
        """Apply a status change unless another request already moved the job on."""
        with metadata_lock:
            job = read(ident)
            return write(job, **fields) if job['status'] == observed else job

    def prune():
        finished = []
        for record in root.glob('*/job.json'):
            try:
                if json.loads(record.read_bytes())['status'] in TERMINAL:
                    finished.append((record.stat().st_mtime_ns, record.parent))
            except (OSError, ValueError, KeyError, TypeError):
                continue
        for _, folder in sorted(finished, reverse=True)[KEEP_TERMINAL:]:
            shutil.rmtree(folder, ignore_errors=True)

    @router.post('', status_code=202, dependencies=[Depends(require_marker('Use the Portrait Studio actor generator.'))])
    def submit(form: GenerationInput):
        ident = form.id.hex
        with metadata_lock:
            if (root / ident / 'job.json').exists():
                job = read(ident)
                if job['description'] != form.description:
                    raise HTTPException(409, 'This request ID already belongs to another description.')
                return public(job)
            prune()
            (root / ident).mkdir(parents=True, exist_ok=True)
            write({'id': ident, 'description': form.description, 'origin': origin, 'status': 'submitting'})
        try:
            upstream_id = editor.submit_actor_scout(form.description, ident)
        except ScoutNotSubmitted as error:
            fields = {'status': 'failed', 'error': str(error)}
        except HTTPError as error:
            with error:
                fields = ({'status': 'failed', 'error': f'Studio rejected the generation (HTTP {error.code}).'}
                          if 400 <= error.code < 500 else {'status': 'unknown'})
        except TRANSPORT_ERRORS:
            fields = {'status': 'unknown'}
        else:
            fields = {'status': 'queued', 'upstream_id': upstream_id}
        return public(commit(ident, 'submitting', **fields))

    @router.get('/{generation_id}')
    def poll(generation_id: UUID):
        ident = generation_id.hex
        job = read(ident)
        observed = job['status']
        if observed in TERMINAL:
            return public(job)
        if job['origin'] != origin:
            return public(job, 'Restore the original Imagination Studio endpoint to check this generation.')
        try:
            if observed in {'submitting', 'unknown'}:
                found = editor.find_job(ident, 'scout', editor.scout_title(ident))
                if found is None:
                    return public(job)
                job = commit(ident, observed, status='queued', upstream_id=found)
                observed = job['status']
                if observed in TERMINAL:
                    return public(job)
            upstream = editor.job(job['upstream_id'])
        except PermanentEditError as error:
            return public(commit(ident, observed, status='failed', error=str(error)))
        except HTTPError as error:
            with error:
                if error.code >= 500 or error.code in {401, 403, 408, 429}:
                    return public(job, POLL_ERROR)
            return public(commit(ident, observed, status='failed',
                                 error=f'Studio rejected the status check (HTTP {error.code}).'))
        except TRANSPORT_ERRORS:
            return public(job, POLL_ERROR)
        status = upstream.get('status')
        if status == 'done':
            try:
                fields = {'status': 'done', 'outputs': takes(upstream.get('outputs'))}
            except ValueError:
                fields = {'status': 'failed', 'error': NO_IMAGE}
        elif status in {'failed', 'error', 'cancelled', 'canceled'}:
            fields = {'status': 'failed', 'error': str(upstream.get('error') or status)[:200]}
        elif status in {'queued', 'running'}:
            fields = {'status': status}
        else:
            return public(job, 'Studio returned an unrecognized job status.')
        return public(commit(ident, observed, **fields))

    @router.get('/{generation_id}/images/{index}')
    def image(generation_id: UUID, index: int):
        job = read(generation_id.hex)
        if job['origin'] != origin:
            raise HTTPException(409, 'Restore the original Imagination Studio endpoint to view this image.')
        outputs = job.get('outputs', ()) if job['status'] == 'done' else ()
        if not 0 <= index < len(outputs):
            raise HTTPException(404, 'Image not available.')
        with studio_errors(not_found=None, rejected='Imagination Studio could not return the image.',
                           unreachable='Could not reach Imagination Studio.'):
            suffix, data = editor.output(outputs[index])
        return Response(data, media_type=IMAGE_TYPES[suffix])

    return router
