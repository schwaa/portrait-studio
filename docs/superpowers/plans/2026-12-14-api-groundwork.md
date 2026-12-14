# API Groundwork Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the existing client API safe and deliberate to build on: optional bearer-token authentication, one error shape, and a test that forces every route to be either published in the contract or declared UI-only.

**Architecture:** Keep the existing versioned contract (`contracts/client-api-v1.json`, `info.version`) as the single published surface; do not add an `/api/v1` URL prefix. Add an ASGI-level token guard in a new `auth.py`, a validation-error handler in `errors.py`, and a coverage test over `app.openapi()`. ImageBot's proxy (a separate repo) forwards a server-side token; the phone never sees it.

**Tech Stack:** Python 3.12, FastAPI, unittest, `jsonschema` (already a dev dependency), ruff. ImageBot: FastAPI, pytest.

**Spec:** This plan is its own spec; background in `docs/architecture.md` ("Public contract", "API and casting constraints") and `docs/superpowers/plans/2026-12-13-imagebot-studio-tab.md`.

## Current state (verified 2026-12-14)

- The contract is already published at version 1.1.0 and covers **17 of the 66** operations the app serves. The rest (batches, import, edits submit/poll/save/delete, workflows, shows, settings, studio) are UI-only by accident, not by decision.
- ImageBot already has an allowlisted proxy (`imagebot/studio.py`) and a Studio tab. It sends `X-Portrait-Studio: person-package`, which is a browser-origin marker, **not authentication**. It forwards no credential.
- Validation failures return FastAPI's default 422 body (`detail` is a list); every other error returns `detail` as a string. ImageBot shows `detail` verbatim, so a 422 renders as `[object Object]`.
- `docs_url=None, redoc_url=None` is deliberate (CSP `default-src 'self'`); `/openapi.json` still exists unguarded.

## Global Constraints

- Auth is **optional**: with no token configured, behavior is unchanged (trusted-LAN default; localhost default bind).
- Token comes from the environment variable `PORTRAIT_STUDIO_API_TOKEN` only; never from `config.toml`, never logged, never in `repr`. At least 32 printable ASCII characters or startup fails.
- Compare tokens with `hmac.compare_digest`. Send `WWW-Authenticate: Bearer` on 401.
- Existing route paths and response shapes do not change. Contract changes bump `info.version` (1.1.0 -> 1.2.0).
- Portrait Studio never learns about ImageBot: no ImageBot-specific code or headers.
- Tests use synthetic data and temp dirs; no network to real providers.
- Checks: `venv/bin/python -m unittest discover -s tests -q` and `venv/bin/ruff check .`; JS: `node --check <file>`.

## Review Focus

1. Token compare on non-ASCII or very long `Authorization` values must return 401, never 500. Pinned in Task 3.
2. `Authorization` on a request to a static page or the pages' own assets must not be required, or the UI can't load to ask for a token. Pinned in Task 3.
3. The bearer token must not be accepted from a query string (it would land in logs). Pinned in Task 3.
4. A 422 with several errors still yields a short string `detail`. Pinned in Task 2.
5. A new route added without a contract entry or an explicit UI-only entry fails CI. Pinned in Task 1.

---

### Task 1: Force a decision for every route

**Files:**
- Create: `contracts/ui-only-operations.json` (list of `["METHOD", "/path"]` pairs, each with a one-line `reason` in a sibling array item)
- Create: `tests/test_contract_coverage.py`
- Modify: `docs/architecture.md` ("Public contract" paragraph), `README.md` ("Client API contract")

**Interfaces:**
- Produces: `contracts/ui-only-operations.json` as `{"operations": [{"method": "POST", "path": "/api/batches", "reason": "bundled UI only"}]}`.

- [ ] **Step 1: Write the failing test**

`test_every_operation_is_published_or_declared_ui_only`: build the app with a temp library, collect `(method, path)` from `app.openapi()["paths"]`, subtract the contract's operations and the UI-only list, assert the result is empty with the leftovers in the message.
`test_ui_only_entries_exist_and_are_not_published`: every UI-only entry is a live operation and absent from the contract.

- [ ] **Step 2: Run to verify it fails**

Run: `venv/bin/python -m unittest tests.test_contract_coverage -v`
Expected: FAIL listing 49 operations.

- [ ] **Step 3: Classify the 49**

