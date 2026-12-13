"""Register standalone ComfyUI presets locally, without executing them."""

import json
import logging
import re
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from http_guards import require_marker
from local_store import sibling_root, write_atomic
from urls import normalize_url

LOG = logging.getLogger(__name__)
MAX_PRESET_BYTES = 1024 * 1024
REVISION = re.compile(r'[0-9a-f]{32}')
_PRESETS = {}
_MARKER = [Depends(require_marker('Use the Portrait Studio settings page.'))]


class Endpoint(BaseModel):
    url: str = Field(max_length=2048)


class Bindings(BaseModel):
    model_config = ConfigDict(extra='forbid')

    image: str
    outfit: str | None = None
    prompt: str | None = None
    seed: str | None = None
    output: str


class Preset(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: Literal['appearance', 'outfit', 'sheet', 'upscale']
    bindings: Bindings
    graph: dict


def _image_output(class_type):
    folded = ''.join(ch for ch in class_type if ch.isalnum()).casefold()
    return 'saveimage' in folded or 'previewimage' in folded


def validate_preset(preset):
    graph = preset.graph
    if not graph or any(
        not key or not isinstance(node, dict) or not isinstance(node.get('class_type'), str)
        or not node['class_type'].strip() or not isinstance(node.get('inputs'), dict)
        for key, node in graph.items()
    ):
        raise HTTPException(400, 'Upload a ComfyUI API-format JSON graph, not the editor export.')
    if not preset.name.strip():
        raise HTTPException(400, 'Enter a preset name and choose a workflow type.')
    bindings = preset.bindings.model_dump(exclude_none=True)
    if preset.kind == 'sheet' and 'outfit' in bindings:
        raise HTTPException(400, 'A character sheet workflow must use a single source image.')
    if preset.kind == 'upscale' and 'outfit' in bindings:
        raise HTTPException(400, 'An upscale workflow must use a single source image.')
    output = bindings.pop('output')
    node = graph.get(output)
    if not isinstance(node, dict) or not _image_output(node.get('class_type', '')):
        raise HTTPException(400, 'Output must map to an existing image output node.')
    if len(set(bindings.values())) != len(bindings):
        raise HTTPException(400, 'Each input must map to a different field.')
    for kind, binding in bindings.items():
        node_id, _, field = binding.rpartition(':')
        value = graph.get(node_id, {}).get('inputs', {}).get(field)
        if type(value) is not (int if kind == 'seed' else str):
            raise HTTPException(400, f'{kind.title()} must map to an existing input of the expected type.')


def workflow_root(library):
    return sibling_root(library, 'workflows')


def read_endpoint(library):
    try:
        return (workflow_root(library) / 'endpoint').read_text(encoding='utf-8')
    except FileNotFoundError:
        return ''


def _remember(folder, record):
    _PRESETS[(str(folder), record['revision'])] = record


def forget_preset(folder, revision):
    _PRESETS.pop((str(folder), revision), None)


def preset_records(library):
    folder = workflow_root(library) / 'presets'
    records = []
    if not folder.is_dir():
        return records
    for path in folder.glob('*.json'):
        revision = path.stem
        cached = _PRESETS.get((str(folder), revision))
        if cached is not None:
            records.append(cached)
            continue
        try:
            record = json.loads(path.read_bytes())
        except (OSError, ValueError, RecursionError):
            LOG.warning('Skipping unreadable workflow preset %s', path, exc_info=True)
            continue
        if not isinstance(record, dict) or not isinstance(record.get('name'), str) or record.get('revision') != revision:
            LOG.warning('Skipping unusable workflow preset %s', path)
            continue
        _remember(folder, record)
        records.append(record)
    return records


def workflow_routes(library):
    router = APIRouter(prefix='/api/settings/workflows')
    root = workflow_root(library)

    def summarize(preset):
        return {key: value for key, value in preset.items() if key != 'graph'}

    @router.get('')
    def get_settings():
        presets = [summarize(preset) for preset in preset_records(library)]
        presets.sort(key=lambda preset: (preset['name'].casefold(), preset['revision']))
        return {'url': read_endpoint(library), 'presets': presets}

    @router.put('/endpoint', dependencies=_MARKER)
    def set_endpoint(endpoint: Endpoint):
        url = normalize_url(endpoint.url)
        root.mkdir(parents=True, exist_ok=True)
        write_atomic(root / 'endpoint', url.encode())
        return {'url': url}

    def save_preset(preset):
        revision = uuid4().hex
        saved = preset.model_dump() | {'revision': revision, 'name': preset.name.strip(), 'status': 'not-tested'}
        folder = root / 'presets'
        folder.mkdir(parents=True, exist_ok=True)
        write_atomic(folder / f'{revision}.json', json.dumps(saved).encode())
        _remember(folder, saved)
        return summarize(saved)

    @router.post('', status_code=201, dependencies=_MARKER)
    async def register(request: Request):
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > MAX_PRESET_BYTES:
                raise HTTPException(413, 'Workflow upload must be at most 1 MiB.')
            raw.extend(chunk)
        try:
            preset = Preset.model_validate_json(raw)
        except (ValidationError, RecursionError) as error:
            raise HTTPException(400, 'Upload a valid API-format workflow with its input mappings.') from error
        validate_preset(preset)
        return await run_in_threadpool(save_preset, preset)

    @router.delete('/{revision}', status_code=204, dependencies=_MARKER)
    def delete_preset(revision: str):
        if not REVISION.fullmatch(revision):
            raise HTTPException(404, 'Workflow preset not found.')
        folder = root / 'presets'
        try:
            (folder / f'{revision}.json').unlink()
        except FileNotFoundError as error:
            raise HTTPException(404, 'Workflow preset not found.') from error
        forget_preset(folder, revision)
        return Response(status_code=204)

    return router
