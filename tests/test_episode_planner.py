import unittest

from tests.support import HEADERS, PNG, StudioHarness


class EpisodePlannerTests(StudioHarness, unittest.TestCase):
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

    def test_update_show_rejects_invalid_roster(self):
        guest = self.client.post('/api/people/create', headers=HEADERS,
                                 data={'name': 'Guest', 'canonical_index': '0'},
                                 files={'files': ('guest.png', PNG)}).json()['id']
        show = self.client.post('/api/shows', headers=HEADERS, json={'name': 'Roster'}).json()
        url = f"/api/shows/{show['id']}"
        person = self.person['id']

        def put(plan):
            return self.client.put(url, headers=HEADERS, json={'revision': show['revision'], 'name': show['name'], **plan})

        self.assertEqual(put({'recurring': [person, person], 'episodes': []}).status_code, 400)
        self.assertEqual(put({'recurring': [], 'episodes': [
            {'film_id': 'test-film'}, {'film_id': 'test-film'}]}).status_code, 400)
        self.assertEqual(put({'recurring': [person], 'episodes': [
            {'film_id': 'test-film', 'guests': [person]}]}).status_code, 400)
        self.assertEqual(put({'recurring': [person], 'episodes': [
            {'film_id': 'test-film', 'exclude': [guest]}]}).status_code, 400)
        self.assertEqual(put({'recurring': [], 'episodes': [
            {'film_id': 'test-film', 'guests': [guest, guest]}]}).status_code, 400)
        self.assertEqual(put({'recurring': [person], 'episodes': [{
            'film_id': 'test-film', 'exclude': [person],
            'references': {person: {'set_id': 'a' * 32, 'mode': 'dialogue'}},
        }]}).status_code, 400)
        missing = put({'recurring': ['missing-person'], 'episodes': []})
        self.assertEqual(missing.status_code, 404)
