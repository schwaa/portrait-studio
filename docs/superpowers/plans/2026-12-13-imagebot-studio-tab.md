# ImageBot Studio Tab (Step One) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A new Studio tab in the ImageBot phone PWA that creates Portrait Studio characters from a photo or a chosen video frame, through an allowlisted ImageBot proxy, with the API contract published and tested in Portrait Studio.

**Architecture:** Portrait Studio ships a client API contract file that we author and maintain plus two tests that tie it to the real app. ImageBot adds `studio.py` (an allowlisted streaming proxy behind `verify_token`) and a vanilla-JS Studio tab split into a DOM-free core (`studio-core.js`, node-testable) and a view (`studio.js`). The two repositories share only HTTP and one vendored JSON file used by ImageBot's tests.

**Tech Stack:** Portrait Studio: Python 3.12, FastAPI, unittest, ruff, `jsonschema` (new dev dependency). ImageBot: FastAPI, httpx, pytest, vanilla JS, node:test, Playwright.

**Spec:** `docs/superpowers/specs/2026-12-13-imagebot-studio-tab-design.md` (in the Portrait Studio repo). Read it first.

## Repositories and workflow

- Portrait Studio: `/home/browe/generalchannel/projects/portrait-studio`. Branch `feat/client-api-contract` from `main`. Use `venv/bin/python`; checks: `venv/bin/python -m unittest discover -s tests -q` and `venv/bin/ruff check .`.
- ImageBot: `/home/browe/generalchannel/imagebot` (separate Git repo; never touch its working tree directly because static files there are live). Create a worktree under `/home/browe/generalchannel/scratch/imagebot/studio-tab` on branch `feat/studio-tab`; inside it run `UV_PROJECT_ENVIRONMENT=venv uv sync --frozen` and `npm --prefix tests ci`. Checks: `venv/bin/python -m pytest -q <file>`, `node --test tests/node/<file>`, `npx --prefix tests playwright test --config tests/playwright.config.js <spec>`, and the full gate `venv/bin/python tools/check.py` at the end. Remove the worktree after merge.
- No file, import or path in either repo may reference the other repo's directory. Do not deploy or restart either service.

## Global Constraints

- Two independent code bases: no imports, symlinks, shared modules, shared files, shared virtualenv or shared data directory. The only coupling is the HTTP contract and one vendored JSON copy in ImageBot used by tests.
- Portrait Studio never learns about ImageBot (no ImageBot-specific routes, headers or code paths). Existing Portrait Studio routes keep their shapes; clip limit stays 64 MiB (`67108864` bytes) and 120 s (`120000` ms).
- Portrait Studio limits: bodies 64 MiB, 32 stills per character, name 200 characters, description 4000, PNG/JPEG/WebP only (by file suffix), video at most 4096x2160, `ffmpeg`/`ffprobe` required for video (503 otherwise). State-changing routes require header `X-Portrait-Studio: person-package`.
- The phone talks only to ImageBot. Every ImageBot Studio route is behind `verify_token`. Proxy is an allowlist, never a general relay.
- Upstream base URL: runtime setting `PORTRAIT_STUDIO_URL`, default `http://127.0.0.1:8091`. No service token in step one.
- Photos: PNG, JPEG, WebP pass through unchanged; anything else (HEIC etc.) or anything over 16 MiB is re-encoded through a canvas to JPEG quality `0.92`, longest edge at most `4096` px; a decode failure is shown to the user, never silently sent.
- Video: reject on the phone when over the clip limit or longer than 120 s; otherwise upload, scrub, fetch the chosen frame as PNG, create the character with it as `canonical_index=0`, then delete the clip session. Leaving or discarding deletes the session.
- Create is not idempotent upstream: Create button disabled while in flight; after a network failure with no response, refresh the list and ask before retrying.
- Server error `detail` strings are shown verbatim; an unreachable upstream is `502 {"detail": "Portrait Studio is not reachable."}` and shows an offline state with retry.
- Portrait tab/gallery behavior is unchanged. ImageBot style: single-file vanilla JS, no bundler, existing `apiFetch` client, shell changes followed by `venv/bin/python tools/release.py`.
- Tests use synthetic data and temporary state only; none contacts real providers or creates characters in the user's library.

## Review Focus

