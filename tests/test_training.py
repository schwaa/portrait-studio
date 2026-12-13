import io
import json
import unittest
import zipfile
from http.server import ThreadingHTTPServer

from PIL import Image

from portrait_studio import StudioConnection
from tests.support import MARKER, QuietHandler, make_client, serving, temp_dir


def png(color):
    output = io.BytesIO()
    Image.new('RGB', (32, 32) if isinstance(color, tuple) else (240, 200), color).save(output, 'PNG')
    return output.getvalue()


class TrainingTests(unittest.TestCase):
    def test_spark_h3_pilot_waits_for_idle_and_collects_its_own_weights(self):
        root = temp_dir(self)
        uploads, datasets, runs = [], [], []
        state = {'busy': True, 'complete': False, 'failed': False}
        header = b'{"weight":{"dtype":"F32","shape":[1],"data_offsets":[0,4]}}'
        weights = len(header).to_bytes(8, 'little') + header + b'\x00\x00\x80\x3f'

        class Studio(QuietHandler):
            def do_POST(self):
                payload = self.rfile.read(int(self.headers['Content-Length']))
                if self.path == '/api/upload':
                    uploads.append(payload)
                    return self.send({'path': f'uploads/{len(uploads)}.png'})
                if self.path == '/api/train/datasets':
                    datasets.append(json.loads(payload))
                    return self.send({'id': 'portrait-dataset', 'items': len(uploads)})
                if self.path == '/api/train/start':
                    runs.append(json.loads(payload))
                    return self.send({'id': 'studio-job', 'kind': 'train', 'status': 'queued',
                                      'params': {'lora': 'character-lora'}, 'estimate': 18900})
                return self.send({}, 404)

            def do_GET(self):
                if self.path == '/api/jobs':
                    active = [{'id': 'other', 'status': 'running'}] if state['busy'] else []
                    return self.send([*active, {'id': 'old', 'status': 'done', 'log': 'x' * (1024**2)}])
                if self.path == '/api/train':
                    return self.send({'ready': True, 'spark': True, 'limits': {'items': 8}, 'runs': []})
                if self.path in ('/api/train/status/studio-job', '/api/train/status/character-lora'):
                    return self.send({'lora': 'character-lora', 'installed': state['complete'],
                                      'job': {'status': 'done' if state['complete'] else 'failed' if state['failed'] else 'running',
                                              'estimate': 18900, 'error': 'Memory is still releasing.' if state['failed'] else None},
                                      'run': {'saved': 300 if state['complete'] else 0, 'done': state['complete']}})
                if self.path == '/files/loras/character-lora.safetensors' and state['complete']:
                    return self.send(weights)
                return self.send({}, 404)

        port = self.enterContext(serving(ThreadingHTTPServer(('127.0.0.1', 0), Studio)))

        def portrait(color):
            output = io.BytesIO()
            Image.new('RGB', (240, 200), color).save(output, 'PNG')
            return output.getvalue()

        with make_client(StudioConnection(f'http://127.0.0.1:{port}', auth='none'), root / 'people') as client:
            created = client.post('/api/people/create', headers=MARKER,
                                  files=[('files', (f'{i}.png', portrait((i * 32, 0, 0)))) for i in range(4)],
                                  data={'name': 'Training fixture', 'canonical_index': 0}).json()
            base = f"/api/people/{created['id']}"
            route = base + '/lora'
            sheet = client.post(base + '/reference-sets', headers=MARKER, files={'file': ('sheet.png', portrait('blue'))},
                                data={'name': 'Training crops', 'cuts': '[325,575,770]', 'face_bottom': '920'}).json()
            crops = [f"sheet:{sheet['id']}:{key}" for key in ('close-up', 'front', 'side', 'back')]
            ids = [*created['stills'], *crops]
            self.assertEqual({photo['id'] for photo in client.get(route).json()['photos']}, set(ids))
            request = {'photos': ids, 'trigger': 'psfixture', 'steps': 300, 'size': 'small'}
            self.assertEqual(client.post(route, headers=MARKER, json=request).status_code, 409)
            self.assertEqual(uploads, [])
            state['busy'] = False
            result = client.post(route, headers=MARKER, json=request)
            self.assertEqual(result.status_code, 202, result.text)
            job = result.json()
            self.assertEqual((job['base_model'], job['trigger']), ('minimax-h3', 'psfixture'))
            self.assertEqual(datasets[0]['items'], [f'uploads/{i}.png' for i in range(1, 9)])
            self.assertEqual(datasets[0]['kind'], 'character')
            self.assertEqual(datasets[0]['trigger'], job['trigger'])
            self.assertEqual(runs[0] | {'name': ''}, {'name': '', 'dataset': 'portrait-dataset', 'steps': 300, 'size': 'small'})
            self.assertEqual(client.post(route, headers=MARKER, json=request).status_code, 409)
            detail = f"{route}/{job['id']}"
            self.assertEqual(client.get(detail).json()['status'], 'running')
            self.assertEqual(client.post(detail + '/collect', headers=MARKER).status_code, 409)
            state['failed'] = True
            self.assertEqual(client.get(detail).json()['status'], 'stopped')
            retry = client.post(detail + '/retry', headers=MARKER)
            self.assertEqual(retry.status_code, 202, retry.text)
            self.assertEqual(retry.json()['id'], job['id'])
            self.assertEqual(len(datasets), 1)
            self.assertEqual(len(uploads), 8)
            self.assertEqual(runs[1]['dataset'], runs[0]['dataset'])
            self.assertNotEqual(runs[1]['name'], runs[0]['name'])
            state['failed'] = False
            state['complete'] = True
            self.assertEqual(client.get(detail).json()['status'], 'completed')
            saved = client.post(detail + '/collect', headers=MARKER)
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(saved.json()['status'], 'saved')
            self.assertEqual(client.get(detail + '/download').content, weights)
            with zipfile.ZipFile(io.BytesIO(client.get(base + '/download').content)) as package:
                self.assertFalse(any(name.endswith('.safetensors') for name in package.namelist()))

    def _unconfirmed_server(self, confirm):
        class Studio(QuietHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                if self.path == '/api/upload':
                    return self.send({'path': 'uploads/1.png'})
                if self.path == '/api/train/datasets':
                    return self.send({'id': 'portrait-dataset'})
                if self.path == '/api/train/start':
                    if not confirm['value']:
                        return self.send({'error': 'lost'}, 500)
                    return self.send({'id': 'studio-job', 'status': 'queued', 'params': {'lora': 'character-lora'}})
                return self.send({}, 404)

            def do_GET(self):
                if self.path == '/api/jobs':
                    return self.send([])
                if self.path == '/api/train':
                    return self.send({'ready': True, 'runs': []})
                return self.send({}, 404)

        return Studio

    def _eight_stills(self, client, name):
        created = client.post('/api/people/create', headers=MARKER,
                              files=[('files', (f'{i}.png', png((i * 20, 0, 0)))) for i in range(8)],
                              data={'name': name, 'canonical_index': 0}).json()
        return created, f"/api/people/{created['id']}/lora"

    def test_unconfirmed_job_can_be_retried(self):
        confirm = {'value': False}
        port = self.enterContext(serving(ThreadingHTTPServer(('127.0.0.1', 0), self._unconfirmed_server(confirm))))
        library = temp_dir(self) / 'people'
        url = f'http://127.0.0.1:{port}'
        with make_client(StudioConnection(url, auth='none'), library) as client:
            created, route = self._eight_stills(client, 'Unconfirmed')
            request = {'photos': created['stills'], 'trigger': 'pslost', 'steps': 300, 'size': 'small'}
            started = client.post(route, headers=MARKER, json=request)
            self.assertEqual(started.status_code, 202, started.text)
            self.assertEqual(started.json()['status'], 'unconfirmed')
            detail = f"{route}/{started.json()['id']}"
            self.assertEqual(client.post(route, headers=MARKER, json=request).status_code, 409)
            confirm['value'] = True
            retried = client.post(detail + '/retry', headers=MARKER)
            self.assertEqual(retried.status_code, 202, retried.text)
            self.assertEqual(retried.json()['status'], 'queued')
            self.assertEqual(retried.json()['id'], started.json()['id'])

    def test_unconfirmed_job_can_be_discarded(self):
        confirm = {'value': False}
        port = self.enterContext(serving(ThreadingHTTPServer(('127.0.0.1', 0), self._unconfirmed_server(confirm))))
        library = temp_dir(self) / 'people'
        url = f'http://127.0.0.1:{port}'
        with make_client(StudioConnection(url, auth='none'), library) as client:
            created, route = self._eight_stills(client, 'Discard me')
            started = client.post(route, headers=MARKER, json={
                'photos': created['stills'], 'trigger': 'psdrop', 'steps': 300, 'size': 'small'})
            self.assertEqual(started.json()['status'], 'unconfirmed')
            detail = f"{route}/{started.json()['id']}"
        with make_client(StudioConnection('http://127.0.0.1:9', auth='none'), library) as other:
            self.assertEqual(other.get(detail).status_code, 200)
            self.assertEqual(other.get(detail).json()['status'], 'unconfirmed')
            discarded = other.post(detail + '/discard', headers=MARKER)
            self.assertEqual(discarded.status_code, 200, discarded.text)
            self.assertEqual(discarded.json()['status'], 'discarded')
            self.assertEqual(other.post(route, headers=MARKER, json={
                'photos': created['stills'], 'trigger': 'psdrop', 'steps': 300, 'size': 'small'}).status_code, 502)
