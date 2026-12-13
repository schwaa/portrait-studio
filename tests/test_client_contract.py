"""The published client API contract stays aligned with the running routes."""

import io
import json
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft202012Validator, FormatChecker
from PIL import Image

from character_profiles import OPTIONS
from portrait_studio import StudioConnection, create_app
from tests.support import MARKER as REQUEST_HEADERS
from tests.support import app_client, temp_dir
from video_frames import MAX_CLIP, MAX_DURATION_MS
from web_library import MAX_BODY, MAX_DESCRIPTION, MAX_NAME, MAX_STILLS

CONTRACT_PATH = Path(__file__).resolve().parents[1] / 'contracts' / 'client-api-v1.json'
HTTP_METHODS = {'get', 'post', 'put', 'patch', 'delete', 'head', 'options', 'trace'}
APP_LIMITS = {
    'clip_bytes': MAX_CLIP,
    'clip_ms': MAX_DURATION_MS,
    'body_bytes': MAX_BODY,
    'stills': MAX_STILLS,
    'name_chars': MAX_NAME,
    'description_chars': MAX_DESCRIPTION,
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
        self.client = app_client(self, StudioConnection(), self.library)

    def contract(self):
        self.assertTrue(CONTRACT_PATH.is_file(), 'contracts/client-api-v1.json is missing')
        return json.loads(CONTRACT_PATH.read_text(encoding='utf-8'))

    def test_contract_declares_version_limits_and_marker(self):
        document = self.contract()
        self.assertEqual(document['info']['version'], '1.0.0')
        self.assertEqual(document['x-limits'], APP_LIMITS)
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

    def test_step_one_flow_matches_the_contract(self):
        document = self.contract()
        png = tiny_png()
        fields = create_fields(document)
        data = {'name': 'Ada', 'description': 'A stored character', 'canonical_index': '0'}
        self.assertEqual(set(data), set(fields) - {'files'})
        created = self.client.post('/api/people/create', headers=REQUEST_HEADERS, data=data,
                                   files={'files': ('front.png', png, 'image/png')})
        self.assertEqual(created.status_code, 201, created.text)
        validate_response(created, document, '/api/people/create', 'post')
        person = created.json()
        filename = person['canonical_still'].removeprefix('stills/')
        listed = self.client.get('/api/people', params={'page': 1, 'limit': 24})
        self.assertEqual(listed.status_code, 200, listed.text)
        validate_response(listed, document, '/api/people', 'get')
        thumbnail = self.client.get(f"/api/people/{person['id']}/stills/{filename}/thumbnail")
        self.assertEqual(thumbnail.headers['content-type'].split(';', 1)[0], 'image/webp')
        validate_response(thumbnail, document, '/api/people/{person_id}/stills/{filename}/thumbnail', 'get')
        denied = self.client.post('/api/people/create', data=data, files={'files': ('front.png', png, 'image/png')})
        self.assertEqual(denied.status_code, 403, denied.text)
        validate_response(denied, document, '/api/people/create', 'post')
        self.assertIn('detail', denied.json())

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg is required for video frame tests')
    def test_video_flow_matches_the_contract(self):
        document = self.contract()
        video = temp_dir(self) / 'clip.mp4'
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'color=red:s=64x64:r=5:d=1',
                        '-c:v', 'libx264', '-threads', '1', '-pix_fmt', 'yuv420p', str(video)], check=True, timeout=8)
        upload = self.client.post('/api/video-frames', headers=REQUEST_HEADERS | {'Content-Type': 'video/mp4'},
                                  content=video.read_bytes())
        self.assertEqual(upload.status_code, 201, upload.text)
        validate_response(upload, document, '/api/video-frames', 'post')
        clip_id = upload.json()['id']
        Draft202012Validator(parameter_schema(document, '/api/video-frames/{clip_id}/preview', 'get', 'clip_id'),
                             format_checker=FormatChecker()).validate(clip_id)
        preview = self.client.get(f'/api/video-frames/{clip_id}/preview', params={'at': 0})
        self.assertEqual(preview.headers['content-type'].split(';', 1)[0], 'image/png')
        validate_response(preview, document, '/api/video-frames/{clip_id}/preview', 'get')
        bad_at = self.client.get(f'/api/video-frames/{clip_id}/preview', params={'at': -1})
        self.assertEqual(bad_at.status_code, 422, bad_at.text)
        validate_response(bad_at, document, '/api/video-frames/{clip_id}/preview', 'get')
        bad_id = self.client.get('/api/video-frames/not-a-clip/preview')
        self.assertEqual(bad_id.status_code, 422, bad_id.text)
        validate_response(bad_id, document, '/api/video-frames/{clip_id}/preview', 'get')
        with patch('video_frames.subprocess.run', side_effect=FileNotFoundError('ffmpeg')):
            missing = self.client.get(f'/api/video-frames/{clip_id}/preview', params={'at': 0})
        self.assertEqual(missing.status_code, 503, missing.text)
        validate_response(missing, document, '/api/video-frames/{clip_id}/preview', 'get')
        discarded = self.client.delete(f'/api/video-frames/{clip_id}', headers=REQUEST_HEADERS)
        self.assertEqual(discarded.status_code, 204, discarded.text)
        validate_response(discarded, document, '/api/video-frames/{clip_id}', 'delete')
        again = self.client.delete(f'/api/video-frames/{clip_id}', headers=REQUEST_HEADERS)
        self.assertEqual(again.status_code, 404, again.text)
        validate_response(again, document, '/api/video-frames/{clip_id}', 'delete')
        self.assertIn('detail', again.json())

    def test_create_limits_match_x_limits(self):
        document = self.contract()
        limits = document['x-limits']
        png = tiny_png()
        files = [('files', (f'{index:02d}.png', png)) for index in range(limits['stills'] + 1)]
        too_many = self.client.post('/api/people/create', headers=REQUEST_HEADERS,
                                    data={'name': 'Crowd', 'canonical_index': '0'}, files=files)
        self.assertEqual(too_many.status_code, 400, too_many.text)
        validate_response(too_many, document, '/api/people/create', 'post')
        long_name = self.client.post('/api/people/create', headers=REQUEST_HEADERS, data={
            'name': 'n' * (limits['name_chars'] + 1), 'canonical_index': '0',
        }, files={'files': ('front.png', png, 'image/png')})
        self.assertEqual(long_name.status_code, 400, long_name.text)
        validate_response(long_name, document, '/api/people/create', 'post')
        self._plant_readable_person(limits['name_chars'] + 1, limits['stills'] + 1)
        listed = self.client.get('/api/people', params={'page': 1, 'limit': 24})
        self.assertEqual(listed.status_code, 200, listed.text)
        validate_response(listed, document, '/api/people', 'get')
        at_limit = (
            ('Boundary name', 'n' * limits['name_chars'], '', [('files', ('front.png', png, 'image/png'))]),
            ('Boundary description', 'Described', 'd' * limits['description_chars'],
             [('files', ('front.png', png, 'image/png'))]),
            ('Boundary stills', 'Full set', '',
             [('files', (f'{index:02d}.png', png, 'image/png')) for index in range(limits['stills'])]),
        )
        for name, stored_name, description, files in at_limit:
            with self.subTest(name=name):
                created = self.client.post('/api/people/create', headers=REQUEST_HEADERS, data={
                    'name': stored_name, 'description': description, 'canonical_index': '0',
                }, files=files)
                self.assertEqual(created.status_code, 201, created.text)
                validate_response(created, document, '/api/people/create', 'post')

    def test_create_oversize_documents_text_and_json(self):
        document = self.contract()
        content = document['paths']['/api/people/create']['post']['responses']['413']['content']
        self.assertEqual(set(content), {'text/plain', 'application/json'})
        self.assertEqual(content['text/plain']['schema']['const'], 'Content Too Large')
        json_schema = resolved_schema(document, content['application/json']['schema'])
        Draft202012Validator(json_schema).validate({'detail': 'Content Too Large'})

    def _plant_readable_person(self, name_chars, stills):
        person_id = 'stored-beyond-create-limits'
        folder = self.library / person_id / 'stills'
        folder.mkdir(parents=True)
        paths = []
        png = tiny_png()
        for index in range(1, stills + 1):
            name = f'{index:02d}.png'
            (folder / name).write_bytes(png)
            paths.append(f'stills/{name}')
        manifest = {'schema_version': 1, 'id': person_id, 'name': 'n' * name_chars, 'description': '',
                    'canonical_still': paths[0], 'stills': paths}
        (self.library / person_id / 'person.json').write_text(json.dumps(manifest), encoding='utf-8')
