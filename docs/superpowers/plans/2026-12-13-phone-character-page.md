# Phone character page Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** From the ImageBot PWA Studio tab, tap a character and get a phone-first page that shows its photos, saved looks and poses, and lets the owner set the default photo, edit the description and edit the profile, all through Portrait Studio's existing API.

**Architecture:** The phone talks only to ImageBot over the existing connection. ImageBot's allowlisted proxy (`studio.py`) forwards a longer list of Portrait Studio routes to `127.0.0.1:8091`. ImageBot's own JavaScript builds the screen. Portrait Studio's published contract (`contracts/client-api-v1.json`) grows to list the new routes; ImageBot keeps a byte-identical fixture copy that its tests read. No new ports, no iframe, no tickets, no router or DNS change, no cross-repo imports.

**Tech Stack:** Python 3 / FastAPI / `unittest` (Portrait Studio); FastAPI / pytest / vanilla JS / Playwright / node tests (ImageBot).

**Spec:** the owner's instruction in conversation (no separate design doc; the owner opted out of the design discussion). This phase is phase 1 of "everything the desktop app does, on the phone". Later phases, each its own plan: (2) run edits and look generation with progress, (3) upscale and character sheets, reference-set creation and casting, (4) batches, (5) LoRA training, (6) Send to Studio from the ImageBot gallery and export back. Settings pages (workflows, vision, studio connection) stay desktop-only.

## Global Constraints

- Repositories stay independent. Portrait Studio `/home/browe/generalchannel/projects/portrait-studio`: branch `feat/phone-character-page` from `main`. ImageBot: new worktree `/home/browe/generalchannel/scratch/imagebot/phone-character`, branch `feat/phone-character` from `master`; never edit `/home/browe/generalchannel/imagebot` (live tree). ImageBot code and tests must not import or path-reference Portrait Studio; the only link is `tests/fixtures/portrait-studio-client-api-v1.json`, a byte-identical copy of `contracts/client-api-v1.json` (verify with `cmp`).
- No new network ports, listeners, tickets, cookies, iframes, DNS or router changes. The phone talks only to ImageBot. Portrait Studio stays on `127.0.0.1:8091`.
- Do not edit any `.env`, `runtime.conf`, systemd unit, or `config.toml`. Do not restart services, push `main`/`master`, or merge. The Portrait Studio branch may be pushed only by the controller.
- Python via each project's `venv/bin/python` (ImageBot worktree: `UV_PROJECT_ENVIRONMENT=venv uv sync --frozen`; Playwright from `tests/node_modules`). Never install into system Python.
- Marker: every Portrait Studio write needs header `X-Portrait-Studio: person-package`; the ImageBot proxy already overwrites the client's value with that constant. Do not let the browser send the marker.
- New phone-contract routes (exact, all under `/api/people/{person_id}`): `GET /edits`, `GET /edits/{job_id}/preview`, `GET /edits/{job_id}/thumbnail`, `GET /reference-sets`, `GET /reference-sets/{set_id}/{view}` (`view` is one of `source`, `close-up`, `front`, `side`, `back`), `PUT /default-photo` (JSON `{"photo": string}`), `PUT /description` (JSON `{"description": string}`, at most 4000 characters), `GET /profile`, `PUT /profile` (JSON object of any subset of `safety`, `gender`, `build`, `height`, `skin_tone`, `eye_color`, `hair_color`). `job_id` and `set_id` are UUIDs. `GET /api/people/{person_id}` already exists and returns `{"person", "profile_options", "default_photo"}`.
- Contract `info.version` becomes `1.1.0`; existing 1.0.0 routes and their schemas stay unchanged.
- Phone UI language and labels: originals are `Original · Canonical` and `Original · Reference N` (N from 1), saved looks use their saved `name`; the canonical original comes first, then other originals, then saved looks only; the current default photo carries a `Default` badge. Section names: `Photos`, `Poses`, `Description`, `Profile`.
- Existing behaviour stays green: Portrait Studio `venv/bin/python -m unittest discover -s tests -q` and `venv/bin/ruff check .` (96 tests today); ImageBot `venv/bin/python tools/check.py`. The native step-one Studio tab keeps working unchanged.

## Review Focus

