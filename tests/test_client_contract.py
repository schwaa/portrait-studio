"""The published client API contract stays aligned with the running routes."""

import io
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker
from PIL import Image

from character_profiles import OPTIONS, edit_root
from portrait_studio import StudioConnection, create_app
from tests.support import MARKER as REQUEST_HEADERS
from tests.support import PNG, StudioHarness, app_client, temp_dir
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
    ('/api/people/{person_id}/edits', 'get'),
    ('/api/people/{person_id}/edits/{job_id}/preview', 'get'),
    ('/api/people/{person_id}/edits/{job_id}/thumbnail', 'get'),
    ('/api/people/{person_id}/reference-sets', 'get'),
    ('/api/people/{person_id}/reference-sets/{set_id}/{view}', 'get'),
    ('/api/people/{person_id}/default-photo', 'put'),
    ('/api/people/{person_id}/description', 'put'),
    ('/api/people/{person_id}/profile', 'get'),
    ('/api/people/{person_id}/profile', 'put'),
    ('/api/people/import-photos', 'post'),
    ('/api/people/{person_id}/edits', 'post'),
    ('/api/people/{person_id}/edits/reference', 'post'),
    ('/api/people/{person_id}/edits/{job_id}', 'get'),
    ('/api/people/{person_id}/edits/{job_id}/save', 'post'),
    ('/api/people/{person_id}/edits/{job_id}', 'delete'),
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
        self.assertEqual(document['info']['version'], '1.3.0')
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


