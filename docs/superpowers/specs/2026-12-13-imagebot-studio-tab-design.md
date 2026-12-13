# ImageBot Studio tab, step one: create a character from the phone

Status: design for approval. Date: 2026-12-13.

## Intent

The owner wants to use Portrait Studio from the ImageBot phone PWA. Not every photo in the ImageBot gallery belongs in Portrait Studio, so characters move in and out deliberately, not automatically. The first step is a new **Studio** tab in ImageBot where a photo or a video taken on the phone becomes a new Portrait Studio character.

Portrait Studio (`projects/portrait-studio`) and ImageBot (`/home/browe/generalchannel/imagebot`) are, and stay, two independent code bases and Git repositories. They share a network contract and nothing else.

## Goals

- A new **Studio** tab in the ImageBot PWA, added beside the existing Portraits gallery. Portraits is not changed or replaced.
- **New character** from a **Photo** (camera or phone library) or a **Video** (clip, then a chosen frame).
- A basic character list (thumbnail, name) so the owner sees what was created.
- The phone talks only to ImageBot. ImageBot reaches Portrait Studio through a thin, allowlisted, authenticated proxy.
- Portrait Studio publishes a small versioned API contract that either side tests against, so drift fails a test.

## Non-goals (step one)

- Editing a character, running workflows, profiles, looks, reference sets, casting, training.
- **Send to Studio** from the ImageBot gallery and **export back to the gallery**. These are step two and reuse the same proxy.
- Replacing the Portraits gallery.
- A user/account system in Portrait Studio.
- A Portrait Studio service token. ImageBot and Portrait Studio run on the same host today (ImageBot listens on `0.0.0.0:8090`, Portrait Studio on loopback), so loopback plus the Host and marker checks is enough. Add a token only if ImageBot moves to another host.
- Trimming or transcoding video inside the app. The owner trims clips on the phone before uploading; the tab only needs to grab one frame from a clip of a few seconds, so Portrait Studio's 64 MiB and 120 s limits stay.
- Offline queuing of uploads.

## Anti-goals

- Any import, symlink, shared module, shared file, shared virtualenv or shared data directory between the repositories. ImageBot never reads or writes the Portrait Studio library; Portrait Studio never knows ImageBot exists (no ImageBot-specific routes, headers or code paths; the contract is client-agnostic).
- The proxy becoming a general open relay to Portrait Studio.
- Exposing Portrait Studio beyond its current loopback or trusted-LAN binding because of this feature.
- Duplicating Portrait Studio business rules in ImageBot (limits come from the server's responses; client checks are only early rejection for UX).

## Constraints from the code as it is

- Portrait Studio has no sign-in. It rejects any `Host` other than loopback or its bind address, requires `X-Portrait-Studio: person-package` on state-changing routes, and serves a CSP of `default-src 'self'`.
- Portrait Studio limits: request bodies and clips 64 MiB, video 120 s and at most 4096x2160, 32 stills per character, name 200 and description 4000 characters, PNG/JPEG/WebP stills only (by file suffix). Video needs `ffmpeg` and `ffprobe` on the Portrait Studio host (503 otherwise).
- ImageBot is a FastAPI app with a bearer-token login (`verify_token`), an existing proxy pattern (`/chat` keeps the upstream key server-side), vanilla JS with no bundler, and sections wired through `navigateTo`, `view-<name>` containers, and the sidebar. It already shrinks picked photos on the device with a canvas re-encode. Static shell changes are live deployments, gated by `tools/check.py` and `tools/release.py`.
- ImageBot data and credentials live outside the repository (`IMAGEBOT_DATA_DIR`, the General profile `.env`).

## Approaches considered

| Approach | Trade-off | Decision |
| --- | --- | --- |
| **A. ImageBot proxies an allowlisted Portrait Studio API** | One login and one URL for the phone; Portrait Studio stays on loopback; no CORS. Costs a phone-first UI inside ImageBot and a proxy that must handle uploads and images. | **Chosen** |
| B. Phone calls Portrait Studio directly | Needs a real auth system in Portrait Studio, a second exposed origin with CORS and certificates. Much larger security surface. | Rejected |
| C. Iframe the Portrait Studio UI | Almost no code, but the UI is not phone-first and ImageBot is not using the API. | Rejected (stopgap only) |

## Design

```mermaid
flowchart LR
    Phone[Phone PWA: Studio tab] -->|ImageBot bearer token| IB[ImageBot /api/studio/*]
    IB -->|allowlist, marker header, optional service token| PS[Portrait Studio /api/*]
    PS --> Lib[(Portrait Studio library)]
```

### Portrait Studio side (contract only; no ImageBot code)

1. **Published contract.** Add `contracts/client-api-v1.json`: an OpenAPI 3.1 document we author and maintain ourselves for the client-usable routes, with request and response schemas, multipart fields, the marker header and the limits. FastAPI's generated schema cannot express these (several routes read the raw request and have no response models), and routes stay as they are. Two tests keep it honest: (a) every contract path, method and path/query parameter exists in `app.openapi()` and the reverse for the contract's prefixes; (b) a conformance test drives the real app through the contract's step-one flow (multipart create with the contract's fields, list, thumbnail, clip upload, preview, discard) and validates each response against the contract's schema. Changing a route without updating the file and `info.version` fails a test. Step-one routes:
   - `GET /api/people` (list, search, paging), `GET /api/people/{id}`, `GET /api/people/{id}/stills/{filename}` and `.../thumbnail`
   - `POST /api/people/create` (multipart: `name`, `description`, `canonical_index`, `files`)
   - `POST /api/video-frames` (raw clip body), `GET /api/video-frames/{id}/preview?at=<ms>`, `DELETE /api/video-frames/{id}`
   - The marker header requirement and the limits above are part of the contract text.
