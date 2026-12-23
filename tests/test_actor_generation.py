import json
import unittest
from http.server import ThreadingHTTPServer
from uuid import uuid4

from portrait_studio import StudioConnection
from tests.support import HEADERS, PNG, QuietHandler, app_client, serving, temp_library

ROUTE = '/api/actor-generations'
FOLDER = 'scouts/2026-12/actor'


class ActorGenerationTests(unittest.TestCase):
    def setUp(self):
        self.library = temp_library(self)
        self.posts, self.views = [], []
        self.models = [{'id': 'qwen'}]
        self.status = 'done'
        self.disconnect = False
        self.outputs = [f'{FOLDER}/take_s{index}.png' for index in (2, 0, 3, 1)] + [f'{FOLDER}/sheet.jpg']
        fixture = self

        class Studio(QuietHandler):
            def do_GET(self):
                if self.path == '/api/state':
                    self.send({'image_models': fixture.models})
                elif self.path == '/api/jobs':
                    self.send([{'id': f'job-{i}', 'kind': body['kind'], 'title': body['title']}
                               for i, body in enumerate(fixture.posts, 1)])
                elif self.path.startswith('/api/jobs/job-'):
                    self.send({'status': fixture.status, 'outputs': fixture.outputs})
                elif self.path.startswith('/files/'):
                    fixture.views.append(self.path)
                    self.send(PNG + self.path.rsplit('/', 1)[-1].encode(), mime='image/png')
                else:
                    self.send_error(404)

            def do_POST(self):
                fixture.posts.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                if not fixture.disconnect:
                    self.send({'id': f'job-{len(fixture.posts)}'})

        port = self.enterContext(serving(ThreadingHTTPServer(('127.0.0.1', 0), Studio)))
        self.config = StudioConnection(f'http://127.0.0.1:{port}', auth='none')
        self.client = app_client(self, self.config, self.library)

    def submit(self, ident=None, description='  A weathered sailor  '):
        ident = ident or uuid4().hex
        response = self.client.post(ROUTE, headers=HEADERS, json={'id': ident, 'description': description})
        return ident, response

    def poll(self, ident):
        return self.client.get(f'{ROUTE}/{ident}').json()

    def people(self):
        return self.client.get('/api/people').json()['people']

    def test_four_candidates_without_library_writes_then_save_only_one(self):
        ident, response = self.submit()
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(self.submit(ident)[1].json()['status'], 'queued')
        self.assertEqual(self.submit(ident, 'Someone else')[1].status_code, 409)
        self.assertEqual(len(self.posts), 1)
        body = self.posts[0]
        self.assertEqual((body['kind'], body['title']), ('scout', f'Portrait Studio actor {ident}'))
        self.assertEqual(set(body['params']), {'prompt', 'count', 'seed', 'image_model', 'preset'})
        self.assertEqual((body['params']['count'], body['params']['image_model']), (4, 'qwen'))
        self.assertTrue(body['params']['prompt'].startswith('Single fictional actor'))
        self.assertTrue(body['params']['prompt'].endswith(' A weathered sailor'))
        result = self.poll(ident)
        self.assertEqual(result['images'], [f'{ROUTE}/{ident}/images/{index}' for index in range(4)])
        self.assertEqual(self.views, [])
        self.assertEqual(self.people(), [])
        image = self.client.get(result['images'][2])
        self.assertEqual(image.content, PNG + b'take_s2.png')
        self.assertEqual(image.headers['content-type'], 'image/png')
        self.assertEqual(self.client.get(f'{ROUTE}/{ident}/images/4').status_code, 404)
        self.assertEqual(self.client.get(f'{ROUTE}/{ident}/images/-1').status_code, 404)
        saved = self.client.post('/api/people/create', headers=HEADERS, data={
            'name': 'Sam', 'description': 'A weathered sailor', 'canonical_index': '0',
        }, files={'files': ('actor.png', image.content, 'image/png')})
        self.assertEqual(saved.status_code, 201, saved.text)
        self.assertEqual([row['name'] for row in self.people()], ['Sam'])
        self.assertEqual(len(self.views), 1)

    def test_mutation_needs_the_page_marker(self):
        response = self.client.post(ROUTE, json={'id': uuid4().hex, 'description': 'x'})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.submit(description='   ')[1].status_code, 422)
        self.assertEqual(self.posts, [])

    def test_missing_model_never_queues(self):
        self.models = [{'id': 'other'}]
        _, response = self.submit()
        self.assertEqual(response.json()['status'], 'failed')
        self.assertIn('Qwen', response.json()['error'])
        self.assertEqual(self.posts, [])

    def test_ambiguous_submission_recovers_without_a_second_post(self):
        self.disconnect = True
        ident, response = self.submit()
        self.assertEqual(response.json()['status'], 'unknown')
        self.assertIn('Check Imagination Studio', response.json()['error'])
        self.assertEqual(self.submit(ident)[1].json()['status'], 'unknown')
        self.assertEqual(self.poll(ident)['status'], 'done')
        self.assertEqual(len(self.posts), 1)

    def test_changed_endpoint_gets_no_image_or_poll(self):
        ident, _ = self.submit()
        self.assertEqual(self.poll(ident)['status'], 'done')
        pending, _ = self.submit()
        other = StudioConnection(self.config.url.replace('127.0.0.1', 'localhost'), auth='none')
        moved = app_client(self, other, self.library)
        self.assertEqual(moved.get(f'{ROUTE}/{ident}/images/0').status_code, 409)
        self.assertIn('original', moved.get(f'{ROUTE}/{pending}').json()['error'])
        self.assertEqual(self.views, [])

    def test_unsafe_duplicate_or_missing_takes_give_no_images(self):
        for outputs in (['../take_s0.png'], [f'{FOLDER}/a_s0.png', f'{FOLDER}/b_s0.png'], [f'{FOLDER}/sheet.jpg']):
            self.outputs = outputs
            ident, _ = self.submit()
            result = self.poll(ident)
            self.assertEqual((result['status'], result['images']), ('failed', []), outputs)
            self.assertEqual(self.client.get(f'{ROUTE}/{ident}/images/0').status_code, 404)
        self.outputs = [f'{FOLDER}/a_s1.png', f'{FOLDER}/sheet.jpg']
        ident, _ = self.submit()
        self.assertEqual(len(self.poll(ident)['images']), 1)

    def test_only_old_terminal_manifests_are_pruned(self):
        self.status = 'running'
        active, _ = self.submit()
        self.models = []
        for _ in range(34):
            self.submit()
        root = self.library.with_name('people-actor-generations')
        self.assertEqual(len(list(root.iterdir())), 34)
        self.assertEqual(self.poll(active)['status'], 'running')


if __name__ == '__main__':
    unittest.main()
