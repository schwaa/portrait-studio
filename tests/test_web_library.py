import io
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from person_package import export_person, import_person
from portrait_studio import StudioConnection, create_app

HEADERS = {'X-Portrait-Studio': 'person-package'}
FRONT = b'front-data'
SIDE = b'side-data'


class WebLibraryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.library = self.root / 'people'
        self.client = self.new_client()

    def new_client(self):
        return self.enterContext(TestClient(create_app(StudioConnection(), self.library), base_url='http://localhost'))

    def create(self, headers=HEADERS):
        return self.client.post('/api/people/create', headers=headers, data={
            'name': 'Mára', 'description': 'Recurring character', 'canonical_index': '1',
        }, files=[('files', ('z-front.png', FRONT)), ('files', ('a-side.jpg', SIDE))])

    def package_files(self, still='stills/front.png'):
        manifest = dict(schema_version=1, id='person-mara', name='Mára', description='',
                        canonical_still=still, stills=[still])
        return [('files', ('person.json', json.dumps(manifest))), ('files', (still, FRONT))]

    def test_create_persists_and_download_is_cli_compatible(self):
        created = self.create()
        self.assertEqual(created.status_code, 201, created.text)
        person = created.json()
        front, side = person['stills']
        self.assertEqual(person['canonical_still'], side)
        reloaded = self.new_client()
        self.assertEqual(reloaded.get('/api/people').json()['people'], [person])
        url = f"/api/people/{person['id']}"
        for path, content, mime in [(front, FRONT, 'image/png'), (side, SIDE, 'image/jpeg')]:
            image = reloaded.get(f'{url}/{path}')
            self.assertEqual(image.content, content)
            self.assertEqual(image.headers['content-type'], mime)
        self.assertEqual(reloaded.get(f'{url}/stills/unlisted.png').status_code, 404)
        result = reloaded.get(f'{url}/download')
        self.assertEqual(result.status_code, 200)
        unpacked = self.root / 'unpacked'
        with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
            self.assertEqual(set(archive.namelist()), {'person.json', front, side})
            archive.extractall(unpacked)
        stored = import_person(unpacked, self.root / 'other-library')
        self.assertEqual(json.loads((stored / 'person.json').read_text()), person)
        (unpacked / front).write_bytes(b'changed download')
        self.assertEqual((self.library / person['id'] / front).read_bytes(), FRONT)
        self.assertEqual((stored / front).read_bytes(), FRONT)

    def test_adjusted_reference_set_round_trips_through_browser_and_cli(self):
        created = self.create()
        created.raise_for_status()
        person = created.json()
        base = f"/api/people/{person['id']}"
        source = io.BytesIO()
        Image.new('RGB', (400, 240), 'orange').save(source, 'PNG')
        crop = self.client.post(base + '/reference-sets', headers=HEADERS,
                                data={'name': 'Adjusted Krea2', 'cuts': '[345,575,770]', 'face_bottom': '910'},
                                files={'file': ('sheet.png', source.getvalue())})
        self.assertEqual(crop.status_code, 201, crop.text)
        set_id = crop.json()['id']
        download = self.client.get(base + '/download')
        download.raise_for_status()
        with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
            prefix = f'reference-sets/{set_id}/'
            self.assertEqual({name.removeprefix(prefix) for name in archive.namelist() if name.startswith(prefix)},
                             {'set.json', 'source.png', 'close-up.png', 'front.png', 'side.png', 'back.png'})
            archive.extractall(self.root / 'unpacked-set')
        incoming = self.root / 'cli-library'
        import_person(self.root / 'unpacked-set', incoming)
        exported = export_person(person['id'], incoming, self.root / 'cli-export')
        files = [('files', (path.relative_to(exported).as_posix(), path.read_bytes()))
                 for path in exported.rglob('*') if path.is_file()]
        unsafe = [(field, (name, json.dumps(crop.json() | {'source_file': '../../person.json'})) if name == prefix + 'set.json'
                   else (name, data)) for field, (name, data) in files]
        with TestClient(create_app(StudioConnection(), self.root / 'clean'), base_url='http://localhost') as clean:
            for invalid in ([entry for entry in files if entry[1][0] != prefix + 'side.png'],
                            files + [('files', (prefix + 'weights.safetensors', b'extra'))], unsafe):
                response = clean.post('/api/people/import', headers=HEADERS, files=invalid)
                self.assertEqual(response.status_code, 400, response.text)
                self.assertEqual(clean.get('/api/people').json()['total'], 0)
            imported = clean.post('/api/people/import', headers=HEADERS, files=files)
            self.assertEqual(imported.status_code, 201, imported.text)
            self.assertEqual(imported.json(), person)
            self.assertEqual(clean.get(base + '/reference-sets').json(), [crop.json()])
            self.assertEqual(clean.get(f"{base}/{person['canonical_still']}").content, SIDE)
            for key in ('source', 'close-up', 'front', 'side', 'back'):
                url = f'{base}/reference-sets/{set_id}/{key}'
                self.assertEqual(clean.get(url).content, self.client.get(url).content)

    def test_folder_import_rejects_duplicate_without_overwrite(self):
        route = '/api/people/import'
        result = self.client.post(route, headers=HEADERS, files=self.package_files())
        self.assertEqual(result.status_code, 201, result.text)
        manifest, (field, (filename, _)) = self.package_files()
        duplicate = self.client.post(route, headers=HEADERS, files=[manifest, (field, (filename, b'changed'))])
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual((self.library / 'person-mara/stills/front.png').read_bytes(), FRONT)

    def test_invalid_folder_leaves_no_entry(self):
        for files in (self.package_files('stills/../escape.png'), self.package_files() + [('files', ('weights.safetensors', b'no'))]):
            with self.subTest(files=files):
                response = self.client.post('/api/people/import', headers=HEADERS, files=files)
                self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(self.client.get('/api/people').json()['people'], [])
        self.assertFalse((self.root / 'escape.png').exists())

    def test_write_requires_marker_and_rejects_oversize(self):
        self.assertEqual(self.create(headers={}).status_code, 403)
        self.assertEqual(self.client.post('/api/people/import', headers={
            **HEADERS, 'Content-Length': str(64 * 1024 * 1024 + 1),
        }).status_code, 413)
        self.assertEqual(self.client.get('/api/people', headers={'Host': 'foreign.example'}).status_code, 403)
        self.assertEqual(self.client.get('/api/people').json()['people'], [])

    def test_only_explicit_lan_host_is_allowed(self):
        lan = '192.168.42.10'
        self.assertEqual(self.client.get('/', headers={'Host': f'{lan}:8091'}).status_code, 403)
        with TestClient(create_app(StudioConnection(), self.library, bind_host=lan)) as client:
            self.assertEqual(client.get('/', headers={'Host': f'{lan}:8091'}).status_code, 200)
            self.assertEqual(client.get('/api/people', headers={'Host': '192.168.42.11:8091'}).status_code, 403)

    def test_cli_rejects_wildcard_and_public_bind_addresses(self):
        entrypoint = Path(__file__).resolve().parents[1] / 'portrait_studio.py'
        for host in ('0.0.0.0', '8.8.8.8'):
            with self.subTest(host=host):
                result = subprocess.run([sys.executable, entrypoint, '--host', host],
                                        capture_output=True, text=True, timeout=4, check=False)
                self.assertEqual(result.returncode, 2)
                self.assertIn('private IPv4', result.stderr)

    def test_paged_search_has_stable_order_and_counts_all_matches(self):
        for i in range(53):
            person_id = f'actor-{i:03}'
            folder = self.library / person_id
            (folder / 'stills').mkdir(parents=True)
            (folder / 'stills/front.png').write_bytes(FRONT)
            (folder / 'person.json').write_text(json.dumps({
                'schema_version': 1, 'id': person_id, 'name': f'Recurring actor {i // 2:03}',
                'description': 'Detective', 'canonical_still': 'stills/front.png', 'stills': ['stills/front.png'],
            }))
        first = self.client.get('/api/people?q=detective&page=1&limit=24').json()
        second = self.client.get('/api/people?q=detective&page=2&limit=24').json()
        last = self.client.get('/api/people?q=detective&page=99&limit=24').json()
        self.assertEqual(first['total'], 53)
        self.assertEqual([len(x['people']) for x in (first, second, last)], [24, 24, 5])
        self.assertEqual(last['page'], 3)
        self.assertEqual([p['id'] for page in (first, second, last) for p in page['people']],
                         [f'actor-{i:03}' for i in range(53)])
        reverse = self.client.get('/api/people?page=1&limit=12&sort=name-desc').json()
        self.assertEqual(reverse['people'][0]['id'], 'actor-052')
        self.assertEqual(len(reverse['people']), 12)
        self.assertEqual(self.client.get('/api/people/actor-052').json()['person']['id'], 'actor-052')

    def test_filtered_page_contains_matches_only_for_visible_cards(self):
        for name in ('Alpha', 'Beta'):
            result = self.client.post('/api/people/create', headers=HEADERS,
                                      data={'name': name, 'canonical_index': '0'},
                                      files={'files': ('front.png', FRONT)})
            result.raise_for_status()
            pid = result.json()['id']
            self.client.put(f'/api/people/{pid}/profile', headers=HEADERS, json={'eye_color': 'blue'}).raise_for_status()
        result = self.client.get('/api/people?eye_color=blue&page=2&limit=1').json()
        self.assertEqual(result['total'], 2)
        self.assertEqual([person['name'] for person in result['people']], ['Beta'])
        self.assertEqual(set(result['matches']), {result['people'][0]['id']})

    def test_thumbnail_is_bounded_and_does_not_replace_original(self):
        image = io.BytesIO()
        Image.new('RGB', (832, 1216), '#967c87').save(image, 'PNG')
        original = image.getvalue()
        created = self.client.post('/api/people/create', headers=HEADERS,
                                   data={'name': 'Thumbnail', 'canonical_index': '0'},
                                   files={'files': ('front.png', original)})
        created.raise_for_status()
        url = f"/api/people/{created.json()['id']}/stills/01.png"
        result = self.client.get(url + '/thumbnail')
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.headers['content-type'], 'image/webp')
        with Image.open(io.BytesIO(result.content)) as scaled:
            self.assertEqual(scaled.height, 450)
            self.assertLessEqual(scaled.width, 360)
        self.assertEqual(self.client.get(url).content, original)
        self.assertEqual(self.client.get(url.replace('01.png', 'missing.png') + '/thumbnail').status_code, 404)
