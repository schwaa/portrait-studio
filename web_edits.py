"""Persist managed edits and approved looks next to the local person library."""

import asyncio
import hashlib
import json
import secrets
import shutil
import tempfile
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.error import HTTPError
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from batch_preparation import batch_routes
from character_profiles import Profile, edit_root
from comfy_edits import ComfyEditor
from local_store import write_atomic
from person_package import PackageError, read_person
from photo_defaults import forget_preferred_look, preferred_photo
from reference_sets import save_generated_sheet
from slate_cast import casting_routes
from studio_edits import IMAGE_TYPES, LABEL, MODEL, TRANSPORT_ERRORS, StudioEditError
from thumbnails import thumbnail_response
from video_frames import video_frame_routes
from workflow_settings import preset_records, read_endpoint

SPECIAL_WORKFLOWS = {'sheet': 'Generate Krea2 sheet', 'upscale': 'Upscale photo'}


def collect_in_background(job):
    return job.get('auto_add') or job.get('look_kind') == 'upscale'


ACTIVE = {'queued', 'running'}
REFERENCE_WORKFLOW = 'qwen-outfit-reference'
REFERENCE_PROMPT = (
    'Replace only the outfit of the person in image 1 with the clothing shown in image 2. '
    'Match the clothing design, color, and pattern from image 2. '
    'Preserve the person, face, hair, pose, framing, lighting, and background of image 1. '
    'Do not copy any person or background from image 2.'
)
MAX_OUTFIT_BYTES = 16 * 1024 * 1024
WORKFLOWS = {
    'qwen-edit': 'Qwen · Appearance edit',
    'qwen-outfit': 'Qwen · Outfit swap (text)',
    REFERENCE_WORKFLOW: 'Qwen · Outfit swap (reference image)',
}


class EditInput(BaseModel):
    id: UUID
    still: str
    prompt: str = Field(default='', max_length=4000)
    workflow: str = 'qwen-edit'
    modifier: str = Field(default='', max_length=1000)
    auto_add: bool = False


class GenerateSheet(BaseModel):
    id: UUID
    workflow: str = Field(max_length=120)


class UpscalePhoto(GenerateSheet):
    still: str


class LookInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    profile: Profile | None = None


class GalleryPhoto(BaseModel):
    model_config = ConfigDict(extra='forbid')
    person_id: str
    photo: str