1. Double tap on Create (or Enter then tap) must send exactly one create request. Pinned in Task 5.
2. Network failure after the upload left the phone: the character may exist. UI refreshes the list and asks before a retry; never auto-retries. Pinned in Task 5.
3. Allowlist bypass via encoded or dotted paths (`people/..%2fsettings/workflows`, `//`, trailing odd segments) must 404, never reach upstream. Pinned in Task 3.
4. A clip that is too large, too long, has no video track, or a photo that cannot be decoded (HEIC on a browser without HEIC support): clear message, nothing uploaded silently, no dangling clip session. Pinned in Tasks 4 and 5.
5. Client-supplied `Authorization`, `Cookie`, `Host`, `X-Portrait-Studio` and hop-by-hop headers must not reach upstream as sent; ImageBot's own bearer token must never leak to Portrait Studio. Pinned in Task 3.

---

### Task 1: Portrait Studio client API contract and route-parity test

**Files:**
- Create: `contracts/client-api-v1.json`, `tests/test_client_contract.py`
- Modify: `pyproject.toml`, `uv.lock` (add `jsonschema` to the `dev` group)

**Interfaces:**
- Produces: `contracts/client-api-v1.json`, an OpenAPI 3.1 document with `info.version` `"1.0.0"`, an `x-limits` object (`clip_bytes: 67108864`, `clip_ms: 120000`, `body_bytes: 67108864`, `stills: 32`, `name_chars: 200`, `description_chars: 4000`) and `x-marker: {"header": "X-Portrait-Studio", "value": "person-package"}`. Paths and methods: `GET /api/people`, `GET /api/people/{person_id}`, `GET /api/people/{person_id}/stills/{filename}`, `GET /api/people/{person_id}/stills/{filename}/thumbnail`, `POST /api/people/create`, `POST /api/video-frames`, `GET /api/video-frames/{clip_id}/preview`, `DELETE /api/video-frames/{clip_id}`. Each has request body (multipart fields `name`, `description`, `canonical_index`, `files`; raw `video/*` body), parameters (`q`, `page`, `limit`, `sort`, `at`) and response schemas (list: `people`, `total`, `page`, `limit`, `unavailable`, `matches`, `profile_options`, `default_photos`; person object: `schema_version`, `id`, `name`, `description`, `canonical_still`, `stills`; clip session: `id`, `duration_ms`, `last_ms`; error: `detail` string).
- Consumed by: Task 2 (conformance), Task 3 (vendored copy).

