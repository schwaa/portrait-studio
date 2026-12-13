"""Copy person snapshots into an existing Slate film using its native API."""

import json
from typing import Annotated
from urllib.error import HTTPError

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from http_guards import require_marker
from provider_http import StudioEditError
from studio_client import casting_studio_errors

FilmID = Annotated[str, Field(pattern=r'^[A-Za-z0-9_-]{1,128}$')]


class CastInput(BaseModel):
    film_id: FilmID
    photos: list[str] = Field(min_length=1, max_length=32)


def actor_id(person_id):
    return 'portrait-studio-' + person_id


class SlateCaster:
    def __init__(self, studio):
        self.studio = studio

    @staticmethod
    def _path(film_id):
        return '/api/slate/projects/' + film_id

    def _read(self, film_id):
        film = self.studio.get_json(self._path(film_id), limit=16 * 1024 * 1024)
        if (film.get('id') != film_id or not isinstance(film.get('name'), str)
                or not isinstance(film.get('updatedAt'), str) or not film['updatedAt']
                or not isinstance(film.get('characters'), list)
                or any(not isinstance(actor, dict) for actor in film['characters'])):
            raise StudioEditError('Studio did not return a usable film with a revision.')
        return film

    @staticmethod
    def _actor_ids(film):
        return {row['id'] for row in film['characters'] if isinstance(row.get('id'), str)}

    def preview(self, film_id, manifests):
        with casting_studio_errors():
            film = self._read(film_id)
        existing = self._actor_ids(film)
        return {'film': film['name'], 'existing': [row['name'] for row in film['characters']
                                                   if isinstance(row.get('name'), str)],
                'planned': [{'name': manifest['name'], 'status': 'already_cast' if actor_id(manifest['id']) in existing
                             else 'to_add'} for manifest in manifests]}

    def _snapshot(self, manifest, photos):
        return dict.fromkeys(('age', 'gender', 'ethnicity', 'faceFeatures', 'hair', 'clothing',
                              'expression', 'eyeDirection', 'mood', 'environment'), '') | {
            'id': actor_id(manifest['id']), 'name': manifest['name'], 'notes': manifest['description'],
            'keyLightSide': 'Key light from left', 'lightingMood': 'Natural soft light', 'scenario': 'cinematic',
            'images': [self.studio.upload_still(photo) for photo in photos],
        }

    def send(self, film_id, people):
        with casting_studio_errors():
            film = self._read(film_id)
            snapshots = {}
            for attempt in range(2):
                existing = self._actor_ids(film)
                additions = []
                for manifest, photos in people:
                    key = actor_id(manifest['id'])
                    if key in existing:
                        continue
                    if key not in snapshots:
                        snapshots[key] = self._snapshot(manifest, photos)
                    additions.append(snapshots[key])
                if not additions:
                    return {'film': film['name'], 'added': []}
                try:
                    with self.studio.open(self._path(film_id), json.dumps(film | {'characters': [*film['characters'], *additions]}).encode(),
                                          'application/json', method='PUT') as response:
                        response.read()
                    return {'film': film['name'], 'added': [actor['name'] for actor in additions]}
                except HTTPError as error:
                    if error.code != 409:
                        raise
                    error.close()
                    film = self._read(film_id)
                    if attempt:
                        existing = self._actor_ids(film)
                        if all(actor['id'] in existing for actor in additions):
                            return {'film': film['name'], 'added': []}
                        raise HTTPException(409, 'The film changed again. Preview the cast and try again.') from error


def casting_routes(person, resolve_photo, studio):
    router = APIRouter(prefix='/api/people/{person_id}')
    caster = SlateCaster(studio)

    @router.post('/cast', dependencies=[Depends(require_marker('Use the Portrait Studio character page.'))])
    def cast(person_id: str, selection: CastInput):
        manifest = person(person_id)
        if len(set(selection.photos)) != len(selection.photos):
            raise HTTPException(400, 'Select each reference photo only once.')
        photos = [resolve_photo(person_id, photo) for photo in selection.photos]
        result = caster.send(selection.film_id, [(manifest, photos)])
        return {'status': 'cast' if result['added'] else 'already_cast', 'film': result['film']}

    return router