class GalleryReference(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: UUID
    still: str
    modifier: str = Field(default='', max_length=1000)
    auto_add: bool = False
    workflow: str = REFERENCE_WORKFLOW
    gallery: GalleryPhoto


def outfit_suffix(image):
    if image.startswith(bytes.fromhex('89504e470d0a1a0a')):
        return '.png'
    if image.startswith(bytes.fromhex('ffd8ff')):
        return '.jpg'
    if image.startswith(b'RIFF') and image[8:12] == b'WEBP':
        return '.webp'
    raise HTTPException(400, 'Choose a PNG, JPEG, or WebP outfit image.')


def edit_routes(library, editor, vision):
    root = edit_root(library)
    origin = hashlib.sha256(editor.config.url.encode()).hexdigest()
    lock = vision.metadata_lock
    pending = set()

    async def collect_pending():
        while True:
            await run_in_threadpool(collect)
            await asyncio.sleep(2)

    @asynccontextmanager
    async def lifespan(_app):
        for record in root.glob('*/*/job.json'):
            job = read(record.parent)
            if collect_in_background(job) and job['status'] in ACTIVE:
                pending.add((record.parent.parent.name, UUID(record.parent.name)))
        task = asyncio.create_task(collect_pending())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def collect():
        with lock:
            jobs = tuple(pending)
        for person_id, job_id in jobs:
            try:
                job = refresh(person_id, job_id)
            except (HTTPException, OSError):
                # The job record may temporarily be unavailable; retain it for the next poll.
                continue
            if job['status'] not in ACTIVE:
                with lock:
                    pending.discard((person_id, job_id))

    router = APIRouter(prefix='/api/people/{person_id}/edits', lifespan=lifespan)

    def person(person_id):
        try:
            return read_person(person_id, library)
        except PackageError as error:
            raise HTTPException(404, 'Character not available.') from error

    def require_marker(request):
        if request.headers.get('X-Portrait-Studio') != 'person-package':
            raise HTTPException(403, 'Use the Portrait Studio page to change edits.')

    def read(folder):
        try:
            return json.loads((folder / 'job.json').read_bytes())
        except FileNotFoundError as error:
            raise HTTPException(404, 'Edit not found.') from error

    def update(folder, job, **fields):
        job = job | fields
        write_atomic(folder / 'job.json', json.dumps(job).encode())
        return job

    def public(job):
        result = {key: value for key, value in job.items() if key not in {'origin', 'output', 'reference_digest'}}
        result['saved'] = bool(job.get('name'))
        if result['status'] == 'submitting':
            result.update(status='unknown', error='Submission has not been confirmed. Do not retry it as a new render.')
        return result

    def registered_workflows():
        return {f'comfy:{preset["revision"]}': preset for preset in preset_records(library)}

    def choose_comfy():
        return ComfyEditor(read_endpoint(library), editor.opener)

    def provider_origin(comfy):
        return hashlib.sha256(comfy.endpoint.encode()).hexdigest() if comfy else origin

    @router.get('')
    def list_edits(person_id: str):
        person(person_id)
        entries = sorted((root / person_id).glob('*/job.json'), key=lambda path: path.stat().st_mtime_ns, reverse=True)
        workflows = WORKFLOWS.copy() if editor.config.url else {}
        inputs = {}
        special = {kind: {} for kind in SPECIAL_WORKFLOWS}
        if read_endpoint(library):
            for key, preset in registered_workflows().items():
                if preset['kind'] in special:
                    special[preset['kind']][key] = preset['name']
                    continue
                bindings = preset['bindings']
                workflows[key] = preset['name'] + ' · ComfyUI'
                inputs[key] = {'reference': bool(bindings.get('outfit')), 'modifier': bool(bindings.get('prompt')),
                               'seed': bool(bindings.get('seed')), 'kind': preset['kind']}
        return {'enabled': bool(workflows), 'model': LABEL, 'workflows': workflows, 'workflow_inputs': inputs,
                **{f'{kind}_workflows': options for kind, options in special.items()},
                'jobs': [public(read(entry.parent)) for entry in entries]}

    @router.post('', status_code=202)
    def submit(person_id: str, edit: EditInput, request: Request):
        require_marker(request)
        if edit.workflow == REFERENCE_WORKFLOW:
            raise HTTPException(400, 'Attach an outfit reference image for this workflow.')
        return submit_edit(person_id, edit)

    @router.post('/generate-sheet', status_code=202)
    def generate_sheet(person_id: str, sheet: GenerateSheet, request: Request):
        require_marker(request)
        manifest = person(person_id)
        photo, _ = preferred_photo(library, manifest)
        return submit_edit(person_id, EditInput(id=sheet.id, still=photo, workflow=sheet.workflow, auto_add=True),
                           purpose='sheet')

    @router.post('/upscale', status_code=202)
    def upscale(person_id: str, photo: UpscalePhoto, request: Request):
        require_marker(request)
        return submit_edit(person_id, EditInput(id=photo.id, still=photo.still, workflow=photo.workflow),
                           purpose='upscale')


    @router.post('/reference', status_code=202)
    async def submit_reference(person_id: str, request: Request):
        require_marker(request)
        if request.headers.get('content-type', '').split(';', 1)[0].lower() == 'application/json':
            try:
                body = GalleryReference.model_validate_json(await request.body())
            except ValidationError as error:
                raise HTTPException(400, 'Choose one outfit photo from the gallery.') from error
            edit = EditInput(**body.model_dump(exclude={'gallery'}), prompt=REFERENCE_PROMPT)
            return await run_in_threadpool(submit_gallery, person_id, edit, body.gallery)
        if request.headers.get('content-type', '').split(';', 1)[0].lower() != 'multipart/form-data':
            raise HTTPException(415, 'Send the outfit image as a multipart upload.')
        async with request.form(max_files=1, max_fields=5, max_part_size=4096) as form:
            upload = form.get('outfit')
            if not isinstance(upload, UploadFile):
                raise HTTPException(400, 'Choose an outfit reference image.')
            if upload.size is not None and upload.size > MAX_OUTFIT_BYTES:
                raise HTTPException(413, 'Outfit reference images are limited to 16 MiB.')
            image = await upload.read(MAX_OUTFIT_BYTES + 1)
            if len(image) > MAX_OUTFIT_BYTES:
                raise HTTPException(413, 'Outfit reference images are limited to 16 MiB.')
            suffix = outfit_suffix(image)
            try:
                edit = EditInput(id=form.get('id'), still=form.get('still'), modifier=form.get('modifier', ''),
                                 auto_add=form.get('auto_add', False),
                                 workflow=form.get('workflow', REFERENCE_WORKFLOW), prompt=REFERENCE_PROMPT)
            except ValidationError as error:
                raise HTTPException(400, 'Choose a source still and use a modifier of at most 1,000 characters.') from error
        return await run_in_threadpool(submit_edit, person_id, edit, (suffix, image))

    def submit_gallery(person_id, edit, gallery):
        source = resolve_photo(gallery.person_id, gallery.photo)
        with source.open('rb') as image_file:
            image = image_file.read(MAX_OUTFIT_BYTES + 1)
        if len(image) > MAX_OUTFIT_BYTES:
            raise HTTPException(413, 'Outfit reference images are limited to 16 MiB.')
        return submit_edit(person_id, edit, (outfit_suffix(image), image))

    def resolve_photo(person_id, still):
        manifest = person(person_id)
        if still in manifest['stills']:
            return library / person_id / still
        if still.startswith('look:'):
            try:
                look_id = UUID(still.removeprefix('look:')).hex
            except ValueError as error:
                raise HTTPException(400, 'Choose a saved look.') from error
            look_folder = root / person_id / look_id
            look = read(look_folder)
            if look['status'] != 'done' or not look.get('name'):
                raise HTTPException(400, 'Choose a saved look.')
            return look_folder / look['output']
        raise HTTPException(400, 'Choose a reference still.')

    def submit_edit(person_id, edit, reference=None, *, expected_endpoint=None, purpose=None):
        preset = registered_workflows().get(edit.workflow) if edit.workflow.startswith('comfy:') else None
        if not preset and edit.workflow not in WORKFLOWS:
            raise HTTPException(400, 'Choose an available workflow.')
        kind = preset['kind'] if preset else None
        if purpose is not None and kind != purpose:
            raise HTTPException(400, f'Choose a workflow for {SPECIAL_WORKFLOWS[purpose]}.')
        if purpose is None and kind in SPECIAL_WORKFLOWS:
            raise HTTPException(400, f'Use {SPECIAL_WORKFLOWS[kind]} for this workflow.')
        comfy = choose_comfy() if preset else None
        if expected_endpoint is not None and (comfy is None or comfy.endpoint != expected_endpoint):
            raise HTTPException(409, 'The ComfyUI endpoint changed after this batch was queued.')
        bindings = preset['bindings'] if preset else {}
        needs_reference = bool(bindings.get('outfit')) if preset else edit.workflow == REFERENCE_WORKFLOW
        if needs_reference != (reference is not None):
            raise HTTPException(400, 'This workflow requires an outfit photo.' if needs_reference
                                else 'This workflow does not use an outfit photo.')
        if preset and edit.modifier.strip() and not bindings.get('prompt'):
            raise HTTPException(400, 'This workflow does not expose a prompt modifier.')
        if not preset and not edit.prompt.strip():
            raise HTTPException(400, 'Enter an edit instruction or outfit description.')
        source = resolve_photo(person_id, edit.still)
        folder = root / person_id / edit.id.hex
        prompt = edit.prompt.strip()
        if edit.workflow == 'qwen-outfit':
            outfit = prompt.rstrip('.')
            prompt = f'Replace only the outfit with: {outfit}. Preserve the same person, pose, framing, and background.'
        if modifier := edit.modifier.strip():
            prompt += '\n' + modifier
        if preset:
            prompt = edit.modifier.strip()
        reference_digest = hashlib.sha256(reference[1]).hexdigest() if reference else None
        with lock:
            try:
                folder.mkdir(parents=True)
            except FileExistsError:
                job = read(folder)
                if (job['still'] != edit.still or job['prompt'] != prompt
                        or job.get('workflow', 'qwen-edit') != edit.workflow
                        or job.get('auto_add', False) != edit.auto_add
                        or job.get('reference_digest') != reference_digest):
                    raise HTTPException(409, 'This request ID already belongs to another edit.') from None
                return public(job)
            job = update(folder, {}, id=edit.id.hex, still=edit.still, prompt=prompt,
                         seed=secrets.randbits(48) if not preset or bindings.get('seed') else None,
                         backend='comfyui' if preset else 'imagination-studio',
                         model=preset['name'] if preset else MODEL,
                         origin=provider_origin(comfy), status='submitting', workflow=edit.workflow,
                         auto_add=edit.auto_add, output_node=bindings.get('output'), look_kind=preset['kind'] if preset else None,
                         **({'reference_digest': reference_digest} if reference else {}))
        try:
            if comfy:
                graph = comfy.prepare(source, reference, preset, prompt, job['seed'])
            else:
                uploaded, references = editor.prepare(source, reference)
        except TRANSPORT_ERRORS as error:
            detail = str(error) if isinstance(error, StudioEditError) else 'Could not upload the selected photos to the renderer.'
            return public(update(folder, job, status='failed', error=detail))

        def finish_submission(**fields):
            with lock:
                latest = read(folder)
                if latest['status'] == 'submitting':
                    latest = update(folder, latest, **fields)
                if collect_in_background(latest) and latest['status'] in ACTIVE:
                    pending.add((person_id, edit.id))
                return public(latest)
        try:
            upstream_id = (comfy.submit(graph, edit.id.hex) if comfy
                           else editor.submit(uploaded, references, prompt, job['seed'], edit.id.hex))
        except HTTPError as error:
            if 400 <= error.code < 500:
                renderer = 'ComfyUI' if comfy else 'Studio'
                detail = f'{renderer} rejected the edit (HTTP {error.code}).'
                if comfy:
                    try:
                        with error:
                            rejection = json.loads(error.read(65536))
                        if isinstance(rejection, dict):
                            message = rejection.get('error')
                            if isinstance(message, dict) and message.get('message'):
                                detail += ' ' + str(message['message'])[:500]
                    except (ValueError, OSError):
                        pass
                return finish_submission(status='failed', error=detail)
            return finish_submission(status='unknown', error='The renderer did not confirm submission. Check its queue before trying again.')
        except TRANSPORT_ERRORS:
            return finish_submission(status='unknown', error='The renderer did not confirm submission. Check its queue before trying again.')
        return finish_submission(status='queued', upstream_id=upstream_id)

    @router.get('/{job_id}')
    def poll(person_id: str, job_id: UUID):
        person(person_id)
        stored = read(root / person_id / job_id.hex)
        if collect_in_background(stored) and stored['status'] in ACTIVE:
            return public(stored)
        return refresh(person_id, job_id)

    def refresh(person_id, job_id):
        folder = root / person_id / job_id.hex
        with lock:
            job = read(folder)
            if job['status'] not in ACTIVE and job['status'] not in {'unknown', 'submitting'}:
                return public(job)
            comfy = choose_comfy() if job['backend'] == 'comfyui' else None
            if job['origin'] != provider_origin(comfy):
                return public(job) | {'poll_error': 'Restore the original renderer endpoint to check this edit.'}
            try:
                if job['status'] not in ACTIVE:
                    upstream_id = (comfy or editor).find_job(job['id'])
                    if upstream_id is None:
                        return public(job) | {'poll_error': 'No matching renderer job is visible yet.'}
                    job = update(folder, job, status='queued', upstream_id=upstream_id, error=None)
                    if collect_in_background(job):
                        pending.add((person_id, job_id))
                upstream = comfy.job(job['upstream_id'], job['output_node']) if comfy else editor.job(job['upstream_id'])
                status = upstream.get('status')
                if status == 'done':
                    outputs = upstream.get('outputs')
                    result = None
                    if isinstance(outputs, list):
                        if comfy:
                            result = comfy.output(outputs)
                        else:
                            image = next((path for path in outputs if isinstance(path, str)
                                          and Path(path).suffix.lower() in IMAGE_TYPES), None)
                            result = editor.output(image) if image else None
                    if result is None:
                        return public(update(folder, job, status='failed', error='The renderer finished without an image from the selected output.'))
                    suffix, data = result
                    if job.get('look_kind') == 'sheet':
                        try:
                            reference_set = save_generated_sheet(library, person_id, job_id, data)
                        except HTTPException as error:
                            return public(update(folder, job, status='failed', error=str(error.detail)))
                        return public(update(folder, job, status='done', reference_set=reference_set['id']))
                    filename = 'look' + suffix
                    write_atomic(folder / filename, data)
                    fields = {}
                    if job.get('auto_add'):
                        appearance = job['workflow'] == 'qwen-edit' or job.get('look_kind') == 'appearance'
                        label = 'Appearance edit' if appearance else 'Outfit swap'
                        fields = {'name': f'{label} · {job_id.hex[:6]}', 'profile': Profile().model_dump()}
                    job = update(folder, job, status='done', output=filename, **fields)
                    if fields:
                        vision.enqueue_look(person_id, job_id.hex)
                elif status in {'failed', 'error', 'cancelled', 'canceled'}:
                    job = update(folder, job, status='failed', error=str(upstream.get('error') or status)[:1000])
                elif status in ACTIVE and status != job['status']:
                    job = update(folder, job, status=status)
                elif status not in ACTIVE:
                    return public(job) | {'poll_error': 'Studio returned an unrecognized job status.'}
            except TRANSPORT_ERRORS:
                return public(job) | {'poll_error': 'Could not check or retrieve the renderer output. Try again shortly.'}
            return public(job)

    def completed(person_id, job_id):
        person(person_id)
        folder = root / person_id / job_id.hex
        job = read(folder)
        if job.get('reference_set'):
            raise HTTPException(409, 'Open the completed sheet under Reference sets.')
        if job['status'] != 'done':
            raise HTTPException(409, 'The edit is not ready.')
        return folder, job

    @router.get('/{job_id}/preview')
    def preview(person_id: str, job_id: UUID):
        folder, job = completed(person_id, job_id)
        path = folder / job['output']
        return FileResponse(path, media_type=IMAGE_TYPES[path.suffix])

    @router.get('/{job_id}/thumbnail')
    def thumbnail(person_id: str, job_id: UUID):
        folder, job = completed(person_id, job_id)
        if not job.get('name'):
            raise HTTPException(404, 'Look not available.')
        return thumbnail_response(folder / job['output'])

    @router.post('/{job_id}/save')
    def save(person_id: str, job_id: UUID, look: LookInput, request: Request):
        require_marker(request)
        if not look.name.strip():
            raise HTTPException(400, 'Enter a look name.')
        with lock:
            folder, job = completed(person_id, job_id)
            if not job.get('name'):
                profile = (look.profile or Profile()).model_dump()
                job = update(folder, job, name=look.name.strip(), profile=profile)
                if look.profile is not None:
                    vision.manual(person_id, job_id.hex, look.profile.model_fields_set)
                vision.enqueue_look(person_id, job_id.hex)
            return public(job)

    def save_video_frame(person_id, name, image):
        ident = uuid4().hex
        folder = root / person_id / ident
        job = {'id': ident, 'status': 'done', 'name': name, 'output': 'look.png',
               'workflow': 'video-frame', 'profile': Profile().model_dump()}
        with lock:
            folder.mkdir(parents=True, exist_ok=False)
            try:
                write_atomic(folder / 'look.png', image)
                update(folder, job)
            except OSError:
                shutil.rmtree(folder, ignore_errors=True)
                raise
            vision.enqueue_look(person_id, ident)
        return public(job)

    @router.put('/{job_id}/profile')
    def update_look_profile(person_id: str, job_id: UUID, profile: Profile, request: Request):
        require_marker(request)
        with lock:
            folder, job = completed(person_id, job_id)
            if not job.get('name'):
                raise HTTPException(409, 'Save the edit as a look first.')
            changes = profile.model_dump(exclude_unset=True)
            vision.manual(person_id, job_id.hex, changes)
            return public(update(folder, job, profile=(job.get('profile') or Profile().model_dump()) | changes))

    @router.delete('/{job_id}', status_code=204, response_class=Response)
    def delete_render(person_id: str, job_id: UUID, request: Request):
        require_marker(request)
        with lock:
            folder, job = completed(person_id, job_id)
            if not job.get('name'):
                raise HTTPException(409, 'Only a saved alternate can be deleted here.')
            try:
                shutil.rmtree(folder)
            except OSError as error:
                raise HTTPException(500, 'Could not delete the local render.') from error
            vision.remove_look(person_id, job_id.hex)
            forget_preferred_look(library, person_id, job_id.hex)
        return Response(status_code=204)


    @router.get('/{job_id}/download')
    def download(person_id: str, job_id: UUID):
        folder, job = completed(person_id, job_id)
        if not job.get('name'):
            raise HTTPException(409, 'Save the edit as a look before downloading it.')
        still = 'stills/' + job['output']
        manifest = person(person_id) | {'canonical_still': still, 'stills': [still]}
        archive = tempfile.TemporaryFile(dir=folder)
        try:
            with zipfile.ZipFile(archive, 'w') as output:
                output.writestr('person.json', json.dumps(manifest, ensure_ascii=False))
                output.write(folder / job['output'], arcname=still)
            archive.seek(0)
        except BaseException:
            archive.close()
            raise
        return StreamingResponse(iter(lambda: archive.read(65536), b''), media_type='application/zip',
                                 headers={'Content-Disposition': f'attachment; filename="{person_id}-{job_id.hex[:8]}.zip"'},
                                 background=BackgroundTask(archive.close))

    routes = APIRouter()
    routes.include_router(router)
    routes.include_router(casting_routes(person, resolve_photo, editor))
    routes.include_router(video_frame_routes(library, person, require_marker, save_video_frame))

    def batch_submit(person_id, ident, still, workflow, modifier, expected_endpoint, *, sheet):
        return submit_edit(person_id, EditInput(id=UUID(ident), still=still, workflow=workflow,
                                                modifier=modifier, auto_add=True), expected_endpoint=expected_endpoint,
                           purpose='sheet' if sheet else None)

    def batch_progress(person_id, ident):
        try:
            return public(read(root / person_id / ident))
        except HTTPException as error:
            if error.status_code != 404:
                raise
            return None

    routes.include_router(batch_routes(library, person, registered_workflows, batch_submit, batch_progress))
    return routes
