"""Execute a trusted, registered API-format graph on standalone ComfyUI."""

import copy
import hashlib
import json
from pathlib import PurePosixPath
from urllib.error import HTTPError
from urllib.parse import quote, urlencode

from media import IMAGE_TYPES
from provider_http import (
    MAX_IMAGE,
    StudioEditError,
    checked_image,
    if_deleted,
    missing_listing,
    multipart_body,
    open_url,
    read_json,
    safe_components,
)


class ComfyEditor:
    def __init__(self, endpoint, opener):
        self.endpoint = endpoint
        self.opener = opener

    def _open(self, path, data=None, content_type='application/json'):
        if not self.endpoint:
            raise StudioEditError('Set the standalone ComfyUI endpoint in Workflow settings.')
        headers = {'Content-Type': content_type} if data is not None else {}
        return open_url(self.opener, self.endpoint + path, data, headers)

    def _json(self, path, data=None, content_type='application/json', *, limit=8 * 1024 * 1024):
        with self._open(path, data, content_type) as response:
            return read_json(response, limit=limit, expect=dict,
                             oversize='ComfyUI returned too much job data.',
                             invalid='ComfyUI returned invalid job data.')

    def upload(self, suffix, image):
        if not image or len(image) > MAX_IMAGE or suffix not in IMAGE_TYPES:
            raise StudioEditError('ComfyUI input must be a PNG, JPEG, or WebP under 64 MiB.')
        boundary, body = multipart_body([
            ('subfolder', 'portrait-studio'),
            ('image', uuid_name(suffix), IMAGE_TYPES[suffix], image),
        ])
        result = self._json('/upload/image', body, f'multipart/form-data; boundary={boundary}')
        filename, folder = result.get('name'), result.get('subfolder', '')
        if result.get('type') != 'input' or not safe_components(filename) or '/' in filename or not safe_components(folder, empty=True):
            raise StudioEditError('ComfyUI did not return a usable input image.')
        return f'{folder}/{filename}' if folder else filename

    def prepare(self, source, reference, preset, modifier, seed):
        graph = copy.deepcopy(preset['graph'])
        bindings = preset['bindings']

        def inject(key, value=None):
            node, field = bindings[key].rsplit(':', 1)
            inputs = graph[node]['inputs']
            if key == 'prompt':
                base = inputs[field]
                inputs[field] = f'{base}\n{modifier}' if base else modifier
            else:
                inputs[field] = value

        with source.open('rb') as image:
            inject('image', self.upload(source.suffix.lower(), image.read(MAX_IMAGE + 1)))
        if reference:
            inject('outfit', self.upload(*reference))
        if modifier:
            inject('prompt')
        if seed is not None:
            inject('seed', seed)
        return graph

    def submit(self, graph, job_id):
        result = self._json('/prompt', json.dumps({'prompt': graph, 'client_id': job_id,
                            'extra_data': {'portrait_studio_id': job_id}}).encode())
        prompt_id = result.get('prompt_id')
        if not safe_components(prompt_id) or '/' in prompt_id:
            raise StudioEditError('ComfyUI did not confirm submission with a prompt ID.')
        return prompt_id

    def _listing(self, path):
        try:
            return self._json(path)
        except HTTPError as error:
            if missing_listing(error):
                return None
            raise

    def find_job(self, job_id):
        def matches(entry):
            return (isinstance(entry, list) and len(entry) >= 4 and isinstance(entry[3], dict)
                    and entry[3].get('portrait_studio_id') == job_id)

        queue = self._listing('/queue')
        if isinstance(queue, dict):
            for key in ('queue_running', 'queue_pending'):
                for entry in queue.get(key, []):
                    if matches(entry):
                        return entry[1]
        history = self._listing('/history?max_items=50')
        if isinstance(history, dict):
            for prompt_id, entry in history.items():
                if isinstance(entry, dict) and matches(entry.get('prompt')):
                    return prompt_id
        return None

    def job(self, prompt_id, output_node):
        try:
            payload = self._json('/history/' + quote(prompt_id, safe=''))
        except HTTPError as error:
            if_deleted(error)
        result = payload.get(prompt_id) if isinstance(payload, dict) else None
        if result is None:
            return {'status': 'queued'}
        if not isinstance(result, dict):
            raise StudioEditError('ComfyUI returned invalid job data.')
        status = result.get('status') or {}
        if not isinstance(status, dict):
            raise StudioEditError('ComfyUI returned invalid job data.')
        if status.get('status_str') == 'error':
            messages = status.get('messages', [])
            message = next((item[1].get('exception_message') for item in messages
                            if isinstance(item, list) and len(item) == 2 and item[0] == 'execution_error'
                            and isinstance(item[1], dict)), None)
            return {'status': 'failed', 'error': str(message or 'ComfyUI reported an execution error.')[:1000]}
        if not status.get('completed'):
            return {'status': 'running'}
        outputs = result.get('outputs') or {}
        if not isinstance(outputs, dict):
            raise StudioEditError('ComfyUI returned invalid job data.')
        node = outputs.get(output_node) or {}
        images = node.get('images', []) if isinstance(node, dict) else []
        if not isinstance(images, list):
            raise StudioEditError('ComfyUI returned invalid job data.')
        return {'status': 'done', 'outputs': images}

    def output(self, outputs):
        if not isinstance(outputs, list):
            return None
        for image in outputs:
            if not isinstance(image, dict):
                continue
            name, folder, kind = image.get('filename'), image.get('subfolder', ''), image.get('type')
            if not safe_components(name) or '/' in name or not safe_components(folder, empty=True) or kind not in ('output', 'temp'):
                continue
            suffix = PurePosixPath(name).suffix.lower()
            if suffix not in IMAGE_TYPES:
                continue
            query = urlencode({'filename': name, 'subfolder': folder, 'type': kind})
            try:
                with self._open('/view?' + query) as response:
                    return checked_image(response, suffix,
                                         type_message='ComfyUI did not return an image of the expected type.',
                                         size_message='ComfyUI returned an empty or oversized image.')
            except HTTPError as error:
                if_deleted(error)
        return None

    def provider(self, preset=None, output_node=None):
        return ComfyEditProvider(self, preset, output_node)


def uuid_name(suffix):
    from uuid import uuid4
    return uuid4().hex + suffix


class ComfyEditProvider:
    """EditProvider: prepare/submit/find_job/job/fetch against standalone ComfyUI."""

    def __init__(self, editor, preset=None, output_node=None):
        self.editor = editor
        self.preset = preset
        self.output_node = output_node if output_node is not None else (preset or {}).get('bindings', {}).get('output')
        self.origin = hashlib.sha256(editor.endpoint.encode()).hexdigest()

    def prepare(self, source, reference, prompt, seed):
        return self.editor.prepare(source, reference, self.preset, prompt, seed)

    def submit(self, prepared, prompt, seed, job_id):
        return self.editor.submit(prepared, job_id)

    def find_job(self, job_id):
        return self.editor.find_job(job_id)

    def job(self, upstream_id):
        return self.editor.job(upstream_id, self.output_node)

    def fetch(self, outputs):
        return self.editor.output(outputs)

    def submit_error(self, error):
        detail = f'ComfyUI rejected the edit (HTTP {error.code}).'
        try:
            rejection = json.loads(error.read(65536))
            if isinstance(rejection, dict):
                message = rejection.get('error')
                if isinstance(message, dict) and message.get('message'):
                    detail += ' ' + str(message['message'])[:500]
        except (ValueError, OSError):
            pass
        return detail
