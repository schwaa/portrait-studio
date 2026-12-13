"""Persistent batches of canonical-still edits using registered ComfyUI workflows."""

import asyncio
import logging
import sqlite3
from contextlib import asynccontextmanager
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from http_guards import require_marker
from local_store import SqliteQueue, sibling_root
from photo_defaults import preferred_photo
from workflow_settings import read_endpoint

LOG = logging.getLogger(__name__)
# Finished batches retained beside the library. Older finished batches and their items are deleted.
MAX_FINISHED_BATCHES = 100
MARKER = require_marker('Use the Portrait Studio batch page.')


BatchKind = Literal['photo', 'sheet']


class BatchInput(BaseModel):
    workflow: str = Field(max_length=120)
    people: list[str] = Field(min_length=1, max_length=1000)
    modifier: str = Field(default='', max_length=1000)
    kind: BatchKind = 'photo'


def batch_routes(library, person, presets, submit, progress):
    root = sibling_root(library, 'batches')
    store = SqliteQueue(root / 'queue.sqlite3', '''
        CREATE TABLE IF NOT EXISTS batch (
            id TEXT PRIMARY KEY, workflow TEXT NOT NULL, name TEXT NOT NULL,
            endpoint TEXT NOT NULL, modifier TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'photo'
        );
        CREATE TABLE IF NOT EXISTS item (
            id TEXT PRIMARY KEY, batch TEXT NOT NULL, person TEXT NOT NULL,
            name TEXT NOT NULL, still TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'waiting', error TEXT
        );
        CREATE INDEX IF NOT EXISTS item_batch ON item(batch);
        CREATE INDEX IF NOT EXISTS item_status ON item(status);
    ''')

    def database():
        return store.connect()

    def eligible(kind):
        if not read_endpoint(library):
            return {}
        kinds = {'sheet'} if kind == 'sheet' else {'appearance', 'outfit'}
        return {key: {'name': preset['name'], 'modifier': bool(preset['bindings'].get('prompt'))}
                for key, preset in presets().items()
                if preset['kind'] in kinds and not preset['bindings'].get('outfit')}

    def next_row(db):
        query = '''SELECT item.*, batch.workflow, batch.endpoint, batch.modifier, batch.kind FROM item
            JOIN batch ON batch.id = item.batch WHERE item.status = ? ORDER BY item.rowid LIMIT 1'''
        for status in ('rendering', 'unknown', 'waiting'):
            row = db.execute(query, (status,)).fetchone()
            if row is not None:
                return row
        return None

    def prune_finished(db):
        finished = db.execute('''
            SELECT batch.id FROM batch
            WHERE NOT EXISTS (
                SELECT 1 FROM item WHERE item.batch = batch.id AND item.status NOT IN ('done', 'failed')
            )
            ORDER BY batch.rowid DESC
        ''').fetchall()
        stale = [row[0] for row in finished[MAX_FINISHED_BATCHES:]]
        if not stale:
            return
        db.executemany('DELETE FROM item WHERE batch = ?', ((item,) for item in stale))
        db.executemany('DELETE FROM batch WHERE id = ?', ((item,) for item in stale))

    def step():
        if not store.ready and not store.path.is_file():
            return
        with database() as db:
            prune_finished(db)
            row = next_row(db)
        if row is None:
            return
        try:
            job = progress(row['person'], row['id'])
            if job is None:
                if row['status'] != 'waiting':
                    raise HTTPException(404, 'The local render is no longer available.')
                job = submit(row['person'], row['id'], row['still'], row['workflow'], row['modifier'], row['endpoint'],
                             sheet=row['kind'] == 'sheet')
            raw = job['status']
            status = 'rendering' if raw in {'queued', 'running'} else raw
            error = job.get('error')
        except HTTPException as failure:
            status, error = 'failed', str(failure.detail)
        except Exception:
            LOG.exception('Could not advance batch item %s', row['id'])
            status, error = 'failed', 'Could not prepare this item. The batch will continue with the next character.'
        if status != row['status'] or error != row['error']:
            with database() as db:
                db.execute('UPDATE item SET status = ?, error = ? WHERE id = ?', (status, error, row['id']))

    @asynccontextmanager
    async def lifespan(_app):
        async def run():
            while True:
                try:
                    await asyncio.to_thread(step)
                except (OSError, sqlite3.Error, ValueError):
                    LOG.exception('Could not advance batch preparation')
                await asyncio.sleep(.65)
        task = asyncio.create_task(run())
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    router = APIRouter(prefix='/api/batches', lifespan=lifespan)

    @router.get('/workflows')
    def workflows(kind: BatchKind = 'photo'):
        return eligible(kind)

    @router.get('')
    def recent():
        with database() as db:
            return [dict(row) for row in db.execute('SELECT id, name, kind FROM batch ORDER BY rowid DESC LIMIT 30')]

    @router.get('/{batch_id}')
    def get_batch(batch_id: UUID):
        with database() as db:
            batch = db.execute('SELECT id, name, workflow, modifier, kind FROM batch WHERE id = ?', (batch_id.hex,)).fetchone()
            if batch is None:
                raise HTTPException(404, 'Batch not found.')
            rows = db.execute('SELECT id, person, name, status, error FROM item WHERE batch = ? ORDER BY rowid',
                              (batch_id.hex,)).fetchall()
        return dict(batch) | {'items': [dict(row) for row in rows]}

    @router.post('', status_code=202, dependencies=[Depends(MARKER)])
    def start(form: BatchInput):
        workflow = eligible(form.kind).get(form.workflow)
        if workflow is None:
            raise HTTPException(400, 'Choose a registered single-photo workflow for this batch type.')
        if form.modifier.strip() and not workflow['modifier']:
            raise HTTPException(400, 'This workflow does not expose a prompt modifier.')
        if len(set(form.people)) != len(form.people):
            raise HTTPException(400, 'Select each character only once.')
        endpoint = read_endpoint(library)
        if not endpoint:
            raise HTTPException(400, 'Configure standalone ComfyUI before starting a batch.')
        characters = [person(pid) for pid in form.people]
        batch_id = uuid4().hex
        with database() as db:
            db.execute('INSERT INTO batch(id, workflow, name, endpoint, modifier, kind) VALUES (?, ?, ?, ?, ?, ?)',
                       (batch_id, form.workflow, workflow['name'], endpoint, form.modifier.strip(), form.kind))
            db.executemany('INSERT INTO item(id, batch, person, name, still) VALUES (?, ?, ?, ?, ?)', (
                (uuid4().hex, batch_id, p['id'], p['name'], preferred_photo(library, p)[0]) for p in characters))
        return {'id': batch_id}

    return router
