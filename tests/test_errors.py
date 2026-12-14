"""Client errors share one shape: `detail` is always a short string."""

import unittest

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


if __name__ == '__main__':
    unittest.main()
