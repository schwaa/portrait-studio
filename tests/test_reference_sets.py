import io
import unittest

from PIL import Image

from tests.support import HEADERS, PNG, StudioHarness


class ReferenceSetTests(StudioHarness, unittest.TestCase):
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
