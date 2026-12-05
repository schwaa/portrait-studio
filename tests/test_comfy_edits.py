import io
import json
import tempfile
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image

from portrait_studio import StudioConnection, create_app
from test_connection import serving
from test_studio_edits import HEADERS, PNG
from test_workflow_settings import SETTINGS

GRAPH = {
    '1': {'class_type': 'LoadImage', 'inputs': {'image': 'old-person.png'}},
    '2': {'class_type': 'LoadImage', 'inputs': {'image': 'old-outfit.png'}},
    '3': {'class_type': 'Prompt', 'inputs': {'text': 'Transfer clothing.', 'seed': 42}},
    '4': {'class_type': 'SaveImage', 'inputs': {'images': ['1', 0]}},
    '5': {'class_type': 'SaveImage', 'inputs': {'images': ['2', 0]}},
}


class ComfyEditTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.uploads, self.prompts, self.views = [], [], []
        self.failed = False
        self.failed_jobs = set()
        self.image = PNG + b'edited'
        fixture = self

        class Comfy(BaseHTTPRequestHandler):
            def send(self, data, code=200, mime='application/json'):
                self.send_response(code)
                self.send_header('Content-Type', mime)
                self.end_headers()
                self.wfile.write(json.dumps(data).encode() if mime == 'application/json' else data)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers['Content-Length']))
                if self.path == '/upload/image':
                    fixture.uploads.append(raw)
                    self.send({'name': f'input-{len(fixture.uploads)}.png', 'subfolder': 'portrait-studio', 'type': 'input'})
                elif self.path == '/prompt':
                    fixture.prompts.append(json.loads(raw))
                    self.send({'prompt_id': f'job-{len(fixture.prompts)}'})
                else:
                    self.send({}, 404)

            def do_GET(self):
                url = urlsplit(self.path)
                if url.path.startswith('/history/'):
                    job = url.path.split('/')[-1]
                    failed = fixture.failed or job in fixture.failed_jobs
                    status = {'completed': not failed, 'status_str': 'error' if failed else 'success'}
                    image = lambda name: {'filename': name, 'subfolder': 'folder two', 'type': 'output'}
                    self.send({job: {'status': status, 'outputs': {'4': {'images': [image('wanted.png')]},
                                                                   '5': {'images': [image('other.png')]}}}})
                elif url.path == '/view':
                    fixture.views.append(parse_qs(url.query))
                    self.send(fixture.image, mime='image/png')
                else:
                    self.send({}, 404)

            def log_message(self, *_args):
                pass

        port = self.enterContext(serving(ThreadingHTTPServer(('127.0.0.1', 0), Comfy)))
        self.client = self.enterContext(TestClient(create_app(StudioConnection(), folder / 'people'), base_url='http://localhost'))
        self.client.put(f'{SETTINGS}/endpoint', headers=HEADERS, json={'url': f'http://127.0.0.1:{port}'}).raise_for_status()
        person = self.client.post('/api/people/create', headers=HEADERS, data={'name': 'Mara', 'canonical_index': 0},
                                  files={'files': ('photo.png', PNG)}).json()
        self.route = f"/api/people/{person['id']}/edits"

    def register(self, bindings, kind='outfit'):
        preset = self.client.post(SETTINGS, headers=HEADERS, json={'name': 'Fixture', 'kind': kind, 'graph': GRAPH,
                                  'bindings': bindings | {'image': '1:image', 'output': '4'}})
        self.assertEqual(preset.status_code, 201, preset.text)
        return 'comfy:' + preset.json()['revision']

    def test_two_images_modifier_seed_and_only_mapped_output(self):
        workflow = self.register({'outfit': '2:image', 'prompt': '3:text', 'seed': '3:seed'})
        data = self.client.get(self.route).json()
        self.assertIn(workflow, data['workflows'])
        self.assertTrue(data['workflow_inputs'][workflow]['reference'])
        for modifier in ('Keep the lighting.', ''):
            result = self.client.post(f'{self.route}/reference', headers=HEADERS, data={
                'id': uuid4().hex, 'still': 'stills/01.png', 'workflow': workflow, 'modifier': modifier,
            }, files={'outfit': ('wardrobe.png', PNG + b'outfit')})
            self.assertEqual(result.status_code, 202, result.text)
            job = result.json()
            self.assertEqual(job['backend'], 'comfyui')
            status = self.client.get(f"{self.route}/{job['id']}").json()
            self.assertEqual(status['status'], 'done', status)
            self.assertEqual(self.client.get(f"{self.route}/{job['id']}/preview").content, PNG + b'edited')
        first, second = [p['prompt'] for p in self.prompts]
        self.assertIn(PNG + b'outfit', self.uploads[1])
        self.assertNotIn(PNG + b'outfit', self.uploads[0])
        self.assertEqual(first['1']['inputs']['image'], 'portrait-studio/input-1.png')
        self.assertEqual(first['2']['inputs']['image'], 'portrait-studio/input-2.png')
        self.assertEqual(first['3']['inputs']['text'], 'Transfer clothing.\nKeep the lighting.')
        self.assertEqual(second['3']['inputs']['text'], 'Transfer clothing.')
        self.assertNotEqual(first['3']['inputs']['seed'], second['3']['inputs']['seed'])
        self.assertEqual(self.views, [{'filename': ['wanted.png'], 'subfolder': ['folder two'], 'type': ['output']}] * 2)

    def test_unbound_prompt_seed_and_provider_failure(self):
        workflow = self.register({})
        self.failed = True
        result = self.client.post(self.route, headers=HEADERS, json={
            'id': uuid4().hex, 'still': 'stills/01.png', 'workflow': workflow, 'prompt': '',
        })
        self.assertEqual(result.status_code, 202, result.text)
        job = result.json()
        params = self.prompts[0]['prompt']
        self.assertEqual(params['3']['inputs'], {'text': 'Transfer clothing.', 'seed': 42})
        self.assertIsNone(job['seed'])
        self.assertEqual(self.client.get(f"{self.route}/{job['id']}").json()['status'], 'failed')
        self.assertFalse(self.views)

    def test_batch_import_and_prepare_preserves_originals(self):
        imported = self.client.post('/api/people/import-photos', headers=HEADERS,
                                    data={'name': 'Second', 'canonical_index': 0},
                                    files={'files': ('photo.png', PNG + b'second')})
        self.assertEqual(imported.status_code, 201, imported.text)
        second = imported.json()['id']
        duplicate = self.client.post('/api/people/import-photos', headers=HEADERS,
                                     data={'name': 'Renamed', 'canonical_index': 0},
                                     files={'files': ('different.png', PNG + b'second')})
        self.assertEqual(duplicate.status_code, 409)
        first = self.route.split('/')[3]
        unsupported = self.register({'outfit': '2:image'})
        workflow = self.register({'prompt': '3:text'})
        options = self.client.get('/api/batches/workflows').json()
        self.assertEqual(set(options), {workflow})
        body = {'people': [first, second], 'workflow': unsupported}
        self.assertEqual(self.client.post('/api/batches', headers=HEADERS, json=body).status_code, 400)
        result = self.client.post('/api/batches', headers=HEADERS,
                                  json=body | {'workflow': workflow, 'modifier': 'Neutral lighting'})
        self.assertEqual(result.status_code, 202, result.text)
        url = '/api/batches/' + result.json()['id']
        for _ in range(90):
            items = self.client.get(url).json()['items']
            if all(item['status'] == 'done' for item in items):
                break
            time.sleep(.1)
        self.assertEqual([item['status'] for item in items], ['done', 'done'], items)
        for person, item, original in zip((first, second), items, (PNG, PNG + b'second'), strict=True):
            base = f'/api/people/{person}'
            self.assertEqual(self.client.get(base + '/stills/01.png').content, original)
            self.assertEqual(self.client.get(base + f"/edits/{item['id']}/preview").content, PNG + b'edited')
        self.assertEqual(len(self.prompts), 2)
        self.assertTrue(all(p['prompt']['3']['inputs']['text'].endswith('Neutral lighting') for p in self.prompts))

    def test_default_look_drives_new_batches_and_delete_falls_back(self):
        workflow = self.register({})
        base = self.route.removesuffix('/edits')
        pid = base.split('/')[-1]
        look = uuid4().hex
        self.client.post(self.route, headers=HEADERS, json={
            'id': look, 'still': 'stills/01.png', 'workflow': workflow,
        }).raise_for_status()
        self.assertEqual(self.client.get(f'{self.route}/{look}').json()['status'], 'done')
        self.assertEqual(self.client.put(base + '/default-photo', headers=HEADERS,
                                        json={'photo': f'look:{look}'}).status_code, 400)
        self.client.post(f'{self.route}/{look}/save', headers=HEADERS, json={'name': 'Studio look'}).raise_for_status()
        chosen = self.client.put(base + '/default-photo', headers=HEADERS, json={'photo': f'look:{look}'})
        self.assertEqual(chosen.status_code, 200, chosen.text)
        self.assertEqual(self.client.get(base).json()['default_photo'], f'look:{look}')
        self.assertEqual(self.client.get('/api/people?page=1').json()['default_photos'][pid], f'look:{look}')
        self.assertEqual(self.client.get(base).json()['person']['canonical_still'], 'stills/01.png')
        batch = self.client.post('/api/batches', headers=HEADERS, json={'workflow': workflow, 'people': [pid]})
        batch.raise_for_status()
        for _ in range(40):
            if len(self.uploads) == 2:
                break
            time.sleep(.1)
        self.assertEqual(len(self.uploads), 2)
        self.assertIn(PNG + b'edited', self.uploads[1])
        self.client.delete(f'{self.route}/{look}', headers=HEADERS).raise_for_status()
        self.assertEqual(self.client.get(base).json()['default_photo'], 'stills/01.png')
        self.assertEqual(self.client.get(base + '/stills/01.png').content, PNG)

    def test_sheet_generation_uses_default_and_saves_four_references(self):
        base = self.route.removesuffix('/edits')
        original = self.client.get(base).json()['default_photo']
        source = io.BytesIO()
        Image.new('RGB', (600, 400), 'orange').save(source, 'PNG')
        self.image = source.getvalue()
        workflow = self.register({'seed': '3:seed'}, kind='sheet')
        self.assertNotIn(workflow, self.client.get('/api/batches/workflows').json())
        self.assertNotIn(workflow, self.client.get(self.route).json()['workflows'])
        job = uuid4().hex
        result = self.client.post(self.route + '/generate-sheet', headers=HEADERS, json={'id': job, 'workflow': workflow})
        self.assertEqual(result.status_code, 202, result.text)
        for _ in range(55):
            state = self.client.get(f'{self.route}/{job}').json()
            if state['status'] not in {'queued', 'running'}:
                break
            time.sleep(.1)
        self.assertEqual(state['status'], 'done', state)
        self.assertEqual(state['still'], original)
        self.assertFalse(state['saved'])
        sets = self.client.get(base + '/reference-sets').json()
        self.assertEqual([v['key'] for v in sets[0]['views']], ['close-up', 'front', 'side', 'back'])
        self.assertEqual(self.client.get(f"{base}/reference-sets/{sets[0]['id']}/source").content, self.image)
        self.assertEqual(self.client.get(base).json()['default_photo'], original)

    def test_sheet_batch_creates_reference_sets_and_can_retry_only_failures(self):
        source = io.BytesIO()
        Image.new('RGB', (600, 400), 'orange').save(source, 'PNG')
        self.image = source.getvalue()
        first = self.route.split('/')[3]
        second = self.client.post('/api/people/create', headers=HEADERS,
                                  data={'name': 'Second', 'canonical_index': 0},
                                  files={'files': ('second.png', PNG + b'second')}).json()['id']
        workflow = self.register({}, kind='sheet')
        sheet_choices = self.client.get('/api/batches/workflows?kind=sheet').json()
        self.assertEqual(set(sheet_choices), {workflow})
        self.failed_jobs = {'job-1'}
        data = {'kind': 'sheet', 'workflow': workflow, 'people': [first, second]}
        self.assertEqual(self.client.post('/api/batches', headers=HEADERS, json=data | {'kind': 'photo'}).status_code, 400)

        def complete(people):
            run = self.client.post('/api/batches', headers=HEADERS, json=data | {'people': people})
            self.assertEqual(run.status_code, 202, run.text)
            for _ in range(85):
                batch = self.client.get('/api/batches/' + run.json()['id']).json()
                if all(item['status'] in {'done', 'failed'} for item in batch['items']):
                    break
                time.sleep(.1)
            self.assertEqual(batch['kind'], 'sheet')
            return batch['items']

        items = complete([first, second])
        self.assertEqual([row['status'] for row in items], ['failed', 'done'])
        repeated = complete([first])
        self.assertEqual(repeated[0]['status'], 'done')
        for person_id, item, original in [(first, repeated[0], PNG), (second, items[1], PNG + b'second')]:
            base = f'/api/people/{person_id}'
            self.assertEqual(self.client.get(base + '/stills/01.png').content, original)
            sets = self.client.get(base + '/reference-sets').json()
            self.assertEqual([entry['id'] for entry in sets], [item['id']])
            self.assertEqual(len(sets[0]['views']), 4)
            self.assertEqual(self.client.get(base).json()['default_photo'], 'stills/01.png')
        self.assertEqual(len(self.prompts), 3)

    def test_upscale_uses_the_selected_saved_look_and_requires_explicit_save(self):
        base = self.route.removesuffix('/edits')
        initial = self.client.get(base).json()['default_photo']
        appearance = self.register({}, kind='appearance')
        ident = uuid4().hex
        self.client.post(self.route, headers=HEADERS, json={'id': ident, 'still': initial, 'workflow': appearance}).raise_for_status()
        self.client.get(f'{self.route}/{ident}').raise_for_status()
        self.client.post(f'{self.route}/{ident}/save', headers=HEADERS, json={'name': 'Video still'}).raise_for_status()
        source = 'look:' + ident
        output = io.BytesIO()
        Image.new('RGB', (60, 40), 'blue').save(output, 'PNG')
        self.image = output.getvalue()
        upscale = self.register({}, kind='upscale')
        choices = self.client.get(self.route).json()
        self.assertEqual(choices['upscale_workflows'], {upscale: 'Fixture'})
        self.assertNotIn(upscale, choices['workflows'])
        self.assertNotIn(upscale, self.client.get('/api/batches/workflows').json())
        request = {'id': uuid4().hex, 'still': source, 'workflow': upscale, 'auto_add': True}
        self.assertEqual(self.client.post(self.route, headers=HEADERS, json=request).status_code, 400)
        response = self.client.post(self.route + '/upscale', headers=HEADERS, json=request)
        self.assertEqual(response.status_code, 202, response.text)
        path = f"{self.route}/{request['id']}"
        for _ in range(55):
            actual = self.client.get(path).json()
            if actual['status'] not in {'queued', 'running'}:
                break
            time.sleep(.1)
        self.assertEqual(actual['status'], 'done', actual)
        self.assertFalse(actual['saved'])
        self.assertEqual(actual['still'], source)
        self.assertIn(PNG + b'edited', self.uploads[-1])
        self.assertEqual(self.client.get(path + '/preview').content, self.image)
        self.assertEqual(self.client.get(path + '/thumbnail').status_code, 404)
        saved = self.client.post(path + '/save', headers=HEADERS, json={'name': 'Upscaled video still'})
        self.assertTrue(saved.json()['saved'])
        self.assertEqual(self.client.get(path + '/thumbnail').status_code, 200)
        self.assertEqual(self.client.get(base).json()['default_photo'], initial)
