import io
import json
import unittest
import zipfile
from uuid import uuid4

from tests.support import HEADERS, PNG, StudioHarness, wait_until


class StudioEditTests(StudioHarness, unittest.TestCase):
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

    def test_casting_try_on_saves_only_the_chosen_preview(self):
        first, second = uuid4().hex, uuid4().hex
        for job in (first, second):
            result = self.client.post(f'{self.route}/reference', headers=HEADERS,
                                      data={'id': job, 'still': 'stills/01.png', 'auto_add': 'false',
                                            'workflow': 'qwen-outfit-reference'},
                                      files={'outfit': ('wardrobe.png', PNG + b'outfit', 'image/png')})
            self.assertEqual(result.status_code, 202, result.text)
        self.state = 'done'
        for job in (first, second):
            self.assertEqual(self.client.get(f'{self.route}/{job}').json()['status'], 'done')
            self.assertEqual(self.client.get(f'{self.route}/{job}/preview').content, PNG + b'edited')
        self.client.post(f'{self.route}/{first}/save', headers=HEADERS,
                         json={'name': 'Casting outfit'}).raise_for_status()
        self.assertEqual(sorted(job['saved'] for job in self.client.get(self.route).json()['jobs']), [False, True])
        person = self.client.get(self.route.removesuffix('/edits')).json()
        self.assertEqual(person['default_photo'], 'stills/01.png')
        self.assertEqual(person['person']['canonical_still'], 'stills/01.png')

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
        seen = {}

        def saved():
            seen['job'] = self.client.get(self.route).json()['jobs'][0]
            return seen['job']['saved']

        wait_until(saved, seconds=4, interval=0.04)
        result = seen['job']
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

    def test_collector_survives_a_bad_job_and_incomplete_folder_can_retry(self):
        edits = self.library.with_name(self.library.name + '-edits')
        corrupt = edits / 'ghost' / ('ab' * 16)
        corrupt.mkdir(parents=True)
        (corrupt / 'job.json').write_text('{')
        bad = edits / self.person['id'] / uuid4().hex
        bad.mkdir(parents=True)
        (bad / 'job.json').write_text(json.dumps({'status': 'running', 'auto_add': True, 'id': bad.name}))
        with self.assertLogs('web_edits', level='ERROR') as logged:
            self.client = self.new_client()
            incomplete = uuid4().hex
            (edits / self.person['id'] / incomplete).mkdir()
            _, recovered = self.submit(incomplete)
            self.assertEqual(recovered['status'], 'queued')
            source = {'id': uuid4().hex, 'still': 'stills/01.png', 'auto_add': True, 'prompt': 'Auburn hair'}
            created = self.client.post(self.route, headers=HEADERS, json=source)
            self.assertEqual(created.status_code, 202, created.text)
            self.state = 'done'
            url = f"{self.route}/{source['id']}"
            seen = {}

            def saved():
                seen['result'] = self.client.get(url).json()
                return seen['result'].get('saved')

            wait_until(saved, seconds=6, interval=0.05)
        result = seen['result']
        self.assertTrue(result.get('saved'), result)
        self.assertTrue(any('Skipping unreadable edit job' in line for line in logged.output))

    def test_permanent_output_error_fails_instead_of_retrying(self):
        self.output_type = 'text/plain'
        typed, _ = self.submit()
        self.state = 'done'
        failed = self.client.get(f'{self.route}/{typed}').json()
        self.assertEqual(failed['status'], 'failed')
        self.assertNotIn('poll_error', failed)
        self.assertNotIn('renderer', failed['error'].lower())
        self.assertIn('image', failed['error'].lower())
        self.output_type = 'image/png'
        self.assertEqual(self.client.get(f'{self.route}/{typed}').json()['status'], 'failed')
        self.job_missing = True
        missing, _ = self.submit()
        gone = self.client.get(f'{self.route}/{missing}').json()
        self.assertEqual(gone['status'], 'failed', gone)
        self.assertIn('no longer has this job', gone['error'])
        self.job_missing = False
        local, _ = self.submit()
        folder = self.library.with_name(self.library.name + '-edits') / self.person['id'] / local
        folder.chmod(0o500)
        try:
            saved = self.client.get(f'{self.route}/{local}').json()
        finally:
            folder.chmod(0o700)
        self.assertEqual(saved['status'], 'failed', saved)
        self.assertIn('this computer', saved['error'])
        self.assertNotIn('renderer', saved['error'].lower())
