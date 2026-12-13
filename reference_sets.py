"""Local character-sheet crops and ordered continuity references for Slate."""

import io
import json
import shutil
import time
from contextlib import nullcontext
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from PIL import Image, ImageOps
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from http_guards import person_reader, require_marker
from person_package import REFERENCE_VIEWS as VIEW_NAMES
from person_package import reference_root
from photo_defaults import photo_path
from slate_cast import FilmID, SlateCaster

PAIRS = {'dialogue': ('close-up', 'front'), 'wide': ('front', 'side')}
FORMATS = {'PNG': ('png', 'image/png'), 'JPEG': ('jpg', 'image/jpeg'), 'WEBP': ('webp', 'image/webp')}
MAX_SHEET = 32 * 1024 * 1024
KREA2_CUTS = (325, 575, 770)
KREA2_BOTTOM = 920
PAIR_LABELS = {'dialogue': 'Close-up + Front', 'wide': 'Front + Side'}


class SheetLayout(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    cuts: tuple[int, int, int]
    face_bottom: int = Field(ge=500, le=1000)


class CastSet(BaseModel):
    film_id: FilmID
    mode: Literal['dialogue', 'wide']


def load_reference_set(library, person_id, set_id):
    folder = reference_root(library) / person_id / set_id.hex
    try:
        return folder, json.loads((folder / 'set.json').read_bytes())
    except FileNotFoundError as error:
        raise HTTPException(404, 'Reference set not found.') from error


def reference_pair(library, person_id, set_id, mode):
    folder, info = load_reference_set(library, person_id, set_id)
    return info['name'] + ' · ' + PAIR_LABELS[mode], [folder / f'{key}.png' for key in PAIRS[mode]]


def save_sheet(library, person_id, set_id, layout, original, size):
    target = reference_root(library) / person_id
    if (target / set_id.hex / 'set.json').is_file():
        return load_reference_set(library, person_id, set_id)[1]
    if not size or size > MAX_SHEET:
        raise HTTPException(413, 'Choose a sheet no larger than 32 MiB.')
    try:
        with Image.open(original) as image:
            suffix, _ = FORMATS[image.format]
            if min(image.size) < 160 or image.width * image.height > 24_000_000:
                raise HTTPException(400, 'Use a sheet at least 160 px on each side and no larger than 24 megapixels.')
            sheet = ImageOps.exif_transpose(image)
    except (OSError, KeyError, ValueError, Image.DecompressionBombError) as error:
        raise HTTPException(400, 'Choose a valid PNG, JPEG, or WebP sheet.') from error
    with sheet:
        source_file = f'source.{suffix}'
        target.mkdir(parents=True, exist_ok=True)
        info = {'id': set_id.hex, 'name': layout.name.strip(), 'created': datetime.now(UTC).isoformat(),
                'source_file': source_file, 'cuts': list(layout.cuts), 'face_bottom': layout.face_bottom, 'views': []}
        edges = (0, *(sheet.width * cut // 1000 for cut in layout.cuts), sheet.width)
        mode = 'RGBA' if sheet.has_transparency_data else 'RGB'
        staging_root = reference_root(library) / '.staging'
        staging_root.mkdir(parents=True, exist_ok=True)
        cutoff = time.time() - 3600
        for stale in staging_root.iterdir():
            try:
                expired = stale.stat().st_mtime < cutoff
            except FileNotFoundError:
                continue
            if expired:
                shutil.rmtree(stale, ignore_errors=True)
        with TemporaryDirectory(prefix='split-', dir=staging_root) as staging:
            folder = Path(staging) / 'set'
            folder.mkdir()
            original.seek(0)
            with (folder / source_file).open('wb') as output:
                shutil.copyfileobj(original, output)
            for index, key in enumerate(VIEW_NAMES):
                height = sheet.height * layout.face_bottom // 1000 if key == 'close-up' else sheet.height
                with sheet.crop((edges[index], 0, edges[index + 1], height)) as crop:
                    if crop.mode == mode:
                        crop.save(folder / f'{key}.png')
                    else:
                        with crop.convert(mode) as converted:
                            converted.save(folder / f'{key}.png')
                    info['views'].append({'key': key, 'width': crop.width, 'height': crop.height})
            (folder / 'set.json').write_text(json.dumps(info), encoding='utf-8')
            folder.rename(target / set_id.hex)
        return info


def save_generated_sheet(library, person_id, job_id, data):
    layout = SheetLayout(name=f'Krea2 sheet · {job_id.hex[:6]}', cuts=KREA2_CUTS, face_bottom=KREA2_BOTTOM)
    with io.BytesIO(data) as original:
        return save_sheet(library, person_id, job_id, layout, original, len(data))


def reference_set_routes(library, studio):
    router = APIRouter(prefix='/api/people/{person_id}/reference-sets')
    root = reference_root(library)
    caster = SlateCaster(studio)
    person = person_reader(library)
    marker = [Depends(require_marker('Use the Portrait Studio character page.'))]

    def load(person_id, set_id):
        manifest = person(person_id)
        folder, info = load_reference_set(library, person_id, set_id)
        return manifest, folder, info

    @router.get('')
    def list_sets(person_id: str):
        person(person_id)
        records = [json.loads(path.read_bytes()) for path in (root / person_id).glob('*/set.json')]
        return sorted(records, key=lambda entry: entry['created'], reverse=True)

    def save(manifest, layout, source, upload):
        pid = manifest['id']
        if source:
            if source.startswith('sheet:'):
                try:
                    set_id = UUID(source.removeprefix('sheet:'))
                except ValueError as error:
                    raise HTTPException(400, 'Choose a valid reference set.') from error
                folder, info = load_reference_set(library, pid, set_id)
                path = folder / info['source_file']
            else:
                path = photo_path(library, manifest, source)
            if path is None:
                raise HTTPException(404, 'Selected sheet photo not available.')
            size = path.stat().st_size
            stream = path.open('rb')
        else:
            size = upload.size
            stream = nullcontext(upload.file)
        with stream as original:
            return save_sheet(library, pid, uuid4(), layout, original, size)

    @router.post('', status_code=201, dependencies=marker)
    async def split(person_id: str, request: Request):
        manifest = person(person_id)
        if request.headers.get('content-type', '').split(';', 1)[0].lower() != 'multipart/form-data':
            raise HTTPException(415, 'Use the character sheet form.')
        async with request.form(max_files=1, max_fields=4, max_part_size=8192) as form:
            upload = form.get('file')
            source = form.get('photo')
            if ((source is not None and not isinstance(source, str)) or bool(source) == isinstance(upload, UploadFile)):
                raise HTTPException(400, 'Choose the selected photo or upload one sheet.')
            try:
                layout = SheetLayout(name=form.get('name'), cuts=json.loads(form.get('cuts', '')),
                                     face_bottom=form.get('face_bottom'))
            except (TypeError, ValueError, RecursionError) as error:
                raise HTTPException(400, 'Enter a set name and valid crop boundaries.') from error
            edges = (0, *layout.cuts, 1000)
            if not layout.name.strip() or any(right - left < 70 for left, right in pairwise(edges)):
                raise HTTPException(400, 'Keep the three cut lines in order with space between them.')
            return await run_in_threadpool(save, manifest, layout, source, upload)

    @router.get('/{set_id}/{view}')
    def get_view(person_id: str, set_id: UUID, view: Literal['source', 'close-up', 'front', 'side', 'back']):
        _, folder, info = load(person_id, set_id)
        if view == 'source':
            path = folder / info['source_file']
            mime = next(mime for suffix, mime in FORMATS.values() if path.suffix == '.' + suffix)
            return FileResponse(path, media_type=mime)
        return FileResponse(folder / f'{view}.png', media_type='image/png')

    @router.post('/{set_id}/cast', dependencies=marker)
    def cast(person_id: str, set_id: UUID, form: CastSet):
        manifest = person(person_id)
        _, paths = reference_pair(library, person_id, set_id, form.mode)
        result = caster.send(form.film_id, [(manifest, paths)])
        return {'status': 'cast' if result['added'] else 'already_cast', 'film': result['film']}

    return router
