"""The optional bearer token guards /api/ and nothing else."""

import unittest

from fastapi.testclient import TestClient

from auth import TOKEN_VAR, exposure_warning, load_api_token
from portrait_studio import StudioConnection, create_app
from tests.support import HEADERS, LOCALHOST, temp_library

TOKEN = 'a' * 16 + 'B' * 16


class BearerGuardTests(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(TestClient(
            create_app(StudioConnection(), temp_library(self), token=TOKEN), base_url=LOCALHOST))

    def test_api_requires_bearer_when_configured(self):
        missing = self.client.get('/api/people')
        self.assertEqual(missing.status_code, 401)
        self.assertEqual(missing.headers['www-authenticate'], 'Bearer')
        self.assertEqual(missing.json(), {'detail': 'A valid API token is required.'})
        self.assertEqual(self.client.get('/api/people', headers={'Authorization': 'Bearer wrong'}).status_code, 401)
        self.assertEqual(self.client.get('/api/people', headers={'Authorization': f'Basic {TOKEN}'}).status_code, 401)
        ok = self.client.get('/api/people', headers={'Authorization': f'Bearer {TOKEN}'})
        self.assertEqual(ok.status_code, 200)

    def test_marker_alone_is_not_authentication(self):
        response = self.client.put('/api/people/anyone/description', headers=HEADERS, json={'description': ''})
        self.assertEqual(response.status_code, 401)

    def test_pages_stay_public(self):
        self.assertEqual(self.client.get('/').status_code, 200)
        self.assertEqual(self.client.get('/library.js').status_code, 200)

    def test_token_in_query_is_rejected(self):
        self.assertEqual(self.client.get('/api/people', params={'token': TOKEN}).status_code, 401)

    def test_unusual_authorization_values_are_401_not_500(self):
        for value in ('Bearer é', 'Bearer ' + 'x' * 10000, 'Bearer', 'Bearer  ', ''):
            with self.subTest(value=value[:12]):
                response = self.client.get('/api/people', headers={'Authorization': value.encode('latin-1', 'replace')})
                self.assertEqual(response.status_code, 401)

    def test_bearer_scheme_is_case_insensitive_and_head_is_guarded(self):
        self.assertEqual(self.client.get('/api/people', headers={'Authorization': f'bearer {TOKEN}'}).status_code, 200)
        self.assertEqual(self.client.head('/api/people').status_code, 401)

    def test_bad_host_is_refused_before_the_token_is_checked(self):
        for headers in ({'Host': 'evil.example'}, {'Host': 'evil.example', 'Authorization': f'Bearer {TOKEN}'}):
            with self.subTest(headers=sorted(headers)):
                self.assertEqual(self.client.get('/api/people', headers=headers).status_code, 403)

    def test_served_schema_matches_the_contract_shapes(self):
        schema = self.client.get('/api/openapi.json', headers={'Authorization': f'Bearer {TOKEN}'}).json()
        self.assertEqual(schema['components']['securitySchemes']['bearer'], {'type': 'http', 'scheme': 'bearer'})
        self.assertEqual(schema['security'], [{'bearer': []}])
        validation = schema['components']['schemas']['HTTPValidationError']
        self.assertEqual(validation['properties']['detail']['type'], 'string')
        self.assertIn('errors', validation['properties'])

    def test_openapi_schema_is_served_only_behind_the_guard(self):
        self.assertEqual(self.client.get('/openapi.json').status_code, 404)
        self.assertEqual(self.client.get('/api/openapi.json').status_code, 401)
        schema = self.client.get('/api/openapi.json', headers={'Authorization': f'Bearer {TOKEN}'})
        self.assertEqual(schema.status_code, 200)
        self.assertIn('/api/people', schema.json()['paths'])


class UnauthenticatedSchemaTests(unittest.TestCase):
    def test_schema_without_a_token_has_no_security_requirement(self):
        client = self.enterContext(TestClient(create_app(StudioConnection(), temp_library(self)), base_url=LOCALHOST))
        schema = client.get('/api/openapi.json').json()
        self.assertNotIn('security', schema)
        self.assertNotIn('securitySchemes', schema['components'])
        self.assertEqual(schema['components']['schemas']['HTTPValidationError']['properties']['detail']['type'], 'string')


class LoadTokenTests(unittest.TestCase):
    def test_unset_or_blank_means_no_token(self):
        self.assertIsNone(load_api_token({}))
        self.assertIsNone(load_api_token({TOKEN_VAR: '  '}))

    def test_valid_token_is_returned_stripped(self):
        self.assertEqual(load_api_token({TOKEN_VAR: f' {TOKEN}\n'}), TOKEN)

    def test_short_or_unprintable_tokens_are_rejected(self):
        for value in ('a' * 31, 'a' * 31 + 'é', 'a' * 31 + '\x07'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                load_api_token({TOKEN_VAR: value})


class ExposureWarningTests(unittest.TestCase):
    def test_warns_only_for_lan_binds_without_a_token(self):
        self.assertIn(TOKEN_VAR, exposure_warning('192.168.1.5', None))
        self.assertIsNone(exposure_warning('192.168.1.5', TOKEN))
        self.assertIsNone(exposure_warning('127.0.0.1', None))


if __name__ == '__main__':
    unittest.main()
