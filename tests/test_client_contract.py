"""The published client API contract stays aligned with the running routes."""

import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

from character_profiles import OPTIONS
from portrait_studio import StudioConnection, create_app
from tests.support import temp_dir

CONTRACT_PATH = Path(__file__).resolve().parents[1] / 'contracts' / 'client-api-v1.json'
HTTP_METHODS = {'get', 'post', 'put', 'patch', 'delete', 'head', 'options', 'trace'}
LIMITS = {
    'clip_bytes': 67108864,
    'clip_ms': 120000,
    'body_bytes': 67108864,
    'stills': 32,
    'name_chars': 200,
    'description_chars': 4000,
}
MARKER = {'header': 'X-Portrait-Studio', 'value': 'person-package'}
# Query names GET /api/people reads that FastAPI does not declare on the operation.
UNDECLARED_QUERY = {'/api/people': {'q', *OPTIONS}}
OPERATIONS = {
    ('/api/people', 'get'),
    ('/api/people/{person_id}', 'get'),
    ('/api/people/{person_id}/stills/{filename}', 'get'),
    ('/api/people/{person_id}/stills/{filename}/thumbnail', 'get'),
    ('/api/people/create', 'post'),
    ('/api/video-frames', 'post'),
    ('/api/video-frames/{clip_id}/preview', 'get'),
    ('/api/video-frames/{clip_id}', 'delete'),
}


def resolve(document, ref):
    """Follow an internal JSON pointer. External or dangling refs do not resolve."""
    if not isinstance(ref, str) or not ref.startswith('#'):
        raise KeyError(ref)
    node = document
    if ref in {'#', '#/'}:
        return node
    if not ref.startswith('#/'):
        raise KeyError(ref)
    for part in ref[2:].split('/'):
        part = part.replace('~1', '/').replace('~0', '~')
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            raise KeyError(ref)
    return node


def deref(document, node):
    seen = set()
    while isinstance(node, dict) and '$ref' in node:
        ref = node['$ref']
        if ref in seen:
            raise KeyError(ref)
        seen.add(ref)
        node = resolve(document, ref)
    return node


def parameter_names(document, path_item, operation):
    """Path and query parameter names declared on the path item or the operation."""
    names = set()
    for source in (path_item, operation):
        source = deref(document, source)
        for parameter in source.get('parameters', []):
            parameter = deref(document, parameter)
            if parameter.get('in') in {'path', 'query'}:
                names.add(parameter['name'])
    return names


def schemas(document):
    """Schema objects the contract publishes: components plus every `schema` keyword."""
    found = []
    components = document.get('components', {}).get('schemas', {})
    found.extend(components.values())

    def walk(node):
        if isinstance(node, dict):
            schema = node.get('schema')
            if isinstance(schema, dict):
                found.append(schema)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(document)
    return found


def refs(node):
    found = []
    if isinstance(node, dict):
        if '$ref' in node:
            found.append(node['$ref'])
        for value in node.values():
            found.extend(refs(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(refs(value))
    return found


class ClientContractTests(unittest.TestCase):
    def setUp(self):
        self.library = temp_dir(self) / 'people'

    def contract(self):
        self.assertTrue(CONTRACT_PATH.is_file(), 'contracts/client-api-v1.json is missing')
        return json.loads(CONTRACT_PATH.read_text(encoding='utf-8'))

    def test_contract_declares_version_limits_and_marker(self):
        document = self.contract()
        self.assertEqual(document['info']['version'], '1.0.0')
        self.assertEqual(document['x-limits'], LIMITS)
        self.assertEqual(document['x-marker'], MARKER)

    def test_every_contract_route_exists_in_the_app(self):
        document = self.contract()
        live = create_app(StudioConnection(), self.library).openapi()
        found = set()
        for path, path_item in document['paths'].items():
            self.assertIn(path, live['paths'], path)
            for method, operation in path_item.items():
                if method not in HTTP_METHODS:
                    continue
                found.add((path, method))
                self.assertIn(method, live['paths'][path], path)
                contract_names = parameter_names(document, path_item, operation)
                live_names = parameter_names(live, live['paths'][path], live['paths'][path][method])
                undeclared = UNDECLARED_QUERY.get(path, set())
                self.assertEqual(contract_names - live_names, undeclared, f'{method.upper()} {path} extras')
                self.assertEqual(contract_names, live_names | undeclared, f'{method.upper()} {path}')
        self.assertEqual(found, OPERATIONS)

    def test_contract_is_valid_openapi(self):
        document = self.contract()
        self.assertTrue(str(document.get('openapi', '')).startswith('3.1.'), document.get('openapi'))
        for ref in refs(document):
            resolve(document, ref)
        for schema in schemas(document):
            Draft202012Validator.check_schema(schema)
