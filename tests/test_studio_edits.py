import io
import json
import tempfile
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import time
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image

from portrait_studio import StudioConnection, create_app
from test_connection import serving

HEADERS = {'X-Portrait-Studio': 'person-package'}
PNG = b'\x89PNG\r\n\x1a\nfixture'


class StudioEditTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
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
        fixture = self

        class Studio(BaseHTTPRequestHandler):
            def json(self, body):
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def do_GET(self):
                if self.path == '/api/slate/projects/test-film':
                    self.json(fixture.film)
                elif self.path == '/api/slate/projects/second-film':
                    self.json(fixture.second_film)
                elif self.path == '/api/edit/state':
                    self.json({'ready': fixture.available, 'models': [{'id': 'qwen'}], 'pictures': fixture.pictures})
                elif self.path == '/api/jobs':
                    self.json([{'id': f'job-{i}', 'kind': body['kind'], 'title': body['title']}
                               for i, body in enumerate(fixture.params, 1)])
                elif self.path.startswith('/api/jobs/job-'):
                    self.json({'status': fixture.state, 'outputs': ['outputs/look.png'], 'error': 'fixture error'})
                elif self.path == '/files/outputs/look.png':
                    self.send_response(200)
                    self.send_header('Content-Type', 'image/png')
                    self.end_headers()
                    self.wfile.write(PNG + b'edited')
                else:
                    self.send_error(404)

            def do_PUT(self):
                targets = {'/api/slate/projects/test-film': 'film', '/api/slate/projects/second-film': 'second_film'}
                target = targets.get(self.path)
                if target is None:
                    self.send_error(404)
                    return
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                if fixture.conflict:
                    fixture.conflict = False
                    fixture.film = fixture.film | {'updatedAt': '2', 'scenes': [{'id': 'concurrent'}]}
                if body.get('updatedAt') != getattr(fixture, target)['updatedAt']:
                    self.send_error(409)
                    return
                film = body | {'updatedAt': '3'}
                setattr(fixture, target, film)
                self.json(film)

            def do_POST(self):
                body = self.rfile.read(int(self.headers['Content-Length']))
                if self.path == '/api/upload' and PNG[:8] in body and b'name="file"' in body:
                    fixture.uploads.append(body)
                    path = 'source.png' if len(fixture.uploads) == 1 else f'source-{len(fixture.uploads)}.png'
                    self.json({'path': f'uploads/{path}'})
                elif self.path == '/api/jobs':
                    fixture.params.append(json.loads(body))
                    if not fixture.disconnect:
                        self.json({'id': f'job-{len(fixture.params)}'})
                else:
                    self.send_error(400)

            def log_message(self, *args):
                pass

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
        return self.enterContext(TestClient(create_app(self.config, self.library), base_url='http://localhost'))

    def submit(self, job_id=None):
        job_id = job_id or uuid4().hex
        response = self.client.post(self.route, headers=HEADERS, json={
            'id': job_id, 'still': 'stills/01.png', 'prompt': 'Change the hair to auburn',
        })
        self.assertEqual(response.status_code, 202, response.text)
        return job_id, response.json()

    def test_recover_poll_and_save_two_independent_looks(self):
        first, status = self.submit()
        self.assertEqual(status['status'], 'queued')
        self.submit(first)
        second, _ = self.submit()
        self.assertEqual(len(self.params), 2)
        one, two = self.params
        self.assertEqual(one['kind'], 'edit')
        self.assertEqual(one['params']['image_model'], 'qwen')
        self.assertEqual(one['params']['image'], 'uploads/source.png')
        self.assertNotEqual(one['params']['seed'], two['params']['seed'])
        self.client = self.new_client()
        self.state = 'running'
        self.assertEqual(self.client.get(f'{self.route}/{first}').json()['status'], 'running')
        self.state = 'done'
        for job in (first, second):
            url = f'{self.route}/{job}'
            self.assertEqual(self.client.get(url).json()['status'], 'done')
            self.assertEqual(self.client.get(f'{url}/preview').content, PNG + b'edited')
            result = self.client.post(f'{url}/save', headers=HEADERS, json={'name': 'Auburn'})
            self.assertEqual(result.status_code, 200, result.text)
            with zipfile.ZipFile(io.BytesIO(self.client.get(f'{url}/download').content)) as archive:
                manifest = json.loads(archive.read('person.json'))
                self.assertEqual(manifest['id'], self.person['id'])
                self.assertEqual(archive.read(manifest['canonical_still']), PNG + b'edited')
                self.assertEqual(set(archive.namelist()), {'person.json', manifest['canonical_still']})
        self.client = self.new_client()
        self.assertEqual(sum(job['saved'] for job in self.client.get(self.route).json()['jobs']), 2)
        original = f"/api/people/{self.person['id']}/stills/01.png"
        self.assertEqual(self.client.get(original).content, PNG)

    def test_failed_and_unknown_jobs_are_not_retried(self):
        failed, _ = self.submit()
        self.state = 'failed'
        self.assertEqual(self.client.get(f'{self.route}/{failed}').json()['status'], 'failed')
        self.disconnect = True
        unknown, response = self.submit()
        self.assertEqual(response['status'], 'unknown')
        self.client = self.new_client()
        self.assertEqual(self.submit(unknown)[1]['status'], 'unknown')
        self.assertEqual(len(self.params), 2)
        self.state = 'running'
        found = self.client.get(f'{self.route}/{unknown}').json()
        self.assertEqual(found['status'], 'running')
        self.assertEqual(found['upstream_id'], 'job-2')

    def test_unavailable_model_never_queues(self):
        self.available = False
        _, result = self.submit()
        self.assertEqual(result['status'], 'failed')
        self.assertIn('Qwen', result['error'])
        self.assertEqual(self.params, [])

    def test_outfit_workflow_suffix_and_searchable_look_profile(self):
        base = self.route.removesuffix('/edits')
        original = {'hair_color': 'brown', 'eye_color': 'blue', 'safety': 'sfw'}
        response = self.client.put(f'{base}/profile', headers=HEADERS, json=original)
        self.assertEqual(response.status_code, 200, response.text)
        for modifier in ('Keep the studio lighting.', '  '):
            job_id = uuid4().hex
            response = self.client.post(self.route, headers=HEADERS, json={
                'id': job_id, 'still': 'stills/01.png', 'workflow': 'qwen-outfit',
                'prompt': 'Dark green jacket', 'modifier': modifier,
            })
            self.assertEqual(response.status_code, 202, response.text)
            prompt = 'Replace only the outfit with: Dark green jacket. Preserve the same person, pose, framing, and background.'
            self.assertEqual(self.params[-1]['params']['prompt'], chr(10).join(filter(None, (prompt, modifier.strip()))))
        url = f'{self.route}/{job_id}'
        self.state = 'done'
        self.assertEqual(self.client.get(url).json()['status'], 'done')
        saved = self.client.post(f'{url}/save', headers=HEADERS, json={
            'name': 'Jacket look', 'profile': original | {'hair_color': 'blonde', 'eye_color': 'green'},
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        client = self.new_client()
        self.assertEqual(client.get(f'{base}/profile').json()['hair_color'], 'brown')
        self.assertEqual(client.get('/api/people?hair_color=blonde&eye_color=blue').json()['people'], [])
        match = client.get('/api/people?q=mara&hair_color=blonde&eye_color=green').json()
        self.assertEqual(match['matches'][self.person['id']]['name'], 'Jacket look')
        self.assertEqual(client.get('/api/people?hair_color=brown&eye_color=blue').json()['people'][0]['id'], self.person['id'])

    def outfit_reference(self, job_id, image=PNG + b'outfit'):
        return self.client.post(
            f'{self.route}/reference', headers=HEADERS,
            data={'id': job_id, 'still': 'stills/01.png', 'modifier': 'Keep the lighting.'},
            files={'outfit': ('wardrobe.png', image, 'image/png')},
        )

    def test_reference_outfit_preserves_input_order_and_deduplicates_uploads(self):
        job_id = uuid4().hex
        result = self.outfit_reference(job_id)
        self.assertEqual(result.status_code, 202, result.text)
        self.assertEqual(result.json()['status'], 'queued')
        self.assertEqual(self.outfit_reference(job_id).status_code, 202)
        self.assertEqual(self.outfit_reference(job_id, PNG + b'other').status_code, 409)
        self.assertEqual(len(self.uploads), 2)
        self.assertNotIn(PNG + b'outfit', self.uploads[0])
        self.assertIn(PNG + b'outfit', self.uploads[1])
        self.assertEqual(len(self.params), 1)
        params = self.params[0]['params']
        self.assertEqual(params['image'], 'uploads/source.png')
        self.assertEqual(params['images'], ['uploads/source-2.png'])
        self.assertIn('image 1', params['prompt'])
        self.assertIn('image 2', params['prompt'])
        self.assertTrue(params['prompt'].endswith('Keep the lighting.'))
        self.assertNotIn('images', self.submit()[1])
        self.assertNotIn('images', self.params[-1]['params'])

    def test_reference_rejects_invalid_input_and_unsupported_backend(self):
        self.assertEqual(self.outfit_reference(uuid4().hex, b'not an image').status_code, 400)
        self.assertEqual(self.outfit_reference(uuid4().hex, PNG + b'x' * (16 * 1024 * 1024)).status_code, 413)
        result = self.client.post(self.route, headers=HEADERS, json={
            'id': uuid4().hex, 'still': 'stills/01.png', 'workflow': 'qwen-outfit-reference', 'prompt': 'test',
        })
        self.assertEqual(result.status_code, 400)
        self.pictures = 1
        result = self.outfit_reference(uuid4().hex)
        self.assertEqual(result.status_code, 202, result.text)
        self.assertEqual(result.json()['status'], 'failed')
        self.assertIn('reference', result.json()['error'])
        self.assertEqual(self.uploads, [])
        self.assertEqual(self.params, [])

    def test_gallery_reference_auto_adds_without_browser_polling(self):
        outfit = self.client.post('/api/people/create', headers=HEADERS,
                                  data={'name': 'Another character', 'canonical_index': '0'},
                                  files={'files': ('outfit.png', PNG + b'gallery outfit')}).json()
        source = {'id': uuid4().hex, 'still': 'stills/01.png', 'auto_add': True,
                  'gallery': {'person_id': outfit['id'], 'photo': outfit['canonical_still']}}
        response = self.client.post(f'{self.route}/reference', headers=HEADERS, json=source)
        self.assertEqual(response.status_code, 202, response.text)
        self.assertIn(PNG + b'gallery outfit', self.uploads[1])
        self.assertNotIn(PNG + b'gallery outfit', self.uploads[0])
        self.assertEqual(self.params[0]['params']['images'], ['uploads/source-2.png'])
        self.state = 'done'
        deadline = time.monotonic() + 4
        while not (result := self.client.get(self.route).json()['jobs'][0])['saved'] and time.monotonic() < deadline:
            time.sleep(.04)
        self.assertTrue(result['saved'], result)
        self.assertEqual(result['profile']['safety'], 'unclassified')
        self.assertEqual(self.client.get(f'{self.route}/{source["id"]}/download').status_code, 200)
        original = self.route.removesuffix('/edits') + '/stills/01.png'
        self.assertEqual(self.client.get(original).content, PNG)
        self.assertEqual(self.new_client().get(self.route).json()['jobs'][0]['name'], result['name'])

    def test_gallery_reference_rejects_unlisted_photo(self):
        response = self.client.post(f'{self.route}/reference', headers=HEADERS, json={
            'id': uuid4().hex, 'still': 'stills/01.png',
            'gallery': {'person_id': self.person['id'], 'photo': 'stills/unlisted.png'},
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.params, [])

    def test_delete_saved_alternate_removes_only_its_local_files(self):
        first, _ = self.submit()
        second, _ = self.submit()
        self.state = 'done'
        first_url, second_url = (f'{self.route}/{job}' for job in (first, second))
        for url in (first_url, second_url):
            self.assertEqual(self.client.get(url).json()['status'], 'done')
            self.client.post(f'{url}/save', headers=HEADERS, json={'name': 'Alternate'}).raise_for_status()
        original = self.route.removesuffix('/edits') + '/stills/01.png'
        self.assertEqual(self.client.delete(first_url).status_code, 403)
        self.assertEqual(self.client.get(f'{first_url}/preview').status_code, 200)
        result = self.client.delete(first_url, headers=HEADERS)
        self.assertEqual(result.status_code, 204, result.text)
        reopened = self.new_client()
        self.assertEqual([job['id'] for job in reopened.get(self.route).json()['jobs']], [second])
        for suffix in ('', '/preview', '/download'):
            self.assertEqual(reopened.get(first_url + suffix).status_code, 404)
        edits = self.library.with_name(self.library.name + '-edits') / self.person['id']
        self.assertEqual({entry.name for entry in edits.iterdir()}, {second})
        self.assertEqual(reopened.get(original).content, PNG)
        self.assertEqual(reopened.get(f'{second_url}/preview').content, PNG + b'edited')
        self.assertEqual(len(self.params), 2)

    def test_delete_rejects_active_and_unsaved_jobs(self):
        job, _ = self.submit()
        url = f'{self.route}/{job}'
        self.assertEqual(self.client.delete(url, headers=HEADERS).status_code, 409)
        self.state = 'done'
        self.assertEqual(self.client.get(url).json()['status'], 'done')
        self.assertEqual(self.client.delete(url, headers=HEADERS).status_code, 409)
        self.assertEqual(self.client.get(f'{url}/preview').content, PNG + b'edited')

    def test_cast_orders_selected_stills_and_preserves_concurrent_film_edits(self):
        job, _ = self.submit()
        self.state = 'done'
        url = f'{self.route}/{job}'
        self.client.get(url).raise_for_status()
        self.client.post(f'{url}/save', headers=HEADERS, json={'name': 'Alternate'}).raise_for_status()
        self.uploads.clear()
        self.conflict = True
        route = self.route.removesuffix('/edits') + '/cast'
        body = {'film_id': 'test-film', 'photos': [f'look:{job}', 'stills/01.png']}
        result = self.client.post(route, headers=HEADERS, json=body)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['status'], 'cast')
        original, cast = self.film['characters']
        self.assertEqual(original, {'id': 'other', 'name': 'Keep me', 'images': []})
        self.assertEqual(self.film['scenes'], [{'id': 'concurrent'}])
        self.assertEqual(cast['name'], 'Mara')
        self.assertEqual(cast['images'], ['uploads/source.png', 'uploads/source-2.png'])
        self.assertIn(PNG + b'edited', self.uploads[0])
        self.assertNotIn(PNG + b'edited', self.uploads[1])
        repeat = self.new_client().post(route, headers=HEADERS, json=body)
        self.assertEqual(repeat.json()['status'], 'already_cast')
        self.assertEqual(len(self.film['characters']), 2)
        self.assertEqual(len(self.uploads), 2)

    def test_cast_rejects_invalid_selection_before_uploading(self):
        route = self.route.removesuffix('/edits') + '/cast'
        body = {'film_id': 'test-film', 'photos': ['stills/01.png', 'stills/missing.png']}
        self.assertEqual(self.client.post(route, json=body).status_code, 403)
        self.assertEqual(self.client.post(route, headers=HEADERS, json=body).status_code, 400)
        self.assertEqual(self.uploads, [])
        self.assertEqual(len(self.film['characters']), 1)

    def test_episode_preview_and_send_inherits_recurring_cast_and_keeps_guests_local(self):
        guest = self.client.post('/api/people/create', headers=HEADERS,
                                 data={'name': 'Guest', 'canonical_index': '0'},
                                 files={'files': ('guest.png', PNG)}).json()['id']
        created = self.client.post('/api/shows', headers=HEADERS, json={'name': 'My show'})
        self.assertEqual(created.status_code, 201, created.text)
        show = created.json()
        url = f"/api/shows/{show['id']}"
        plan = {'revision': show['revision'], 'name': show['name'], 'recurring': [self.person['id']],
                'episodes': [{'film_id': 'test-film'}, {'film_id': 'second-film', 'guests': [guest]}]}
        saved = self.client.put(url, headers=HEADERS, json=plan)
        self.assertEqual(saved.status_code, 200, saved.text)
        client = self.new_client()
        self.assertEqual(client.get('/api/shows').json(), [saved.json()])
        first, second = [f'{url}/episodes/{film}' for film in ('test-film', 'second-film')]
        preview = client.get(second + '/preview').json()
        self.assertEqual(preview['existing'], ['Keep me'])
        self.assertEqual([row['name'] for row in preview['planned']], ['Mara', 'Guest'])
        self.assertTrue(all(row['status'] == 'to_add' for row in preview['planned']))
        self.assertEqual(self.uploads, [])
        current = {'revision': saved.json()['revision']}
        self.assertEqual(client.post(first + '/send', headers=HEADERS, json=current).status_code, 200)
        self.assertEqual([a['name'] for a in self.film['characters']], ['Keep me', 'Mara'])
        self.assertEqual([a['name'] for a in self.second_film['characters']], ['Keep me'])
        for _ in range(2):
            response = client.post(second + '/send', headers=HEADERS, json=current)
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([a['name'] for a in self.second_film['characters']], ['Keep me', 'Mara', 'Guest'])
        self.assertEqual(len(self.uploads), 3)
        plan['revision'] = current['revision']
        plan['episodes'][1]['exclude'] = [self.person['id']]
        revised = client.put(url, headers=HEADERS, json=plan).json()
        self.assertEqual(client.post(second + '/send', headers=HEADERS, json=current).status_code, 409)
        self.assertEqual([row['name'] for row in client.get(second + '/preview').json()['planned']], ['Guest'])
        self.assertEqual(client.post(second + '/send', headers=HEADERS,
                                     json={'revision': revised['revision']}).status_code, 200)
        self.assertEqual([a['name'] for a in self.second_film['characters']], ['Keep me', 'Mara', 'Guest'])

    def test_episode_casts_default_look_first_and_keeps_original_reference(self):
        job, _ = self.submit()
        self.state = 'done'
        original_url = self.route.removesuffix('/edits')
        self.client.get(f'{self.route}/{job}').raise_for_status()
        self.client.post(f'{self.route}/{job}/save', headers=HEADERS, json={'name': 'Studio look'}).raise_for_status()
        result = self.client.put(original_url + '/default-photo', headers=HEADERS, json={'photo': f'look:{job}'})
        self.assertEqual(result.status_code, 200, result.text)
        show = self.client.post('/api/shows', headers=HEADERS, json={'name': 'Default photo test'}).json()
        url = f"/api/shows/{show['id']}"
        plan = self.client.put(url, headers=HEADERS, json={
            'revision': show['revision'], 'name': show['name'], 'recurring': [self.person['id']],
            'episodes': [{'film_id': 'test-film'}],
        }).json()
        self.uploads.clear()
        self.client.post(f'{url}/episodes/test-film/send', headers=HEADERS,
                         json={'revision': plan['revision']}).raise_for_status()
        self.assertEqual(self.film['characters'][-1]['images'], ['uploads/source.png', 'uploads/source-2.png'])
        self.assertIn(PNG + b'edited', self.uploads[0])
        self.assertNotIn(PNG + b'edited', self.uploads[1])

    def test_reference_set_persists_crops_and_casts_dialogue_pair_in_order(self):
        sheet = Image.new('RGB', (400, 300))
        for i, color in enumerate(('red', 'green', 'blue', 'white')):
            sheet.paste(color, (i * 100, 0, (i + 1) * 100, 300))
        original = io.BytesIO()
        sheet.save(original, 'PNG')
        person = self.client.post('/api/people/create', headers=HEADERS,
                                  data={'name': 'Sheet actor', 'canonical_index': '0'},
                                  files={'files': ('sheet.png', original.getvalue())}).json()
        base = f"/api/people/{person['id']}"
        sets = base + '/reference-sets'
        created = self.client.post(sets, headers=HEADERS, files={
            'photo': (None, 'stills/01.png'), 'cuts': (None, '[250,500,750]'),
            'face_bottom': (None, '900'), 'name': (None, 'Krea2 test'),
        })
        self.assertEqual(created.status_code, 201, created.text)
        item = created.json()
        reopened = self.new_client()
        self.assertEqual(reopened.get(sets).json(), [item])
        url = f"{sets}/{item['id']}"
        self.assertEqual(reopened.get(f'{url}/source').content, original.getvalue())
        self.assertEqual(reopened.get(base + '/stills/01.png').content, original.getvalue())
        self.assertEqual(reopened.get(base).json()['default_photo'], 'stills/01.png')
        views = {}
        for key, rgb, height in [('close-up', (255, 0, 0), 270), ('front', (0, 128, 0), 300),
                                 ('side', (0, 0, 255), 300), ('back', (255, 255, 255), 300)]:
            views[key] = reopened.get(f'{url}/{key}').content
            with Image.open(io.BytesIO(views[key])) as crop:
                self.assertEqual((crop.size, crop.getpixel((0, 0))), ((100, height), rgb))
        body = {'film_id': 'test-film', 'mode': 'dialogue'}
        result = reopened.post(f'{url}/cast', headers=HEADERS, json=body)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.film['characters'][-1]['images'], ['uploads/source.png', 'uploads/source-2.png'])
        self.assertIn(views['close-up'], self.uploads[0])
        self.assertIn(views['front'], self.uploads[1])
        self.assertEqual(reopened.post(f'{url}/cast', headers=HEADERS, json=body).json()['status'], 'already_cast')
        self.assertEqual(len(self.uploads), 2)
        show = reopened.post('/api/shows', headers=HEADERS, json={'name': 'Sheet planner test'}).json()
        plan_url = f"/api/shows/{show['id']}"
        saved = reopened.put(plan_url, headers=HEADERS, json={
            'name': show['name'], 'revision': show['revision'], 'recurring': [person['id']],
            'episodes': [{'film_id': 'second-film', 'references': {person['id']: {'set_id': item['id'], 'mode': 'wide'}}}],
        })
        saved.raise_for_status()
        episode = plan_url + '/episodes/second-film'
        preview = reopened.get(episode + '/preview').json()
        self.assertEqual(preview['planned'][0]['reference'], 'Krea2 test · Front + Side')
        reopened.post(episode + '/send', headers=HEADERS,
                      json={'revision': saved.json()['revision']}).raise_for_status()
        self.assertIn(views['front'], self.uploads[2])
        self.assertIn(views['side'], self.uploads[3])

    def test_reference_set_upload_rejects_unordered_cuts_and_keeps_original(self):
        base = self.route.removesuffix('/edits')
        route = base + '/reference-sets'
        data = {'name': 'Uploaded sheet', 'cuts': '[500,250,750]', 'face_bottom': '1000'}
        image = io.BytesIO()
        Image.new('RGB', (400, 300), 'white').save(image, 'PNG')
        files = {'file': ('sheet.png', image.getvalue())}
        self.assertEqual(self.client.post(route, headers=HEADERS, data=data, files=files).status_code, 400)
        self.assertEqual(self.client.get(route).json(), [])
        result = self.client.post(route, headers=HEADERS, data=data | {'cuts': '[250,500,750]'}, files=files)
        self.assertEqual(result.status_code, 201, result.text)
        self.assertEqual(self.client.get(base + '/stills/01.png').content, PNG)
