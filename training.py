"""Train and collect character LoRAs through the configured Imagination Studio."""
import json
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from typing import Literal
from urllib.error import HTTPError
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from character_profiles import edit_root
from local_store import write_atomic
from person_package import REFERENCE_VIEWS, PackageError, read_person, reference_root
from photo_defaults import photo_path
from studio_edits import TRANSPORT_ERRORS, StudioEditError

MODEL = 'minimax-h3'
MIN_PHOTOS = 8
MAX_WEIGHTS = 2 * 1024**3
ACTIVE = {'preparing', 'submitting', 'queued', 'running', 'stopping', 'unconfirmed'}
IDENTIFIER = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}')
SHEET_PHOTO = re.compile(r'sheet:([0-9a-f]{32}):(close-up|front|side|back)')


class TrainingInput(BaseModel):
    photos: list[str] = Field(min_length=MIN_PHOTOS, max_length=24)
    trigger: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{1,31}$')
    steps: int = Field(default=300, ge=300, le=3000)
    size: Literal['small', 'standard'] = 'small'


def valid_id(value):
    return isinstance(value, str) and IDENTIFIER.fullmatch(value)


@contextmanager
def studio_errors():
    try:
        yield
    except HTTPError as error:
        with error:
            try:
                message = json.loads(error.read(8192)).get('error')
            except (AttributeError, ValueError):
                message = None
        detail = message[:400] if isinstance(message, str) else f'Imagination Studio returned HTTP {error.code}.'
        raise HTTPException(502, detail) from error
    except StudioEditError as error:
        raise HTTPException(502, str(error)) from error
    except TRANSPORT_ERRORS as error:
        raise HTTPException(502, 'Could not reach the configured Imagination Studio or read its response.') from error