class CharacterPageContractTests(StudioHarness, unittest.TestCase):
    def contract(self):
        return json.loads(CONTRACT_PATH.read_text(encoding='utf-8'))

    def test_character_page_reads(self):
        document = self.contract()
        person_id = self.person['id']
        base = f'/api/people/{person_id}'
        person = self.client.get(base)
        self.assertEqual(person.status_code, 200, person.text)
        validate_response(person, document, '/api/people/{person_id}', 'get')

        edits_path = '/api/people/{person_id}/edits'
        quiet = app_client(self, StudioConnection(), self.library).get(base + '/edits')
        self.assertEqual(quiet.status_code, 200, quiet.text)
        self.assertIs(quiet.json()['enabled'], False)
        self.assertEqual(quiet.json()['jobs'], [])
        validate_response(quiet, document, edits_path, 'get')
        edits = self.client.get(base + '/edits')
        self.assertEqual(edits.status_code, 200, edits.text)
        self.assertIs(edits.json()['enabled'], True)
        self.assertIsInstance(edits.json()['jobs'], list)
        validate_response(edits, document, edits_path, 'get')
        sets_path = '/api/people/{person_id}/reference-sets'
        sets = self.client.get(base + '/reference-sets')
        self.assertEqual(sets.status_code, 200, sets.text)
        self.assertEqual(sets.json(), [])
        validate_response(sets, document, sets_path, 'get')
        missing = self.client.get('/api/people/missing/edits')
        self.assertEqual(missing.status_code, 404, missing.text)
        validate_response(missing, document, edits_path, 'get')

        job_id, _ = self.submit()
        preview_path = '/api/people/{person_id}/edits/{job_id}/preview'
        thumb_path = '/api/people/{person_id}/edits/{job_id}/thumbnail'
        not_ready = self.client.get(f'{self.route}/{job_id}/preview')
        self.assertEqual(not_ready.status_code, 409, not_ready.text)
        validate_response(not_ready, document, preview_path, 'get')
        thumb_not_ready = self.client.get(f'{self.route}/{job_id}/thumbnail')
        self.assertEqual(thumb_not_ready.status_code, 409, thumb_not_ready.text)
        validate_response(thumb_not_ready, document, thumb_path, 'get')
        bad_job = self.client.get(f'{self.route}/not-a-uuid/preview')
        self.assertEqual(bad_job.status_code, 422, bad_job.text)
        validate_response(bad_job, document, preview_path, 'get')
        missing_id = uuid4().hex
        for label, path in (('preview', preview_path), ('thumbnail', thumb_path)):
            with self.subTest(missing=label):
                missing_job = self.client.get(f'{self.route}/{missing_id}/{label}')
                self.assertEqual(missing_job.status_code, 404, missing_job.text)
                self.assertEqual(missing_job.json()['detail'], 'Edit not found.')
                validate_response(missing_job, document, path, 'get')
        self.state = 'done'
        finished = self.client.get(f'{self.route}/{job_id}')
        self.assertEqual(finished.json()['status'], 'done', finished.text)
        preview = self.client.get(f'{self.route}/{job_id}/preview')
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.headers['content-type'].split(';', 1)[0], 'image/png')
        validate_response(preview, document, preview_path, 'get')
        unsaved = self.client.get(f'{self.route}/{job_id}/thumbnail')
        self.assertEqual(unsaved.status_code, 404, unsaved.text)
        validate_response(unsaved, document, thumb_path, 'get')
        saved = self.client.post(f'{self.route}/{job_id}/save', headers=REQUEST_HEADERS, json={'name': 'Auburn'})
        self.assertEqual(saved.status_code, 200, saved.text)
        listed = self.client.get(base + '/edits')
        validate_response(listed, document, edits_path, 'get')
        match = next(job for job in listed.json()['jobs'] if job['id'] == job_id)
        self.assertTrue(match['saved'])
        self.assertEqual(match['name'], 'Auburn')
        chosen = self.client.put(base + '/default-photo', headers=REQUEST_HEADERS, json={'photo': f'look:{job_id}'})
        self.assertEqual(chosen.status_code, 200, chosen.text)
        self.assertEqual(chosen.json()['default_photo'], f'look:{job_id}')
        validate_response(chosen, document, '/api/people/{person_id}/default-photo', 'put')
        # The stock studio fixture appends bytes that are not a decodable image.
        images = [path for path in (edit_root(self.library) / person_id / job_id).iterdir()
                  if path.suffix.lower() in {'.png', '.jpg', '.jpeg', '.webp'}]
        self.assertEqual(len(images), 1)
        undecodable = self.client.get(f'{self.route}/{job_id}/thumbnail')
        self.assertEqual(undecodable.status_code, 422, undecodable.text)
        self.assertIsInstance(undecodable.json()['detail'], str)
        validate_response(undecodable, document, thumb_path, 'get')
        images[0].write_bytes(tiny_png())
        thumbnail = self.client.get(f'{self.route}/{job_id}/thumbnail')
        self.assertEqual(thumbnail.status_code, 200, thumbnail.text)
        self.assertEqual(thumbnail.headers['content-type'].split(';', 1)[0], 'image/webp')
        validate_response(thumbnail, document, thumb_path, 'get')

        sheet = io.BytesIO()
        Image.new('RGB', (400, 200), 'red').save(sheet, 'PNG')
        created = self.client.post(base + '/reference-sets', headers=REQUEST_HEADERS, data={
            'name': 'Phone sheet', 'cuts': '[250,500,750]', 'face_bottom': '900',
        }, files={'file': ('sheet.png', sheet.getvalue(), 'image/png')})
        self.assertEqual(created.status_code, 201, created.text)
        listed_sets = self.client.get(base + '/reference-sets')
        self.assertEqual(listed_sets.status_code, 200, listed_sets.text)
        validate_response(listed_sets, document, sets_path, 'get')
        self.assertEqual([item['id'] for item in listed_sets.json()], [created.json()['id']])
        view_path = '/api/people/{person_id}/reference-sets/{set_id}/{view}'
        for view in ('source', 'close-up', 'front', 'side', 'back'):
            with self.subTest(view=view):
                body = self.client.get(f"{base}/reference-sets/{created.json()['id']}/{view}")
                self.assertEqual(body.status_code, 200, body.text)
                self.assertEqual(body.headers['content-type'].split(';', 1)[0], 'image/png')
                validate_response(body, document, view_path, 'get')
        jpeg = io.BytesIO()
        Image.new('RGB', (400, 160), 'blue').save(jpeg, 'JPEG')
        jpeg_set = self.client.post(base + '/reference-sets', headers=REQUEST_HEADERS, data={
            'name': 'Jpeg sheet', 'cuts': '[250,500,750]', 'face_bottom': '1000',
        }, files={'file': ('sheet.jpg', jpeg.getvalue(), 'image/jpeg')})
        self.assertEqual(jpeg_set.status_code, 201, jpeg_set.text)
        source = self.client.get(f"{base}/reference-sets/{jpeg_set.json()['id']}/source")
        self.assertEqual(source.headers['content-type'].split(';', 1)[0], 'image/jpeg')
        validate_response(source, document, view_path, 'get')
        crop = self.client.get(f"{base}/reference-sets/{jpeg_set.json()['id']}/front")
        self.assertEqual(crop.headers['content-type'].split(';', 1)[0], 'image/png')
        validate_response(crop, document, view_path, 'get')
        missing_set = self.client.get(f'{base}/reference-sets/{uuid4().hex}/front')
        self.assertEqual(missing_set.status_code, 404, missing_set.text)
        validate_response(missing_set, document, view_path, 'get')
        bad_view = self.client.get(f"{base}/reference-sets/{created.json()['id']}/bad")
        self.assertEqual(bad_view.status_code, 422, bad_view.text)
        validate_response(bad_view, document, view_path, 'get')

    def test_default_photo_round_trip(self):
        document = self.contract()
        base = f"/api/people/{self.person['id']}"
        path = '/api/people/{person_id}/default-photo'
        denied = self.client.put(base + '/default-photo', json={'photo': 'stills/01.png'})
        self.assertEqual(denied.status_code, 403, denied.text)
        validate_response(denied, document, path, 'put')
        unknown = self.client.put(base + '/default-photo', headers=REQUEST_HEADERS, json={'photo': 'stills/missing.png'})
        self.assertEqual(unknown.status_code, 400, unknown.text)
        validate_response(unknown, document, path, 'put')
        empty = self.client.put(base + '/default-photo', headers=REQUEST_HEADERS, json={'photo': ''})
        self.assertEqual(empty.status_code, 422, empty.text)
        validate_response(empty, document, path, 'put')
        chosen = self.client.put(base + '/default-photo', headers=REQUEST_HEADERS, json={'photo': 'stills/01.png'})
        self.assertEqual(chosen.status_code, 200, chosen.text)
        self.assertEqual(chosen.json(), {'default_photo': 'stills/01.png'})
        validate_response(chosen, document, path, 'put')
        person = self.client.get(base)
        self.assertEqual(person.json()['default_photo'], 'stills/01.png')
        validate_response(person, document, '/api/people/{person_id}', 'get')
        missing = self.client.put('/api/people/missing/default-photo', headers=REQUEST_HEADERS, json={'photo': 'stills/01.png'})
        self.assertEqual(missing.status_code, 404, missing.text)
        validate_response(missing, document, path, 'put')

    def test_description_round_trip(self):
        document = self.contract()
        base = f"/api/people/{self.person['id']}"
        path = '/api/people/{person_id}/description'
        denied = self.client.put(base + '/description', json={'description': 'x'})
        self.assertEqual(denied.status_code, 403, denied.text)
        validate_response(denied, document, path, 'put')
        trimmed = self.client.put(base + '/description', headers=REQUEST_HEADERS, json={'description': '  A note  '})
        self.assertEqual(trimmed.status_code, 200, trimmed.text)
        self.assertEqual(trimmed.json(), {'description': 'A note'})
        validate_response(trimmed, document, path, 'put')
        blank = self.client.put(base + '/description', headers=REQUEST_HEADERS, json={'description': '   '})
        self.assertEqual(blank.json(), {'description': ''})
        validate_response(blank, document, path, 'put')
        person = self.client.get(base)
        self.assertEqual(person.json()['person']['description'], '')
        validate_response(person, document, '/api/people/{person_id}', 'get')
        accepted = self.client.put(base + '/description', headers=REQUEST_HEADERS, json={'description': 'd' * 4000})
        self.assertEqual(accepted.status_code, 200, accepted.text)
        validate_response(accepted, document, path, 'put')
        self.assertEqual(self.client.get(base).json()['person']['description'], 'd' * 4000)
        too_long = self.client.put(base + '/description', headers=REQUEST_HEADERS, json={'description': 'd' * 4001})
        self.assertEqual(too_long.status_code, 422, too_long.text)
        validate_response(too_long, document, path, 'put')

    def test_profile_round_trip(self):
        document = self.contract()
        base = f"/api/people/{self.person['id']}"
        path = '/api/people/{person_id}/profile'
        current = self.client.get(base + '/profile')
        self.assertEqual(current.status_code, 200, current.text)
        validate_response(current, document, path, 'get')
        self.assertEqual(current.json()['hair_color'], 'unknown')
        denied = self.client.put(base + '/profile', json={'hair_color': 'brown'})
        self.assertEqual(denied.status_code, 403, denied.text)
        validate_response(denied, document, path, 'put')
        updated = self.client.put(base + '/profile', headers=REQUEST_HEADERS, json={'hair_color': 'brown'})
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()['hair_color'], 'brown')
        self.assertEqual(updated.json()['gender'], 'unknown')
        validate_response(updated, document, path, 'put')
        unknown = self.client.put(base + '/profile', headers=REQUEST_HEADERS, json={'hair_color': 'chartreuse'})
        self.assertEqual(unknown.status_code, 422, unknown.text)
        validate_response(unknown, document, path, 'put')
        extra = self.client.put(base + '/profile', headers=REQUEST_HEADERS, json={'nickname': 'no'})
        self.assertEqual(extra.status_code, 422, extra.text)
        validate_response(extra, document, path, 'put')
        missing = self.client.get('/api/people/missing/profile')
        self.assertEqual(missing.status_code, 404, missing.text)
        validate_response(missing, document, path, 'get')