1. A character with no saved looks and no reference sets: empty states with plain text, never an error (Task 4).
2. Edits list failing (404, 502 upstream unreachable, `enabled: false`): the page still shows the original photos and a readable message in the looks area (Task 4).
3. Default photo: after `PUT /default-photo` the `Default` badge follows the response value; a 400 shows the server's `detail` and leaves the badge unchanged; a default that points at a look missing from the list shows no badge and no error (Tasks 3, 4).
4. Description save: whitespace-only, exactly 4000 and 4001 characters, double tap sends one request, a failed save keeps the typed text (Tasks 3, 4).
5. Authenticated images: thumbnails and full photos load as blob URLs with the bearer token, blob URLs are released when leaving the page, and a still named like `Photo.JPG` works (Tasks 3, 4).

---

### Task 1: Publish the new routes in the client contract

**Files (Portrait Studio):**
- Modify: `contracts/client-api-v1.json`, `tests/test_client_contract.py`, `docs/architecture.md` (one sentence on the contract version)
- Test: `tests/test_client_contract.py`

**Interfaces:**
- Produces: contract `1.1.0` listing the routes in Global Constraints with request schemas, response schemas (`EditsList`: object with `enabled` boolean and `jobs` array of `EditJob` (required `id`, `saved`; `name` string when saved; other fields allowed); `ReferenceSet`: `id`, `name`, `created`, `views` array of `{key, width, height}`; `Profile`: the seven string fields; `DefaultPhoto`: `{default_photo}`; `DescriptionBody`/`Description`), content types (`image/*` for preview, `image/webp` for the edit thumbnail, `image/png` or the source mime for set views) and the error statuses each route really returns (read `web_library.py`, `web_edits.py`, `reference_sets.py` and record the real ones: 400, 403 without marker, 404, 409, 422).
- Consumes: existing schemas `Person`, `ProfileOptions`, `ErrorBody`, `ValidationError`, parameters `PersonId`, `Marker`.

- [ ] **Step 1: Write the failing tests** in `tests/test_client_contract.py`: extend `OPERATIONS` with the nine new `(method, path)` pairs so `test_every_contract_route_exists_in_the_app` fails first; add conformance cases that drive the real app and validate every response with the existing `validate_response` helper: `test_character_page_reads` (create a person; `GET /api/people/{id}` still valid; `GET /edits` returns `enabled` and `jobs` as a list; `GET /reference-sets` returns `[]`; with a saved look seeded by writing a completed job into the temporary library exactly the way `tests/test_web_edits`-style fixtures do, or by the real edit flow with the fake provider from `tests/support.py`, the list shows it with `saved: true`, `GET .../preview` is an image and `GET .../thumbnail` is `image/webp`; with a reference set created through the real `POST /reference-sets` route and a tiny sheet image, the list shows it and each of its views is served), `test_default_photo_round_trip` (`PUT` with the marker returns the new value and `GET /api/people/{id}` agrees; without the marker 403; unknown photo 400), `test_description_round_trip` (set, read back; 4000 characters accepted, 4001 gives 422; whitespace trimmed; no marker 403), `test_profile_round_trip` (`GET`, `PUT` a subset, an unknown value 422, an extra field 422, no marker 403).
- [ ] **Step 2: Run** `venv/bin/python -m unittest tests.test_client_contract -q`. Expected: FAIL.
- [ ] **Step 3: Add the routes, schemas and parameters to the contract** (bump `info.version` to `1.1.0`). Responses must match what the app really returns; do not weaken a schema to make a test pass.
- [ ] **Step 4: Run** the contract tests, the full suite once and `venv/bin/ruff check .`. Expected: PASS, clean.
- [ ] **Step 5: Commit** `git add contracts tests docs && git commit -m "Publish the character page routes in the client contract"`.

---

### Task 2: Proxy the new routes in ImageBot

**Files (ImageBot worktree):**
- Modify: `studio.py` (`ALLOWED`, route methods), `tests/fixtures/portrait-studio-client-api-v1.json` (byte copy), `README.md` (one line listing what the phone can do)
- Test: `tests/unit/test_studio_proxy.py`

**Interfaces:**
- Consumes: Task 1's contract.
- Produces: the proxy forwards exactly the nine new routes plus the existing eight; `PUT` is now a supported method on the catch-all and is streamed/forwarded like POST (JSON body, `Content-Type` and `Content-Length` preserved, marker overwritten); `UUID` patterns for `job_id`/`set_id` and an alternation for `view`; anything else still 404; the 64 MiB body cap unchanged.