Write the JSON. Default everything to UI-only with a reason; move to the contract only what the ImageBot slices need next. Recommended first promotion (done in Task 4): five operations, `POST /api/people/import-photos`, `POST /api/people/{person_id}/edits`, `GET /api/people/{person_id}/edits/{job_id}`, `POST .../edits/{job_id}/save`, `DELETE .../edits/{job_id}`. (`GET /api/people/{person_id}/edits` is already published.) After promotion: 22 public, 44 UI-only. Settings, workflows, shows, batches, studio stay UI-only.

- [ ] **Step 4: Run to verify it passes**

Run: `venv/bin/python -m unittest tests.test_contract_coverage -v`
Expected: PASS.

- [ ] **Step 5: Document the rule** in the two docs: a route must be in the contract or in the UI-only list.

- [ ] **Step 6: Commit** `git add contracts tests docs README.md && git commit -m "test: require every route to be published or declared UI-only"`

### Task 2: One error shape

**Files:**
- Create: `errors.py`
- Modify: `portrait_studio.py` (register in `create_app`)
- Test: `tests/test_errors.py`

**Interfaces:**
- Produces: `install_error_handlers(app: FastAPI) -> None`. A `RequestValidationError` returns `422 {"detail": "<first error: loc: msg>", "errors": [...]}`; every other error body is unchanged.

- [ ] **Step 1: Write the failing test** `test_validation_error_detail_is_a_short_string`: PUT `/api/people/{id}/description` with a 5000-char body; assert `status_code == 422`, `isinstance(body["detail"], str)`, `len(body["detail"]) <= 200`, and `body["errors"]` is a list. `test_other_errors_keep_their_shape`: unknown person GET still `{"detail": "Character not available."}`.
- [ ] **Step 2: Run, expect FAIL** (`detail` is a list).
- [ ] **Step 3: Implement** `install_error_handlers` in `errors.py`; call it from `create_app`.
- [ ] **Step 4: Run** `venv/bin/python -m unittest tests.test_errors tests.test_client_contract -q`; expected PASS (the contract tests catch accidental shape changes).
- [ ] **Step 5: Commit** `feat: return a string detail for validation errors`

### Task 3: Optional bearer-token guard

**Files:**
- Create: `auth.py`, `tests/test_auth.py`
- Modify: `portrait_studio.py` (`StudioConnection` is untouched; add `load_api_token()` and a `token` argument to `create_app`; register guard in the existing `require_configured_host` area; startup warning in `main`)

**Interfaces:**
- Produces: `load_api_token(environ=os.environ) -> str | None` (raises `ValueError` if shorter than 32 or not printable ASCII); `install_token_guard(app: FastAPI, token: str | None) -> None`. The guard requires `Authorization: Bearer <token>` on every path starting `/api/`, and on nothing else (pages and their assets stay public so the UI can load and prompt).

- [ ] **Step 1: Write the failing tests** (`create_app(..., token='x'*32)`):
  - `test_api_requires_bearer_when_configured`: no header -> 401 with `WWW-Authenticate: Bearer`; wrong -> 401; correct -> 200 on `GET /api/people`.
  - `test_pages_stay_public`: `GET /` -> 200 without a header.
  - `test_token_in_query_is_rejected`: `GET /api/people?token=...` -> 401.
  - `test_non_ascii_and_oversize_header_is_401_not_500`: header `Bearer é` and a 10 KB header -> 401.
  - `test_no_token_changes_nothing`: with `token=None`, the existing suite behavior holds (run whole suite in Step 4).
  - `test_load_api_token_rejects_short`: 31 chars -> `ValueError`; unset -> `None`.
- [ ] **Step 2: Run, expect FAIL** (module missing).
- [ ] **Step 3: Implement** `auth.py` with `hmac.compare_digest` on encoded bytes; middleware ordering: host check first, then token. Let `/api/openapi.json` pass through the guard like any `/api/` path (see Task 4).
- [ ] **Step 4: Run the full suite** `venv/bin/python -m unittest discover -s tests -q` -> PASS.
- [ ] **Step 5: Startup warning.** In `main`, if `--host` is not `127.0.0.1` and no token is set, print one line to stderr: `warning: serving the API on a LAN address without PORTRAIT_STUDIO_API_TOKEN`. Do not refuse to start.
- [ ] **Step 6: Commit** `feat: add optional bearer-token authentication`

### Task 4: Publish auth in the contract; promote the next operations

**Files:**
- Modify: `contracts/client-api-v1.json` (version 1.2.0), `contracts/ui-only-operations.json`, `tests/test_client_contract.py`, `portrait_studio.py`
- Modify: `config.example.toml` (comment only: token is an environment variable), `README.md`

