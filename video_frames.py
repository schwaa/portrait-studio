"""Temporary video uploads for extracting a character alternate."""
import json
import shutil
import subprocess
import time
from decimal import Decimal, InvalidOperation
from threading import Lock
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from http_guards import require_marker
from local_store import sibling_root, write_atomic

MAX_CLIP = 64 * 1024 * 1024
MAX_DURATION_MS = 120_000
SESSION_TTL = 3600
MAX_SESSIONS = 16
MARKER = require_marker('Use the Portrait Studio page to change edits.')


class FrameInput(BaseModel):
    at: int | None = Field(default=None, ge=0, le=MAX_DURATION_MS)
    name: str = Field(min_length=1, max_length=100)


def run(args):
    try:
        return subprocess.run(args, capture_output=True, check=True, timeout=20).stdout
    except FileNotFoundError as error:
        raise HTTPException(503, 'Video import requires FFmpeg and FFprobe on the Portrait Studio server.') from error
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise HTTPException(400, 'Could not read a frame from this clip. Try an MP4, MOV, or WebM video.') from error


def inspect(path):
    with path.open('rb') as stream:
        head = stream.read(12)
    if head[4:8] == b'ftyp':
        container = 'mov'
    elif head.startswith(b'\x1a\x45\xdf\xa3'):
        container = 'matroska'
    else:
        raise HTTPException(400, 'Choose an MP4, MOV, or WebM video.')
    try:
        probe = json.loads(run(['ffprobe', '-v', 'error', '-protocol_whitelist', 'file', '-f', container,
                                '-select_streams', 'V:0', '-show_entries',
                                'stream=width,height:format=duration,start_time', '-of', 'json', str(path)]))
        stream = probe['streams'][0]
        duration = round(Decimal(probe['format']['duration']) * 1000)
        start = Decimal(probe['format'].get('start_time', '0'))
        if not 0 < duration <= MAX_DURATION_MS or not 0 < stream['width'] * stream['height'] <= 4096 * 2160:
            raise HTTPException(400, 'Choose a clip up to 2 minutes and no larger than 4K.')
        timestamps = run(['ffprobe', '-v', 'error', '-protocol_whitelist', 'file', '-f', container,
                          '-select_streams', 'V:0', '-show_entries', 'packet=pts_time', '-of', 'default=nw=1:nk=1', str(path)])
        last = max(Decimal(value.decode()) for value in timestamps.splitlines() if value not in {b'N/A', b''})
        last_ms = max(0, int((last - start) * 1000))
        if last_ms > MAX_DURATION_MS:
            raise ValueError('invalid timestamp')
    except (KeyError, IndexError, ValueError, OverflowError, InvalidOperation) as error:
        raise HTTPException(400, 'The clip does not contain a readable video track with timestamps.') from error
    return {'duration_ms': duration, 'last_ms': last_ms, 'container': container}


def extract(path, info, at):
    when = info['last_ms'] if at is None else at
    if when > info['last_ms']:
        raise HTTPException(400, 'Choose a time within the clip.')
    image = run(['ffmpeg', '-nostdin', '-v', 'error', '-protocol_whitelist', 'file', '-ss',
                 f'{when // 1000}.{when % 1000:03}', '-f', info['container'], '-threads', '2', '-i', str(path),
                 '-map', '0:V:0', '-frames:v', '1', '-c:v', 'png', '-threads', '1', '-f', 'image2pipe', 'pipe:1'])
    if not image:
        raise HTTPException(400, 'There is no frame at that point in the clip.')
    return image


def video_frame_routes(library, person, save_alternate):
    root = sibling_root(library, 'video-uploads')
    routes = APIRouter()
    sessions = Lock()
    character = '/api/people/{person_id}/video-frames'
    creation = '/api/video-frames'

    def reserve():
        with sessions:
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            active = 0
            for folder in list(root.iterdir()):
                try:
                    expired = time.time() - folder.stat().st_mtime >= SESSION_TTL
                except FileNotFoundError:
                    continue
                if expired:
                    shutil.rmtree(folder, ignore_errors=True)
                else:
                    active += 1
            if active >= MAX_SESSIONS:
                raise HTTPException(429, 'Too many clips are open. Close another video import and try again.')
            clip_id = uuid4().hex
            folder = root / clip_id
            folder.mkdir(mode=0o700)
            return clip_id, folder

    def session(person_id, clip_id):
        if person_id is not None:
            person(person_id)
        folder = root / clip_id.hex
        try:
            info = json.loads((folder / 'session.json').read_bytes())
            if info['person'] == person_id and time.time() - folder.stat().st_mtime < SESSION_TTL:
                return folder, info
        except (OSError, ValueError, KeyError, TypeError):
            pass
        raise HTTPException(404, 'This upload is no longer available. Choose the clip again.')

    @routes.post(creation, status_code=201, dependencies=[Depends(MARKER)])
    @routes.post(character, status_code=201, dependencies=[Depends(MARKER)])
    async def upload(request: Request):
        person_id = request.path_params.get('person_id')
        if person_id is not None:
            await run_in_threadpool(person, person_id)
        if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
            raise HTTPException(503, 'Video import requires FFmpeg and FFprobe on the Portrait Studio server.')
        clip_id, folder = await run_in_threadpool(reserve)
        size = 0
        try:
            path = folder / 'clip'
            with path.open('wb') as destination:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_CLIP:
                        raise HTTPException(413, 'Choose a clip no larger than 64 MiB.')
                    await run_in_threadpool(destination.write, chunk)
            info = await run_in_threadpool(inspect, path)
            payload = json.dumps(info | {'person': person_id}).encode()
            await run_in_threadpool(write_atomic, folder / 'session.json', payload)
            return {'id': clip_id, 'duration_ms': info['duration_ms'], 'last_ms': info['last_ms']}
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    @routes.get(creation + '/{clip_id}/preview')
    @routes.get(character + '/{clip_id}/preview')
    def preview(request: Request, clip_id: UUID, at: Annotated[int | None, Query(ge=0, le=MAX_DURATION_MS)] = None):
        folder, info = session(request.path_params.get('person_id'), clip_id)
        return Response(extract(folder / 'clip', info, at), media_type='image/png')

    @routes.post(character + '/{clip_id}/save', status_code=201, dependencies=[Depends(MARKER)])
    def save(person_id: str, clip_id: UUID, frame: FrameInput):
        name = frame.name.strip()
        if not name:
            raise HTTPException(400, 'Enter a name for the alternate.')
        folder, info = session(person_id, clip_id)
        image = extract(folder / 'clip', info, frame.at)
        result = save_alternate(person_id, name, image)
        shutil.rmtree(folder, ignore_errors=True)
        return result

    @routes.delete(creation + '/{clip_id}', status_code=204, dependencies=[Depends(MARKER)])
    @routes.delete(character + '/{clip_id}', status_code=204, dependencies=[Depends(MARKER)])
    def discard(clip_id: UUID, request: Request):
        folder, _ = session(request.path_params.get('person_id'), clip_id)
        shutil.rmtree(folder, ignore_errors=True)
        return Response(status_code=204)

    return routes
