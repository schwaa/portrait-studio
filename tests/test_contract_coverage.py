"""Every served operation is either published in the client contract or declared UI-only."""

import json
import unittest
from pathlib import Path

from portrait_studio import StudioConnection, create_app
from tests.support import temp_dir

CONTRACTS = Path(__file__).resolve().parents[1] / 'contracts'
HTTP_METHODS = {'get', 'post', 'put', 'patch', 'delete'}


def operations(document):
    return {(method.upper(), path) for path, item in document['paths'].items() for method in item if method in HTTP_METHODS}


class ContractCoverageTests(unittest.TestCase):
    def setUp(self):
        library = temp_dir(self) / 'people'
        self.served = operations(create_app(StudioConnection(), library).openapi())
        self.published = operations(json.loads((CONTRACTS / 'client-api-v1.json').read_text()))
        listed = json.loads((CONTRACTS / 'ui-only-operations.json').read_text())['operations']
        self.ui_only = {(row['method'], row['path']) for row in listed}
        self.reasons = [row.get('reason') for row in listed]

    def test_every_operation_is_published_or_declared_ui_only(self):
        undecided = sorted(self.served - self.published - self.ui_only)
        self.assertEqual(undecided, [], 'add each route to the contract or contracts/ui-only-operations.json')

    def test_ui_only_entries_exist_and_are_not_published(self):
        self.assertEqual(sorted(self.ui_only - self.served), [])
        self.assertEqual(sorted(self.ui_only & self.published), [])
        self.assertTrue(all(isinstance(reason, str) and reason.strip() for reason in self.reasons))


if __name__ == '__main__':
    unittest.main()
