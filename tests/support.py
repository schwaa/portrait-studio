"""Fixtures shared by Portrait Studio tests: quiet HTTP servers, headers, and polling."""

import json
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from fastapi.testclient import TestClient

from portrait_studio import StudioConnection, create_app
from remote_access import RemoteConfig

HEADERS = {'X-Portrait-Studio': 'person-package'}
MARKER = HEADERS
PNG = b'\x89PNG\r\n\x1a\nfixture'
LOCALHOST = 'http://localhost'
WORKFLOW_SETTINGS = '/api/settings/workflows'

COMFY_GRAPH = {
    '1': {'class_type': 'LoadImage', 'inputs': {'image': 'old-person.png'}},
    '2': {'class_type': 'LoadImage', 'inputs': {'image': 'old-outfit.png'}},
    '3': {'class_type': 'Prompt', 'inputs': {'text': 'Transfer clothing.', 'seed': 42}},
    '4': {'class_type': 'SaveImage', 'inputs': {'images': ['1', 0]}},
    '5': {'class_type': 'SaveImage', 'inputs': {'images': ['2', 0]}},
}


@contextmanager
def serving(server):
    with server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


class QuietHandler(BaseHTTPRequestHandler):
    """Local fixture handler that does not write access logs."""

    def log_message(self, *_args):
        pass

    def send(self, data, code=200, mime='application/json'):
        raw = data if isinstance(data, (bytes, bytearray)) else json.dumps(data).encode()
        self.send_response(code)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def temp_dir(case):
    return Path(case.enterContext(tempfile.TemporaryDirectory()))


def temp_library(case):
    return temp_dir(case) / 'people'


def make_client(connection, library):
    return TestClient(create_app(connection, library), base_url=LOCALHOST)


def app_client(case, connection, library):
    return case.enterContext(make_client(connection, library))


# Throwaway only. The real ticket secret never appears in tests.
THROWAWAY_SECRET = b'throwaway-remote-session-secret-0123456789'
REMOTE = RemoteConfig(
    port=8092,
    host='0.0.0.0',
    remote_hosts=('therowebots.com:8081',),
    frame_ancestors=('http://therowebots.com:8080',),
    allow_settings=False,
    secret=THROWAWAY_SECRET,
)


def remote_app(library, remote=None, *, bind_host='127.0.0.1'):
    return create_app(StudioConnection(), library, bind_host=bind_host, remote=REMOTE if remote is None else remote)


def remote_client(app, host='therowebots.com:8081', port=8092, *, client=('testclient', 50000)):
    """Remote-port TestClient. base_url sets scope['server']; Host is only a header."""
    return TestClient(
        app,
        base_url=f'http://127.0.0.1:{port}',
        headers={'Host': host},
        client=client,
    )


def wait_until(check, *, seconds=5, interval=0.05):
    """Call check until it returns a truthy value or the deadline passes.

    Returns the last value. Callers keep their own assertions, including on timeout.
    """
    deadline = time.monotonic() + seconds
    value = check()
    while not value and time.monotonic() < deadline:
        time.sleep(interval)
        value = check()
    return value


class StudioHarness:
    """Imagination Studio fixture used by edit, cast, planner, and reference-set tests."""

    def setUp(self):
        root = temp_dir(self)
        self.library = root / 'people'
        self.params = []
        self.state = 'queued'
        self.disconnect = False
        self.available = True
        self.uploads = []
        self.pictures = 10
        self.film = {'id': 'test-film', 'name': 'Disposable', 'updatedAt': '1',
                     'characters': [{'id': 'other', 'name': 'Keep me', 'images': []}], 'scenes': []}
        self.second_film = self.film | {'id': 'second-film', 'name': 'Episode two'}
        self.conflict = False
        self.conflict_count = 0
        self.output_type = 'image/png'
        self.job_missing = False
        fixture = self

        class Studio(QuietHandler):
            def do_GET(self):
                if self.path == '/api/slate/projects/test-film':
                    self.send(fixture.film)
                elif self.path == '/api/slate/projects/second-film':
                    self.send(fixture.second_film)
                elif self.path == '/api/edit/state':
                    self.send({'ready': fixture.available, 'models': [{'id': 'qwen'}], 'pictures': fixture.pictures})
                elif self.path == '/api/jobs':
                    self.send([{'id': f'job-{i}', 'kind': body['kind'], 'title': body['title']}
                               for i, body in enumerate(fixture.params, 1)])
                elif self.path.startswith('/api/jobs/job-'):
                    if fixture.job_missing:
                        self.send_error(404)
                    else:
                        self.send({'status': fixture.state, 'outputs': ['outputs/look.png'], 'error': 'fixture error'})
                elif self.path == '/files/outputs/look.png':
                    self.send(PNG + b'edited', mime=fixture.output_type)
                else:
                    self.send_error(404)

            def do_PUT(self):
                targets = {'/api/slate/projects/test-film': 'film', '/api/slate/projects/second-film': 'second_film'}
                target = targets.get(self.path)
                if target is None:
                    self.send_error(404)
                    return
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if fixture.conflict or fixture.conflict_count:
                    if fixture.conflict:
                        fixture.conflict = False
                    if fixture.conflict_count:
                        fixture.conflict_count -= 1
                    current = getattr(fixture, target)
                    setattr(fixture, target, current | {
                        'updatedAt': str(int(current['updatedAt']) + 1), 'scenes': [{'id': 'concurrent'}],
                    })
                if body.get('updatedAt') != getattr(fixture, target)['updatedAt']:
                    self.send_error(409)
                    return
                film = body | {'updatedAt': '3'}
                setattr(fixture, target, film)
                self.send(film)

            def do_POST(self):
                body = self.rfile.read(int(self.headers['Content-Length']))
                if self.path == '/api/upload' and PNG[:8] in body and b'name="file"' in body:
                    fixture.uploads.append(body)
                    path = 'source.png' if len(fixture.uploads) == 1 else f'source-{len(fixture.uploads)}.png'
                    self.send({'path': f'uploads/{path}'})
                elif self.path == '/api/jobs':
                    fixture.params.append(json.loads(body))
                    if not fixture.disconnect:
                        self.send({'id': f'job-{len(fixture.params)}'})
                else:
                    self.send_error(400)

        port = self.enterContext(serving(ThreadingHTTPServer(('127.0.0.1', 0), Studio)))
        self.config = StudioConnection(f'http://127.0.0.1:{port}', auth='none')
        self.client = self.new_client()
        result = self.client.post('/api/people/create', headers=HEADERS,
                                  data={'name': 'Mara', 'canonical_index': '0'},
                                  files={'files': ('front.png', PNG)})
        self.assertEqual(result.status_code, 201, result.text)
        self.person = result.json()
        self.route = f"/api/people/{self.person['id']}/edits"

    def new_client(self):
        return app_client(self, self.config, self.library)

    def submit(self, job_id=None):
        job_id = job_id or uuid4().hex
        response = self.client.post(self.route, headers=HEADERS, json={
            'id': job_id, 'still': 'stills/01.png', 'prompt': 'Change the hair to auburn',
        })
        self.assertEqual(response.status_code, 202, response.text)
        return job_id, response.json()