- [ ] **Step 1: Write failing tests.** `test_contract_declares_bearer_scheme`: `components.securitySchemes.bearer == {"type": "http", "scheme": "bearer"}` and top-level `security` allows it. `test_promoted_operations_validate`: extend the existing conformance flow to drive and validate the five operations promoted in Task 1 (22 public in total).
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** Add the security scheme and the five operations; move them out of the UI-only list; add a shared `Error` schema with `detail` string. Describe the marker header as origin protection, not authentication. Serve the generated schema at `/api/openapi.json` (set `openapi_url='/api/openapi.json'`) so it passes the guard; keep Swagger UI off.
- [ ] **Step 4: Run** `venv/bin/python -m unittest discover -s tests -q && venv/bin/ruff check .` -> PASS.
- [ ] **Step 5: Commit** `feat: publish bearer auth and the edit operations in contract 1.2.0`

### Task 5: Bundled UI can use a token — DROPPED

> **Decision (2026-12-14):** a token-protected instance serves API clients and ImageBot only; the bundled pages cannot send the header. Documented in README and `docs/architecture.md`. The steps below are kept for reference and were not implemented.

**Files:**
- Modify: `ui.js` (the shared `api` helper at line 66), `tests/test_frontend_assets.py`
- Test: `tests/test_frontend_assets.py`

- [ ] **Step 1: Write the failing test** `test_ui_sends_bearer_from_session_storage_and_prompts_on_401`: the existing asset test style checks `ui.js` source for the `Authorization` header built from `sessionStorage` key `portrait-studio-token` and a `401` branch that prompts once and retries.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** in `ui.js`: on 401, `prompt` for the token, store in `sessionStorage`, retry once; image `src` requests keep working because stills are same-origin `<img>` tags: **decision below**.
- [ ] **Step 4: `node --check ui.js` and the unittest suite** -> PASS.
- [ ] **Step 5: Commit** `feat: let the bundled UI send an API token`

> **Open decision for this task:** `<img src="/api/people/.../stills/...">` can't carry a header. With a token set, the bundled UI's images fail. Options: (a) fetch images as blobs in the UI (more JS), (b) exempt `GET .../stills/*` and `.../thumbnail` from the token (simplest; image bytes are readable on the LAN anyway), (c) ship the token requirement without UI support and document that a token-protected instance is for API clients plus ImageBot only. Recommend (c) for v0.1.1 and drop Task 5; revisit when a real remote-UI need exists.

### Task 6: ImageBot proxy forwards a server-side token

**Repo:** `/home/browe/generalchannel/imagebot` (separate repo; use a worktree under `/home/browe/generalchannel/scratch/imagebot/studio-token` on branch `feat/studio-token`; never edit the live tree). Checks: `venv/bin/python -m pytest -q tests/unit/test_studio_proxy.py`.

**Files:**
- Modify: `studio.py` (`_outbound_headers`, line 94), `settings.py`
- Test: `tests/unit/test_studio_proxy.py`

**Interfaces:**
- Consumes: Portrait Studio's bearer guard (Task 3).
- Produces: setting `PORTRAIT_STUDIO_TOKEN` (loaded from the General profile `.env`; report only the variable name if missing). When set, outbound requests carry `Authorization: Bearer <token>`.

- [ ] **Step 1: Write failing tests.** `test_proxy_sends_configured_service_token`: upstream fixture sees `Authorization: Bearer <token>`. `test_client_authorization_header_never_reaches_upstream`: the phone's own bearer (ImageBot's `verify_token`) is not forwarded, and the configured token is not echoed in any response.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** the header in `_outbound_headers` only when the setting is non-empty.
- [ ] **Step 4: Run** the proxy tests, then `venv/bin/python tools/check.py`. Do not run `tools/release.py` unless shell assets changed.
- [ ] **Step 5: Commit** `feat: forward a service token to Portrait Studio`

---

## Self-review

- **Counts:** 66 served = 17 published + 49 unpublished; after Task 4, 22 published + 44 UI-only.
- **Coverage:** auth (3, 6), error shape (2), contract coverage and versioning (1, 4), UI interaction with auth (5, with a recommendation to defer).
- **Not in this plan:** renaming routes to `/api/v1`, Swagger UI, rate limiting, TLS, multi-user accounts, ImageBot's next UI slice.
- **Type consistency:** `install_token_guard(app, token)` and `load_api_token()` are used the same way in Tasks 3 and 4; the env var name `PORTRAIT_STUDIO_API_TOKEN` (Portrait Studio) differs deliberately from ImageBot's `PORTRAIT_STUDIO_TOKEN` (the same secret, set in each service's own environment).
