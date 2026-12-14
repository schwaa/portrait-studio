# Phone Editing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (this session). Steps use checkbox (`- [ ]`) syntax.

**Goal:** From the ImageBot Studio tab, edit a character's selected photo with a registered text-prompt workflow, watch it run, and save the result as a look or leave it unsaved.

**Architecture:** `static/js/studio-core.js` (DOM-free client) gains four wrappers over routes the proxy already forwards. `static/js/studio.js` gains an edit panel inside the character page, a poller owned by the open character, and a "Render activity" list. Two small items ride along: a "Preparing photo…" message for large uploads, and slow-request diagnostics.

**Tech Stack:** Vanilla JS (no bundler), Playwright (desktop + phone projects), node:test, FastAPI proxy (`studio.py`), pytest.

**Spec:** `docs/design.md` (Character workflow), contract `contracts/client-api-v1.json` 1.2.0 (vendored in ImageBot at `tests/fixtures/portrait-studio-client-api-v1.json`).

## Global Constraints

- ImageBot worktree only (`/home/browe/generalchannel/scratch/imagebot/<name>`); never edit the live tree directly; no push, no service restart, no .env or runtime.conf edits.
- Synthetic data in tests; never contact real providers.
- All server strings reach the DOM through `textContent`/`el()`; no `innerHTML`.
- `crypto.getRandomValues` for the edit id, NOT `crypto.randomUUID` (the LAN app runs over plain HTTP, where `randomUUID` is unavailable on iOS Safari).
- No automatic retry of a submission. A lost response leaves the job `unknown`; the user checks Render activity.
- **Scope limit (from the contract):** reference-image workflows (`workflow_inputs[key].reference === true`) use an unpublished route. The phone offers text-prompt workflows only, i.e. `reference === false` and `kind` in `appearance` or `outfit`. Sheet and upscale workflows are not in this slice.
- Unsaved previews cannot be deleted through the API ("Only saved looks can be deleted"); only saved looks get **Delete render**, and it is permanent with a confirmation.
- Studio scripts are `no-store`; `static/js/studio*.js` are not in the service-worker shell, so a merge needs no restamp unless `app.css`, `index.html` or `app.js` change.

## Review Focus

- Double tap on Go submits once; the same edit id is reused on a lost response.
- Closing and reopening the character resumes polling of running jobs and shows finished unsaved ones.
- Poll error (`poll_error`) keeps polling; `failed` stops with the server's message; `unknown` never resubmits.
- Leaving the character or tab stops the poller and revokes preview blob URLs.
- Opening character B while A's job is polling never paints A's result on B.
- Saving a look refreshes the photo tiles and makes it selectable; saving twice does not duplicate.
- Deleting the default look falls back to the original and the badge moves.
- A 4000/4001-character prompt and a 1000/1001-character modifier are enforced client-side.
- `enabled: false` (no renderer) disables Go with a clear message but still shows saved looks.

---

### Task 1: Client wrappers

**Files:** Modify `static/js/studio-core.js`; Test `tests/node/studio-core.test.js`.

**Interfaces — Produces** (added to the object returned by `createStudioApi`):
- `submitEdit(id, {editId, still, prompt, workflow, modifier}) -> Promise<EditJob>` (`POST /edits`, JSON; `prompt` ≤ 4000, `modifier` ≤ 1000 characters, else `StudioError` before any request)
- `getEdit(id, jobId) -> Promise<EditJob>` (`GET /edits/{job}`)
- `saveEdit(id, jobId, name) -> Promise<EditJob>` (`POST /edits/{job}/save`, JSON `{name}`, trimmed, 1–120 characters)
- `deleteEdit(id, jobId) -> Promise<void>` (`DELETE /edits/{job}`, resolves on 204)
- `newEditId() -> string` (32 lowercase hex characters from `crypto.getRandomValues`)
- `textWorkflows(list) -> Array<[key,label]>` (filters an `EditsList`: `reference === false` and `kind` in `appearance|outfit`, label from `workflows[key]`)

