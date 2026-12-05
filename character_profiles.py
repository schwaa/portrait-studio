"""Searchable local profile metadata, independent of portable packages."""

import json

from pydantic import BaseModel, ConfigDict, ValidationInfo, field_validator

from local_store import write_atomic

OPTIONS = {
    'safety': ['unclassified', 'sfw', 'nsfw'],
    'gender': ['unknown', 'female', 'male', 'nonbinary', 'other'],
    'build': ['unknown', 'slim', 'average', 'athletic', 'muscular', 'curvy', 'stocky', 'plus-size', 'other'],
    'height': ['unknown', 'short', 'medium', 'tall'],
    'skin_tone': ['unknown', 'light', 'fair', 'medium', 'olive', 'tan', 'brown', 'deep', 'other'],
    'eye_color': ['unknown', 'brown', 'blue', 'green', 'hazel', 'gray', 'other'],
    'hair_color': ['unknown', 'black', 'brown', 'blonde', 'auburn', 'red', 'gray', 'white',
                   'blue', 'purple', 'pink', 'bald', 'other'],
}


class Profile(BaseModel):
    model_config = ConfigDict(extra='forbid')

    safety: str = 'unclassified'
    gender: str = 'unknown'
    build: str = 'unknown'
    height: str = 'unknown'
    skin_tone: str = 'unknown'
    eye_color: str = 'unknown'
    hair_color: str = 'unknown'

    @field_validator('*')
    @classmethod
    def valid_value(cls, value: str, info: ValidationInfo) -> str:
        if value not in OPTIONS[info.field_name]:
            raise ValueError('Unrecognized profile value.')
        return value


def edit_root(library):
    return library.with_name(library.name + '-edits')


def read_profile(library, person_id):
    try:
        raw = (edit_root(library) / person_id / 'profile.json').read_bytes()
    except FileNotFoundError:
        return Profile().model_dump()
    return Profile.model_validate_json(raw).model_dump()


def write_profile(library, person_id, profile):
    folder = edit_root(library) / person_id
    folder.mkdir(parents=True, exist_ok=True)
    write_atomic(folder / 'profile.json', profile.model_dump_json().encode())
    return profile.model_dump()


def match_profile(library, person_id, filters):
    def matches(profile):
        return all(profile.get(key) == value for key, value in filters.items())

    if matches(read_profile(library, person_id)):
        return {'name': 'Original', 'id': None}
    for record in sorted((edit_root(library) / person_id).glob('*/job.json')):
        job = json.loads(record.read_bytes())
        if job.get('name') and matches(job.get('profile') or Profile().model_dump()):
            return {'name': job['name'], 'id': job['id']}
    return None
