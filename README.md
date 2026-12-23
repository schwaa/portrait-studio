# Portrait Studio

Portrait Studio is a standalone character library for AI films and shorts. Keep portraits and reusable reference sets on your own machine, and import or export independent person packages. The `0.1` preview is for a single trusted operator or a trusted private LAN; ImageBot, Hermes, and a GPU are not required for the core library.

## Project documentation

- [Product design](docs/design.md): character and episode workflows, UI scope, and milestones.
- [Architecture](docs/architecture.md): deployment, provider boundaries, configuration, and casting.
- [Person package contract](docs/person-package.md): the versioned folder format and copy semantics.

## Import and export a person

Use a local library folder outside the checkout. Neither command needs the web app, a network connection, or provider credentials.

```sh
venv/bin/python person_package_cli.py --library "$HOME/.local/share/portrait-studio/people" import /path/to/incoming-package
venv/bin/python person_package_cli.py --library "$HOME/.local/share/portrait-studio/people" export person-mara /path/to/new-package
```

Import uses the ID in `person.json`; export takes that ID and a new folder path whose parent already exists. Neither command overwrites an existing package.

## Run locally

**Requirements:** Python 3.12+ and [uv](https://docs.astral.sh/uv/). The preview is verified on Linux. Install FFmpeg and FFprobe on the machine running Portrait Studio if you want to import frames from video; you do not need them for photo or package import.

```sh
UV_PROJECT_ENVIRONMENT=venv uv sync --frozen
venv/bin/python portrait_studio.py
```

Open <http://127.0.0.1:8091/>. Try **New character → Photos**, choose a PNG, JPEG, or WebP, and save it. On the character page, choose **Export character package**. Unzip it to get the folder accepted by the offline CLI and **Library → Import package**. To test importing a package you just exported, use a separate empty library; the same ID cannot be imported twice. Still uploads are limited to 32 photos and request bodies to 64 MiB, including multipart overhead.

The web app and CLI can use the same local library. The web default is `$XDG_DATA_HOME/portrait-studio/people` or `~/.local/share/portrait-studio/people`; use `--library` to override it. The prototype binds to loopback by default.

To test from another device on a trusted LAN, run `venv/bin/python portrait_studio.py --host YOUR_PRIVATE_IPV4` and open `http://YOUR_PRIVATE_IPV4:8091/`. Use the server's private address, not `0.0.0.0`. The prototype has no sign-in; anyone who can reach that address can use the library. Do not port-forward it to the internet.

### Optional: connect Imagination Studio

If you use Imagination Studio, copy `config.example.toml` to `config.toml` if it does not already exist. Set `studio.url` to your Studio address. Choose the mode that matches your installation:

- **Trusted private LAN, no key:** set `studio.auth = "none"`. Plain HTTP works, and Portrait Studio never reads or sends an access key in this mode. Only use it when access to your Studio is restricted to a network you trust.
- **Key required (default):** leave `studio.auth = "required"` and supply `IMAGINATION_STUDIO_ACCESS_KEY` through the process environment or secret manager. Get the key from **Imagination Studio → Settings → Access key**. Use HTTPS or an encrypted tunnel forwarding to a loopback IP; Portrait Studio does not send the key over remote plain HTTP. It also checks that the remote Studio actually requires the key.

Neither Hermes nor ImageBot is required.

Open **Studio connection** in the app to run the read-only film-list check. Restart Portrait Studio after changing the config or key. Pass `--config` to read a different file.

### Optional integrations

| Feature | Requires |
| --- | --- |
| Local portraits, search, crops, and package import/export | No provider or GPU |
| Video frame import | FFmpeg and FFprobe on the app host |
| Custom edits, sheet generation, batch rendering, and upscaling | A configured standalone ComfyUI with the nodes and models named by each registered workflow |
| Automatic traits and descriptions | An image-capable OpenAI-compatible Vision endpoint |
| Film and episode casting, Studio edits, and H3 LoRA training | A configured Imagination Studio with the corresponding feature available. H3 training is an optional Spark integration. |

Only configure services and workflow graphs you trust. Registered graphs run on your ComfyUI; they are not sandboxed by Portrait Studio. Analysis and render jobs copy selected images to the configured provider. The app does not ship model weights, custom nodes, or a character library. Package images retain embedded metadata, so inspect images before sharing a package publicly.

The **Actor library** (`/library`) is a portrait grid. Search by name or description, use the trait filters, and sort or jump to a results page. Cards show the matching look when a trait search matches an alternate. Open a card for the photo workspace; **Back to library** restores the search, filters, and page. Profile traits and look overrides are local, not part of the v1 package.

On a character page, select an original or alternate, then choose **Edit photo**. For **Outfit swap (reference image)**, upload a PNG, JPEG, or WebP (up to 16 MiB) or search for an outfit photo in the gallery. The person and outfit previews show the inputs before you press **Go**. Successful jobs add a new photo automatically without changing the original. Each photo has its own profile and package download; new results start unclassified. Jobs and looks live in `<library>-edits`, and outfit references aren't included in exports.

To permanently remove a generated alternate, select it and choose **Delete render → Delete permanently**. This deletes only its local Portrait Studio files. Original photos and copies held by render providers are unaffected.

Select an original or saved look and choose **Make default** to use it as the library thumbnail, opening photo, batch input, and first episode-casting reference. A matching look from a trait search still opens directly. This does not change the portable package’s canonical still or existing film copies. Deleting the default look restores the original canonical photo.

Choose **Split Krea2 sheet** on a character page to split the selected image or an uploaded sheet. Preview and adjust the four crops, then save a reference set. The full sheet stays available and the character’s default photo does not change. **Cast reference set** sends either **Close-up + Front** or **Front + Side**, in that order, to an existing film. It does not replace a character that is already in the film.

Register a single-image ComfyUI preset as **Krea2 character sheet**, then choose **Generate Krea2 sheet** on a character. The job uses the default photo and saves the full sheet and four crops under **Reference sets**. **Adjust crops** saves a new set from the same sheet without rendering again. In **Shows & episodes**, assign a saved reference set and pair to each character who needs one, then save and preview the plan before sending it.

Open **Vision** to set an OpenAI-compatible server URL and image-capable model. **Test connection** lists the server’s models without sending a photo. Once configured, new character uploads, person-package imports, and saved renders are analyzed in the background. Descriptions are about the character’s appearance, not the shot. The canonical photo is analyzed before the other original references, and saved looks get their own searchable traits. Manual edits and existing values are never overwritten. Clear the model to pause the queue.

For existing photos, choose **Analyze now** on a character page to prioritize the selected photo and fill its missing values. **Fill missing traits** in the library checks all characters (not just the current search), using one canonical photo per untagged original profile and checking each untagged alternate separately. A profile with any real trait is skipped by the library scan.

Open **Batches** to import loose photos as one character per file, or choose a folder of character subfolders and unpacked person packages. A photo named `front` or `canonical` is preferred for ordinary folders; otherwise the first filename is used. Packages keep their canonical still. Generic batch imports skip matching sets of photo bytes from earlier batch imports; packages skip matching character IDs. The report lists all imports, skips, and failures. In **Prepare**, choose characters and a registered single-photo ComfyUI workflow. The batch continues in the background and adds each result as an alternate, leaving the original in place.

For a sheet batch, choose **Krea2 reference sheets** as the batch type. Results save the full sheet and four crops for each character. Use **Preview crops** in the batch results and follow **Open set and adjust crops** to save a corrected set without rerendering. **Select failed for retry** keeps successes out of the next batch.

In **Actor library → New character**, choose **Video** as the portrait source to upload a clip and pick a frame. The selected frame becomes the canonical portrait; the clip is not kept. On an existing character, **Import frame from video** saves an alternate instead.

On a character page, **Train LoRA** uses the Imagination Studio configured on **Connection**. Select at least eight distinct originals, alternate looks, or reference crops for a MiniMax H3 character LoRA. Enter a trigger word and start when Studio’s queue is idle. On the Spark, Studio stops ComfyUI to free memory during training. The finished LoRA appears in Studio; use **Save trained weights** to keep a separate copy in the character’s training record. H3 weights are not included in person packages and do not work with image models such as Krea 2.

Choose **Cast in Imagination Studio** on a character page, select an existing film, then choose the front reference and any additional photos. **Cast character** copies the name, description, and ordered images into the film. Casting the same character again leaves the existing film copy alone. Later library changes don’t update the film.

In the cast picker, paste a book or episode description and choose **Find matches** to rank up to 96 actors with the Vision model (text only; filters apply first, and ranking is a suggestion from recorded descriptions and traits). **+ New actor from this** (or **Describe** under **New character** in the library) renders four candidates with Studio’s Qwen picture model, which is licensed for research and non-commercial use; only the one you save joins the library. **Compare outfits** tries one outfit description or photo on up to eight actors; nothing is kept as a look unless you choose **Save look**.

Portrait Studio opens on **Shows & episodes**. Create a show and add episodes with a title and a pitch. **+ Add cast** opens a photo picker with the same trait filters as the library; add each actor as a show regular or an episode guest, then give guests their role and why they fit. Drafts are local and need no Imagination Studio connection; titles, pitches, and guest notes are never sent to Studio. To hand off a cast, link the episode to an existing Studio project. If an actor has a saved reference set, their cast card offers **Photos sent to Studio** for that episode. **Save plan → Preview cast → Send this episode** adds only missing actors. Without that choice, the default photo is sent first, followed by the remaining originals. Existing film copies are not replaced.

**Workflow settings** is separate: save a standalone ComfyUI base URL, upload a trusted API-format graph, and map its inputs and output. Select the registered preset from the character page to run it on that server. Registration itself does not test the preset or install required models, nodes, or LoRAs. ComfyUI and Imagination Studio each use their own queue. On the trusted LAN, any user who can reach the app can change settings or submit edits.

For **Upscale photo**, register a single-image ComfyUI API graph as **Photo upscale**. The bundled [`portrait-upscale-2x.json`](workflows/portrait-upscale-2x.json) uses built-in nodes and Lanczos resizing; bind `1:image` and output `3`. It doubles the pixel dimensions without inventing detail. Select a photo or alternate on a character page, run the workflow, compare the original and output, then choose **Save as alternate** if you want to keep it. The default photo changes only if you explicitly make another photo the default.

The standalone [Qwen Edit 2509 outfit preset](workflows/qwen-edit-2509-outfit.json) is served by the running app the same way as the upscale starter, at `/workflows/qwen-edit-2509-outfit.json` (the upscale graph is `/workflows/portrait-upscale-2x.json`). It requires Qwen Edit 2509 weights and the ComfyUI `ClothesSegment` and `MaskBlur+` nodes. Register it as **Outfit** with `1:image` (person), `2:image` (outfit), `10:prompt` (modifier), `20:seed`, and `40` (output). The workflow strips the reference down to detected garments. It edits around the original outfit and limbs so coverage can change (for example, adding sleeves), then composites the edit back onto the original while excluding the detected face and hair. Use a clear, single-person photo and a reference that shows the outfit.

Check the tree without a helper script:

```sh
ruff check .
python -m unittest discover -s tests
for f in *.js; do node --check "$f"; done
```

With this checkout's environment: `venv/bin/ruff check .` and `venv/bin/python -m unittest discover -s tests -v`.

The CI workflow runs the offline tests on Linux with Python 3.12 and FFmpeg. Tests use temporary libraries and local service fixtures, not real GPU providers.

## Client API contract

`contracts/client-api-v1.json` is the published, versioned contract for client-visible routes (`info.version`). Changing a client-visible route requires updating that file and bumping `info.version`. Every served operation must also be published in that file or listed with a reason in `contracts/ui-only-operations.json`; `tests/test_contract_coverage.py` fails otherwise. Two tests enforce it: one checks that every contract path, method, and path or query parameter exists on the running app, and one drives the app and validates the responses of the exercised flow against the contract.

### API token

For API clients, set `PORTRAIT_STUDIO_API_TOKEN` in the process environment (at least 32 printable ASCII characters). Every `/api/` request then needs `Authorization: Bearer <token>`. The bundled web pages cannot send the header, so use a token-protected instance only for API clients such as the ImageBot proxy. Without a token the app serves the pages and API unauthenticated on loopback or a trusted private LAN, and starting on a LAN address prints a warning.

## License

[Apache License 2.0](LICENSE). See [NOTICE](NOTICE). The license covers this project and its bundled example graphs; external models, ComfyUI nodes, and provider software retain their own licenses.
