# Portrait Studio design

Portrait Studio is a standalone character library for people making AI films, shorts, or episodic shows. Save a character once and pass a copy to whichever tools need them. The public interchange contract is the [person package](person-package.md), not a Slate cast entry.

## Two interfaces, one library

| Interface | Jobs it supports |
| --- | --- |
| ImageBot PWA | Create a character from a portrait, request an image edit, and save an approved result as an alternate look. |
| Portrait Studio web UI | Manage the full character library and looks; organize shows and episodes; select returning and guest cast; send a cast to a Slate film. |

Episode planning stays in the standalone web UI. ImageBot is an optional private client, not a dependency. Its button, proxy, workflow picker, gallery, and private tools belong in ImageBot, not this repository.

## Character workflow

1. Create a character with a name, description, and canonical portrait.
2. Request an edit such as a hair color or skin tone change. Portrait Studio sends the edit to ComfyUI. Save the chosen output as a look without changing the canonical portrait.
3. Choose ordered reference stills for the look. Keep individual views as assets; a character-sheet collage is a separate deliverable.
4. Pick an episode, the matching Slate film, and the returning or guest characters. Choose the look and stills each character should use.
5. Review and send that cast. The film gets its own cast entries. Changing a library character afterward does not silently recast past episodes.

## Milestones

1. **Person package:** Import an existing folder into a local library and export an independent copy. Verify that identity, metadata, canonical still, reference order, and image bytes survive without any provider running.
2. **Standalone editing:** Use a configured ComfyUI connector to edit a portrait and save a variant without changing the original. Verify the variant survives reopening the app.
3. **Episode casting:** Use the same person package through the Slate connector. Cast a recurring character into two disposable films and a guest into only the second. Verify reference order, preservation of existing cast, concurrent saves, and duplicate-free retries.
4. **Advanced tools:** Add character sheets and optional LoRA workflows. Train or blend only with compatible base models. Keep weights out of person packages.

Phone creation is an ImageBot milestone after package support exists, not a release gate for Portrait Studio.
