# Person Package Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Import a person folder into Portrait Studio and export a separate interoperable copy, entirely offline.

**Architecture:** Keep validation and copying in `person_package.py`. Use a directory per stable ID and a small CLI over the same functions a future web API would call. Do not change the existing Studio connection screen.

**Tech Stack:** Python 3.12+, standard library, `unittest`, project `venv/`.

**Spec:** [`docs/person-package.md`](../../person-package.md)

## Global Constraints

- Use the spec's exact v1 fields and filename rules. Preserve image bytes and declared still order; do not inspect or transcode images.
- Working data belongs on a local filesystem outside the source tree. No provider calls, credentials, weights, shared NAS database, or ImageBot integration.
- Never overwrite an existing library entry or export destination. Do not edit or remove an incoming package. Use the repository's selective commit tooling if committing.

## Review Focus

- A path, symlink, or unlisted file must not pull outside or unrelated data into a copy: `test_rejects_unsafe_layout`.
- Case collisions, reserved names, and duplicate manifest keys must fail predictably across platforms: `test_rejects_nonportable_names_and_metadata`.
- Malformed or unsupported manifests must not create a destination: `test_rejects_invalid_manifest`.
- A repeat import or occupied destination must not overwrite edited data: `test_refuses_existing_destinations`.
- An I/O failure mid-copy must not publish a usable partial package or delete previous content: `test_failed_copy_removes_only_new_destination`.

---

### Task 1: Offline package core and CLI

**Files:** Create `person_package.py`, `person_package_cli.py`, `tests/test_person_package.py`. Modify `README.md` with the tested commands.

**Interfaces:** In `person_package.py`, define `PackageError(ValueError)`, `import_person(source: Path, library: Path) -> Path`, and `export_person(person_id: str, library: Path, destination: Path) -> Path`. Paths returned are the new folder; invalid packages, duplicate destinations, and unusable paths fail without modifying pre-existing data. CLI entry point `main(argv: list[str] | None = None) -> int` in `person_package_cli.py`.

- [ ] **Write failing core tests.** `test_round_trip_preserves_order_canonical_and_bytes`: use `person-mara`, Unicode text, two filenames whose declared order differs from lexical order, and the second still as canonical; assert the imported and exported manifests equal the input object and both stills retain their bytes. Mutate the source after import and the exported folder after export; verify the library copy still has the original bytes.
- [ ] **Add rejection tests.** `test_rejects_unsafe_layout`: absolute paths, `..`, backslashes, a missing still, a symlinked listed file or `stills/`, and an extra `.safetensors` file each raise `PackageError` and leave no imported entry. `test_rejects_nonportable_names_and_metadata`: reject a case-insensitive duplicate, reserved device stem, path-like ID, and duplicate JSON key. `test_rejects_invalid_manifest`: reject a missing canonical reference, wrong field type, unrecognized field, empty still list, and version 2. `test_refuses_existing_destinations`: preserve the contents of an existing ID and export directory byte-for-byte after the refused operation. `test_failed_copy_removes_only_new_destination`: inject an error copying the second still; assert failure leaves the source and an adjacent existing entry intact and removes only the new directory.
- [ ] **Write a CLI round-trip test.** Invoke the CLI with `sys.executable` and a temporary library. Assert `--library PATH import SOURCE` and `--library PATH export person-mara DEST` succeed, the output is a valid independent package, and a repeated import fails nonzero with an actionable message and no traceback.
- [ ] **Run the new tests before implementation.** `venv/bin/python -m unittest discover -s tests -p test_person_package.py -v`; expect failure because the package interfaces do not exist yet.
- [ ] **Implement the package core.** Parse and validate the manifest and exact layout before reserving a destination. Validate IDs before building filesystem paths. Create the new destination exclusively, copy only the listed stills as ordinary files, and write `person.json` last. On copy failure remove only the new destination created by this operation; translate ordinary input and filesystem errors to `PackageError`. Exports require an existing destination parent; imports may create the local library root. A directory with no complete manifest is not a valid package.
- [ ] **Implement and document the CLI.** Expose only the two commands from the test. Use `argparse`, print the created folder on success, and write a short error to stderr with a nonzero exit status on failure. Do not add endpoints, dependency changes, or connector work in this milestone.
- [ ] **Verify.** Run `venv/bin/python -m unittest discover -s tests -p test_person_package.py -v`; expect all package tests green. Run `venv/bin/python -m unittest discover -s tests -p test_connection.py -v`; expect the existing connection tests green. Neither command needs a provider or accesses user media.