class AuthenticatedContractTests(unittest.TestCase):
    def test_every_published_operation_documents_its_401(self):
        document = json.loads(CONTRACT_PATH.read_text(encoding='utf-8'))
        token = 'T' * 40
        guarded = self.enterContext(TestClient(
            create_app(StudioConnection(), temp_dir(self) / 'people', token=token), base_url='http://localhost'))
        for path, item in document['paths'].items():
            for method in item:
                if method not in HTTP_METHODS:
                    continue
                url = re.sub(r'\{[^}]+\}', 'x', path)
                with self.subTest(method=method, path=path):
                    response = guarded.request(method.upper(), url, headers=REQUEST_HEADERS)
                    self.assertEqual(response.status_code, 401)
                    validate_response(response, document, path, method)
                    declared = deref(document, document['paths'][path][method])['responses']['401']
                    self.assertIn('WWW-Authenticate', declared['headers'])
                    self.assertEqual(response.headers['www-authenticate'], 'Bearer')

    def test_undocumented_statuses_added_by_review_are_declared(self):
        document = json.loads(CONTRACT_PATH.read_text(encoding='utf-8'))

        def declared(path, method):
            return set(document['paths'][path][method]['responses'])

        self.assertLessEqual({'422'}, declared('/api/people', 'get'))
        self.assertLessEqual({'422'}, declared('/api/video-frames/{clip_id}', 'delete'))
        self.assertLessEqual({'422', '500'}, declared('/api/people/{person_id}/edits/{job_id}', 'delete'))
        for path, method in (('/api/people/{person_id}/edits', 'post'), ('/api/people/{person_id}/edits/{job_id}/save', 'post')):
            self.assertIn('413', declared(path, method))


