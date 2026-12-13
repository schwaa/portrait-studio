import json
import unittest
from io import BytesIO
from uuid import uuid4

from PIL import Image

from comfy_edits import ComfyEditor
from provider_http import StudioEditError
from tests.support import HEADERS, PNG, ComfyHarness, wait_until


class ComfyEditTests(ComfyHarness, unittest.TestCase):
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

    def test_upscale_uses_the_selected_saved_look_and_requires_explicit_save(self):
        base = self.route.removesuffix('/edits')
        initial = self.client.get(base).json()['default_photo']
        appearance = self.register({}, kind='appearance')
        ident = uuid4().hex
        self.client.post(self.route, headers=HEADERS, json={
            'id': ident, 'still': initial, 'workflow': appearance,
        }).raise_for_status()
        self.client.get(f'{self.route}/{ident}').raise_for_status()
        self.client.post(f'{self.route}/{ident}/save', headers=HEADERS, json={'name': 'Video still'}).raise_for_status()
        source = 'look:' + ident
        output = BytesIO()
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
        seen = {}

        def settled():
            seen['actual'] = self.client.get(path).json()
            return seen['actual']['status'] not in {'queued', 'running'}

        wait_until(settled, seconds=5.5, interval=0.1)
        actual = seen['actual']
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

    def test_job_rejects_a_non_dict_history_payload(self):
        class Response:
            def read(self, _limit):
                return json.dumps({'prompt-1': ['not', 'a', 'dict']}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

        class Opener:
            def open(self, _request, timeout=None):
                return Response()

        with self.assertRaises(StudioEditError):
            ComfyEditor('http://127.0.0.1:9', Opener()).job('prompt-1', '4')
