import base64
import io
import json
import tempfile
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image

from person_package import import_person
from portrait_studio import StudioConnection, create_app
from test_connection import serving

MARKER = {'X-Portrait-Studio': 'person-package'}
SETTINGS = '/api/settings/vision'


class VisionTests(unittest.TestCase):
    def setUp(self):
        self.library = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'people'
        source = io.BytesIO()
        Image.new('RGB', (16, 12), '#c27d67').save(source, 'PNG')
        self.png = source.getvalue()
        rendered = io.BytesIO()
        Image.new('RGB', (16, 12), '#48b978').save(rendered, 'PNG')
        self.look_png = rendered.getvalue()
        self.offline = False
        self.entered = Event()
        self.continue_ = Event()
        self.continue_.set()
        self.requests = []
        fixture = self

        class Server(BaseHTTPRequestHandler):
            def respond(self, status, result):
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(result).encode())

            def do_GET(self):
                if self.path == '/api/edit/state':
                    return self.respond(200, {'ready': True, 'models': [{'id': 'qwen'}]})
                if self.path == '/api/jobs/render':
                    return self.respond(200, {'status': 'done', 'outputs': ['outputs/look.png']})
                if self.path == '/files/outputs/look.png':
                    self.send_response(200)
                    self.send_header('Content-Type', 'image/png')
                    self.end_headers()
                    return self.wfile.write(fixture.look_png)
                self.respond(200, {'data': [{'id': 'vision-fixture'}]})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers['Content-Length']))
                if self.path == '/api/upload':
                    return self.respond(200, {'path': 'uploads/source.png'})
                if self.path == '/api/jobs':
                    return self.respond(200, {'id': 'render'})
                fixture.requests.append(json.loads(raw))
                fixture.entered.set()
                if fixture.offline:
                    return self.respond(503, {})
                fixture.continue_.wait(4)
                content = {'description': 'A character with auburn hair and blue eyes.',
                           'traits': {'hair_color': 'auburn', 'eye_color': 'blue', 'height': '7 feet'}}
                image = fixture.requests[-1]['messages'][0]['content'][-1]['image_url']['url']
                with Image.open(io.BytesIO(base64.b64decode(image.split(',', 1)[1]))) as uploaded:
                    red, green, _ = uploaded.getpixel((0, 0))
                if green > red:
                    content = {'description': 'A character with blonde hair.',
                               'traits': {'hair_color': 'blonde'}}
                self.respond(200, {'choices': [{'message': {'content': json.dumps(content)}}]})

            def log_message(self, *_):
                pass

        port = self.enterContext(serving(ThreadingHTTPServer(('127.0.0.1', 0), Server)))
        self.settings = {'url': f'http://127.0.0.1:{port}/v1', 'model': 'vision-fixture'}
        self.studio = StudioConnection(f'http://127.0.0.1:{port}', auth='none')

    def app(self):
        return TestClient(create_app(self.studio, self.library), base_url='http://localhost')

    def create(self, client, name='Avery', description=''):
        response = client.post('/api/people/create', headers=MARKER,
                               data={'name': name, 'description': description, 'canonical_index': '0'},
                               files={'files': ('face.png', self.png)})
        response.raise_for_status()
        return '/api/people/' + response.json()['id']

    def until(self, check):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            value = check()
            if value:
                return value
            time.sleep(.05)
        self.fail('Background analysis did not reach the expected state')

    def test_offline_queue_survives_restart_and_indexes_traits(self):
        self.offline = True
        with self.app() as client:
            self.assertEqual(client.put(SETTINGS, json=self.settings).status_code, 403)
            result = client.put(SETTINGS, headers=MARKER, json=self.settings)
            self.assertEqual(result.status_code, 200, result.text)
            first = self.create(client)
            second = self.create(client, 'Mara')
            self.until(lambda: client.get(SETTINGS).json()['queue']['retrying'] >= 1)
            self.assertEqual(client.get(first).json()['person']['description'], '')
        self.offline = False
        with self.app() as client:
            result = self.until(lambda: client.get(SETTINGS).json()['queue']['done'] == 2)
            self.assertTrue(result)
            found = client.get('/api/people?hair_color=auburn&eye_color=blue').json()['people']
            self.assertEqual([person['name'] for person in found], ['Avery', 'Mara'])
            self.assertEqual(client.get(second + '/profile').json()['height'], 'unknown')
            self.assertIn('auburn hair', client.get(first).json()['person']['description'])
            image = self.requests[-1]['messages'][-1]['content'][-1]['image_url']['url']
            self.assertTrue(base64.b64decode(image.split(',', 1)[1]))

    def test_inflight_analysis_preserves_manual_corrections_and_cleared_values(self):
        self.continue_.clear()
        try:
            with self.app() as client:
                client.put(SETTINGS, headers=MARKER, json=self.settings).raise_for_status()
                person = self.create(client)
                self.assertTrue(self.entered.wait(4))
                client.put(person + '/profile', headers=MARKER,
                           json={'hair_color': 'unknown'}).raise_for_status()
                client.put(person + '/description', headers=MARKER,
                           json={'description': 'Handwritten biography.'}).raise_for_status()
                self.continue_.set()
                self.until(lambda: client.get(SETTINGS).json()['queue']['done'] == 1)
                actual = client.get(person + '/profile').json()
                self.assertEqual(actual['hair_color'], 'unknown')
                self.assertEqual(actual['eye_color'], 'blue')
                self.assertEqual(client.get(person).json()['person']['description'], 'Handwritten biography.')
        finally:
            self.continue_.set()

    def test_imported_canonical_first_and_saved_render_gets_its_own_search_traits(self):
        with self.app() as client:
            client.put(SETTINGS, headers=MARKER, json=self.settings).raise_for_status()
            package = {'schema_version': 1, 'id': 'vision-import', 'name': 'Mara', 'description': '',
                       'canonical_still': 'stills/front.png', 'stills': ['stills/side.png', 'stills/front.png']}
            client.post('/api/people/import', headers=MARKER, files=[
                ('files', ('person.json', json.dumps(package))),
                ('files', ('stills/side.png', self.look_png)),
                ('files', ('stills/front.png', self.png)),
            ]).raise_for_status()
            self.until(lambda: client.get(SETTINGS).json()['queue']['done'] == 2)
            person = '/api/people/vision-import'
            self.assertEqual(client.get(person + '/profile').json()['hair_color'], 'auburn')
            job = uuid4().hex
            client.post(person + '/edits', headers=MARKER,
                        json={'id': job, 'still': 'stills/front.png', 'prompt': 'Change hair to blonde', 'auto_add': True}).raise_for_status()
            self.until(lambda: client.get(f'{person}/edits/{job}').json()['saved'])
            self.until(lambda: client.get(SETTINGS).json()['queue']['done'] == 3)
            found = client.get('/api/people?hair_color=blonde').json()
            self.assertEqual(found['matches']['vision-import']['id'], job)
            self.assertIn('auburn hair', client.get(person).json()['person']['description'])

    def legacy(self, pid):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'stills').mkdir()
            (root / 'stills/01.png').write_bytes(self.png)
            (root / 'person.json').write_text(json.dumps({
                'schema_version': 1, 'id': pid, 'name': pid, 'description': '',
                'canonical_still': 'stills/01.png', 'stills': ['stills/01.png'],
            }))
            import_person(root, self.library)
        return '/api/people/' + pid

    def test_backfill_scans_existing_empty_profiles_and_empty_saved_looks_only(self):
        blank = self.legacy('blank')
        tagged = self.legacy('tagged')
        look_id = uuid4().hex
        folder = self.library.with_name('people-edits') / 'tagged' / look_id
        folder.mkdir(parents=True)
        (folder / 'look.png').write_bytes(self.look_png)
        (folder / 'job.json').write_text(json.dumps({
            'id': look_id, 'status': 'done', 'name': 'Older look', 'output': 'look.png', 'profile': {},
        }))
        with self.app() as client:
            client.put(tagged + '/profile', headers=MARKER, json={'eye_color': 'green'}).raise_for_status()
            client.put(SETTINGS, headers=MARKER, json=self.settings).raise_for_status()
            queued = client.post(SETTINGS + '/backfill', headers=MARKER)
            self.assertEqual(queued.status_code, 202, queued.text)
            self.assertEqual(queued.json(), {'queued': 2, 'skipped': 1})
            self.until(lambda: client.get(SETTINGS).json()['queue']['done'] == 2)
            self.assertEqual(len(self.requests), 2)
            self.assertEqual(client.get(blank + '/profile').json()['hair_color'], 'auburn')
            self.assertEqual(client.get(tagged + '/profile').json()['hair_color'], 'unknown')
            self.assertEqual(client.get('/api/people?hair_color=blonde').json()['matches']['tagged']['id'], look_id)
            self.assertEqual(client.post(SETTINGS + '/backfill', headers=MARKER).json(), {'queued': 0, 'skipped': 3})

    def test_analyze_selected_photo_preserves_existing_traits_and_runs_again(self):
        person = self.legacy('selected')
        path = person + '/vision'
        photo = {'photo': 'stills/01.png'}
        with self.app() as client:
            self.assertEqual(client.post(path, headers=MARKER, json=photo).status_code, 409)
            client.put(SETTINGS, headers=MARKER, json=self.settings).raise_for_status()
            self.assertEqual(client.post(path, json=photo).status_code, 403)
            self.assertEqual(client.post(path, headers=MARKER, json={'photo': 'stills/missing.png'}).status_code, 404)
            client.put(person + '/profile', headers=MARKER, json={'hair_color': 'pink'}).raise_for_status()
            for _ in range(2):
                queued = client.post(path, headers=MARKER, json=photo)
                self.assertEqual(queued.status_code, 202, queued.text)
                state = self.until(lambda: (status := client.get(path, params=photo).json())['status'] == 'done' and status)
                self.assertEqual(state['profile']['hair_color'], 'pink')
                self.assertEqual(state['profile']['eye_color'], 'blue')
            self.assertEqual(len(self.requests), 2)

    def test_selected_alternate_runs_ahead_of_pending_library_work(self):
        person = self.legacy('priority')
        look_id = uuid4().hex
        folder = self.library.with_name('people-edits') / 'priority' / look_id
        folder.mkdir(parents=True)
        (folder / 'look.png').write_bytes(self.look_png)
        (folder / 'job.json').write_text(json.dumps({
            'id': look_id, 'status': 'done', 'name': 'Urgent look', 'output': 'look.png', 'profile': {},
        }))
        client = self.app()
        client.put(SETTINGS, headers=MARKER, json=self.settings).raise_for_status()
        client.post(SETTINGS + '/backfill', headers=MARKER).raise_for_status()
        photo = {'photo': 'look:' + look_id}
        client.post(person + '/vision', headers=MARKER, json=photo).raise_for_status()
        with client:
            self.until(lambda: client.get(SETTINGS).json()['queue']['done'] == 2)
            first = self.requests[0]['messages'][0]['content'][-1]['image_url']['url']
            with Image.open(io.BytesIO(base64.b64decode(first.split(',', 1)[1]))) as image:
                red, green, _ = image.getpixel((0, 0))
            self.assertGreater(green, red)
            self.assertEqual(client.get(person + '/vision', params=photo).json()['profile']['hair_color'], 'blonde')