def resolved_schema(document, node):
    """Copy a schema with internal ``$ref`` values replaced by their targets."""
    if isinstance(node, dict):
        node = deref(document, node)
        return {key: resolved_schema(document, value) for key, value in node.items()}
    if isinstance(node, list):
        return [resolved_schema(document, value) for value in node]
    return node


def contract_schema(document, path, method, status):
    """Resolved response schema for one operation status. Empty when the body is empty."""
    operation = deref(document, document['paths'][path][method])
    response = operation['responses'][str(status)]
    content = response.get('content') or {}
    if 'application/json' in content:
        chosen = content['application/json']['schema']
    elif content:
        chosen = next(iter(content.values()))['schema']
    else:
        return {}
    return resolved_schema(document, chosen)


def validate_response(response, document, path, method):
    """Check status, content type, and body against the contract, resolving ``$ref``."""
    status = str(response.status_code)
    operation = deref(document, document['paths'][path][method])
    if status not in operation['responses']:
        raise AssertionError(f'{method.upper()} {path} does not document {status}')
    content = operation['responses'][status].get('content') or {}
    schema = contract_schema(document, path, method, response.status_code)
    if not content:
        if response.content:
            raise AssertionError(f'{method.upper()} {path} {status} should have an empty body')
        return schema
    media = response.headers['content-type'].split(';', 1)[0].strip().lower()
    if media not in content:
        raise AssertionError(f'{method.upper()} {path} {status} content-type {media!r} not in {sorted(content)}')
    body_schema = resolved_schema(document, content[media]['schema'])
    if media == 'application/json':
        Draft202012Validator(body_schema, format_checker=FormatChecker()).validate(response.json())
    elif media.startswith('text/'):
        Draft202012Validator(body_schema, format_checker=FormatChecker()).validate(response.text)
    elif not response.content:
        raise AssertionError(f'{method.upper()} {path} {status} returned an empty {media} body')
    return body_schema


def parameter_schema(document, path, method, name):
    operation = deref(document, document['paths'][path][method])
    path_item = deref(document, document['paths'][path])
    for source in (operation, path_item):
        for parameter in source.get('parameters', []):
            parameter = deref(document, parameter)
            if parameter.get('name') == name and 'schema' in parameter:
                return resolved_schema(document, parameter['schema'])
    raise KeyError(name)


def tiny_png():
    buffer = io.BytesIO()
    Image.new('RGB', (8, 8), 'red').save(buffer, 'PNG')
    return buffer.getvalue()


def create_fields(document):
    schema = resolved_schema(document, document['components']['schemas']['CreatePersonRequest'])
    return schema['properties']