class EditFlowContractTests(StudioHarness, unittest.TestCase):
    def contract(self):
        return json.loads(CONTRACT_PATH.read_text(encoding='utf-8'))

    def test_contract_declares_bearer_authentication(self):
        document = self.contract()
        self.assertEqual(document['components']['securitySchemes']['bearer'], {'type': 'http', 'scheme': 'bearer'})
        self.assertIn({'bearer': []}, document['security'])
        self.assertIn({}, document['security'])  # authentication is optional: a server may run without a token

    def test_edit_submit_poll_save_and_delete_match_the_contract(self):
        document = self.contract()
        item = '/api/people/{person_id}/edits/{job_id}'
        submit_path = '/api/people/{person_id}/edits'
        job_id, submitted = self.submit()
        validate_response(self.client.post(self.route, headers=REQUEST_HEADERS, json={
            'id': uuid4().hex, 'still': 'stills/01.png', 'prompt': 'x'}), document, submit_path, 'post')
        for label, response in (
            ('marker', self.client.post(self.route, json={'id': uuid4().hex, 'still': 'stills/01.png'})),
            ('unknown character', self.client.post('/api/people/missing/edits', headers=REQUEST_HEADERS,
                                                   json={'id': uuid4().hex, 'still': 'stills/01.png'})),
            ('invalid body', self.client.post(self.route, headers=REQUEST_HEADERS, json={'id': 'nope'})),
        ):
            with self.subTest(submit=label):
                validate_response(response, document, submit_path, 'post')
        self.assertEqual(submitted['id'], job_id)
        self.state = 'done'
        polled = self.client.get(f'{self.route}/{job_id}')
        self.assertEqual(polled.status_code, 200, polled.text)
        validate_response(polled, document, item, 'get')
        validate_response(self.client.get(f'{self.route}/{uuid4().hex}'), document, item, 'get')
        validate_response(self.client.get(f'{self.route}/not-a-uuid'), document, item, 'get')

        save_path = item + '/save'
        validate_response(self.client.post(f'{self.route}/{job_id}/save', json={'name': 'x'}), document, save_path, 'post')
        validate_response(self.client.post(f'{self.route}/{job_id}/save', headers=REQUEST_HEADERS, json={'name': ''}),
                          document, save_path, 'post')
        unsaved = self.client.delete(f'{self.route}/{job_id}', headers=REQUEST_HEADERS)
        self.assertEqual(unsaved.status_code, 409, unsaved.text)
        validate_response(unsaved, document, item, 'delete')
        saved = self.client.post(f'{self.route}/{job_id}/save', headers=REQUEST_HEADERS, json={'name': 'Auburn'})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertIs(saved.json()['saved'], True)
        validate_response(saved, document, save_path, 'post')

        validate_response(self.client.delete(f'{self.route}/{job_id}'), document, item, 'delete')
        deleted = self.client.delete(f'{self.route}/{job_id}', headers=REQUEST_HEADERS)
        self.assertEqual(deleted.status_code, 204, deleted.text)
        validate_response(deleted, document, item, 'delete')
        validate_response(self.client.delete(f'{self.route}/{job_id}', headers=REQUEST_HEADERS), document, item, 'delete')

    def test_gallery_reference_edit_matches_the_contract(self):
        document = self.contract()
        path = '/api/people/{person_id}/edits/reference'
        outfit = self.client.post('/api/people/create', headers=REQUEST_HEADERS,
                                  data={'name': 'Outfit donor', 'canonical_index': '0'},
                                  files=[('files', ('donor.png', PNG + b'donor', 'image/png'))])
        self.assertEqual(outfit.status_code, 201, outfit.text)
        donor = outfit.json()
        url = f'{self.route}/reference'
        body = {'id': uuid4().hex, 'still': 'stills/01.png', 'workflow': 'qwen-outfit-reference',
                'gallery': {'person_id': donor['id'], 'photo': donor['canonical_still']}}
        accepted = self.client.post(url, headers=REQUEST_HEADERS, json=body)
        self.assertEqual(accepted.status_code, 202, accepted.text)
        validate_response(accepted, document, path, 'post')
        self.assertEqual(accepted.json()['id'], body['id'])
        for label, response in (
            ('marker', self.client.post(url, json=body)),
            ('unknown character', self.client.post('/api/people/missing/edits/reference',
                                                   headers=REQUEST_HEADERS, json=body)),
            ('unlisted donor photo', self.client.post(url, headers=REQUEST_HEADERS, json=body | {
                'id': uuid4().hex, 'gallery': {'person_id': donor['id'], 'photo': 'stills/missing.png'}})),
            ('wrong body', self.client.post(url, headers=REQUEST_HEADERS, json={'id': uuid4().hex})),
            ('not json', self.client.post(url, headers=REQUEST_HEADERS | {'Content-Type': 'text/plain'},
                                          content=b'x')),
        ):
            with self.subTest(reference=label):
                validate_response(response, document, path, 'post')
        declared = set(document['paths'][path]['post']['responses'])
        self.assertNotIn('422', declared, 'this route maps body problems to 400, so 422 must not be promised')
        for label, bad in (('bad id', body | {'id': 'nope'}),
                           ('long modifier', body | {'id': uuid4().hex, 'modifier': 'y' * 1001}),
                           ('extra field', body | {'id': uuid4().hex, 'prompt': 'x'}),
                           ('no gallery', {'id': uuid4().hex, 'still': 'stills/01.png'})):
            with self.subTest(status=label):
                response = self.client.post(url, headers=REQUEST_HEADERS, json=bad)
                self.assertEqual(response.status_code, 400, response.text)
                validate_response(response, document, path, 'post')

    def test_listing_describes_the_built_in_workflows_so_clients_need_no_key_table(self):
        listing = self.client.get(self.route).json()
        validate_response(self.client.get(self.route), self.contract(), '/api/people/{person_id}/edits', 'get')
        self.assertEqual(set(listing['workflows']), {'qwen-edit', 'qwen-outfit', 'qwen-outfit-reference'})
        self.assertEqual(set(listing['workflow_inputs']), set(listing['workflows']))
        self.assertEqual(listing['workflow_inputs']['qwen-edit'],
                         {'reference': False, 'modifier': True, 'seed': True, 'kind': 'appearance'})
        self.assertEqual(listing['workflow_inputs']['qwen-outfit'],
                         {'reference': False, 'modifier': True, 'seed': True, 'kind': 'outfit'})
        self.assertEqual(listing['workflow_inputs']['qwen-outfit-reference'],
                         {'reference': True, 'modifier': True, 'seed': True, 'kind': 'outfit'})

    def test_listing_without_a_configured_studio_has_no_built_in_workflows(self):
        client = app_client(self, StudioConnection(), self.library)
        listing = client.get(self.route).json()
        self.assertFalse(listing['enabled'])
        self.assertEqual(listing['workflows'], {})
        self.assertEqual(listing['workflow_inputs'], {})

    def test_documented_422s_are_what_the_server_returns(self):
        document = self.contract()
        cases = (
            ('/api/people', 'get', self.client.get('/api/people', params={'limit': 0})),
            ('/api/people', 'get', self.client.get('/api/people', params={'sort': 'bad'})),
            ('/api/video-frames/{clip_id}', 'delete', self.client.delete('/api/video-frames/not-a-clip', headers=REQUEST_HEADERS)),
            ('/api/people/{person_id}/edits/{job_id}', 'delete',
             self.client.delete(f'{self.route}/not-a-uuid', headers=REQUEST_HEADERS)),
        )
        for path, method, response in cases:
            with self.subTest(path=path, method=method):
                self.assertEqual(response.status_code, 422, response.text)
                validate_response(response, document, path, method)

    def test_import_photos_matches_the_contract_and_skips_duplicates(self):
        document = self.contract()
        path = '/api/people/import-photos'
        files = [('files', ('front.png', PNG, 'image/png'))]
        data = {'name': 'Imported', 'canonical_index': '0'}
        created = self.client.post(path, headers=REQUEST_HEADERS, data=data, files=files)
        self.assertEqual(created.status_code, 201, created.text)
        validate_response(created, document, path, 'post')
        validate_response(self.client.post(path, headers=REQUEST_HEADERS, data=data, files=files), document, path, 'post')
        validate_response(self.client.post(path, data=data, files=files), document, path, 'post')
        validate_response(self.client.post(path, headers=REQUEST_HEADERS, data={'canonical_index': '0'}, files=files),
                          document, path, 'post')
