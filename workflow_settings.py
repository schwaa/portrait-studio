"""Register standalone ComfyUI presets locally, without executing them."""

import json
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from local_store import write_atomic

MAX_PRESET_BYTES = 1024 * 1024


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
    kind: str
    bindings: Bindings
    graph: dict


def normalize_url(url):
    url = url.strip()
    if not url:
        return ''
    try:
        target = urlsplit(url)
        if (target.scheme in {'http', 'https'} and target.hostname and target.port != 0
                and target.username is None and target.password is None
                and target.path in {'', '/'} and not any(c in url for c in ('?', '#', '\\'))
                and not any(c.isspace() or ord(c) < 32 for c in url)):
            return f'{target.scheme}://{target.netloc}'
    except ValueError:
        pass
    raise HTTPException(400, 'Use an HTTP(S) base URL without credentials, a path, or a query.')


def validate_preset(preset):
    graph = preset.graph
    if not graph or any(
        not key or not isinstance(node, dict) or not isinstance(node.get('class_type'), str)
        or not node['class_type'].strip() or not isinstance(node.get('inputs'), dict)
        for key, node in graph.items()
    ):
        raise HTTPException(400, 'Upload a ComfyUI API-format JSON graph, not the editor export.')
    if not preset.name.strip() or preset.kind not in {'appearance', 'outfit', 'sheet', 'upscale'}:
        raise HTTPException(400, 'Enter a preset name and choose a workflow type.')
    bindings = preset.bindings.model_dump(exclude_none=True)
    if preset.kind == 'sheet' and 'outfit' in bindings:
        raise HTTPException(400, 'A character sheet workflow must use a single source image.')
    if preset.kind == 'upscale' and 'outfit' in bindings:
        raise HTTPException(400, 'An upscale workflow must use a single source image.')
    if bindings.pop('output') not in graph:
        raise HTTPException(400, 'Output must map to an existing image output node.')
    if len(set(bindings.values())) != len(bindings):
        raise HTTPException(400, 'Each input must map to a different field.')
    for kind, binding in bindings.items():
        node, _, field = binding.rpartition(':')
        value = graph.get(node, {}).get('inputs', {}).get(field)
        if type(value) is not (int if kind == 'seed' else str):
            raise HTTPException(400, f'{kind.title()} must map to an existing input of the expected type.')


def workflow_root(library):
    return library.with_name(library.name + '-workflows')


def read_endpoint(library):
    try:
        return (workflow_root(library) / 'endpoint').read_text(encoding='utf-8')
    except FileNotFoundError:
        return ''


def preset_records(library):
    return [json.loads(path.read_bytes()) for path in (workflow_root(library) / 'presets').glob('*.json')]


def workflow_routes(library):
    router = APIRouter(prefix='/api/settings/workflows')
    root = workflow_root(library)

    def require_marker(request):
        if request.headers.get('X-Portrait-Studio') != 'person-package':
            raise HTTPException(403, 'Use the Portrait Studio settings page.')


    def summarize(preset):
        return {key: value for key, value in preset.items() if key != 'graph'}

    @router.get('')
    def get_settings():
        presets = [summarize(preset) for preset in preset_records(library)]
        presets.sort(key=lambda preset: (preset['name'].casefold(), preset['revision']))
        return {'url': read_endpoint(library), 'presets': presets}

    @router.put('/endpoint')
    def set_endpoint(endpoint: Endpoint, request: Request):
        require_marker(request)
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
        return summarize(saved)

    @router.post('', status_code=201)
    async def register(request: Request):
        require_marker(request)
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

    return router
