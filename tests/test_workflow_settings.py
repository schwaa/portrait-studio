import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from portrait_studio import StudioConnection, create_app
from tests.support import HEADERS

SETTINGS = '/api/settings/workflows'
GRAPH = {
    '1': {'class_type': 'LoadImage', 'inputs': {'image': 'original.png'}},
    '2': {'class_type': 'LoadImage', 'inputs': {'image': 'outfit.png'}},
    '3': {'class_type': 'Text', 'inputs': {'text': 'original prompt', 'seed': 1}},
    '4': {'class_type': 'SaveImage', 'inputs': {'images': ['1', 0]}},
}
PRESET = {'name': 'Wardrobe', 'kind': 'outfit', 'graph': GRAPH,
          'bindings': {'image': '1:image', 'outfit': '2:image', 'prompt': '3:text', 'seed': '3:seed', 'output': '4'}}


class WorkflowSettingsTests(unittest.TestCase):
    def setUp(self):
        self.library = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'people'
        self.client = self.new_client()

    def new_client(self):
        return self.enterContext(TestClient(create_app(StudioConnection(), self.library), base_url='http://localhost'))

    def test_endpoint_and_immutable_presets_persist_without_contact(self):
        endpoint = 'http://127.0.0.1:1'
        response = self.client.put(f'{SETTINGS}/endpoint', headers=HEADERS, json={'url': endpoint + '/'})
        self.assertEqual(response.status_code, 200, response.text)
        first = self.client.post(SETTINGS, headers=HEADERS, json=PRESET)
        second = self.client.post(SETTINGS, headers=HEADERS, json=PRESET | {'bindings': {'image': '1:image', 'output': '4'}})
        for response in (first, second):
            self.assertEqual(response.status_code, 201, response.text)
            self.assertEqual(response.json()['status'], 'not-tested')
        client = self.new_client()
        saved = client.get(SETTINGS).json()
        self.assertEqual(saved['url'], endpoint)
        self.assertEqual({preset['revision'] for preset in saved['presets']}, {first.json()['revision'], second.json()['revision']})
        self.assertNotEqual(first.json()['revision'], second.json()['revision'])
        self.assertEqual(client.get('/api/studio/config').json()['url'], '')

    def test_invalid_settings_leave_last_valid_values(self):
        self.client.put(f'{SETTINGS}/endpoint', headers=HEADERS, json={'url': 'http://127.0.0.1:1'})
        self.client.post(SETTINGS, headers=HEADERS, json=PRESET)
        before = self.client.get(SETTINGS).json()
        for url in ('file:///tmp', 'http://user:secret@host', 'http://host/?token=secret'):
            self.assertEqual(self.client.put(f'{SETTINGS}/endpoint', headers=HEADERS, json={'url': url}).status_code, 400)
        for broken in (
            {'graph': {'nodes': []}}, {'bindings': PRESET['bindings'] | {'image': '999:image'}},
            {'bindings': PRESET['bindings'] | {'seed': '3:text'}}, {'bindings': PRESET['bindings'] | {'outfit': '1:image'}},
        ):
            response = self.client.post(SETTINGS, headers=HEADERS, json=PRESET | broken)
            self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(self.client.post(SETTINGS, headers=HEADERS, content=b'x' * (1024 * 1024 + 1)).status_code, 413)
        self.assertEqual(self.client.put(f'{SETTINGS}/endpoint', json={'url': ''}).status_code, 403)
        self.assertEqual(self.client.get(SETTINGS).json(), before)

    def test_preset_kind_output_and_seed_branches(self):
        sheet = PRESET | {'kind': 'sheet'}
        upscale = PRESET | {'kind': 'upscale', 'bindings': {'image': '1:image', 'output': '4'}}
        self.assertEqual(self.client.post(SETTINGS, headers=HEADERS, json=sheet).status_code, 400)
        self.assertEqual(self.client.post(SETTINGS, headers=HEADERS, json=PRESET | {'kind': 'upscale'}).status_code, 400)
        self.assertEqual(self.client.post(SETTINGS, headers=HEADERS, json=PRESET | {'kind': 'nope'}).status_code, 400)
        seeded = json.loads(json.dumps(PRESET))
        seeded['graph']['3']['inputs']['seed'] = True
        self.assertEqual(self.client.post(SETTINGS, headers=HEADERS, json=seeded).status_code, 400)
        not_image = json.loads(json.dumps(PRESET))
        not_image['bindings'] = {'image': '1:image', 'output': '1'}
        self.assertEqual(self.client.post(SETTINGS, headers=HEADERS, json=not_image).status_code, 400)
        preview = json.loads(json.dumps(upscale))
        preview['graph']['4']['class_type'] = 'PreviewImage'
        self.assertEqual(self.client.post(SETTINGS, headers=HEADERS, json=preview).status_code, 201)
        bundled = json.loads((Path(__file__).resolve().parents[1] / 'workflows/portrait-upscale-2x.json').read_text())
        registered = self.client.post(SETTINGS, headers=HEADERS, json={
            'name': 'Lanczos', 'kind': 'upscale', 'graph': bundled, 'bindings': {'image': '1:image', 'output': '3'},
        })
        self.assertEqual(registered.status_code, 201, registered.text)

    def test_delete_drops_cached_preset_and_unreadable_file_is_skipped(self):
        created = self.client.post(SETTINGS, headers=HEADERS, json=PRESET)
        created.raise_for_status()
        revision = created.json()['revision']
        self.client.get(SETTINGS)
        folder = self.library.with_name(self.library.name + '-workflows') / 'presets'
        path = folder / f'{revision}.json'
        record = json.loads(path.read_bytes())
        record['name'] = 'Changed on disk'
        path.write_text(json.dumps(record))
        self.assertEqual(self.client.get(SETTINGS).json()['presets'][0]['name'], 'Wardrobe')
        (folder / f'{"b" * 32}.json').write_text('{')
        with self.assertLogs('workflow_settings', level='WARNING') as logged:
            listed = self.client.get(SETTINGS)
            self.assertEqual(listed.status_code, 200, listed.text)
            self.assertEqual([preset['revision'] for preset in listed.json()['presets']], [revision])
            self.assertEqual(self.client.delete(f'{SETTINGS}/{revision}').status_code, 403)
            deleted = self.client.delete(f'{SETTINGS}/{revision}', headers=HEADERS)
            self.assertEqual(deleted.status_code, 204, deleted.text)
            self.assertEqual(self.client.get(SETTINGS).json()['presets'], [])
            self.assertEqual(self.new_client().get(SETTINGS).json()['presets'], [])
            self.assertEqual(self.client.delete(f'{SETTINGS}/{revision}', headers=HEADERS).status_code, 404)
        self.assertTrue(any('Skipping unreadable workflow preset' in line for line in logged.output))
