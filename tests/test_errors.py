"""Client errors share one shape: `detail` is always a short string."""

import json
import unittest
from pathlib import Path

from errors import MAX_DETAIL, VALIDATION_ERROR_SCHEMA, summarize
from portrait_studio import StudioConnection
from tests.support import HEADERS, app_client, temp_library


class ErrorShapeTests(unittest.TestCase):
    def setUp(self):
        self.client = app_client(self, StudioConnection(), temp_library(self))

    def test_validation_error_detail_is_a_short_string(self):
        response = self.client.put('/api/people/anyone/description', headers=HEADERS,
                                   json={'description': 'x' * 5000})
        body = response.json()
        self.assertEqual(response.status_code, 422)
        self.assertIsInstance(body['detail'], str)
        self.assertLessEqual(len(body['detail']), 200)
        self.assertIsInstance(body['errors'], list)

    def test_other_errors_keep_their_shape(self):
        response = self.client.get('/api/people/unknown/profile')
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {'detail': 'Character not available.'})

    def test_several_errors_give_one_short_detail_and_a_complete_list(self):
        response = self.client.put('/api/people/anyone/profile', headers=HEADERS,
                                   json={'hair_color': 'nope', 'eye_color': 'nope'})
        body = response.json()
        self.assertEqual(response.status_code, 422)
        self.assertEqual(len(body['errors']), 2)
        self.assertTrue(body['detail'].startswith(('hair_color:', 'eye_color:')))
        self.assertNotIn('\n', body['detail'])

    def test_query_errors_name_the_parameter(self):
        body = self.client.get('/api/people', params={'limit': 0}).json()
        self.assertTrue(body['detail'].startswith('query.limit: '), body)

    def test_malformed_json_has_a_plain_detail(self):
        response = self.client.put('/api/people/anyone/description', headers=HEADERS | {'Content-Type': 'application/json'},
                                   content=b'{')
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()['detail'], 'The request body is not valid JSON.')

    def test_contract_and_served_validation_schema_agree(self):
        contract = json.loads((Path(__file__).resolve().parents[1] / 'contracts' / 'client-api-v1.json').read_text())
        self.assertEqual(contract['components']['schemas']['ValidationError'], VALIDATION_ERROR_SCHEMA)

    def test_summary_truncates_and_never_echoes_input(self):
        raw = [{'type': 'x', 'loc': ('body', 'name'), 'msg': 'm' * 500, 'input': 'SECRET', 'ctx': {'error': 'SECRET'}}]
        detail, errors = summarize(raw)
        self.assertEqual(len(detail), MAX_DETAIL)
        self.assertEqual(errors, [{'loc': ['body', 'name'], 'msg': 'm' * 500}])
        self.assertNotIn('SECRET', repr((detail, errors)))


if __name__ == '__main__':
    unittest.main()