- [ ] **Step 1: Copy the fixture** (`cp` from the Portrait Studio contract; verify `cmp`).
- [ ] **Step 2: Write the failing tests:** the existing loop over every fixture route and method now includes the new routes and must proxy them (fails until `ALLOWED` is extended); `test_put_forwards_body_and_marker` (a `PUT /api/studio/people/ada/description` with `{"description":"x"}` reaches the fake upstream as `PUT /api/people/ada/description` with the JSON body byte-identical, the marker set to `person-package` even when the client sends another value, and the response status and JSON returned); `test_put_rejects_unknown_paths` (`PUT /api/studio/people/ada/name`, `PUT /api/studio/people/ada/default-photo/x`, `PUT` to a GET-only route all 404 with zero upstream calls); `test_view_and_uuid_patterns` (`reference-sets/<uuid>/front` allowed; `/bad` view, a non-UUID set id, an extra segment, encoded separators `%2f` all 404 with zero upstream calls); `test_edit_job_routes_require_uuid`.
- [ ] **Step 3: Implement** the allowlist entries and the `PUT` method. Run `venv/bin/python -m pytest tests/unit/test_studio_proxy.py -q`. Expected: PASS.
- [ ] **Step 4: Commit** `git commit -m "Proxy the character page routes"`.

---

### Task 3: Studio API client methods

**Files (ImageBot worktree):**
- Modify: `static/js/studio-core.js`
- Test: `tests/node/studio-core.test.js`

**Interfaces:**
- Consumes: `createStudioApi({request})` as it exists (injected `request(path, options)`; read it first).
- Produces on the object returned by `createStudioApi`: `getPerson(id)` → `{person, profile_options, default_photo}`; `listLooks(id)` → `{enabled, jobs}` where `jobs` is filtered by the caller; `listPoseSets(id)` → array; `photoBlobPath(id, photo)` (original still path → `/people/{id}/stills/{file}`) and `lookPaths(id, jobId)` → `{preview, thumbnail}`; `poseViewPath(id, setId, view)`; `setDefaultPhoto(id, photo)` → `{default_photo}`; `saveDescription(id, text)` → `{description}`; `getProfile(id)`; `saveProfile(id, fields)`; `photoTiles(person, default_photo, jobs)` → ordered array of `{key, label, kind: 'original'|'look', isDefault, thumbPath, fullPath}` implementing the label and ordering rules in Global Constraints. `saveDescription` rejects with `StudioError` (message `'Description must be 4000 characters or fewer.'`, no request sent) when over the limit.

- [ ] **Step 1: Write the failing tests** in `tests/node/studio-core.test.js` using the existing fake `request`: path and method for each call (PUT bodies are JSON strings with `Content-Type: application/json`); `photoTiles` ordering (canonical first, other originals in order, only saved looks, default badge on the matching original or on `look:<id>`, no badge when the default points to a missing look); labels `Original · Canonical`, `Original · Reference 1`; description limits at 4000 and 4001; whitespace-only text is sent trimmed as an empty string (the server accepts it) — decide and pin it in the test; encoding of still filenames like `Photo.JPG` and names with spaces.
- [ ] **Step 2: Run** `node --test tests/node/studio-core.test.js`. Expected: FAIL.
- [ ] **Step 3: Implement** the methods and `photoTiles`. Run the node test again, `node --check static/js/studio-core.js`. Expected: PASS.
- [ ] **Step 4: Commit** `git commit -m "Add character page calls to the Studio client"`.

---

### Task 4: The character page screen

**Files (ImageBot worktree):**
- Modify: `static/js/studio.js`, `static/css/app.css`, `static/sw.js` (release stamp via the tool)
- Test: `tests/browser/studio.spec.js` (extend; reuse its mock helpers)