class ComfyHarness:
    """Standalone ComfyUI fixture used by edit, upscale, batch, and sheet tests."""

    def setUp(self):
        folder = temp_dir(self)
        self.uploads, self.prompts, self.views = [], [], []
        self.failed = False
        self.failed_jobs = set()
        self.image = PNG + b'edited'
        self.drop_prompt = False
        self.prompt_codes = []
        fixture = self

        class Comfy(QuietHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers['Content-Length']))
                if self.path == '/upload/image':
                    fixture.uploads.append(raw)
                    self.send({'name': f'input-{len(fixture.uploads)}.png', 'subfolder': 'portrait-studio', 'type': 'input'})
                elif self.path == '/prompt':
                    fixture.prompts.append(json.loads(raw))
                    if fixture.drop_prompt:
                        fixture.drop_prompt = False
                        fixture.prompt_codes.append(500)
                        self.send({'error': 'lost'}, 500)
                    else:
                        fixture.prompt_codes.append(200)
                        self.send({'prompt_id': f'job-{len(fixture.prompts)}'})
                else:
                    self.send({}, 404)

            def do_GET(self):
                url = urlsplit(self.path)
                if url.path == '/queue':
                    self.send({'queue_running': [], 'queue_pending': []})
                elif url.path == '/history':
                    history = {}
                    for index, prompt in enumerate(fixture.prompts, 1):
                        ident = prompt.get('extra_data', {}).get('portrait_studio_id')
                        history[f'job-{index}'] = {
                            'prompt': [0, f'job-{index}', {}, {'portrait_studio_id': ident}],
                            'status': {'completed': True, 'status_str': 'success'},
                            'outputs': {'4': {'images': [{'filename': 'wanted.png', 'subfolder': '', 'type': 'output'}]}},
                        }
                    self.send(history)
                elif url.path.startswith('/history/'):
                    job = url.path.split('/')[-1]
                    failed = fixture.failed or job in fixture.failed_jobs
                    status = {'completed': not failed, 'status_str': 'error' if failed else 'success'}

                    def image(name):
                        return {'filename': name, 'subfolder': 'folder two', 'type': 'output'}

                    self.send({job: {'status': status, 'outputs': {'4': {'images': [image('wanted.png')]},
                                                                   '5': {'images': [image('other.png')]}}}})
                elif url.path == '/view':
                    fixture.views.append(parse_qs(url.query))
                    self.send(fixture.image, mime='image/png')
                else:
                    self.send({}, 404)

        port = self.enterContext(serving(ThreadingHTTPServer(('127.0.0.1', 0), Comfy)))
        self.client = app_client(self, StudioConnection(), folder / 'people')
        self.client.put(f'{WORKFLOW_SETTINGS}/endpoint', headers=HEADERS,
                        json={'url': f'http://127.0.0.1:{port}'}).raise_for_status()
        person = self.client.post('/api/people/create', headers=HEADERS, data={'name': 'Mara', 'canonical_index': 0},
                                  files={'files': ('photo.png', PNG)}).json()
        self.route = f"/api/people/{person['id']}/edits"

    def register(self, bindings, kind='outfit'):
        preset = self.client.post(WORKFLOW_SETTINGS, headers=HEADERS, json={
            'name': 'Fixture', 'kind': kind, 'graph': COMFY_GRAPH,
            'bindings': bindings | {'image': '1:image', 'output': '4'},
        })
        self.assertEqual(preset.status_code, 201, preset.text)
        return 'comfy:' + preset.json()['revision']
