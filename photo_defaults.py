"""Per-character workflow defaults, separate from the portable package's canonical still."""

import json
import logging
import re

from character_profiles import edit_root
from local_store import write_atomic
from looks import saved_look

LOG = logging.getLogger(__name__)

LOOK = re.compile(r'look:([0-9a-f]{32})')


def _record(library, person_id):
    return edit_root(library) / person_id / 'default-photo'


def _stored(library, person_id):
    try:
        return _record(library, person_id).read_text(encoding='utf-8')
    except FileNotFoundError:
        return ''


def photo_path(library, person, photo):
    if photo in person['stills']:
        return library / person['id'] / photo
    match = LOOK.fullmatch(photo)
    if not match:
        return None
    folder = edit_root(library) / person['id'] / match[1]
    try:
        job = json.loads((folder / 'job.json').read_bytes())
        kept = isinstance(job, dict) and saved_look(job)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError, KeyError, TypeError):
        LOG.exception('Ignoring unreadable look %s for %s', match[1], person['id'])
        return None
    if kept:
        output = folder / job['output']
        if output.is_file():
            return output
    return None


def preferred_photo(library, person):
    stored = _stored(library, person['id'])
    if stored and (path := photo_path(library, person, stored)) is not None:
        return stored, path
    canonical = person['canonical_still']
    return canonical, library / person['id'] / canonical


def set_preferred_photo(library, person, photo):
    if photo_path(library, person, photo) is None:
        return False
    record = _record(library, person['id'])
    if photo == person['canonical_still']:
        record.unlink(missing_ok=True)
    else:
        record.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(record, photo.encode())
    return True


def forget_preferred_look(library, person_id, look_id):
    if _stored(library, person_id) == f'look:{look_id}':
        _record(library, person_id).unlink(missing_ok=True)