**Interfaces:**
- Consumes: Task 3's client methods and the existing list/form panel switching in `studio.js`.
- Produces (DOM ids and classes the tests use): list cards become buttons that open the page; `#studio-person` panel with `#studio-person-back` (labelled `Back`), the name as a heading, `#studio-photos` grid of `button.studio-photo` tiles (`data-photo` = tile key, label text under the thumbnail, a `Default` badge element `.studio-default`), `#studio-photo-viewer` (large image, `#studio-make-default` labelled `Make default`, disabled when that photo is already default, `#studio-viewer-close` labelled `Close`), `#studio-looks-note` (message when looks cannot load), `#studio-poses` (sections per reference set with the name and four view images in the order close-up, front, side, back, falling back to nothing for views missing; empty text `No poses yet. Create them in the desktop app.`), `#studio-description` textarea with a character counter and `#studio-save-description` (`Save`), `#studio-profile` with a `<select>` `#studio-profile-<field>` for each of the seven fields (options from `profile_options`) and `#studio-save-profile` (`Save profile`), each section showing its own status/error text. All images load through the authenticated blob helper already used for list thumbnails; blob URLs are revoked when the page closes or the person changes.

Behaviour: opening a character shows the name immediately and loads person, looks, poses and profile in parallel; each section handles its own failure (Review Focus 2) so one failing call never blanks the page; Back returns to the list with the search text and scroll position kept; tapping a photo tile opens the viewer; `Make default` sends one `PUT` (button disabled while in flight), then updates badges from the response; description save sends one request (button disabled while in flight), shows `Saved.` or the server's `detail`, and keeps the typed text on failure; profile save sends only the changed fields.

- [ ] **Step 1: Write the failing Playwright tests** (desktop and phone projects): `tapping a character opens its page with photos, poses and details` (mocks for all calls; asserts tile labels and order, the Default badge, pose tiles in order); `empty states` (no looks, no sets: readable text, no error banner); `looks failure keeps the originals` (mock `/edits` 502 and again `enabled:false`); `make default updates the badge from the response` and `a 400 keeps the badge and shows the detail`; `description saves once on double tap`, `4001 characters blocks the request and shows the limit`, `failed save keeps the text`; `profile saves only changed fields`; `Back keeps the search text`; `blob URLs are revoked on leaving the page` (spy on `URL.revokeObjectURL`); `a still named Photo.JPG loads`; `session expiry keeps the typed description` if the existing re-auth path allows it (otherwise assert the text survives the error). Show them failing first.
- [ ] **Step 2: Implement** the screen in `studio.js` using the file's existing helpers (`el`, `TEXT`, request and blob helpers); add new strings to `TEXT`; scope all CSS under the Studio view so no other view changes (a previous change restyled the top bar buttons by accident). Run `venv/bin/python tools/release.py` then `--check`.
- [ ] **Step 3: Run** `npx --prefix tests playwright test --config tests/playwright.config.js tests/browser/studio.spec.js tests/browser/app.spec.js` (both projects) and `node --check static/js/studio.js`. Expected: PASS.
- [ ] **Step 4: Commit** `git commit -m "Add the character page to the Studio tab"` including `static/sw.js`.

---

### Task 5: Real-services check, gates and hand-off

**Files:** none committed except `README.md` lines if a command is added.

- [ ] **Step 1: Hermetic real-services smoke.** Using the helpers in `/home/browe/generalchannel/projects/studio-embed-acceptance/lib/services.mjs` as a pattern (start Portrait Studio and ImageBot on free ports against a temporary library, token file and env; never the live services or ports 8080, 8090, 8091, 6381; clean up on every exit path), write a throwaway script outside both repositories (under `/home/browe/generalchannel/scratch/phone-character-smoke/`, not committed) that logs in to ImageBot, creates a character with a photo through the proxy, then calls through the proxy: person detail, edits list, reference-sets list, `PUT` default photo (to the canonical still), `PUT` description (and reads it back), `GET`/`PUT` profile; seed one saved look and one reference set by calling Portrait Studio's own write routes on the temporary instance if that is possible with tiny fixtures, otherwise report that those two were not exercised end to end. Report each call's status. Expected: all 2xx and values round-trip.
- [ ] **Step 2: Gates once:** Portrait Studio full suite and `ruff`; ImageBot `venv/bin/python tools/check.py`; boundary check (`git diff master...HEAD` added lines in ImageBot contain no path to or import of Portrait Studio; Portrait Studio has no ImageBot-specific code).
- [ ] **Step 3: Stop.** Do not merge, push `main`/`master`, restart services or deploy. Report branches, counts and smoke results to the controller.
