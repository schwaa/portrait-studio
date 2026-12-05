# Portrait Studio design

Portrait Studio is a standalone character library for people making AI films, shorts, or episodic shows. Save a character once and pass a copy to whichever tools need them. The public interchange contract is the [person package](person-package.md), not a Slate cast entry.

## Two interfaces, one library

| Interface | Jobs it supports |
| --- | --- |
| ImageBot PWA (optional future client) | Create characters and request edits against the shared API; not part of the standalone distribution. |
| Portrait Studio web UI | Manage the full character library and looks; organize shows and episodes; select returning and guest cast; send a cast to a Slate film. |

Episode planning stays in the standalone web UI. ImageBot is an optional private client, not a dependency. Its button, proxy, workflow picker, gallery, and private tools belong in ImageBot, not this repository.

## Character workflow

1. Create a character with a name, description, and canonical portrait.
2. Find a character by name or traits. Open the character and select an original or alternate photo in the strip beside the main image (below it on mobile). Run a workflow on the selected photo; a finished image becomes a new alternate without changing earlier photos.
3. Choose ordered reference stills for the look. Keep individual views as assets; a character-sheet collage is a separate deliverable.
4. Pick an episode, the matching Slate film, and the returning or guest characters. Choose the look and stills each character should use.
5. Review and send that cast. The film gets its own cast entries. Changing a library character afterward does not silently recast past episodes.

### Character profile and search

- Profile: safety classification, gender, build, height, skin tone, eye color, and hair color. Fields start unknown or unclassified. With a configured Vision provider, missing visible traits can be filled from fixed options. Existing values and manual corrections are preserved; height is not estimated by Vision.
- Search combines name and description matching with trait filters. Trait filters match the same original or alternate profile and show which photo matched.
- On the character page, select a photo before running a workflow. If a workflow needs an outfit reference, upload it or choose a gallery photo. Upscaling lets you compare the before and after and explicitly save an alternate.

### Workflow setup

On the separate **Settings → Workflows** screen, set the standalone ComfyUI endpoint and register trusted API-format workflows, including the input/output mappings needed to show the right controls on the character page. The person configuring ComfyUI installs the required models, custom nodes, and LoRAs. Saving a preset doesn't contact the server, install dependencies, or queue a render.

## Milestones

1. **Person package:** Import an existing folder into a local library and export an independent copy. Verify that identity, metadata, canonical still, reference order, and image bytes survive without any provider running.
2. **Character-first editing:** Build searchable profiles, appearance edits, outfit swaps, and standalone ComfyUI workflow settings.
3. **Episode casting:** Use the same person data to cast into Slate films. Preserve ordered references and existing actors.
4. **Advanced tools:** Character sheets, portable reference sets, video-frame import, batch preparation, and optional Studio H3 training. Character blending still requires compatible models and is not a preview requirement.

Phone creation is an ImageBot milestone after package support exists, not a release gate for Portrait Studio.
