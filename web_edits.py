"""Persist managed edits and approved looks next to the local person library."""

import asyncio
import hashlib
import http.client
import json
import logging
import secrets
import shutil
import tempfile
import zipfile
from contextlib import asynccontextmanager
from urllib.error import HTTPError, URLError
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from batch_preparation import batch_routes
from character_profiles import Profile, edit_root
from comfy_edits import ComfyEditor
from http_guards import person_reader, require_marker
from local_store import metadata_lock, write_atomic
from looks import saved_look
from media import IMAGE_TYPES
from photo_defaults import forget_preferred_look, photo_path, preferred_photo
from provider_http import TRANSPORT_ERRORS, StudioEditError
from reference_sets import save_generated_sheet
from slate_cast import casting_routes
from studio_edits import LABEL, MODEL
from thumbnails import thumbnail_response
from video_frames import video_frame_routes
from workflow_settings import preset_records, read_endpoint

LOG = logging.getLogger(__name__)
EDIT_MARKER = require_marker('Use the Portrait Studio page to change edits.')
POLL_ERROR = 'Could not check or retrieve the renderer output. Try again shortly.'
LOCAL_SAVE = 'Could not save the image on this computer.'
NO_IMAGE = 'The renderer finished without an image from the selected output.'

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


# What list_edits tells clients about each built-in workflow, so no client needs its own key table.
# Built-ins always accept a modifier, and the server mints a fresh seed for every job.
BUILTIN_INPUTS = {
    'qwen-edit': {'reference': False, 'modifier': True, 'seed': True, 'kind': 'appearance'},
    'qwen-outfit': {'reference': False, 'modifier': True, 'seed': True, 'kind': 'outfit'},
    REFERENCE_WORKFLOW: {'reference': True, 'modifier': True, 'seed': True, 'kind': 'outfit'},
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


class EditService:
    def __init__(self, library, editor, vision):
        self.library = library
        self.editor = editor
        self.vision = vision
        self.root = edit_root(library)
        self.lock = metadata_lock
        self.pending = set()
        self.person = person_reader(library)
        self.router = self._routes()

    async def collect_pending(self):
        while True:
            await run_in_threadpool(self.collect)
            await asyncio.sleep(2)

    def scan_pending(self):
        for record in self.root.glob('*/*/job.json'):
            try:
                job = self.read(record.parent)
                if collect_in_background(job) and job['status'] in ACTIVE:
                    self.pending.add((record.parent.parent.name, UUID(record.parent.name)))
            except Exception:
                LOG.exception('Skipping unreadable edit job %s', record)

    def collect(self):
        with self.lock:
            jobs = tuple(self.pending)
        for person_id, job_id in jobs:
            try:
                job = self.refresh(person_id, job_id)
            except HTTPException as error:
                if error.status_code == 404:
                    with self.lock:
                        self.pending.discard((person_id, job_id))
                    continue
                LOG.exception('Could not collect edit %s/%s', person_id, job_id)
                continue
            except Exception:
                LOG.exception('Could not collect edit %s/%s', person_id, job_id)
                continue
            if job['status'] not in ACTIVE:
                with self.lock:
                    self.pending.discard((person_id, job_id))

    def read(self, folder):
        try:
            return json.loads((folder / 'job.json').read_bytes())
        except FileNotFoundError as error:
            raise HTTPException(404, 'Edit not found.') from error

    def update(self, folder, job, **fields):
        job = job | fields
        write_atomic(folder / 'job.json', json.dumps(job).encode())
        return job

    def public(self, job):
        result = {key: value for key, value in job.items() if key not in {'origin', 'output', 'reference_digest'}}
        result['saved'] = bool(job.get('name'))
        if result['status'] == 'submitting':
            result.update(status='unknown', error='Submission has not been confirmed. Do not retry it as a new render.')
        return result

    def registered_workflows(self):
        return {f'comfy:{preset["revision"]}': preset for preset in preset_records(self.library)}

    def provider_for(self, *, preset=None, expected_endpoint=None):
        if preset is not None:
            editor = ComfyEditor(read_endpoint(self.library), self.editor.opener)
            if expected_endpoint is not None and editor.endpoint != expected_endpoint:
                raise HTTPException(409, 'The ComfyUI endpoint changed after this batch was queued.')
            return editor.provider(preset)
        if expected_endpoint is not None:
            raise HTTPException(409, 'The ComfyUI endpoint changed after this batch was queued.')
        return self.editor.provider()

    def provider_for_job(self, job):
        if job.get('backend') == 'comfyui':
            editor = ComfyEditor(read_endpoint(self.library), self.editor.opener)
            return editor.provider(output_node=job.get('output_node'))
        return self.editor.provider()

    def resolve_photo(self, person_id, still):
        manifest = self.person(person_id)
        path = photo_path(self.library, manifest, still)
        if path is None:
            raise HTTPException(400, 'Choose a saved look.' if str(still).startswith('look:') else 'Choose a reference still.')
        return path

    def submit_edit(self, person_id, edit, reference=None, *, expected_endpoint=None, purpose=None):
        preset = self.registered_workflows().get(edit.workflow) if edit.workflow.startswith('comfy:') else None
        if not preset and edit.workflow not in WORKFLOWS:
            raise HTTPException(400, 'Choose an available workflow.')
        kind = preset['kind'] if preset else None
        if purpose is not None and kind != purpose:
            raise HTTPException(400, f'Choose a workflow for {SPECIAL_WORKFLOWS[purpose]}.')
        if purpose is None and kind in SPECIAL_WORKFLOWS:
            raise HTTPException(400, f'Use {SPECIAL_WORKFLOWS[kind]} for this workflow.')
        provider = self.provider_for(preset=preset, expected_endpoint=expected_endpoint)
        bindings = preset['bindings'] if preset else {}
        needs_reference = bool(bindings.get('outfit')) if preset else edit.workflow == REFERENCE_WORKFLOW
        if needs_reference != (reference is not None):
            raise HTTPException(400, 'This workflow requires an outfit photo.' if needs_reference
                                else 'This workflow does not use an outfit photo.')
        if preset and edit.modifier.strip() and not bindings.get('prompt'):
            raise HTTPException(400, 'This workflow does not expose a prompt modifier.')
        if not preset and not edit.prompt.strip():
            raise HTTPException(400, 'Enter an edit instruction or outfit description.')
        source = self.resolve_photo(person_id, edit.still)
        folder = self.root / person_id / edit.id.hex
        prompt = edit.prompt.strip()
        if edit.workflow == 'qwen-outfit':
            outfit = prompt.rstrip('.')
            prompt = f'Replace only the outfit with: {outfit}. Preserve the same person, pose, framing, and background.'
        if modifier := edit.modifier.strip():
            prompt += '\n' + modifier
        if preset:
            prompt = edit.modifier.strip()
        reference_digest = hashlib.sha256(reference[1]).hexdigest() if reference else None
        with self.lock:
            try:
                folder.mkdir(parents=True)
            except FileExistsError:
                try:
                    job = self.read(folder)
                except HTTPException as error:
                    if error.status_code != 404:
                        raise
                    shutil.rmtree(folder, ignore_errors=True)
                    folder.mkdir(parents=True)
                    job = None
                else:
                    if (job['still'] != edit.still or job['prompt'] != prompt
                            or job.get('workflow', 'qwen-edit') != edit.workflow
                            or job.get('auto_add', False) != edit.auto_add
                            or job.get('reference_digest') != reference_digest):
                        raise HTTPException(409, 'This request ID already belongs to another edit.') from None
                    return self.public(job)
            try:
                job = self.update(folder, {}, id=edit.id.hex, still=edit.still, prompt=prompt,
                                  seed=secrets.randbits(48) if not preset or bindings.get('seed') else None,
                                  backend='comfyui' if preset else 'imagination-studio',
                                  model=preset['name'] if preset else MODEL,
                                  origin=provider.origin, status='submitting', workflow=edit.workflow,
                                  auto_add=edit.auto_add, output_node=bindings.get('output'),
                                  look_kind=preset['kind'] if preset else None,
                                  **({'reference_digest': reference_digest} if reference else {}))
            except OSError:
                shutil.rmtree(folder, ignore_errors=True)
                raise

        def fail_submitting(detail):
            with self.lock:
                latest = self.read(folder)
                if latest['status'] == 'submitting':
                    latest = self.update(folder, latest, status='failed', error=detail)
                return self.public(latest)

        try:
            prepared = provider.prepare(source, reference, prompt, job['seed'])
        except TRANSPORT_ERRORS as error:
            detail = str(error) if isinstance(error, StudioEditError) else 'Could not upload the selected photos to the renderer.'
            return fail_submitting(detail)

        def finish_submission(**fields):
            with self.lock:
                latest = self.read(folder)
                if latest['status'] == 'submitting':
                    latest = self.update(folder, latest, **fields)
                if collect_in_background(latest) and latest['status'] in ACTIVE:
                    self.pending.add((person_id, edit.id))
                return self.public(latest)

        try:
            upstream_id = provider.submit(prepared, prompt, job['seed'], edit.id.hex)
        except HTTPError as error:
            try:
                if 400 <= error.code < 500:
                    return finish_submission(status='failed', error=provider.submit_error(error))
                return finish_submission(status='unknown', error='The renderer did not confirm submission. Check its queue before trying again.')
            finally:
                error.close()
        except TRANSPORT_ERRORS:
            return finish_submission(status='unknown', error='The renderer did not confirm submission. Check its queue before trying again.')
        return finish_submission(status='queued', upstream_id=upstream_id)

    def refresh(self, person_id, job_id):
        folder = self.root / person_id / job_id.hex
        with self.lock:
            job = self.read(folder)
            if job['status'] not in ACTIVE and job['status'] not in {'unknown', 'submitting'}:
                return self.public(job)
            observed = job['status']
        provider = self.provider_for_job(job)
        if provider.origin != job['origin']:
            return self.public(job) | {'poll_error': 'Restore the original renderer endpoint to check this edit.'}

        def commit(**fields):
            nonlocal job, observed
            with self.lock:
                latest = self.read(folder)
                if latest['status'] != observed:
                    return self.public(latest), False
                job = self.update(folder, latest, **fields)
                observed = job['status']
                if collect_in_background(job) and job['status'] in ACTIVE:
                    self.pending.add((person_id, job_id))
                return self.public(job), True

        try:
            if observed not in ACTIVE:
                found = provider.find_job(job['id'])
                if found is None:
                    return self.public(job) | {'poll_error': 'No matching renderer job is visible yet.'}
                view, committed = commit(status='queued', upstream_id=found, error=None)
                if not committed:
                    return view
            upstream = provider.job(job['upstream_id'])
            status = upstream.get('status') if isinstance(upstream, dict) else None
            if status == 'done':
                return self._finish_output(person_id, job_id, folder, job, observed, provider, upstream)
            if status in {'failed', 'error', 'cancelled', 'canceled'}:
                view, _ = commit(status='failed', error=str(upstream.get('error') or status)[:1000])
                return view
            if status in ACTIVE and status != observed:
                view, _ = commit(status=status)
                return view
            if status not in ACTIVE:
                return self.public(job) | {'poll_error': 'Studio returned an unrecognized job status.'}
            return self.public(job)
        except StudioEditError as error:
            view, _ = commit(status='failed', error=str(error))
            return view
        except HTTPError as error:
            try:
                if error.code >= 500:
                    return self.public(job) | {'poll_error': POLL_ERROR}
                message = ('The renderer no longer has this job.' if error.code == 404
                           else f'The renderer rejected the status check (HTTP {error.code}).')
                view, _ = commit(status='failed', error=message)
                return view
            finally:
                error.close()
        except (URLError, TimeoutError, ConnectionError, http.client.HTTPException, OSError):
            return self.public(job) | {'poll_error': POLL_ERROR}

    def _finish_output(self, person_id, job_id, folder, job, observed, provider, upstream):
        result = provider.fetch(upstream.get('outputs'))
        if result is None:
            return self._commit_observed(folder, observed, status='failed', error=NO_IMAGE)
        suffix, data = result
        if job.get('look_kind') == 'sheet':
            try:
                reference_set = save_generated_sheet(self.library, person_id, job_id, data)
            except HTTPException as error:
                return self._commit_observed(folder, observed, status='failed', error=str(error.detail))
            except OSError:
                return self._fail_local(folder, job, observed)
            return self._commit_observed(folder, observed, status='done', reference_set=reference_set['id'])
        filename = 'look' + suffix
        try:
            write_atomic(folder / filename, data)
        except OSError:
            return self._fail_local(folder, job, observed)
        fields = {}
        if job.get('auto_add'):
            appearance = job['workflow'] == 'qwen-edit' or job.get('look_kind') == 'appearance'
            label = 'Appearance edit' if appearance else 'Outfit swap'
            fields = {'name': f'{label} · {job_id.hex[:6]}', 'profile': Profile().model_dump()}
        with self.lock:
            latest = self.read(folder)
            if latest['status'] != observed:
                return self.public(latest)
            saved = self.update(folder, latest, status='done', output=filename, **fields)
            if fields:
                self.vision.enqueue_look(person_id, job_id.hex)
            return self.public(saved)

    def _commit_observed(self, folder, observed, **fields):
        with self.lock:
            latest = self.read(folder)
            if latest['status'] != observed:
                return self.public(latest)
            return self.public(self.update(folder, latest, **fields))

    def _fail_local(self, folder, job, observed):
        try:
            return self._commit_observed(folder, observed, status='failed', error=LOCAL_SAVE)
        except OSError:
            return self.public(job | {'status': 'failed', 'error': LOCAL_SAVE})

    def completed(self, person_id, job_id):
        self.person(person_id)
        folder = self.root / person_id / job_id.hex
        job = self.read(folder)
        if job.get('reference_set'):
            raise HTTPException(409, 'Open the completed sheet under Reference sets.')
        if job['status'] != 'done':
            raise HTTPException(409, 'The edit is not ready.')
        return folder, job

    def save_video_frame(self, person_id, name, image):
        ident = uuid4().hex
        folder = self.root / person_id / ident
        job = {'id': ident, 'status': 'done', 'name': name, 'output': 'look.png',
               'workflow': 'video-frame', 'profile': Profile().model_dump()}
        with self.lock:
            folder.mkdir(parents=True, exist_ok=False)
            try:
                write_atomic(folder / 'look.png', image)
                self.update(folder, job)
            except OSError:
                shutil.rmtree(folder, ignore_errors=True)
                raise
            self.vision.enqueue_look(person_id, ident)
        return self.public(job)

    def batch_submit(self, person_id, ident, still, workflow, modifier, expected_endpoint, *, sheet):
        return self.submit_edit(person_id, EditInput(id=UUID(ident), still=still, workflow=workflow,
                                                     modifier=modifier, auto_add=True),
                                expected_endpoint=expected_endpoint, purpose='sheet' if sheet else None)

    def batch_progress(self, person_id, ident):
        try:
            stored = self.read(self.root / person_id / ident)
        except HTTPException as error:
            if error.status_code != 404:
                raise
            return None
        if stored['status'] in {'unknown', 'submitting'}:
            return self.refresh(person_id, UUID(ident))
        return self.public(stored)

    def _routes(self):
        service = self
        router = APIRouter(prefix='/api/people/{person_id}/edits', lifespan=self._lifespan())

        @router.get('')
        def list_edits(person_id: str):
            service.person(person_id)
            entries = sorted((service.root / person_id).glob('*/job.json'), key=lambda path: path.stat().st_mtime_ns, reverse=True)
            workflows = WORKFLOWS.copy() if service.editor.config.url else {}
            inputs = {key: dict(BUILTIN_INPUTS[key]) for key in workflows}
            special = {kind: {} for kind in SPECIAL_WORKFLOWS}
            if read_endpoint(service.library):
                for key, preset in service.registered_workflows().items():
                    if preset['kind'] in special:
                        special[preset['kind']][key] = preset['name']
                        continue
                    bindings = preset['bindings']
                    workflows[key] = preset['name'] + ' · ComfyUI'
                    inputs[key] = {'reference': bool(bindings.get('outfit')), 'modifier': bool(bindings.get('prompt')),
                                   'seed': bool(bindings.get('seed')), 'kind': preset['kind']}
            return {'enabled': bool(workflows), 'model': LABEL, 'workflows': workflows, 'workflow_inputs': inputs,
                    **{f'{kind}_workflows': options for kind, options in special.items()},
                    'jobs': [service.public(service.read(entry.parent)) for entry in entries]}

        @router.post('', status_code=202, dependencies=[Depends(EDIT_MARKER)])
        def submit(person_id: str, edit: EditInput):
            if edit.workflow == REFERENCE_WORKFLOW:
                raise HTTPException(400, 'Attach an outfit reference image for this workflow.')
            return service.submit_edit(person_id, edit)

        @router.post('/generate-sheet', status_code=202, dependencies=[Depends(EDIT_MARKER)])
        def generate_sheet(person_id: str, sheet: GenerateSheet):
            manifest = service.person(person_id)
            photo, _ = preferred_photo(service.library, manifest)
            return service.submit_edit(person_id, EditInput(id=sheet.id, still=photo, workflow=sheet.workflow, auto_add=True),
                                       purpose='sheet')

        @router.post('/upscale', status_code=202, dependencies=[Depends(EDIT_MARKER)])
        def upscale(person_id: str, photo: UpscalePhoto):
            return service.submit_edit(person_id, EditInput(id=photo.id, still=photo.still, workflow=photo.workflow),
                                       purpose='upscale')

        @router.post('/reference', status_code=202)
        async def submit_reference(person_id: str, request: Request):
            EDIT_MARKER(request)
            if request.headers.get('content-type', '').split(';', 1)[0].lower() == 'application/json':
                try:
                    body = GalleryReference.model_validate_json(await request.body())
                except ValidationError as error:
                    raise HTTPException(400, 'Choose one outfit photo from the gallery.') from error
                edit = EditInput(**body.model_dump(exclude={'gallery'}), prompt=REFERENCE_PROMPT)
                return await run_in_threadpool(service.submit_gallery, person_id, edit, body.gallery)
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
            return await run_in_threadpool(service.submit_edit, person_id, edit, (suffix, image))

        @router.get('/{job_id}')
        def poll(person_id: str, job_id: UUID):
            service.person(person_id)
            stored = service.read(service.root / person_id / job_id.hex)
            if collect_in_background(stored) and stored['status'] in ACTIVE:
                return service.public(stored)
            return service.refresh(person_id, job_id)

        @router.get('/{job_id}/preview')
        def preview(person_id: str, job_id: UUID):
            folder, job = service.completed(person_id, job_id)
            path = folder / job['output']
            return FileResponse(path, media_type=IMAGE_TYPES[path.suffix])

        @router.get('/{job_id}/thumbnail')
        def thumbnail(person_id: str, job_id: UUID):
            folder, job = service.completed(person_id, job_id)
            if not saved_look(job):
                raise HTTPException(404, 'Look not available.')
            return thumbnail_response(folder / job['output'])

        @router.post('/{job_id}/save', dependencies=[Depends(EDIT_MARKER)])
        def save(person_id: str, job_id: UUID, look: LookInput):
            if not look.name.strip():
                raise HTTPException(400, 'Enter a look name.')
            with service.lock:
                folder, job = service.completed(person_id, job_id)
                if not saved_look(job):
                    profile = (look.profile or Profile()).model_dump()
                    job = service.update(folder, job, name=look.name.strip(), profile=profile)
                    if look.profile is not None:
                        service.vision.manual(person_id, job_id.hex, look.profile.model_fields_set)
                    service.vision.enqueue_look(person_id, job_id.hex)
                return service.public(job)

        @router.put('/{job_id}/profile', dependencies=[Depends(EDIT_MARKER)])
        def update_look_profile(person_id: str, job_id: UUID, profile: Profile):
            with service.lock:
                folder, job = service.completed(person_id, job_id)
                if not saved_look(job):
                    raise HTTPException(409, 'Save the edit as a look first.')
                changes = profile.model_dump(exclude_unset=True)
                service.vision.manual(person_id, job_id.hex, changes)
                return service.public(service.update(folder, job, profile=(job.get('profile') or Profile().model_dump()) | changes))

        @router.delete('/{job_id}', status_code=204, response_class=Response, dependencies=[Depends(EDIT_MARKER)])
        def delete_render(person_id: str, job_id: UUID):
            with service.lock:
                folder, job = service.completed(person_id, job_id)
                if not saved_look(job):
                    raise HTTPException(409, 'Only a saved alternate can be deleted here.')
                try:
                    shutil.rmtree(folder)
                except OSError as error:
                    raise HTTPException(500, 'Could not delete the local render.') from error
                service.vision.remove_look(person_id, job_id.hex)
                forget_preferred_look(service.library, person_id, job_id.hex)
            return Response(status_code=204)

        @router.get('/{job_id}/download')
        def download(person_id: str, job_id: UUID):
            folder, job = service.completed(person_id, job_id)
            if not saved_look(job):
                raise HTTPException(409, 'Save the edit as a look before downloading it.')
            still = 'stills/' + job['output']
            manifest = service.person(person_id) | {'canonical_still': still, 'stills': [still]}
            archive = tempfile.TemporaryFile(dir=folder)  # noqa: SIM115 — closed after the response is sent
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

        return router

    def submit_gallery(self, person_id, edit, gallery):
        source = self.resolve_photo(gallery.person_id, gallery.photo)
        with source.open('rb') as image_file:
            image = image_file.read(MAX_OUTFIT_BYTES + 1)
        if len(image) > MAX_OUTFIT_BYTES:
            raise HTTPException(413, 'Outfit reference images are limited to 16 MiB.')
        return self.submit_edit(person_id, edit, (outfit_suffix(image), image))

    def _lifespan(self):
        service = self

        @asynccontextmanager
        async def lifespan(_app):
            service.scan_pending()
            task = asyncio.create_task(service.collect_pending())
            try:
                yield
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        return lifespan


def edit_routes(library, editor, vision):
    """Build the edit, casting, video-frame, and batch routers. create_app mounts each one."""
    service = EditService(library, editor, vision)
    return (
        service.router,
        casting_routes(service.person, service.resolve_photo, editor),
        video_frame_routes(library, service.person, service.save_video_frame),
        batch_routes(library, service.person, service.registered_workflows, service.batch_submit, service.batch_progress),
    )
