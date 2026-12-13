"""Validate and copy standalone Portrait Studio person packages."""

import json
import re
import shutil
import stat
from datetime import datetime
from itertools import pairwise
from pathlib import Path
from uuid import uuid4

from local_store import sibling_root

MANIFEST = 'person.json'
FIELDS = {'schema_version', 'id', 'name', 'description', 'canonical_still', 'stills'}
PERSON_ID = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}')
STILL = re.compile(r'stills/(?i:([a-z0-9][a-z0-9_-]{0,95})\.(?:png|jpe?g|webp))', re.ASCII)
DEVICE = re.compile(r'(?:con|prn|aux|nul|com[1-9]|lpt[1-9])')
REFERENCE_DIR = 'reference-sets'
STAGING_PREFIX = '.import-'
REFERENCE_VIEWS = ('close-up', 'front', 'side', 'back')
REFERENCE_FILE = re.compile(r'reference-sets/[0-9a-f]{32}/(?:set\.json|source\.(?:png|jpg|webp)|(?:close-up|front|side|back)\.png)')
_SET_ID = re.compile(r'[0-9a-f]{32}')
_SET_FIELDS = {'id', 'name', 'created', 'source_file', 'views'}
_CROP_FIELDS = {'cuts', 'face_bottom'}
_SOURCE_FILES = {'source.png', 'source.jpg', 'source.webp'}


class PackageError(ValueError):
    """The package or its local storage cannot be used."""


def _valid_id(value: object) -> bool:
    return isinstance(value, str) and bool(PERSON_ID.fullmatch(value)) and not DEVICE.fullmatch(value)


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise PackageError('package manifest contains a duplicate key')
        result[key] = value
    return result


def reference_root(library: Path) -> Path:
    return sibling_root(library, REFERENCE_DIR)


def _valid_set(info, set_id):
    if not isinstance(info, dict) or info.keys() not in (_SET_FIELDS, _SET_FIELDS | _CROP_FIELDS) or info['id'] != set_id:
        return False
    name, views = info['name'], info['views']
    if (not isinstance(name, str) or not name.strip() or len(name) > 100
            or not isinstance(info['source_file'], str) or info['source_file'] not in _SOURCE_FILES
            or not isinstance(views, list) or len(views) != len(REFERENCE_VIEWS)):
        return False
    if 'cuts' in info:
        cuts, bottom = info['cuts'], info['face_bottom']
        if (not isinstance(cuts, list) or len(cuts) != 3 or any(type(cut) is not int for cut in cuts)
                or any(right - left < 70 for left, right in pairwise((0, *cuts, 1000)))
                or type(bottom) is not int or not 500 <= bottom <= 1000):
            return False
    try:
        if datetime.fromisoformat(info['created']).tzinfo is None:
            return False
    except (ValueError, TypeError):
        return False
    return all(isinstance(view, dict) and view.keys() == {'key', 'width', 'height'} and view['key'] == key
               and all(type(view[dim]) is int and view[dim] > 0 for dim in ('width', 'height'))
               for key, view in zip(REFERENCE_VIEWS, views, strict=True))


def reference_package_paths(root: Path) -> list[Path]:
    """Return validated file paths relative to an optional reference directory."""
    try:
        mode = root.lstat().st_mode
    except FileNotFoundError:
        return []
    if not stat.S_ISDIR(mode):
        raise PackageError('reference-sets/ must be an ordinary directory')
    paths = []
    for folder in sorted(root.iterdir()):
        if folder.name.startswith('.'):
            continue
        if not _SET_ID.fullmatch(folder.name) or not stat.S_ISDIR(folder.lstat().st_mode):
            raise PackageError('reference-sets/ must contain only set directories with lowercase UUID IDs')
        files = {entry.name: entry for entry in folder.iterdir()}
        if any(not stat.S_ISREG(path.lstat().st_mode) for path in files.values()):
            raise PackageError('reference set files must be ordinary files, not symlinks')
        manifest = files.get('set.json')
        if manifest is None or manifest.stat().st_size > 16384:
            raise PackageError('each reference set requires a set.json manifest')
        try:
            info = json.loads(manifest.read_bytes(), object_pairs_hook=_unique_keys)
        except (ValueError, RecursionError) as error:
            raise PackageError('set.json must contain valid UTF-8 JSON without duplicate keys') from error
        if not _valid_set(info, folder.name):
            raise PackageError('set.json has an invalid ID, name, source, or crop layout')
        if set(files) != {'set.json', info['source_file'], *(f'{key}.png' for key in REFERENCE_VIEWS)}:
            raise PackageError('each reference set must contain the full sheet and exactly four labeled crops')
        paths.extend(Path(folder.name) / name for name in sorted(files))
    return paths


