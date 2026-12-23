"""Imagination Studio's managed Qwen portrait edit queue."""

import hashlib
import json
import secrets
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote

from media import IMAGE_TYPES
from provider_http import (
    MAX_IMAGE,
    TRANSPORT_ERRORS,
    StudioEditError,
    checked_image,
    if_deleted,
    missing_listing,
    multipart_body,
    relative_parts,
    valid_job_id,
)
from studio_client import StudioClient

MODEL = 'qwen'
LABEL = 'Qwen 2.1 Turbo'
SCOUT_PROMPT = ('Single fictional actor, full-body front view from head to toe, neutral standing pose, '
                'plain studio background, one person, no text.')


class ScoutNotSubmitted(StudioEditError):
    """The actor render was refused before anything was queued."""


class StudioEditor(StudioClient):
    def upload_still(self, still):
        suffix = still.suffix.lower()
        if suffix not in IMAGE_TYPES or still.stat().st_size > MAX_IMAGE:
            raise StudioEditError('Choose PNG, JPEG, or WebP stills no larger than 64 MiB each.')
        with still.open('rb') as source:
            image = source.read(MAX_IMAGE + 1)
        if not image or len(image) > MAX_IMAGE:
            raise StudioEditError('The selected still is empty or exceeds 64 MiB.')
        return self._upload(suffix, image)

    def prepare(self, still, reference=None):
        state = self.get_json('/api/edit/state')
        models = state.get('models')
        if not state.get('ready') or not isinstance(models, list) or not any(
            isinstance(model, dict) and model.get('id') == MODEL for model in models
        ):
            raise StudioEditError(f'{LABEL} is not ready for edits in Imagination Studio.')
        if reference is not None and (type(state.get('pictures')) is not int or state['pictures'] < 2):
            raise StudioEditError('This Studio does not advertise outfit-reference image support.')
        uploaded = self.upload_still(still)
        return uploaded, [self._upload(*reference)] if reference is not None else []

    def _upload(self, suffix, image):
        boundary, body = multipart_body([('file', f'reference{suffix}', IMAGE_TYPES[suffix], image)])
        uploaded = self.post_json('/api/upload', body, f'multipart/form-data; boundary={boundary}').get('path')
        if not isinstance(uploaded, str) or not uploaded:
            raise StudioEditError('Studio did not return an uploaded still path.')
        return uploaded

    def submit(self, uploaded, references, prompt, seed, job_id):
        body = {'kind': 'edit', 'title': self.title(job_id), 'params': {
            'image': uploaded, 'prompt': prompt, 'image_model': MODEL,
            'seed': seed, 'size': 'source', 'base': False,
        }}
        if references:
            body['params']['images'] = references
        upstream_id = self.post_json('/api/jobs', json.dumps(body).encode()).get('id')
        if not valid_job_id(upstream_id):
            raise StudioEditError('Studio did not return a usable job ID.')
        return upstream_id

    def submit_actor_scout(self, description, generation_id):
        try:
            models = self.get_json('/api/state').get('image_models')
        except HTTPError as error:
            with error:
                raise ScoutNotSubmitted(f'Imagination Studio returned HTTP {error.code}.') from error
        except StudioEditError as error:
            raise ScoutNotSubmitted(str(error)) from error
        except TRANSPORT_ERRORS as error:
            raise ScoutNotSubmitted('Could not reach Imagination Studio.') from error
        if not isinstance(models, list) or not any(
            isinstance(model, dict) and model.get('id') == MODEL for model in models
        ):
            raise ScoutNotSubmitted(f'{LABEL} is not available for pictures in Imagination Studio.')
        body = {'kind': 'scout', 'title': self.scout_title(generation_id), 'params': {
            'prompt': f'{SCOUT_PROMPT} {description}', 'count': 4, 'seed': secrets.randbits(31),
            'image_model': MODEL, 'preset': '2k',
        }}
        upstream_id = self.post_json('/api/jobs', json.dumps(body).encode()).get('id')
        if not valid_job_id(upstream_id):
            raise StudioEditError('Studio did not return a usable job ID.')
        return upstream_id

    @staticmethod
    def scout_title(generation_id):
        return f'Portrait Studio actor {generation_id}'

    @staticmethod
    def title(job_id):
        return f'Portrait Studio {job_id}'

    def find_job(self, job_id, kind='edit', title=None):
        try:
            # The listing carries every job's params and log, well past the default 1 MiB.
            rows = self.get_json('/api/jobs', expect=list, limit=32 * 1024 * 1024)
        except HTTPError as error:
            if missing_listing(error):
                return None
            raise
        title = title or self.title(job_id)
        matches = [row['id'] for row in rows
                   if isinstance(row, dict) and row.get('kind') == kind
                   and row.get('title') == title and valid_job_id(row.get('id'))]
        return matches[0] if len(matches) == 1 else None

    def job(self, upstream_id):
        try:
            return self.get_json('/api/jobs/' + quote(upstream_id, safe=''))
        except HTTPError as error:
            if_deleted(error)

    def output(self, output_path):
        parts = relative_parts(output_path, 'Studio returned an invalid image path.')
        suffix = Path(parts[-1]).suffix.lower()
        if suffix not in IMAGE_TYPES:
            raise StudioEditError('Studio did not return a supported image.')
        try:
            with self.open('/files/' + '/'.join(quote(part, safe='') for part in parts)) as response:
                return checked_image(response, suffix,
                                     type_message='Studio returned a response that is not the expected image type.',
                                     size_message='Studio returned an empty or oversized image.')
        except HTTPError as error:
            if_deleted(error)

    def provider(self):
        return StudioEditProvider(self)


class StudioEditProvider:
    """EditProvider: prepare/submit/find_job/job/fetch against Imagination Studio."""

    def __init__(self, editor):
        self.editor = editor
        self.origin = hashlib.sha256(editor.config.url.encode()).hexdigest()

    def prepare(self, source, reference, prompt, seed):
        return self.editor.prepare(source, reference)

    def submit(self, prepared, prompt, seed, job_id):
        uploaded, references = prepared
        return self.editor.submit(uploaded, references, prompt, seed, job_id)

    def find_job(self, job_id):
        return self.editor.find_job(job_id)

    def job(self, upstream_id):
        raw = self.editor.job(upstream_id)
        if not isinstance(raw, dict):
            raise StudioEditError('Studio did not return the expected data.')
        return {'status': raw.get('status'), 'outputs': raw.get('outputs'), 'error': raw.get('error')}

    def fetch(self, outputs):
        if not isinstance(outputs, list):
            return None
        image = next((path for path in outputs if isinstance(path, str) and Path(path).suffix.lower() in IMAGE_TYPES), None)
        return self.editor.output(image) if image else None

    def submit_error(self, error):
        return f'Studio rejected the edit (HTTP {error.code}).'
