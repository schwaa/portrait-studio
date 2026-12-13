import io
import os
import shutil
import subprocess
import time
import unittest

from PIL import Image

import video_frames
from portrait_studio import StudioConnection
from tests.support import MARKER, app_client, temp_dir


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg is required for video frame tests')
class VideoFrameTests(unittest.TestCase):
    def setUp(self):
        root = temp_dir(self)
        self.client = app_client(self, StudioConnection(), root / 'people')
        original = io.BytesIO()
        Image.new('RGB', (64, 64), 'green').save(original, 'PNG')
        self.original = original.getvalue()
        created = self.client.post('/api/people/create', headers=MARKER,
                                   data={'name': 'Frame fixture', 'canonical_index': '0'},
                                   files={'files': ('front.png', self.original)}).json()
        self.person = f"/api/people/{created['id']}"
        self.route = self.person + '/video-frames'
        self.video = root / 'clip.mp4'
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', 'color=red:s=64x64:r=5:d=0.6',
                        '-f', 'lavfi', '-i', 'color=blue:s=64x64:r=5:d=0.6', '-filter_complex',
                        '[0:v][1:v]concat=n=2:v=1:a=0', '-c:v', 'libx264', '-threads', '1', '-pix_fmt', 'yuv420p',
                        str(self.video)], check=True, timeout=8)

    def upload(self, content=None, headers=MARKER):
        return self.client.post(self.route, headers=headers | {'Content-Type': 'video/mp4'},
                                content=self.video.read_bytes() if content is None else content)

    def test_last_frame_preview_and_saving_a_different_frame(self):
        upload = self.upload()
        self.assertEqual(upload.status_code, 201, upload.text)
        session = upload.json()
        self.assertEqual(session['duration_ms'], 1200)
        url = f"{self.route}/{session['id']}"
        last = self.client.get(url + '/preview')
        first = self.client.get(url + '/preview?at=0')
        for result, channel in [(last, 2), (first, 0)]:
            self.assertEqual(result.status_code, 200, result.text if not result.is_success else '')
            with Image.open(io.BytesIO(result.content)) as im:
                pixel = im.convert('RGB').getpixel((3, 3))
                self.assertEqual(im.size, (64, 64))
                self.assertGreater(pixel[channel], 220)
        saved = self.client.post(url + '/save', headers=MARKER, json={'at': 0, 'name': 'Opening pose'})
        self.assertEqual(saved.status_code, 201, saved.text)
        job = saved.json()
        look = self.client.get(f"{self.person}/edits/{job['id']}/preview")
        self.assertEqual(look.content, first.content)
        self.assertEqual(self.client.get(self.person).json()['default_photo'], 'stills/01.png')
        self.assertEqual(self.client.get(self.person + '/stills/01.png').content, self.original)
        self.assertEqual(self.client.get(url + '/preview').status_code, 404)

    def test_invalid_clip_and_discard_do_not_create_alternates(self):
        self.assertEqual(self.upload(b'not a clip').status_code, 400)
        self.assertEqual(self.upload(headers={}).status_code, 403)
        upload = self.upload()
        url = f"{self.route}/{upload.json()['id']}"
        self.assertEqual(self.client.get(url + '/preview?at=3000').status_code, 400)
        self.assertEqual(self.client.delete(url, headers=MARKER).status_code, 204)
        self.assertEqual(self.client.get(url + '/preview').status_code, 404)
        self.assertEqual(self.client.get(self.person + '/edits').json()['jobs'], [])

    def test_video_can_supply_the_first_portrait_without_a_character(self):
        route = '/api/video-frames'
        self.assertEqual(self.client.post(route, content=self.video.read_bytes()).status_code, 403)
        upload = self.client.post(route, headers=MARKER, content=self.video.read_bytes())
        self.assertEqual(upload.status_code, 201, upload.text)
        clip = upload.json()['id']
        self.assertEqual(self.client.get(f'{self.route}/{clip}/preview').status_code, 404)
        self.assertEqual(self.client.get('/api/people').json()['total'], 1)
        frame = self.client.get(f'{route}/{clip}/preview?at=0')
        self.assertEqual(frame.status_code, 200)
        created = self.client.post('/api/people/create', headers=MARKER,
                                   data={'name': 'Starting from video', 'canonical_index': '0'},
                                   files={'files': ('video-frame.png', frame.content, 'image/png')})
        self.assertEqual(created.status_code, 201, created.text)
        character = created.json()
        self.assertEqual(character['canonical_still'], 'stills/01.png')
        base = f"/api/people/{character['id']}"
        self.assertEqual(self.client.get(base).json()['default_photo'], 'stills/01.png')
        self.assertEqual(self.client.get(base + '/stills/01.png').content, frame.content)
        self.assertEqual(self.client.delete(f'{route}/{clip}', headers=MARKER).status_code, 204)

    def test_oversize_expired_and_too_many_sessions_are_rejected(self):
        self.assertEqual(self.upload(b'x' * (video_frames.MAX_CLIP + 1)).status_code, 413)
        upload = self.upload()
        self.assertEqual(upload.status_code, 201, upload.text)
        clip = upload.json()['id']
        found = list(self.video.parent.glob('*-video-uploads'))
        self.assertEqual(len(found), 1)
        (found[0] / clip / 'session.json').write_text('{')
        self.assertEqual(self.client.get(f'{self.route}/{clip}/preview').status_code, 404)
        fresh = self.upload()
        self.assertEqual(fresh.status_code, 201, fresh.text)
        fresh_folder = found[0] / fresh.json()['id']
        os.utime(fresh_folder, (time.time() - video_frames.SESSION_TTL - 5,) * 2)
        self.assertEqual(self.client.get(f"{self.route}/{fresh.json()['id']}/preview").status_code, 404)
        for index in range(video_frames.MAX_SESSIONS):
            (found[0] / f'{index:032x}').mkdir()
        self.assertEqual(self.upload().status_code, 429)
