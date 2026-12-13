import io
import unittest
from uuid import uuid4

from PIL import Image

from tests.support import HEADERS, PNG, ComfyHarness, wait_until


class BatchPreparationTests(ComfyHarness, unittest.TestCase):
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
        seen = {}

        def finished():
            seen['items'] = self.client.get(url).json()['items']
            return seen['items'] and all(item['status'] == 'done' for item in seen['items'])

        wait_until(finished, seconds=9, interval=0.1)
        items = seen['items']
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
        wait_until(lambda: len(self.uploads) == 2, seconds=4, interval=0.1)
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
        seen = {}

        def settled():
            seen['state'] = self.client.get(f'{self.route}/{job}').json()
            return seen['state']['status'] not in {'queued', 'running'}

        wait_until(settled, seconds=5.5, interval=0.1)
        state = seen['state']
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
            seen = {}

            def settled():
                seen['batch'] = self.client.get('/api/batches/' + run.json()['id']).json()
                return all(item['status'] in {'done', 'failed'} for item in seen['batch']['items'])

            wait_until(settled, seconds=8.5, interval=0.1)
            self.assertEqual(seen['batch']['kind'], 'sheet')
            return seen['batch']['items']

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

    def test_unknown_batch_item_recovers_without_resubmitting(self):
        workflow = self.register({})
        person = self.route.split('/')[3]
        self.drop_prompt = True
        started = self.client.post('/api/batches', headers=HEADERS, json={'workflow': workflow, 'people': [person]})
        self.assertEqual(started.status_code, 202, started.text)
        url = '/api/batches/' + started.json()['id']
        seen = {}

        def recovered():
            seen['items'] = self.client.get(url).json()['items']
            return seen['items'] and seen['items'][0]['status'] == 'done'

        wait_until(recovered, seconds=8, interval=0.2)
        items = seen['items']
        self.assertEqual(items[0]['status'], 'done', items)
        self.assertEqual(self.prompt_codes, [500])
