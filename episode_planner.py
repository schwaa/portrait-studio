"""Local show plans. Only an explicit episode send writes to Slate."""

import json
from threading import Lock
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StringConstraints, model_validator

from http_guards import person_reader, require_marker
from local_store import sibling_root, write_atomic
from photo_defaults import preferred_photo
from reference_sets import load_reference_set, reference_pair
from slate_cast import FilmID, SlateCaster

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
PersonID = Annotated[str, Field(pattern=r'^[a-z0-9][a-z0-9_-]{0,63}$')]


class NewShow(BaseModel):
    name: Name


class Revision(BaseModel):
    revision: int = Field(ge=1)


class ReferenceChoice(BaseModel):
    set_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    mode: Literal['dialogue', 'wide']


class GuestPitch(BaseModel):
    role: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] = ''
    why: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ''


class Episode(BaseModel):
    """A local draft (episode_id) and/or a link to a Studio film. Pitch text never leaves this app."""

    episode_id: str | None = Field(default=None, pattern=r'^[a-f0-9]{32}$')
    film_id: FilmID | None = None
    title: Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)] = ''
    pitch: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ''
    guests: list[PersonID] = Field(default_factory=list, max_length=32)
    guest_pitches: dict[PersonID, GuestPitch] = Field(default_factory=dict, max_length=32)
    exclude: list[PersonID] = Field(default_factory=list, max_length=32)
    references: dict[PersonID, ReferenceChoice] = Field(default_factory=dict, max_length=64)

    @model_validator(mode='after')
    def identified(self):
        if self.episode_id is None and self.film_id is None:
            raise ValueError('An episode needs a draft ID or a Studio film.')
        if self.episode_id is not None and not self.title:
            raise ValueError('An episode draft needs a title.')
        return self


class Plan(NewShow, Revision):
    recurring: list[PersonID] = Field(max_length=32)
    episodes: list[Episode] = Field(max_length=150)


def planner_routes(library, studio):
    router = APIRouter(prefix='/api/shows')
    root = sibling_root(library, 'shows')
    lock = Lock()
    caster = SlateCaster(studio)
    marker = require_marker('Use the Portrait Studio episode planner.')
    person = person_reader(library, status=404, detail='A character in the plan is no longer available.')

    def load(show_id):
        try:
            return json.loads((root / f'{show_id.hex}.json').read_bytes())
        except FileNotFoundError as error:
            raise HTTPException(404, 'Show not found.') from error

    def save(show):
        root.mkdir(parents=True, exist_ok=True)
        write_atomic(root / f"{show['id']}.json", json.dumps(show, ensure_ascii=False).encode())
        return show

    def require_revision(show, revision):
        if show['revision'] != revision:
            raise HTTPException(409, 'This show plan changed. Reload it and preview again.')

    def roster(show, film_id):
        episode = next((row for row in show['episodes'] if row['film_id'] == film_id), None)
        if episode is None:
            raise HTTPException(404, 'This film is not linked to the show.')
        excluded = set(episode['exclude'])
        return episode, [person(person_id) for person_id in [*(x for x in show['recurring'] if x not in excluded), *episode['guests']]]

    @router.get('')
    def shows():
        items = [json.loads(path.read_bytes()) for path in root.glob('*.json')]
        return sorted(items, key=lambda show: (show['name'].casefold(), show['id']))

    @router.post('', status_code=201, dependencies=[Depends(marker)])
    def create_show(form: NewShow):
        return save({'id': uuid4().hex, 'name': form.name, 'revision': 1, 'recurring': [], 'episodes': []})

    @router.put('/{show_id}', dependencies=[Depends(marker)])
    def update_show(show_id: UUID, plan: Plan):
        films, drafts = set(), set()
        recurring = set(plan.recurring)
        members = recurring.copy()
        if len(recurring) != len(plan.recurring):
            raise HTTPException(400, 'Choose each recurring character only once.')
        for episode in plan.episodes:
            guests, excluded = set(episode.guests), set(episode.exclude)
            if (episode.film_id in films or len(guests) != len(episode.guests)
                    or len(excluded) != len(episode.exclude) or guests & recurring or not excluded <= recurring):
                raise HTTPException(400, 'Each film and character can be selected only once; skip only recurring characters.')
            if episode.episode_id in drafts:
                raise HTTPException(400, 'Each episode draft can appear only once.')
            if not episode.guest_pitches.keys() <= guests:
                raise HTTPException(400, 'Pitch roles only for guests in that episode.')
            if episode.film_id:
                films.add(episode.film_id)
            if episode.episode_id:
                drafts.add(episode.episode_id)
            members.update(guests)
            if not episode.references.keys() <= ((recurring - excluded) | guests):
                raise HTTPException(400, 'Assign reference sets only to characters in that episode.')
            for person_id, choice in episode.references.items():
                load_reference_set(library, person_id, UUID(choice.set_id))
        for person_id in members:
            person(person_id)
        with lock:
            show = load(show_id)
            require_revision(show, plan.revision)
            return save(plan.model_dump() | {'id': show['id'], 'revision': show['revision'] + 1})

    @router.get('/{show_id}/episodes/{film_id}/preview')
    def preview(show_id: UUID, film_id: FilmID):
        show = load(show_id)
        episode, people = roster(show, film_id)
        result = caster.preview(film_id, people)
        choices = episode.get('references', {})
        for row, manifest in zip(result['planned'], people, strict=True):
            if choice := choices.get(manifest['id']):
                row['reference'], _ = reference_pair(library, manifest['id'], UUID(choice['set_id']), choice['mode'])
        return result | {'revision': show['revision']}

    @router.post('/{show_id}/episodes/{film_id}/send', dependencies=[Depends(marker)])
    def send(show_id: UUID, film_id: FilmID, form: Revision):
        show = load(show_id)
        require_revision(show, form.revision)
        people = []
        episode, characters = roster(show, film_id)
        choices = episode.get('references', {})
        for manifest in characters:
            if choice := choices.get(manifest['id']):
                _, paths = reference_pair(library, manifest['id'], UUID(choice['set_id']), choice['mode'])
                people.append((manifest, paths))
                continue
            _, front = preferred_photo(library, manifest)
            package = library / manifest['id']
            originals = (package / still for still in manifest['stills'])
            people.append((manifest, [front, *(path for path in originals if path != front)]))
        return caster.send(film_id, people)

    return router