- [ ] **Step 1: Add the dev dependency.** Run `UV_PROJECT_ENVIRONMENT=venv uv add --dev jsonschema` (the lock must change only by adding `jsonschema` and its dependencies; check `git diff --stat uv.lock`).
- [ ] **Step 2: Write the failing tests** in `tests/test_client_contract.py` using `tests/support.py` helpers: `test_contract_declares_version_limits_and_marker` (asserts the `info.version`, the exact `x-limits` and `x-marker` values above); `test_every_contract_route_exists_in_the_app` (for each contract path/method, the path exists in `create_app(...).openapi()` with the same method and the same set of path and query parameter names; the app's `openapi()` is consulted only for names); `test_contract_is_valid_openapi` (every `$ref` resolves and every schema compiles with `jsonschema.Draft202012Validator.check_schema`).
- [ ] **Step 3: Run `venv/bin/python -m unittest tests.test_client_contract -q`** — expected: FAIL (file missing).
- [ ] **Step 4: Author `contracts/client-api-v1.json`.** Derive response shapes by reading `web_library.py` (`list_people`, `get_character`, `_save_uploads`, create route), `person_package.read_person`, and `video_frames.py`. Error responses: 400, 403 (marker), 404, 409, 413, 415, 502/503 where the code produces them, each `{detail: string}`.
- [ ] **Step 5: Run the tests** — expected: PASS. Run `venv/bin/ruff check .`.
- [ ] **Step 6: Commit** `contracts/client-api-v1.json`, the test, `pyproject.toml`, `uv.lock` with message `Publish the v1 client API contract`.

### Task 2: Contract conformance test and docs

**Files:**
- Modify: `tests/test_client_contract.py`, `README.md`, `docs/architecture.md`

**Interfaces:**
- Consumes: `contracts/client-api-v1.json` (Task 1), `tests/support.py` (`app_client`, `temp_dir`, `MARKER`).
- Produces: `contract_schema(document, path, method, status) -> dict` and `validate_response(...)` helpers local to the test file, resolving `$ref`.

- [ ] **Step 1: Write `test_step_one_flow_matches_the_contract`.** Drive the real app: multipart `POST /api/people/create` with the contract's fields and a tiny PNG (marker header) → 201 and body validates against the person schema; `GET /api/people?page=1&limit=24` validates; `GET .../stills/{file}/thumbnail` returns `image/webp`; the same create without the marker header → 403 with `{detail}` validating the error schema. Add `test_video_flow_matches_the_contract` (skip unless `ffmpeg`/`ffprobe` exist, as `tests/test_video_frames.py` does): upload a 1 s generated clip to `POST /api/video-frames` (201, validates), `GET .../preview?at=0` returns `image/png`, `DELETE` returns 204, a second `DELETE` returns 404 with `{detail}`. Add `test_create_limits_match_x_limits`: 33 files returns 400 and a 201-character name returns 400 (values read from `x-limits`, not hard-coded twice).
- [ ] **Step 2: Run `venv/bin/python -m unittest tests.test_client_contract -q`.** Fix the contract (not the app) wherever the real response differs, until PASS.
- [ ] **Step 3: Document.** README: a short "Client API contract" paragraph (file location, that it is versioned, that changing a client-visible route requires updating it and bumping `info.version`). `docs/architecture.md`: one paragraph on the contract and its two tests.
- [ ] **Step 4: Run full suite** `venv/bin/python -m unittest discover -s tests -q` and `venv/bin/ruff check .` — expected: all pass.
- [ ] **Step 5: Commit** `Test the client contract against the real app`; push `feat/client-api-contract` to `origin` and stop for the owner's review before merging to `main`.

### Task 3: ImageBot allowlisted Studio proxy

**Files:**
- Create: `studio.py`, `tests/unit/test_studio_proxy.py`, `tests/fixtures/portrait-studio-client-api-v1.json` (byte-for-byte copy of Task 1's file; the test asserts its `info.version` is `"1.0.0"` so a stale copy is noticed)
- Modify: `web.py` (import and mount the router next to `trainer_router`, ~line 1280), `settings.py` (`PORTRAIT_STUDIO_URL` via `_runtime_setting`, default `http://127.0.0.1:8091`), `README.md` (add `studio.py` to Code ownership)

**Interfaces:**
- Produces: `router = APIRouter(prefix="/api/studio", dependencies=[Depends(verify_token)])` in `studio.py`; module constants `ALLOWED: list[tuple[str, re.Pattern]]` (method, upstream-path regex over `/api/...`), `MAX_BODY = 67108864`; helper `upstream_path(path: str) -> str | None` (maps `/api/studio/<rest>` to `/api/<rest>` and returns `None` when not allowlisted). Phone-facing paths therefore are `/api/studio/people`, `/api/studio/people/create`, `/api/studio/video-frames` and so on.
- Consumes: `tokens.verify_token`, `settings.PORTRAIT_STUDIO_URL`, `httpx`.

- [ ] **Step 1: Write failing tests** in `tests/unit/test_studio_proxy.py` using the existing `client` fixture (token set) and an `httpx.MockTransport` injected through a module-level `transport` seam (`studio.transport: httpx.AsyncBaseTransport | None = None`). Tests: `test_requires_login` (no token → 401); `test_allowlist_matches_the_vendored_contract` (every contract path+method is proxied; a route outside it such as `/api/studio/settings/workflows` and `DELETE /api/studio/people/x` returns 404 without touching upstream); `test_encoded_and_dotted_paths_are_not_forwarded` (`people/..%2Fsettings%2Fworkflows`, `people//create`, `video-frames/../people`, backslashes → 404, upstream not called); `test_forwards_with_marker_and_clean_headers` (upstream sees `X-Portrait-Studio: person-package`, `Host` equal to the configured upstream host, no `Authorization`, no `Cookie`, client's own `X-Portrait-Studio` replaced, content-type preserved, query string preserved); `test_streams_multipart_create_and_returns_201_json`; `test_body_over_64_mib_is_413_and_not_fully_forwarded` (generate chunks past the cap; assert 413 and that upstream received at most `MAX_BODY` bytes); `test_upstream_error_status_and_detail_pass_through` (e.g. 400 `{"detail":"Choose a canonical still."}`); `test_redirects_are_not_followed` (upstream 302 is returned as 502); `test_unreachable_upstream_is_502_with_message` (`httpx.ConnectError` → `{"detail":"Portrait Studio is not reachable."}`); `test_response_images_stream_with_content_type`.
- [ ] **Step 2: Run `venv/bin/python -m pytest tests/unit/test_studio_proxy.py -q`** — expected: FAIL (module missing).
- [ ] **Step 3: Implement `studio.py`.** One catch-all `@router.api_route("/{path:path}", methods=["GET","POST","DELETE"])` that: rejects paths whose raw segments include `..`, empty segments, backslashes, or percent-encoded `/` or `.` before matching; matches `ALLOWED`; builds the upstream request with `httpx.AsyncClient(follow_redirects=False, timeout=httpx.Timeout(connect=5, read=60, write=120, pool=5), transport=transport)`; forwards only `content-type` and `content-length` from the client plus the marker header; streams the request body through a counting async generator that raises a 413 as soon as the cap is exceeded; streams the response with `StreamingResponse` preserving status, `content-type`, `etag` and `cache-control: no-store`; maps `httpx.ConnectError`/`ConnectTimeout` to the 502 above. Mount it in `web.py`; add the setting in `settings.py`.
- [ ] **Step 4: Run the new tests** — expected: PASS; then `venv/bin/python -m pytest -q tests/unit` — expected: all pass.
- [ ] **Step 5: Commit** `Add the allowlisted Portrait Studio proxy`.

### Task 4: Studio client core (DOM-free)

**Files:**
- Create: `static/js/studio-core.js`, `tests/node/studio-core.test.js`

**Interfaces:**
- Produces (UMD like `runtime.js`: `module.exports` under node, `globalThis.StudioCore` in the browser):
  - `LIMITS = {clipBytes: 67108864, clipMs: 120000, reencodeBytes: 16777216, maxEdge: 4096, jpegQuality: 0.92}`
  - `photoPlan(file: {name, type, size}) -> {reencode: boolean, uploadName: string, uploadType: string}` — PNG/JPEG/WebP ≤ 16 MiB: no re-encode, extension forced to match the MIME type; otherwise re-encode to `image/jpeg` named `<stem>.jpg`.
  - `fitEdge(width: number, height: number, maxEdge: number) -> {width, height}` (integer, never upscales).
  - `videoProblem({size, durationMs}) -> string | null` (message text shown to the user when over `clipBytes` or `clipMs`).
  - `createForm({name, description, image, filename}) -> FormData` (fields `name`, `description`, `canonical_index` = `"0"`, `files`).
  - `class StudioError extends Error {status: number, offline: boolean}`.
  - `createStudioApi({request, token, origin, XHR}) -> {listPeople({q, page}) -> Promise<{people, total, page, limit}>, thumbnailUrl(person) -> string (relative, for fetch with bearer), fetchBlob(path) -> Promise<Blob>, createCharacter({name, description, image, filename}) -> Promise<person>, uploadClip(file, onProgress) -> {promise, abort}, previewFrame(clipId, atMs) -> Promise<Blob>, discardClip(clipId) -> Promise<void>}` where `request` is the app's `apiFetch`, all paths go under `/api/studio/`, a response with `detail` throws `StudioError` with that text, status 502 sets `offline: true`, and a thrown network error sets `status: 0, offline: true`. `uploadClip` uses XHR (progress events) with `Authorization: Bearer <token()>` and `Content-Type` of the file.
- Consumes: Task 3's phone-facing paths.

- [ ] **Step 1: Write failing node tests** in `tests/node/studio-core.test.js`: `photoPlan` for PNG, JPEG, WebP, HEIC (`image/heic`, tiny), a 20 MiB JPEG, an extension that disagrees with the MIME type; `fitEdge` (landscape, portrait, already small); `videoProblem` for exactly 64 MiB (ok), 64 MiB + 1 (message), 120000 ms (ok), 120001 ms (message), both; `createForm` field values with a name containing emoji and surrounding spaces preserved except trim; `StudioError` mapping for `detail` strings, a non-JSON 502 body, and a thrown `TypeError` (offline); `listPeople` builds `?q=&page=&limit=24` correctly and ignores empty `q`; `discardClip` treats 404 as success.
- [ ] **Step 2: Run `node --test tests/node/studio-core.test.js`** — expected: FAIL.
- [ ] **Step 3: Implement** `studio-core.js` to the signatures above. No DOM or `window` access outside the injected `request`/`XHR`.
- [ ] **Step 4: Run the test** — expected: PASS; `node --check static/js/studio-core.js`.
- [ ] **Step 5: Commit** `Add the Studio client core`.

### Task 5: Studio tab UI and phone browser tests

**Files:**
- Create: `static/js/studio.js`, `tests/browser/studio.spec.js`
- Modify: `static/index.html` (sidebar `nav-item` with `data-section="studio"`, a Home card matching the existing card markup, `<div id="view-studio" class="section-view">`, `<script>` tags for `studio-core.js` then `studio.js` after `trainer.js`), `static/js/navigation.js` (add `studio:[loadStudio]` to `loaders`), `static/css/app.css` (scoped under `#view-studio`), `tests/browser/app.spec.js` (extend its Home/sidebar destination list and the fulfilled-asset allowlist with the new files, keeping its assertions green)

**Interfaces:**
- Consumes: `StudioCore` (Task 4), the page's `apiFetch`, `getToken`, `navigateTo`/`sectionPoller`.
- Produces: global `loadStudio()` called by `navigateTo`; no other globals.

- [ ] **Step 1: Write failing Playwright tests** in `tests/browser/studio.spec.js`, following the route-mocking `shell()` helper pattern in `app.spec.js` (copy the helper locally; mock `/api/studio/**`). Run on the phone project and the desktop project. Tests: `studio tab lists characters and searches` (grid of thumbnails with names from a mocked list; typing in search issues `q=`); `creates a character from a photo` (file input fed a small PNG; exactly one `POST /api/studio/people/create` with `canonical_index=0` and the PNG bytes unchanged; list refreshes); `double tap on Create sends one request`; `HEIC that cannot be decoded shows an error and uploads nothing`; `video flow`: choose a tiny mp4 fixture, one `POST /api/studio/video-frames`, scrubber moves issue debounced `preview?at=` GETs, Create fetches the preview then posts it as the canonical still then `DELETE`s the clip; `leaving the Studio screen mid-session deletes the clip`; `clip over the limit is rejected before any upload` (use a mocked `File` size over 64 MiB via `DataTransfer`/fixture size reporting); `network failure on create refreshes the list and asks before retrying`; `portrait upstream down shows the offline state and Retry`.
- [ ] **Step 2: Run `npx --prefix tests playwright test --config tests/playwright.config.js tests/browser/studio.spec.js`** — expected: FAIL.
- [ ] **Step 3: Implement the view** in `studio.js`: list screen (search box, thumbnail grid fetched as blobs via `fetchBlob` and `URL.createObjectURL`, revoked on re-render; paging "More" button; pull to refresh is optional, a Refresh button is required), New character screen (name, description, Photo/Video toggle, camera-capable file input `accept="image/*"` / `accept="video/*"`), photo preparation per `photoPlan` (canvas re-encode via `createImageBitmap` with `fitEdge`, JPEG at `LIMITS.jpegQuality`; decode failure → message), video flow per Global Constraints (duration from a `<video>` element's metadata; upload progress bar; scrubber over `duration_ms`, debounced 250 ms; Cancel/leaving calls `discardClip`), in-flight lock on Create, ambiguous-failure handling per Global Constraints, offline state. Keep user-visible strings in one `TEXT` object at the top of the file.
- [ ] **Step 4: Run the studio spec and `tests/browser/app.spec.js`** — expected: PASS on both projects.
- [ ] **Step 5: Commit** `Add the Studio tab`.

### Task 6: Release, gate and hand-off

**Files:**
- Modify: via the tool only — `static/sw.js` (release stamp)

- [ ] **Step 1: Run `venv/bin/python tools/release.py`** then `venv/bin/python tools/check.py` in the worktree — expected: `All isolated checks passed`.
- [ ] **Step 2: Confirm boundary rules.** `grep -rn "portrait-studio\|projects/portrait" --include=*.py --include=*.js --include=*.md .` in the ImageBot worktree should find only the setting name `PORTRAIT_STUDIO_URL`, user-visible text and the fixture file name; in Portrait Studio `grep -rni imagebot --include=*.py --include=*.js --include=*.json .` (excluding `docs/`) must find nothing.
- [ ] **Step 3: Commit** the release stamp: `Stamp the shell release for the Studio tab`. Push `feat/studio-tab` to ImageBot's remote if one is configured (check `git remote -v`; if none, report that).
- [ ] **Step 4: Report and stop.** Do not merge, deploy or restart. List what the owner must do to try it: merge both branches, set `PORTRAIT_STUDIO_URL` in ImageBot's `runtime.conf` only if Portrait Studio is not on `127.0.0.1:8091`, start Portrait Studio, restart ImageBot, and run the manual phone checks below.

**Manual phone checks (owner, after deploy):** create a character from a camera photo; create from a few-second clip including one near 64 MiB (confirms any tunnel or reverse proxy in front of ImageBot allows it); turn Portrait Studio off and confirm the offline message; confirm the existing Portraits gallery is unchanged.
