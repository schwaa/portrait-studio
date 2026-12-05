"""Imagination Studio's managed Qwen portrait edit queue."""

import http.client
import json
from pathlib import Path
from urllib.parse import quote, urlsplit
from urllib.request import Request
from uuid import uuid4

IMAGE_TYPES = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp'}
MAX_IMAGE = 64 * 1024 * 1024
MODEL = 'qwen'
LABEL = 'Qwen 2.1 Turbo'


class StudioEditError(ValueError):
    pass


class StudioEditor:
    def __init__(self, config, opener):
        self.config = config
        self.opener = opener

    def _open(self, path, data=None, content_type=None, *, method=None):
        config = self.config
        headers = {}
        if not config.url:
            raise StudioEditError('Configure Imagination Studio first.')
        if config.auth == 'required':
            if not config.key:
                raise StudioEditError('Configure the Imagination Studio access key first.')
            target = urlsplit(config.url)
            if target.scheme != 'https' and target.hostname not in {'127.0.0.1', '::1'}:
                raise StudioEditError('Use HTTPS or an encrypted tunnel for a remote Studio access key.')
            headers['X-Studio-Key'] = config.key
        if content_type:
            headers['Content-Type'] = content_type
        return self.opener.open(Request(config.url + path, data=data, headers=headers, method=method), timeout=15)

    def _json(self, path, data=None, content_type=None, *, method=None, limit=1024 * 1024):
        with self._open(path, data, content_type, method=method) as response:
            body = response.read(limit + 1)
        if len(body) > limit:
            raise StudioEditError('Studio returned an oversized response.')
        try:
            result = json.loads(body)
        except (ValueError, RecursionError) as error:
            raise StudioEditError('Studio did not return valid JSON.') from error
        if not isinstance(result, list if path == '/api/jobs' and data is None else dict):
            raise StudioEditError('Studio did not return the expected data.')
        return result

    def film(self, path):
        return self._json(path, limit=16 * 1024 * 1024)

    def save_film(self, path, film):
        with self._open(path, json.dumps(film).encode(), 'application/json', method='PUT'):
            pass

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
        state = self._json('/api/edit/state')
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
        boundary = uuid4().hex
        prefix = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="reference{suffix}"\r\n'
                  f'Content-Type: {IMAGE_TYPES[suffix]}\r\n\r\n').encode()
        body = b''.join((prefix, image, f'\r\n--{boundary}--\r\n'.encode()))
        uploaded = self._json('/api/upload', body, f'multipart/form-data; boundary={boundary}').get('path')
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
        upstream_id = self._json('/api/jobs', json.dumps(body).encode(), 'application/json').get('id')
        if not self.valid_job_id(upstream_id):
            raise StudioEditError('Studio did not return a usable job ID.')
        return upstream_id

    @staticmethod
    def valid_job_id(value):
        return isinstance(value, str) and bool(value) and '/' not in value and value not in {'.', '..'}

    @staticmethod
    def title(job_id):
        return f'Portrait Studio {job_id}'

    def find_job(self, job_id):
        matches = [row['id'] for row in self._json('/api/jobs')
                   if isinstance(row, dict) and row.get('kind') == 'edit'
                   and row.get('title') == self.title(job_id) and self.valid_job_id(row.get('id'))]
        return matches[0] if len(matches) == 1 else None

    def job(self, upstream_id):
        return self._json('/api/jobs/' + quote(upstream_id, safe=''))

    def output(self, output_path):
        parts = output_path.split('/')
        if any(part in {'', '.', '..'} or '\\' in part for part in parts):
            raise StudioEditError('Studio returned an invalid image path.')
        suffix = Path(parts[-1]).suffix.lower()
        if suffix not in IMAGE_TYPES:
            raise StudioEditError('Studio did not return a supported image.')
        with self._open('/files/' + '/'.join(quote(part, safe='') for part in parts)) as response:
            if response.headers.get_content_type() != IMAGE_TYPES[suffix]:
                raise StudioEditError('Studio returned a response that is not the expected image type.')
            data = response.read(MAX_IMAGE + 1)
        if not data or len(data) > MAX_IMAGE:
            raise StudioEditError('Studio returned an empty or oversized image.')
        return suffix, data


TRANSPORT_ERRORS = (OSError, http.client.HTTPException, StudioEditError)