def _read_package(source: Path, *, portable=False) -> tuple[dict, bytes]:
    if not stat.S_ISDIR(source.lstat().st_mode):
        raise PackageError('package must be a directory, not a symlink')
    required = {MANIFEST, 'stills'}
    entries = {entry.name for entry in source.iterdir()}
    if entries != required and (not portable or entries != required | {REFERENCE_DIR}):
        raise PackageError('package must contain person.json, stills/, and optionally reference-sets/')
    manifest_path = source / MANIFEST
    stills_dir = source / 'stills'
    if not stat.S_ISREG(manifest_path.lstat().st_mode) or not stat.S_ISDIR(stills_dir.lstat().st_mode):
        raise PackageError('person.json and stills/ must not be symlinks or special files')
    raw = manifest_path.read_bytes()
    try:
        manifest = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_keys)
    except PackageError:
        raise
    except (ValueError, RecursionError) as error:
        raise PackageError('person.json must contain valid UTF-8 JSON') from error
    if not isinstance(manifest, dict) or manifest.keys() != FIELDS:
        raise PackageError('person.json must contain exactly the v1 fields')
    version = manifest['schema_version']
    if type(version) is not int or version != 1:
        raise PackageError('person.json requires schema_version 1')
    person_id = manifest['id']
    if not _valid_id(person_id):
        raise PackageError('person.json contains an invalid person ID')
    name, description = manifest['name'], manifest['description']
    if not isinstance(name, str) or not name.strip() or not isinstance(description, str):
        raise PackageError('person.json requires a nonblank name and a description string')
    stills = manifest['stills']
    if not isinstance(stills, list) or not stills:
        raise PackageError('person.json requires a nonempty stills array')
    seen = set()
    for still in stills:
        match = STILL.fullmatch(still) if isinstance(still, str) else None
        if not match or DEVICE.fullmatch(match[1].lower()) or still.lower() in seen:
            raise PackageError('stills must have portable, unique paths under stills/')
        seen.add(still.lower())
    if manifest['canonical_still'] not in stills:
        raise PackageError('canonical_still must name a listed still')
    filenames = {still.removeprefix('stills/') for still in stills}
    if {entry.name for entry in stills_dir.iterdir()} != filenames:
        raise PackageError('stills/ must contain exactly the listed stills')
    if any(not stat.S_ISREG((source / still).lstat().st_mode) for still in stills):
        raise PackageError('still files must be ordinary files, not symlinks')
    return manifest, raw


def _stage(parent: Path) -> Path:
    staging = parent / f'{STAGING_PREFIX}{uuid4().hex}'
    staging.mkdir()
    return staging


def _copy_tree(source: Path, staging: Path, paths: list[Path]) -> None:
    for path in paths:
        (staging / path.parent).mkdir(exist_ok=True)
        shutil.copyfile(source / path, staging / path, follow_symlinks=False)
        if not stat.S_ISREG((staging / path).lstat().st_mode):
            raise PackageError('source reference file changed during copy')


def _publish(staging: Path, destination: Path) -> None:
    try:
        staging.rename(destination)
    except FileExistsError as error:
        raise PackageError(f'destination already exists: {destination}') from error


def _copy_package(source: Path, destination: Path, stills: list[str], raw: bytes, *, references=None) -> Path:
    try:
        destination.lstat()
    except FileNotFoundError:
        pass
    else:
        raise PackageError(f'destination already exists: {destination}') from FileExistsError(destination)
    staging = None
    reference_staging = None
    published_references = None
    try:
        staging = _stage(destination.parent)
        (staging / 'stills').mkdir()
        for still in stills:
            shutil.copyfile(source / still, staging / still, follow_symlinks=False)
            if not stat.S_ISREG((staging / still).lstat().st_mode):
                raise PackageError('source still changed during copy')
        outside = None
        if references:
            reference_source, target, paths = references
            if target.is_relative_to(destination):
                inside = staging / target.relative_to(destination)
                inside.mkdir(parents=True)
                _copy_tree(reference_source, inside, paths)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    target.lstat()
                except FileNotFoundError:
                    pass
                else:
                    raise PackageError(f'destination already exists: {target}') from FileExistsError(target)
                reference_staging = _stage(target.parent)
                _copy_tree(reference_source, reference_staging, paths)
                outside = target
        (staging / MANIFEST).write_bytes(raw)
        if outside is not None:
            _publish(reference_staging, outside)
            published_references = outside
            reference_staging = None
        _publish(staging, destination)
        staging = None
    except BaseException:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
        if reference_staging is not None:
            shutil.rmtree(reference_staging, ignore_errors=True)
        if published_references is not None:
            shutil.rmtree(published_references, ignore_errors=True)
        raise
    return destination


def _require_separate(source: Path, destination: Path) -> None:
    if destination.resolve().is_relative_to(source.resolve()):
        raise PackageError('destination must be outside the source package')


def import_person(source: Path, library: Path) -> Path:
    """Import a new independent copy into the library under its stable ID."""
    try:
        manifest, raw = _read_package(source, portable=True)
        reference_source = source / REFERENCE_DIR
        paths = reference_package_paths(reference_source)
        destination = library / manifest['id']
        _require_separate(source, destination)
        library.mkdir(parents=True, exist_ok=True)
        reference_destination = reference_root(library) / manifest['id']
        if paths:
            _require_separate(source, reference_destination)
        return _copy_package(source, destination, manifest['stills'], raw,
                             references=(reference_source, reference_destination, paths) if paths else None)
    except (OSError, RuntimeError) as error:
        raise PackageError(f'cannot import package: {error}') from error


def export_person(person_id: str, library: Path, destination: Path) -> Path:
    """Export a new independent copy of a library entry."""
    if not _valid_id(person_id):
        raise PackageError('invalid person ID')
    try:
        source = library / person_id
        manifest, raw = _read_package(source)
        if manifest['id'] != person_id:
            raise PackageError('package ID does not match its library entry')
        _require_separate(source, destination)
        reference_source = reference_root(library) / person_id
        paths = reference_package_paths(reference_source)
        if paths:
            _require_separate(reference_source, destination)
        return _copy_package(source, destination, manifest['stills'], raw,
                             references=(reference_source, destination / REFERENCE_DIR, paths) if paths else None)
    except (OSError, RuntimeError) as error:
        raise PackageError(f'cannot export package: {error}') from error


def read_person(person_id: str, library: Path) -> dict:
    """Read a validated manifest from a local library entry."""
    if not _valid_id(person_id):
        raise PackageError('invalid person ID')
    try:
        manifest, _ = _read_package(library / person_id)
    except OSError as error:
        raise PackageError(f'cannot read package: {error}') from error
    if manifest['id'] != person_id:
        raise PackageError('package ID does not match its library entry')
    return manifest