2. No other behavior changes. Existing routes keep their shapes. The clip limit stays 64 MiB and 120 s.

### ImageBot side (no Portrait Studio code)

1. **Proxy router** `studio.py` mounted in `web.py`, prefix `/api/studio`, every route behind `verify_token`:
   - Forwards only an explicit allowlist of (method, path pattern) pairs matching the contract; everything else is 404.
   - Upstream base URL from runtime setting `PORTRAIT_STUDIO_URL` (default `http://127.0.0.1:8091`).
   - Adds `X-Portrait-Studio: person-package`; sets `Host` to the configured upstream; drops the client's `Authorization`, cookies and hop-by-hop headers; never follows redirects; bounded connect/read timeouts.
   - Streams request bodies (clips) with a hard cap equal to the contract's clip limit and streams responses (images); passes upstream JSON error `detail` and status through; maps an unreachable upstream to `502 {"detail": "Portrait Studio is not reachable."}`.
2. **Studio tab** (`static/js/studio.js`, a `view-studio` section, nav entry, `navigateTo` loader, service-worker cache scope updated if required). Phone-first, vanilla JS like the rest of the shell:
   - **List:** search box, thumbnail grid with name, paging, pull to refresh. Thumbnails load through `fetch` with the bearer token and blob URLs (an `<img src>` cannot send the header).
   - **New character:** name, optional description, source toggle.
     - **Photo:** file input (`accept="image/*"`, camera allowed). The existing `downscaleFiles` is not suitable: it passes files under 2 MB through untouched (a small HEIC would be rejected) and shrinks larger ones to about 2 MB, which would cost the canonical still its resolution. Studio gets its own preparation step: PNG, JPEG and WebP pass through unchanged; anything else (HEIC and similar), or anything over 16 MiB, is re-encoded through a canvas to JPEG at quality 0.92 with the longest edge capped at 4096 px; if decoding fails the user sees a clear error instead of a silent fallback. Then `POST /api/studio/people/create` with `canonical_index=0`.
     - **Video:** reject early when the file is over the clip limit or longer than 120 s (read from the video element metadata) with a clear message; otherwise upload the clip with progress, show the returned preview frame with a scrubber over `duration_ms` (debounced `preview?at=`), then on Create fetch the chosen frame as PNG, `POST create` with it as the canonical still, and `DELETE` the clip session. Discarding or leaving the screen deletes the session.
   - Errors from the server are shown verbatim; "Portrait Studio is not reachable" shows an offline state with retry. A failed create never leaves the clip upload dangling.
   - Create is not idempotent on the server (each call mints a new character). The Create button is disabled while a request is in flight; after a network failure with no response, the screen refreshes the list and asks before retrying, since the character may already exist.
3. ImageBot keeps a vendored copy of the published `client-api-v1.json` (data, not code, with its version recorded) used only by tests to verify the proxy allowlist and to build the fake upstream. Updating it is a deliberate, reviewed step.

### Boundary rules (enforced, not just agreed)

- No cross-repo imports, paths or shared storage. A test in each repo may not reference the other repo's directory.
- The only coupling is the HTTP contract and one vendored JSON file in ImageBot.
- Each repo gets its own branch, review, commit and release. Portrait Studio ships first.

## Testing

- **Portrait Studio:** the two contract tests above and the existing suite. Run with `venv/bin/python -m unittest discover -s tests` and `ruff check .`.
- **ImageBot:** unit tests for the proxy against an in-process fake upstream (allowlist, header stripping, marker injection, body cap, redirect refusal, upstream error mapping, 502 offline); node tests for client-side limit checks and the frame-scrub logic; a Playwright phone-viewport test with mocked proxy responses for photo create, video create and the offline state. Gate: `venv/bin/python tools/check.py`; run `tools/release.py` after shell asset changes. Develop in a branch or worktree because static changes are live.
- No test contacts real providers or creates real characters in the user's library.

## Decided by the owner

- Add a new Studio tab; do not replace Portraits yet.
- The two code bases never mingle.
- Step one is create-from-photo-or-video from the phone; Send to Studio is step two.

## My calls (correct any)

- Allowlisted proxy in ImageBot rather than a generic relay.
- Oversize or over-length video is rejected on the phone with a clear message, not trimmed.
- No service token in step one (same host); revisit if ImageBot moves.
- ImageBot vendors the contract JSON for tests only.
- Photos keep their resolution; only unsupported or over-16 MiB images are re-encoded.
- The contract is a maintained file verified by two tests, not generated from the app.

## Decided after the builder check

- Keep the 64 MiB clip cap. The owner trims on the phone; clips are a few seconds and only one frame is needed.
- Unanswered, so the builder must verify rather than assume: if the phone reaches ImageBot through a tunnel or reverse proxy, that layer's body limit must be at least 64 MiB. The plan includes a manual check of a near-limit clip from the phone.

## Left to the builder

- Exact JSON shape handling for the list view (read it from the contract), paging size, grid layout and visual polish.
- Whether the contract file is generated by a small script or a test helper.
- Progress UI for the clip upload and service-worker details.
