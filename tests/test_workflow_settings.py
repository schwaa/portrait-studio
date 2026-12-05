import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from portrait_studio import StudioConnection, create_app

HEADERS = {'X-Portrait-Studio': 'person-package'}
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
