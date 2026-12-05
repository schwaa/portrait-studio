"""Loopback browser adapter for the portable person-package core."""

import hashlib
import json
import math
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from character_profiles import OPTIONS, Profile, match_profile, read_profile, write_profile
from local_store import write_atomic
from person_package import (
    MANIFEST, REFERENCE_DIR, REFERENCE_FILE, STILL, PackageError, import_person, read_person,
    reference_package_paths, reference_root,
)
from photo_defaults import preferred_photo, set_preferred_photo
from thumbnails import thumbnail_response

MAX_BODY = 64 * 1024 * 1024
MAX_STILLS = 32
IMAGE_TYPES = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp'}


class Description(BaseModel):
    description: str = Field(max_length=4000)


class DefaultPhoto(BaseModel):
    photo: str = Field(min_length=1, max_length=256)


def _save_uploads(library, form, *, creating, deduplicate=False):
    uploads = form.getlist('files')
    if not uploads or not all(isinstance(upload, UploadFile) and upload.filename for upload in uploads):
        raise HTTPException(400, 'Choose stills or a person-package folder.')
    if creating:
        name = form.get('name')
        description = form.get('description', '')
        canonical = form.get('canonical_index')
        if not isinstance(name, str) or not name.strip() or not isinstance(description, str):
            raise HTTPException(400, 'Enter a character name and description.')
        if not isinstance(canonical, str) or canonical not in {str(i) for i in range(len(uploads))}:
            raise HTTPException(400, 'Choose a canonical still.')
        if len(uploads) > MAX_STILLS:
            raise HTTPException(400, f'Choose at most {MAX_STILLS} stills.')
        paths = []
        for i, upload in enumerate(uploads, 1):
            suffix = Path(upload.filename).suffix.lower()
            if suffix not in IMAGE_TYPES:
                raise HTTPException(400, 'Use PNG, JPEG, or WebP stills.')
            paths.append(f'stills/{i:02d}{suffix}')
    else:
        paths = [upload.filename for upload in uploads]
        if len({path.lower() for path in paths}) != len(paths) or any(
            path != MANIFEST and not STILL.fullmatch(path) and not REFERENCE_FILE.fullmatch(path) for path in paths
        ):
            raise HTTPException(400, 'Choose a person package with unique files under stills/ and optional reference-sets/.')

    library.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.person-upload-', dir=library.parent) as temporary:
        source = Path(temporary)
        (source / 'stills').mkdir()
        fingerprints = []
        for path, upload in zip(paths, uploads, strict=True):
            target_path = source / path
            if path.startswith(f'{REFERENCE_DIR}/'):
                target_path.parent.mkdir(parents=True, exist_ok=True)
            with target_path.open('wb') as target:
                if deduplicate:
                    digest = hashlib.sha256()
                    while chunk := upload.file.read(1024 * 1024):
                        digest.update(chunk)
                        target.write(chunk)
                    fingerprints.append(digest.digest())
                else:
                    shutil.copyfileobj(upload.file, target)
        if creating:
            ident = 'batch-' + hashlib.sha256(b''.join(sorted(fingerprints))).hexdigest()[:56] if deduplicate else uuid4().hex
            manifest = {'schema_version': 1, 'id': ident, 'name': name.strip(),
                        'description': description, 'canonical_still': paths[int(canonical)], 'stills': paths}
            (source / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
        try:
            stored = import_person(source, library)
        except PackageError as error:
            cause = error.__cause__
            if isinstance(cause, FileExistsError):
                raise HTTPException(409, 'A character with that ID already exists.') from error
            if isinstance(cause, OSError):
                raise HTTPException(500, 'Could not save to the character library.') from error
            raise HTTPException(400, str(error)) from error
        return read_person(stored.name, library)


def library_routes(library: Path, vision) -> APIRouter:
    router = APIRouter(prefix='/api/people')

    def get_person(person_id):
        try:
            return read_person(person_id, library)
        except PackageError as error:
            raise HTTPException(404, 'Character not available.') from error

    @router.get('')
    def list_people(request: Request, page: int | None = Query(None, ge=1),
                    limit: int = Query(24, ge=1, le=60), sort: Literal['name', 'name-desc'] = 'name'):
        query = request.query_params.get('q', '').strip().casefold()
        filters = {key: request.query_params[key] for key in OPTIONS if request.query_params.get(key)}
        if any(value not in OPTIONS[key] for key, value in filters.items()):
            raise HTTPException(400, 'Unrecognized profile filter.')
        matches = {}
        people = []
        unavailable = 0
        try:
            for entry in library.iterdir():
                if not entry.is_dir():
                    continue
                try:
                    person = read_person(entry.name, library)
                    if query and query not in person['name'].casefold() and query not in person['description'].casefold():
                        continue
                    if filters:
                        matched = match_profile(library, person['id'], filters)
                        if matched is None:
                            continue
                        matches[person['id']] = matched
                    people.append(person)
                except PackageError:
                    unavailable += 1
        except FileNotFoundError:
            pass
        people.sort(key=lambda person: (person['name'].casefold(), person['id']), reverse=sort == 'name-desc')
        total = len(people)
        if page is not None:
            page = min(page, max(1, math.ceil(total / limit)))
            start = (page - 1) * limit
            people = people[start:start + limit]
            matches = {person['id']: matches[person['id']] for person in people if person['id'] in matches}
        defaults = {}
        if page is not None:
            for person in people:
                photo, _ = preferred_photo(library, person)
                if photo != person['canonical_still']:
                    defaults[person['id']] = photo
        return {'people': people, 'unavailable': unavailable, 'matches': matches, 'profile_options': OPTIONS,
                'total': total, 'page': page, 'limit': limit, 'default_photos': defaults}

    @router.get('/{person_id}')
    def get_character(person_id: str):
        person = get_person(person_id)
        return {'person': person, 'profile_options': OPTIONS, 'default_photo': preferred_photo(library, person)[0]}

    @router.put('/{person_id}/default-photo')
    def put_default_photo(person_id: str, form: DefaultPhoto, request: Request):
        if request.headers.get('X-Portrait-Studio') != 'person-package':
            raise HTTPException(403, 'Use the Portrait Studio character page.')
        with vision.metadata_lock:
            if not set_preferred_photo(library, get_person(person_id), form.photo):
                raise HTTPException(400, 'Choose an original or saved look for this character.')
        return {'default_photo': form.photo}

    @router.get('/{person_id}/profile')
    def get_profile(person_id: str):
        get_person(person_id)
        return read_profile(library, person_id)

    @router.put('/{person_id}/profile')
    def put_profile(person_id: str, profile: Profile, request: Request):
        if request.headers.get('X-Portrait-Studio') != 'person-package':
            raise HTTPException(403, 'Use the Portrait Studio character page.')
        changes = profile.model_dump(exclude_unset=True)
        with vision.metadata_lock:
            get_person(person_id)
            vision.manual(person_id, 'original', changes)
            return write_profile(library, person_id, Profile.model_validate(read_profile(library, person_id) | changes))

    @router.put('/{person_id}/description')
    def put_description(person_id: str, form: Description, request: Request):
        if request.headers.get('X-Portrait-Studio') != 'person-package':
            raise HTTPException(403, 'Use the Portrait Studio character page.')
        with vision.metadata_lock:
            person = get_person(person_id)
            vision.manual(person_id, 'original', ['description'])
            description = form.description.strip()
            write_atomic(library / person_id / MANIFEST,
                         json.dumps(person | {'description': description}, ensure_ascii=False).encode(), staging_dir=library)
        return {'description': description}

    def save_and_enqueue(form, creating, deduplicate):
        person = _save_uploads(library, form, creating=creating, deduplicate=deduplicate)
        vision.enqueue_original(person)
        return person

    async def write_person(request, *, creating, deduplicate=False):
        if request.headers.get('X-Portrait-Studio') != 'person-package':
            raise HTTPException(403, 'Use the Portrait Studio page to upload files.')
        if request.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'multipart/form-data':
            raise HTTPException(415, 'Use a multipart upload.')
        async with request.form(max_files=MAX_STILLS + 1 if creating else 1000, max_fields=3, max_part_size=65536) as form:
            return await run_in_threadpool(save_and_enqueue, form, creating, deduplicate)

    @router.post('/create', status_code=201)
    async def create_person(request: Request):
        return await write_person(request, creating=True)

    @router.post('/import', status_code=201)
    async def import_package(request: Request):
        return await write_person(request, creating=False)

    @router.post('/import-photos', status_code=201)
    async def import_photos(request: Request):
        return await write_person(request, creating=True, deduplicate=True)

    def still_path(person_id, filename):
        still = f'stills/{filename}'
        if still not in get_person(person_id)['stills']:
            raise HTTPException(404, 'Still not available.')
        return library / person_id / still

    @router.get('/{person_id}/stills/{filename}')
    def get_still(person_id: str, filename: str):
        path = still_path(person_id, filename)
        return FileResponse(path, media_type=IMAGE_TYPES[path.suffix.lower()])

    @router.get('/{person_id}/stills/{filename}/thumbnail')
    def get_thumbnail(person_id: str, filename: str):
        return thumbnail_response(still_path(person_id, filename))

    @router.get('/{person_id}/download')
    def download_package(person_id: str):
        person = get_person(person_id)
        package = library / person_id
        references = reference_root(library) / person_id
        try:
            reference_paths = reference_package_paths(references)
        except (OSError, PackageError) as error:
            raise HTTPException(409, f'Could not export the character’s reference sets: {error}') from error
        archive = tempfile.TemporaryFile(dir=library.parent)
        try:
            with zipfile.ZipFile(archive, 'w') as output:
                for path in (MANIFEST, *person['stills']):
                    output.write(package / path, arcname=path)
                for path in reference_paths:
                    output.write(references / path, arcname=f'{REFERENCE_DIR}/{path.as_posix()}')
            archive.seek(0)
        except BaseException:
            archive.close()
            raise
        return StreamingResponse(iter(lambda: archive.read(65536), b''), media_type='application/zip',
                                 headers={'Content-Disposition': f'attachment; filename="{person_id}.zip"'},
                                 background=BackgroundTask(archive.close))

    return router
