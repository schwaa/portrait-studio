# Portrait Studio architecture

## Current implementation

The standalone FastAPI app serves a searchable library, photo and video-frame import, original and look-specific profiles, character sheets and crops, portable package export, and show and episode plans. Optional connectors register standalone ComfyUI workflows, fill traits through a Vision server, and connect to Imagination Studio for Qwen edits, casting, and MiniMax H3 training. Each provider keeps its own queue.

## Public contract

A [person package](person-package.md) is an independent folder copy, not a shared database or a link to a provider's uploads. The core imports and exports packages without calling any provider. ComfyUI and Slate are optional backend connectors; the ImageBot client and its proxy are built in ImageBot's repository.

The client HTTP API is a published, versioned contract at `contracts/client-api-v1.json` (`info.version`). Changing a client-visible route requires updating that file and bumping `info.version`. Two tests enforce it: one checks that every contract path, method, and path or query parameter exists on the running app, and one drives the app through create, list, thumbnail, clip upload, preview, and discard and validates the responses of that exercised flow against the contract.

## Target deployment

```mermaid
flowchart LR
    Web[Standalone web UI] --> API[Portrait Studio FastAPI service]
    Phone[ImageBot PWA] --> Proxy[ImageBot same-origin backend]
    Proxy --> API
    API --> Store[Portrait Studio catalog and media]
    API --> Comfy[Configured ComfyUI]
    API --> Slate[Configured Imagination Studio]
    API --> Vision[Configured Vision endpoint]
```

The local app needs neither ImageBot nor Hermes. A DGX Spark can run Imagination Studio as an optional provider; it is not needed to install or use the library. The browser does not receive provider credentials.

## Ownership

| Owner | Data and responsibilities |
| --- | --- |
| Portrait Studio | Reusable character identities, portraits, looks, ordered reference images, show and episode cast plans, edit jobs, and export mappings. Keep working storage outside the source tree on a local filesystem; do not share a writable SQLite file or provider `uploads/` over the NAS. Transfer independent package copies instead. |
| ComfyUI | Executes configured image-edit workflows. Portrait Studio submits inputs, tracks the job, and saves an approved output as a character variant. |
| Imagination Studio | Films, their cast snapshots, shots, and production work. Use Studio's APIs rather than writing into its data directory. |
| ImageBot | Its existing PWA and the optional authenticated route to Portrait Studio. It does not own a second character catalog. |

## Remote listener

The process can serve the same app on two sockets. The local socket is the loopback (or private-LAN) listener and is unchanged: no cookie, and `frame-ancestors 'none'`. The remote socket is a second port for embedding the app in another origin. Which socket a request arrived on is `scope['server'][1]`, never the `Host` header.

On the remote port the checks run in this order: host allowlist (403), session cookie (401), settings block (403). Only `GET /session` skips the cookie check. That route verifies a single-use ticket, sets `ps_session`, and redirects to a same-origin path. Anything else on that port without a valid cookie is 401. With the settings block on (the default), settings pages and settings APIs then get 403; `POST /api/settings/vision/backfill` and `GET /api/studio/films` stay open. The local port never applies the block.

The remote port is cleartext HTTP unless the owner adds TLS in front of it. The signing secret is the environment variable `PORTRAIT_STUDIO_TICKET_SECRET` only; the app reads that name from the file in `[remote] secret_env_file` and does not store the value in config. The wire format is [session ticket v1](../contracts/session-ticket-v1.md).

## Configuration and access

- Portrait Studio owns its ignored local deployment configuration and runtime preset storage. The example's commented `[remote]` table names `therowebots.com` and the `.hermes` env-file path. It does not contain secrets. Imagination Studio and standalone ComfyUI have independent endpoints; **Settings → Workflows** edits only the standalone endpoint and presets. Edits select a stored workflow ID, never a client-supplied endpoint.
- Keep opt-in keyless HTTP for a trusted private LAN. When Studio requires a key, the backend takes it from `IMAGINATION_STUDIO_ACCESS_KEY` and uses HTTPS or an encrypted tunnel for remote authentication. No Hermes-specific config in the standalone app.
- The app binds to loopback by default. The explicit private LAN mode has no sign-in or per-user permissions: any device that can reach the app can read and change the library, change provider settings, and run jobs. Do not expose it to the internet, put it behind an unauthenticated public reverse proxy, or use it on an untrusted LAN.

## API and casting constraints

Expose the same character, look, reference image, and edit-job operations to both interfaces. The standalone web UI also uses the episode and export operations. Keep the contract independent of ComfyUI node IDs and Slate storage paths.

Profile traits and look-specific overrides are local library metadata outside the strict v1 person-package folder. Keep saved workflow revisions and provider job metadata local as well; exports remain portable snapshots.

Back up the library directory and every sibling folder beside it. User data: the library (person packages), `{name}-edits` (saved looks, profiles, and the default photo), `{name}-reference-sets` (character sheets and crops), `{name}-shows` (episode plans), `{name}-training` (LoRA records and weights), `{name}-workflows` (the ComfyUI endpoint and presets), and `{name}-vision/settings.json` (the vision server and model). Disposable, and safe to leave out of a long-term backup: the vision queue in `{name}-vision/queue.sqlite3`, `{name}-batches` (batch queue), `{name}-video-uploads` (temporary clips removed after a short TTL), and `{name}-reference-sets/.staging` (an in-progress sheet split). A person package is an interchange copy, not a full backup. It omits local traits, provider settings, show plans, and weights.

Slate casting builds a snapshot from the person's package metadata and selected library photos or looks. It uploads the stills through Slate's own API, front reference first, and appends a cast entry with a stable character ID. Repeating a cast leaves that snapshot alone. Film writes submit the loaded `updatedAt`; on `409`, the connector re-reads the film and reapplies only the append once. Subsequent library edits do not change the film. LoRA files are separate, tagged with their base model, and never included in the package.

Show plans are local JSON files beside the library. Each links existing Studio film IDs and stores recurring character IDs plus episode-specific guests and exclusions. Preview is read-only. Send uses the previewed plan revision and appends the missing people in a single film write; changing a plan only changes future previews and never removes existing film actors.

## Frontend events

Character-page scripts share `studio.view`, helpers hung off `studio`, and `showProfile` (registered with `onShowProfile` from `character.js`, called by `photos.js`). Cross-file notifications use these CustomEvents (`event.detail`):

| Event | Dispatched by | Heard by | Detail |
| --- | --- | --- | --- |
| `character-selected` | `character.js` after the person loads | `photos.js`, `reference-sets.js`, `training.js` | Person fields plus `defaultPhoto` and `requestedPhoto` |
| `character-photo-selected` | `photos.js` when the selected photo changes | `character.js`, `reference-sets.js` | Photo `{id, url, label, look?}` |
| `character-video-frame-saved` | `video-frames.js` after saving a frame onto a character | `jobs.js` | The new job |
| `create-character-video-frame` | `video-frames.js` from the library create dialog | `library.js` | `File` still to use as the canonical portrait |
| `character-sheet-options` | `jobs.js` after the edits listing loads | `reference-sets.js` | `{workflows, latest}` |
| `character-sheet-submitted` | `reference-sets.js` after a sheet generate request | `jobs.js` | The submitted job |
| `character-sheet-update` | `jobs.js` when a sheet job changes | `reference-sets.js` | The updated job |

`photos.js` owns the rail and default photo, `jobs.js` job cards and visible-tab polling, `upscale.js` the upscale dialog, `cast.js` both cast dialogs, and `edits.js` the edit form and outfit gallery. `ui.js` `renderNav()` fills each page’s empty `<nav>`.
