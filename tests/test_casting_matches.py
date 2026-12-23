import json
import unittest
from http.server import ThreadingHTTPServer
from uuid import uuid4

from character_profiles import edit_root
from portrait_studio import StudioConnection
from tests.support import HEADERS, PNG, QuietHandler, app_client, serving, temp_library


class CastingMatchTests(unittest.TestCase):
    def setUp(self):
        self.library = temp_library(self)
        self.requests = []
        self.grades = {}
        self.reply = None
        fixture = self

        class Model(QuietHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                fixture.requests.append(body)
                content = json.loads(body['messages'][-1]['content'])
                rows = fixture.reply or [{'id': row['id'], 'grade': fixture.grades.get(row['name'], 0),
                                          'reason': 'Recorded hair colour.'} for row in content['candidates']]
                self.send({'choices': [{'message': {'content': json.dumps({'results': rows})}}]})

        port = self.enterContext(serving(ThreadingHTTPServer(('127.0.0.1', 0), Model)))
        self.url = f'http://127.0.0.1:{port}'
        self.client = app_client(self, StudioConnection(), self.library)

    def configure(self):
        # Written directly so the background portrait indexer has nothing queued to send first.
        root = self.library.with_name('people-vision')
        root.mkdir(exist_ok=True)
        (root / 'settings.json').write_text(json.dumps({'url': self.url, 'model': 'fixture'}))

    def person(self, name, **traits):
        ident = uuid4().hex
        folder = self.library / ident
        (folder / 'stills').mkdir(parents=True)
        (folder / 'stills/01.png').write_bytes(PNG)
        (folder / 'person.json').write_text(json.dumps({
            'schema_version': 1, 'id': ident, 'name': name, 'description': '',
            'canonical_still': 'stills/01.png', 'stills': ['stills/01.png']}))
        if traits:
            self.client.put(f'/api/people/{ident}/profile', headers=HEADERS, json=traits).raise_for_status()
        return ident

    def match(self, **body):
        return self.client.post('/api/casting/matches', headers=HEADERS, json={'brief': 'An older sailor'} | body)

    def sent(self):
        return [row for request in self.requests for row in json.loads(request['messages'][-1]['content'])['candidates']]

    def test_filters_exclude_before_inference_and_ranking_is_stable(self):
        self.configure()
        zed = self.person('Zed', hair_color='gray')
        amy = self.person('Amy', hair_color='gray')
        cal = self.person('Cal', hair_color='gray')
        bob = self.person('Bob', hair_color='gray')
        self.person('Excluded', hair_color='black')
        self.grades = {'Amy': 2, 'Bob': 4, 'Cal': 0, 'Zed': 2}
        result = self.match(traits={'hair_color': 'gray'})
        self.assertEqual(result.status_code, 200, result.text)
        data = result.json()
        self.assertEqual([row['id'] for row in data['people']], [bob, amy, zed])
        self.assertEqual(data['total'], 3)
        self.assertNotIn(cal, data['reasons'])
        self.assertNotIn('Excluded', [row['name'] for row in self.sent()])
        self.assertEqual(self.sent()[0]['traits'], {'hair_color': 'gray'})
        self.assertNotIn('image_url', json.dumps(self.requests))

    def test_matched_saved_look_supplies_the_evidence(self):
        self.configure()
        ident = self.person('Mara', hair_color='brown', eye_color='blue')
        look = uuid4().hex
        folder = edit_root(self.library) / ident / look
        folder.mkdir(parents=True)
        (folder / 'job.json').write_text(json.dumps({'id': look, 'status': 'done', 'name': 'Silver wig',
                                                     'output': 'look.png', 'profile': {'hair_color': 'gray'}}))
        self.grades = {'Mara': 3}
        data = self.match(traits={'hair_color': 'gray'}).json()
        self.assertEqual(data['matches'][ident], {'name': 'Silver wig', 'id': look})
        self.assertEqual(self.sent()[0]['traits'], {'hair_color': 'gray'})

    def test_no_model_call_for_empty_oversized_invalid_or_unconfigured(self):
        self.person('Amy')
        missing = self.match()
        self.assertEqual(missing.status_code, 409, missing.text)
        self.configure()
        self.assertEqual(self.match(q='nobody').json()['people'], [])
        self.assertEqual(self.match(brief='   ').status_code, 422)
        self.assertEqual(self.match(traits={'hair_color': 'plaid'}).status_code, 400)
        self.assertEqual(self.match(traits={'shoe': 'red'}).status_code, 400)
        for index in range(96):
            self.person(f'Extra {index}')
        crowded = self.match()
        self.assertEqual(crowded.status_code, 422)
        self.assertIn('96 actors maximum', crowded.json()['detail'])
        self.assertEqual(self.requests, [])

    def test_large_libraries_are_ranked_in_chunks_and_truncated(self):
        self.configure()
        for index in range(30):
            self.person(f'Actor {index:02d}')
        self.grades = {f'Actor {index:02d}': 1 for index in range(30)} | {'Actor 29': 4}
        data = self.match().json()
        self.assertEqual(len(self.requests), 2)
        self.assertEqual((len(data['people']), data['total']), (24, 30))
        self.assertEqual(data['people'][0]['name'], 'Actor 29')
        self.assertEqual(set(data['reasons']), {row['id'] for row in data['people']})

    def test_foreign_duplicate_and_out_of_range_replies_are_rejected(self):
        self.configure()
        first, second = self.person('Amy'), self.person('Bob')
        good = {'grade': 2, 'reason': 'ok'}
        for reply in ([good | {'id': first}, good | {'id': 'foreign'}],
                      [good | {'id': first}, good | {'id': first}],
                      [good | {'id': first}],
                      [good | {'id': first}, good | {'id': second, 'grade': 5}],
                      [good | {'id': first}, good | {'id': second, 'reason': 'x' * 201}]):
            self.reply = reply
            result = self.match()
            self.assertEqual(result.status_code, 502, result.text)
            self.assertNotIn('foreign', result.json()['detail'])


if __name__ == '__main__':
    unittest.main()