- [ ] Write failing node tests: each wrapper's method, path (ids `encodeURIComponent`'d), JSON headers on POST, body; prompt/modifier/name limit boundaries (4000/4001, 1000/1001, 120/121, blank name); `newEditId` shape and uniqueness; `textWorkflows` on a list mixing reference, sheet and upscale entries; 204 handling for `deleteEdit`; server `detail` surfaced in `StudioError`.
- [ ] Run `node --test tests/node/studio-core.test.js`; confirm they fail for the right reason.
- [ ] Implement the wrappers following `setDefaultPhoto`/`saveDescription`; export them.
- [ ] Run the node tests; commit `Add edit calls to the Studio client`.

### Task 2: Edit panel, progress, save, delete

**Files:** Modify `static/js/studio.js`, `static/css/app.css` (rules scoped under `#view-studio`), `static/sw.js` (via `tools/release.py`); Test `tests/browser/studio.spec.js`.

**Consumes:** Task 1 wrappers and the existing `photoTiles`, selected-photo state, `readable()`, `el()`.

- [ ] Failing Playwright tests (desktop and phone), one per Review Focus line, with mocks: workflow picker lists text workflows only; Go disabled until a photo, workflow and non-empty prompt exist, and while submitting; submit body has the selected photo (`stills/…` or `look:<id>`), prompt, modifier and a 32-hex id; status moves queued → running → done and shows the preview; Save as look posts the name and the new tile appears; a second save tap sends nothing; failed shows the server message; `poll_error` keeps polling; `unknown` shows the check-activity message and never resubmits; reopen resumes a running job; late A response does not paint B; blob URLs revoked on leave; delete confirmation, cancel sends nothing, confirm deletes and fixes the default; `enabled:false` disables Go but keeps saved looks.
- [ ] Run; confirm the failures are the missing feature.
- [ ] Implement panel markup, poller (2 s, stops on leave, per-character generation token), Render activity list (unsaved jobs, newest 5), save and delete flows; accessibility: labelled controls, `role="status"` for progress, focus to the result after Done.
- [ ] `venv/bin/python tools/release.py`, then the full Studio spec; commit `Edit photos from the Studio character page`.

### Task 3: Preparing-photo message

**Files:** Modify `static/js/studio.js`; Test `tests/browser/studio.spec.js`.

- [ ] Failing test: choosing a photo over 16 MiB shows "Preparing photo…" (role status) until the upload starts or an error shows; a small photo shows no message. Mock `createImageBitmap` delay.
- [ ] Implement around `preparePhoto`; commit `Say when a large photo is being prepared`.

### Task 4: Slow-request diagnostics

**Files:** Modify `web.py` (request-timing middleware), `static/js/studio.js` (list-load message); Test `tests/unit/test_request_timing.py`, `tests/browser/studio.spec.js`.

- [ ] Failing pytest: a request slower than 2 s logs one line `slow request <METHOD> <path> <seconds>s status=<code>` (path only, never the query string, never an Authorization header); fast requests log nothing; an exception still logs and re-raises.
- [ ] Implement as a small pure-ASGI middleware (no body buffering; works with streaming responses).
- [ ] Failing Playwright test: a list request pending 5 s shows "Still loading…" with a **Retry** button; the message clears when it lands. Implement in `loadList`.
- [ ] Commit `Log slow requests and show a Still loading message`.

### Task 5: Gate, review, merge

- [ ] `venv/bin/python tools/check.py` passes; independent reviewer on `git diff master...HEAD`; fix findings test-first.
- [ ] Hermetic two-service smoke with a seeded character and a stub renderer.
- [ ] Fast-forward `master`; restamp only if shell files changed; no restart needed for `studio*.js`, restart for the `web.py` middleware.

## Self-Review

Spec coverage: wrappers (Task 1), panel/progress/save/delete (Task 2), the two small items (Tasks 3, 4). The unpublished reference route is explicitly out of scope. Names are consistent across tasks (`submitEdit`, `getEdit`, `saveEdit`, `deleteEdit`, `newEditId`, `textWorkflows`).
