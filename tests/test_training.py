import io
import json
import tempfile
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from portrait_studio import StudioConnection, create_app
from test_connection import serving

MARKER = {'X-Portrait-Studio': 'person-package'}


class TrainingTests(unittest.TestCase):
    def test_spark_h3_pilot_waits_for_idle_and_collects_its_own_weights(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        uploads, datasets, runs = [], [], []
        busy, complete, failed = True, False, False
        header = b'{"weight":{"dtype":"F32","shape":[1],"data_offsets":[0,4]}}'
        weights = len(header).to_bytes(8, 'little') + header + b'\x00\x00\x80\x3f'

        class Studio(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def send(self, value, status=200):
                data = value if isinstance(value, bytes) else json.dumps(value).encode()
                self.send_response(status)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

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
                    active = [{'id': 'other', 'status': 'running'}] if busy else []
                    return self.send([*active, {'id': 'old', 'status': 'done', 'log': 'x' * (1024**2)}])
                if self.path == '/api/train':
                    return self.send({'ready': True, 'spark': True, 'limits': {'items': 8}, 'runs': []})
                if self.path in ('/api/train/status/studio-job', '/api/train/status/character-lora'):
                    return self.send({'lora': 'character-lora', 'installed': complete,
                                      'job': {'status': 'done' if complete else 'failed' if failed else 'running',
                                              'estimate': 18900, 'error': 'Memory is still releasing.' if failed else None},
                                      'run': {'saved': 300 if complete else 0, 'done': complete}})
                if self.path == '/files/loras/character-lora.safetensors' and complete:
                    return self.send(weights)
                return self.send({}, 404)

        port = self.enterContext(serving(ThreadingHTTPServer(('127.0.0.1', 0), Studio)))
        def png(color):
            output = io.BytesIO()
            Image.new('RGB', (240, 200), color).save(output, 'PNG')
            return output.getvalue()

        with TestClient(create_app(StudioConnection(f'http://127.0.0.1:{port}', auth='none'), root / 'people'),
                        base_url='http://localhost') as client:
            created = client.post('/api/people/create', headers=MARKER,
                                  files=[('files', (f'{i}.png', png((i * 32, 0, 0)))) for i in range(4)],
                                  data={'name': 'Training fixture', 'canonical_index': 0}).json()
            base = f"/api/people/{created['id']}"
            route = base + '/lora'
            sheet = client.post(base + '/reference-sets', headers=MARKER, files={'file': ('sheet.png', png('blue'))},
                                data={'name': 'Training crops', 'cuts': '[325,575,770]', 'face_bottom': '920'}).json()
            crops = [f"sheet:{sheet['id']}:{key}" for key in ('close-up', 'front', 'side', 'back')]
            ids = [*created['stills'], *crops]
            self.assertEqual({photo['id'] for photo in client.get(route).json()['photos']}, set(ids))
            request = {'photos': ids, 'trigger': 'psfixture', 'steps': 300, 'size': 'small'}
            self.assertEqual(client.post(route, headers=MARKER, json=request).status_code, 409)
            self.assertEqual(uploads, [])
            busy = False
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
            failed = True
            self.assertEqual(client.get(detail).json()['status'], 'stopped')
            retry = client.post(detail + '/retry', headers=MARKER)
            self.assertEqual(retry.status_code, 202, retry.text)
            self.assertEqual(retry.json()['id'], job['id'])
            self.assertEqual(len(datasets), 1)
            self.assertEqual(len(uploads), 8)
            self.assertEqual(runs[1]['dataset'], runs[0]['dataset'])
            self.assertNotEqual(runs[1]['name'], runs[0]['name'])
            failed = False
            complete = True
            self.assertEqual(client.get(detail).json()['status'], 'completed')
            saved = client.post(detail + '/collect', headers=MARKER)
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(saved.json()['status'], 'saved')
            self.assertEqual(client.get(detail + '/download').content, weights)
            with zipfile.ZipFile(io.BytesIO(client.get(base + '/download').content)) as package:
                self.assertFalse(any(name.endswith('.safetensors') for name in package.namelist()))
