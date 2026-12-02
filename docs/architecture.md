# Portrait Studio architecture

## Current implementation

The standalone Python app serves a local-only connection screen and performs a read-only Slate film listing. The Spark's keyless LAN connection has been verified. The person package, character library, edits, and casting below are planned, not implemented.

## Public contract

A [person package](person-package.md) is an independent folder copy, not a shared database or a link to a provider's uploads. The core imports and exports packages without calling any provider. ComfyUI and Slate are optional backend connectors; the ImageBot client and its proxy are built in ImageBot's repository.

## Target deployment

```mermaid
flowchart LR
    Web[Standalone web UI] --> API[Portrait Studio FastAPI service]
    Phone[ImageBot PWA] --> Proxy[ImageBot same-origin backend]
    Proxy --> API
    API --> Store[Portrait Studio catalog and media]
    API --> Comfy[Configured ComfyUI]
    API --> Slate[Configured Imagination Studio]
```

The Spark is a deployment target, not a requirement. FastAPI is the target API framework; the current connection screen uses the Python standard library. Standalone users do not need ImageBot or Hermes. The browser never receives provider credentials or talks directly to ComfyUI or Imagination Studio.

## Ownership

| Owner | Data and responsibilities |
| --- | --- |
| Portrait Studio | Reusable character identities, portraits, looks, ordered reference images, show and episode cast plans, edit jobs, and export mappings. Keep working storage outside the source tree on a local filesystem; do not share a writable SQLite file or provider `uploads/` over the NAS. Transfer independent package copies instead. |
| ComfyUI | Executes configured image-edit workflows. Portrait Studio submits inputs, tracks the job, and saves an approved output as a character variant. |
| Imagination Studio | Films, their cast snapshots, shots, and production work. Use Studio's APIs rather than writing into its data directory. |
| ImageBot | Its existing PWA and the optional authenticated route to Portrait Studio. It does not own a second character catalog. |

## Configuration and access

- Portrait Studio owns its ignored `config.toml`. The example contains no deployment addresses. Each connector has its own configured URL; the ComfyUI URL is not derived from the Studio URL.
- Keep opt-in keyless HTTP for a trusted private LAN. When Studio requires a key, the backend takes it from `IMAGINATION_STUDIO_ACCESS_KEY` and uses HTTPS or an encrypted tunnel for remote authentication. No Hermes-specific config in the standalone app.
- The current web screen binds to loopback. Decide service authentication and network access before exposing the backend beyond loopback. For the PWA, ImageBot should authenticate the phone session and proxy to a deployment-configured Portrait Studio origin. A keyless Studio connection does not imply a keyless Portrait Studio API.

## API and casting constraints

Expose the same character, look, reference image, and edit-job operations to both interfaces. The standalone web UI also uses the episode and export operations. Keep the contract independent of ComfyUI node IDs and Slate storage paths.

Slate casting reads a person package, uploads its stills through Slate's own API, and merges only the intended cast entries into the target film. Use stable character IDs for duplicate-free retries. Preserve unrelated cast, shots, and metadata. The deployed Slate client sends the loaded `updatedAt` with whole-film saves and expects a `409` on stale writes; verify that contract before trusting a live write. On conflict, re-read and reapply only the intended cast change, never resend the stale film. The exported film cast is independent: subsequent library edits must not change it. LoRA files are separate, tagged with their base model, and never included in the package.
