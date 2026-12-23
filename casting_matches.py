"""Rank library actors against a character description."""

import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from character_profiles import OPTIONS, Profile, edit_root, read_profile
from http_guards import require_marker
from looks import saved_look
from photo_defaults import preferred_photo
from vision import VisionError
from web_library import search_people

MAX_CANDIDATES = 96
MAX_MATCHES = 24


class MatchInput(BaseModel):
    brief: str = Field(max_length=4000)
    q: str = Field(default='', max_length=200)
    traits: dict[str, str] = Field(default_factory=dict)

    @field_validator('brief')
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError('Enter a character description.')
        return value.strip()


def _candidate(library, person, match):
    """Evidence for the photo the card will show; None if the matched look has vanished."""
    if match and match['id']:
        try:
            job = json.loads((edit_root(library) / person['id'] / match['id'] / 'job.json').read_bytes())
            if not (isinstance(job, dict) and saved_look(job)):
                return None
            profile = Profile.model_validate(job.get('profile') or {}).model_dump()
        except (OSError, ValueError, RecursionError, KeyError, TypeError):
            return None
    else:
        profile = read_profile(library, person['id'])
    defaults = Profile().model_dump()
    return {'id': person['id'], 'name': person['name'], 'description': person['description'][:500],
            'traits': {key: value for key, value in profile.items() if value != defaults[key]}}


def casting_match_routes(library, vision) -> APIRouter:
    router = APIRouter()

    @router.post('/api/casting/matches', dependencies=[Depends(require_marker('Use the Portrait Studio planner.'))])
    def match(form: MatchInput):
        if any(value not in OPTIONS.get(key, ()) for key, value in form.traits.items()):
            raise HTTPException(400, 'Unrecognized profile filter.')
        people, matches, _ = search_people(library, form.q, form.traits)
        if len(people) > MAX_CANDIDATES:
            raise HTTPException(422, f'Narrow the actor library with filters before matching ({MAX_CANDIDATES} actors maximum).')
        candidates = [row for person in people if (row := _candidate(library, person, matches.get(person['id'])))]
        try:
            grades = vision.rank_cast(form.brief, candidates) if candidates else {}
        except VisionError as error:
            raise HTTPException(502, f'{error} You can still browse actors manually.') from error
        # sorted() is stable, so equal grades keep library order.
        ranked = sorted((person for person in people if grades.get(person['id'], (0,))[0] > 0),
                        key=lambda person: -grades[person['id']][0])
        shown = ranked[:MAX_MATCHES]
        defaults = {}
        for person in shown:
            photo, _ = preferred_photo(library, person)
            if photo != person['canonical_still']:
                defaults[person['id']] = photo
        return {'people': shown, 'total': len(ranked), 'default_photos': defaults,
                'matches': {person['id']: matches[person['id']] for person in shown if person['id'] in matches},
                'reasons': {person['id']: grades[person['id']][1] for person in shown}}

    return router
