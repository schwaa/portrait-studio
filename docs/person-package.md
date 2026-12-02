# Person package v1

A person package is the public interchange format for Portrait Studio. Another tool can produce or consume it without running Portrait Studio, ComfyUI, Slate, or ImageBot. The format is a folder, not a ZIP, shared database, or provider upload directory.

```text
mara/
  person.json
  stills/
    front.png
    profile.jpg
```

`person.json` is a UTF-8 JSON object with exactly these fields:

```json
{
  "schema_version": 1,
  "id": "person-mara",
  "name": "Mara",
  "description": "Recurs across the series.",
  "canonical_still": "stills/front.png",
  "stills": ["stills/front.png", "stills/profile.jpg"]
}
```

- `id` is stable across copies and renames. Use 1–64 lowercase ASCII letters, digits, hyphens, or underscores, starting with a letter or digit. IDs that are reserved Windows device names are invalid.
- `name` is a nonblank string; `description` is a string and may be empty. Text fields describe the person, not how to connect to a service.
- `stills` is a nonempty ordered array; producers put the front view first. Consumers preserve the array order rather than sorting filenames. `canonical_still` names one listed file and need not be first.
- Still paths have exactly the form `stills/<filename>` with forward slashes. Use a stem of 1–96 ASCII letters, digits, hyphens, or underscores, starting with a letter or digit, and a `.png`, `.jpg`, `.jpeg`, or `.webp` extension (either case). Reject reserved Windows device stems and case-insensitive filename collisions. Files must be ordinary files, not symlinks or special files. The package contains no unlisted files or directories. Image bytes are copied as supplied, not decoded, re-encoded, or stripped of metadata; only include stills suitable for sharing.
- Reject unsupported versions, duplicate JSON keys, invalid paths, missing stills, and extra entries. Do not include machine addresses, access keys, private provider paths, or LoRA weights. Track weights separately by compatible base model.

## Import and export

Import validates the incoming folder and stores a new copy in the local library under its ID. Export looks up that ID and writes a new package folder at the requested destination. Both preserve the metadata values, array order, and image bytes. Neither uses symlinks or hard links. Changes to one copy do not affect the others.

The first release rejects an already-imported ID or an existing export destination rather than overwriting either. A failed copy removes only the new destination it created. The library lives on a local filesystem outside the source tree. Only finished package copies are shared with other processes or machines.

## First interface

Use an offline Python CLI with an explicit library path first: it gives external producers and consumers a way to prove the contract without a server or browser. A web interface could use the same core later. Slate casting is downstream: read the package, upload the stills through Slate, and create a film-local snapshot. There is no live link back to the library.
