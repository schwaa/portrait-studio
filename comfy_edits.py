"""Execute a trusted, registered API-format graph on standalone ComfyUI."""

import json
from pathlib import PurePosixPath
from urllib.parse import quote, urlencode
from urllib.request import Request
from uuid import uuid4

from studio_edits import IMAGE_TYPES, MAX_IMAGE, StudioEditError


def _components(value, *, empty=False):
    return isinstance(value, str) and ((empty and value == '') or all(
        piece and piece not in {'.', '..'} and '\\' not in piece and '\0' not in piece
        for piece in value.split('/')
    ))


class ComfyEditor:
    def __init__(self, endpoint, opener):
        self.endpoint = endpoint
        self.opener = opener

    def _open(self, path, data=None, content_type='application/json'):
        if not self.endpoint:
            raise StudioEditError('Set the standalone ComfyUI endpoint in Workflow settings.')
        return self.opener.open(Request(self.endpoint + path, data=data,
                                       headers={'Content-Type': content_type} if data is not None else {}), timeout=15)

    def _json(self, path, data=None, content_type='application/json'):
        with self._open(path, data, content_type) as response:
            raw = response.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise StudioEditError('ComfyUI returned too much job data.')
        try:
            result = json.loads(raw)
        except (ValueError, RecursionError) as error:
            raise StudioEditError('ComfyUI returned invalid job data.') from error
        if not isinstance(result, dict):
            raise StudioEditError('ComfyUI returned invalid job data.')
        return result

    def upload(self, suffix, image):
        if not image or len(image) > MAX_IMAGE or suffix not in IMAGE_TYPES:
            raise StudioEditError('ComfyUI input must be a PNG, JPEG, or WebP under 64 MiB.')
        boundary = uuid4().hex
        name = uuid4().hex + suffix
        prefix = (f'--{boundary}\r\nContent-Disposition: form-data; name="subfolder"\r\n\r\nportrait-studio\r\n'
                  f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{name}"\r\n'
                  f'Content-Type: {IMAGE_TYPES[suffix]}\r\n\r\n').encode()
        body = b''.join((prefix, image, f'\r\n--{boundary}--\r\n'.encode()))
        result = self._json('/upload/image', body, f'multipart/form-data; boundary={boundary}')
        filename, folder = result.get('name'), result.get('subfolder', '')
        if result.get('type') != 'input' or not _components(filename) or '/' in filename or not _components(folder, empty=True):
            raise StudioEditError('ComfyUI did not return a usable input image.')
        return f'{folder}/{filename}' if folder else filename

    def prepare(self, source, reference, preset, modifier, seed):
        graph = preset['graph']  # The registry loads a private copy for every submission.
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
        if not _components(prompt_id) or '/' in prompt_id:
            raise StudioEditError('ComfyUI did not confirm submission with a prompt ID.')
        return prompt_id

    def find_job(self, job_id):
        def matches(entry):
            return (isinstance(entry, list) and len(entry) >= 4 and isinstance(entry[3], dict)
                    and entry[3].get('portrait_studio_id') == job_id)

        queue = self._json('/queue')
        for key in ('queue_running', 'queue_pending'):
            for entry in queue.get(key, []):
                if matches(entry):
                    return entry[1]
        for prompt_id, entry in self._json('/history?max_items=50').items():
            if isinstance(entry, dict) and matches(entry.get('prompt')):
                return prompt_id
        return None

    def job(self, prompt_id, output_node):
        result = self._json('/history/' + quote(prompt_id, safe='')).get(prompt_id)
        if result is None:
            return {'status': 'queued'}
        status = result.get('status', {})
        if status.get('status_str') == 'error':
            messages = status.get('messages', [])
            message = next((item[1].get('exception_message') for item in messages
                            if isinstance(item, list) and len(item) == 2 and item[0] == 'execution_error'
                            and isinstance(item[1], dict)), None)
            return {'status': 'failed', 'error': str(message or 'ComfyUI reported an execution error.')[:1000]}
        if not status.get('completed'):
            return {'status': 'running'}
        images = result.get('outputs', {}).get(output_node, {}).get('images', [])
        return {'status': 'done', 'outputs': images}

    def output(self, outputs):
        for image in outputs:
            if not isinstance(image, dict):
                continue
            name, folder, kind = image.get('filename'), image.get('subfolder', ''), image.get('type')
            if not _components(name) or '/' in name or not _components(folder, empty=True) or kind not in ('output', 'temp'):
                continue
            suffix = PurePosixPath(name).suffix.lower()
            if suffix not in IMAGE_TYPES:
                continue
            query = urlencode({'filename': name, 'subfolder': folder, 'type': kind})
            with self._open('/view?' + query) as response:
                if response.headers.get_content_type() != IMAGE_TYPES[suffix]:
                    raise StudioEditError('ComfyUI did not return an image of the expected type.')
                data = response.read(MAX_IMAGE + 1)
            if not data or len(data) > MAX_IMAGE:
                raise StudioEditError('ComfyUI returned an empty or oversized image.')
            return suffix, data
        return None