def training_routes(library, studio):
    router = APIRouter(prefix='/api/people/{person_id}/lora')
    root = library.with_name(library.name + '-training')
    lock = Lock()

    def marker(request):
        if request.headers.get('X-Portrait-Studio') != 'person-package':
            raise HTTPException(403, 'Use the Portrait Studio training panel.')

    def person(person_id):
        try:
            return read_person(person_id, library)
        except PackageError as error:
            raise HTTPException(404, 'Character not available.') from error

    def record(folder):
        try:
            return json.loads((folder / 'job.json').read_bytes())
        except FileNotFoundError as error:
            raise HTTPException(404, 'Training job not found.') from error

    def save(folder, job, **fields):
        job = job | fields
        write_atomic(folder / 'job.json', json.dumps(job).encode())
        return job

    def public(job):
        return {key: value for key, value in job.items() if key not in {'studio_url', 'remote_id'}}

    def ensure_same_studio(job):
        if job['studio_url'] != studio.config.url:
            raise HTTPException(409, 'Connect to the Imagination Studio that owns this run.')

    def refresh(folder, job):
        if job['status'] == 'preparing':
            return save(folder, job, status='error', error='Portrait Studio stopped before submitting training.')
        if job['status'] not in ACTIVE:
            return job
        ensure_same_studio(job)
        with studio_errors():
            identifier = job.get('lora') or job.get('remote_id')
            if not identifier:
                matches = (item for item in studio._json('/api/train').get('runs', [])
                           if item.get('dataset') == job.get('dataset') and item.get('name') == job['name'])
                found = next(matches, {})
                if not valid_id(found.get('lora')):
                    return job
                identifier = found['lora']
            result = studio._json('/api/train/status/' + quote(identifier, safe=''))
        run, entry = result.get('run') or {}, result.get('job') or {}
        lora = result.get('lora')
        fields = {'step': run.get('saved', 0), 'estimate': entry.get('estimate') or job.get('estimate')}
        if valid_id(lora):
            fields['lora'] = lora
        state = entry.get('status')
        if result.get('installed') is True and run.get('done') is True and valid_id(lora):
            fields.update(status='completed', step=job['steps'], error=None)
        elif state in {'queued', 'running', 'stopping'}:
            fields.update(status=state, error=None)
        elif state in {'error', 'failed', 'cancelled', 'stopped', 'done'} or (run and not state):
            fields.update(status='stopped' if state != 'error' else 'error',
                          error=(entry.get('error') or 'Studio did not finish this run. Check its Training page for the checkpoint and log.'))
        return save(folder, job, **fields) if any(job.get(key) != value for key, value in fields.items()) else job

    def resolve_photo(manifest, photo):
        match = SHEET_PHOTO.fullmatch(photo)
        if match:
            folder = reference_root(library) / manifest['id'] / match[1]
            path = folder / f'{match[2]}.png'
            return path if path.is_file() and (folder / 'set.json').is_file() else None
        return photo_path(library, manifest, photo)

    @router.get('')
    def listing(person_id: str):
        manifest = person(person_id)
        url = f'/api/people/{person_id}'
        choices = [{'id': still, 'label': 'Canonical' if still == manifest['canonical_still'] else f'Original {i}',
                    'url': f'{url}/{still}/thumbnail'} for i, still in enumerate(manifest['stills'], 1)]
        for path in sorted((edit_root(library) / person_id).glob('*/job.json')):
            look = record(path.parent)
            if look['status'] == 'done' and look.get('name'):
                ident = path.parent.name
                choices.append({'id': f'look:{ident}', 'label': look['name'], 'url': f'{url}/edits/{ident}/thumbnail'})
        for path in sorted((reference_root(library) / person_id).glob('*/set.json')):
            info = json.loads(path.read_bytes())
            ident = path.parent.name
            choices.extend({'id': f'sheet:{ident}:{key}', 'label': f"{info['name']} · {key}",
                            'url': f'{url}/reference-sets/{ident}/{key}'} for key in REFERENCE_VIEWS)
        jobs = [public(record(path.parent)) for path in (root / person_id).glob('*/job.json')]
        return {'studio_url': studio.config.url, 'base_model': MODEL, 'min_photos': MIN_PHOTOS, 'photos': choices,
                'jobs': sorted(jobs, key=lambda job: job['created'], reverse=True)}

    def require_idle_trainer():
        with studio_errors():
            if not studio._json('/api/train').get('ready'):
                raise HTTPException(409, 'The configured Studio says its H3 trainer is not ready.')
            queue = studio._json('/api/jobs', limit=16 * 1024 * 1024)
            if any(entry['status'] in {'queued', 'running', 'stopping'} for entry in queue):
                raise HTTPException(409, 'Imagination Studio is busy. Wait until its queue is idle before training.')

    def submit(folder, job):
        job = save(folder, job, status='submitting', remote_id=None, lora=None, error=None)
        try:
            with studio_errors():
                body = {key: job[key] for key in ('dataset', 'name', 'steps', 'size')}
                submitted = studio._json('/api/train/start', json.dumps(body).encode(), 'application/json')
                remote_id = submitted.get('id')
                if not valid_id(remote_id):
                    raise HTTPException(502, 'Studio did not confirm the training job ID.')
        except HTTPException as error:
            return public(save(folder, job, status='unconfirmed', error=error.detail))
        lora = (submitted.get('params') or {}).get('lora')
        return public(save(folder, job, status='queued', remote_id=remote_id, lora=lora if valid_id(lora) else None,
                           estimate=submitted.get('estimate')))

    @router.post('', status_code=202)
    def start(person_id: str, form: TrainingInput, request: Request):
        marker(request)
        manifest = person(person_id)
        if len(set(form.photos)) != len(form.photos):
            raise HTTPException(400, 'Select each training photo only once.')
        paths = [resolve_photo(manifest, photo) for photo in form.photos]
        if any(path is None for path in paths):
            raise HTTPException(404, 'A selected training photo is no longer available.')
        if not studio.config.url:
            raise HTTPException(409, 'Configure Imagination Studio on the Connection page before training.')
        with lock:
            for path in (root / person_id).glob('*/job.json'):
                if refresh(path.parent, record(path.parent))['status'] in ACTIVE:
                    raise HTTPException(409, 'This character already has an active training job.')
            require_idle_trainer()
            ident = uuid4().hex
            name = 'Portrait ' + form.trigger + '-' + ident[:5]
            folder = root / person_id / ident
            folder.mkdir(parents=True)
            job = save(folder, {'id': ident, 'name': name, 'base_model': MODEL, 'studio_url': studio.config.url,
                                'trigger': form.trigger, 'photos': form.photos, 'steps': form.steps, 'size': form.size,
                                'created': folder.stat().st_mtime, 'status': 'preparing'})
            try:
                with studio_errors():
                    uploads = [studio.upload_still(path) for path in paths]
                    dataset = {'name': name, 'trigger': form.trigger, 'kind': 'character', 'items': uploads, 'captions': 'none'}
                    dataset_id = studio._json('/api/train/datasets', json.dumps(dataset).encode(), 'application/json').get('id')
                    if not valid_id(dataset_id):
                        raise HTTPException(502, 'Studio did not confirm the H3 dataset.')
            except HTTPException as error:
                save(folder, job, status='error', error=error.detail)
                raise
            return submit(folder, job | {'dataset': dataset_id})

    @router.post('/{job_id}/retry', status_code=202)
    def retry(person_id: str, job_id: UUID, request: Request):
        marker(request)
        person(person_id)
        folder = root / person_id / job_id.hex
        with lock:
            job = refresh(folder, record(folder))
            if job['status'] not in {'stopped', 'error'} or job.get('step') != 0 or not job.get('dataset'):
                raise HTTPException(409, 'Only a stopped run with a saved dataset and no checkpoint can be retried here.')
            ensure_same_studio(job)
            require_idle_trainer()
            return submit(folder, job | {'name': f"Portrait {job['trigger']}-{uuid4().hex[:5]}"})

    @router.get('/{job_id}')
    def status(person_id: str, job_id: UUID):
        person(person_id)
        folder = root / person_id / job_id.hex
        with lock:
            return public(refresh(folder, record(folder)))

    @router.post('/{job_id}/collect')
    def collect(person_id: str, job_id: UUID, request: Request):
        marker(request)
        person(person_id)
        folder = root / person_id / job_id.hex
        with lock:
            job = refresh(folder, record(folder))
            if job['status'] == 'saved':
                return public(job)
            if job['status'] != 'completed':
                raise HTTPException(409, 'Wait until H3 training is complete in Imagination Studio.')
            ensure_same_studio(job)
            with tempfile.NamedTemporaryFile(dir=folder, prefix='.weights-', delete_on_close=False) as temporary:
                with studio_errors(), studio._open(f"/files/loras/{quote(job['lora'], safe='')}.safetensors") as response:
                    size = 0
                    while chunk := response.read(1024**2):
                        size += len(chunk)
                        if size > MAX_WEIGHTS:
                            raise HTTPException(502, 'The downloaded weights exceed 2 GiB.')
                        temporary.write(chunk)
                temporary.flush()
                temporary.seek(0)
                header = int.from_bytes(temporary.read(8), 'little')
                if not 2 <= header <= min(8 * 1024**2, size - 9) or temporary.read(1) != b'{':
                    raise HTTPException(502, 'Imagination Studio did not return a safetensors artifact.')
                Path(temporary.name).replace(folder / 'weights.safetensors')
            return public(save(folder, job, status='saved'))

    @router.get('/{job_id}/download')
    def download(person_id: str, job_id: UUID):
        person(person_id)
        folder = root / person_id / job_id.hex
        job = record(folder)
        if job['status'] != 'saved':
            raise HTTPException(404, 'Collect the trained LoRA before downloading it.')
        return FileResponse(folder / 'weights.safetensors', filename=f"{job['lora']}.safetensors")

    return router
