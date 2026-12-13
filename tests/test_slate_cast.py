import unittest

from tests.support import HEADERS, PNG, StudioHarness


class SlateCastTests(StudioHarness, unittest.TestCase):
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

    def test_cast_second_conflict_asks_to_preview_again(self):
        self.conflict_count = 2
        route = self.route.removesuffix('/edits') + '/cast'
        result = self.client.post(route, headers=HEADERS, json={'film_id': 'test-film', 'photos': ['stills/01.png']})
        self.assertEqual(result.status_code, 409, result.text)
        self.assertIn('Preview', result.text)
        self.assertEqual(len(self.film['characters']), 1)
