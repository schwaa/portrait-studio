'use strict';

const byId = id => document.getElementById(id);
const showPicker = byId('show-picker');
const episodePicker = byId('episode-picker');
const linkFilm = byId('link-film');
const newShow = byId('new-show');
const notice = byId('planner-notice');
const castPreview = byId('cast-preview');
let shows = [];
let people = [];
let films = new Map();
let draft;
let filmId = '';
let dirty = false;
let busy = false;
let previewRevision;

async function api(path, method = 'GET', body) {
  const options = {method};
  if (body !== undefined) {
    options.headers = {'Content-Type': 'application/json', 'X-Portrait-Studio': 'person-package'};
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Check the plan inputs and try again.');
  return result;
}

function episode() { return draft?.episodes.find(item => item.film_id === filmId); }
function endpoint() { return `/api/shows/${draft.id}/episodes/${encodeURIComponent(filmId)}`; }
function filmLabel(id) { return films.get(id) ?? id; }

function clearPreview() {
  previewRevision = undefined;
  castPreview.hidden = true;
}

function syncControls() {
  showPicker.disabled = busy || dirty;
  for (const input of newShow.elements) input.disabled = busy || dirty;
  byId('plan-controls').disabled = busy;
  byId('save-plan').disabled = !dirty || !draft?.name.trim();
  byId('discard-plan').disabled = !dirty;
  byId('link-episode').disabled = !linkFilm.value;
  byId('transfer-controls').hidden = !episode();
  byId('preview-cast').disabled = busy || dirty;
  byId('send-episode').disabled = busy || dirty || previewRevision !== draft?.revision;
}

async function action(operation) {
  if (busy) return;
  busy = true;
  notice.textContent = '';
  syncControls();
  try { await operation(); }
  catch (error) { notice.textContent = error.message; }
  finally { busy = false; syncControls(); }
}

function markDirty() {
  dirty = true;
  clearPreview();
  notice.textContent = 'Unsaved changes. Save the plan before previewing a transfer.';
  syncControls();
}

function toggle(ids, id, checked) {
  if (checked) ids.push(id);
  else ids.splice(ids.indexOf(id), 1);
}

function choosePeople(container, entries, isChecked, onChange, empty) {
  const query = byId('roster-search').value.trim().toLowerCase();
  const matches = query ? entries.filter(person => person.name.toLowerCase().includes(query)) : entries;
  const selected = matches.filter(person => isChecked(person.id));
  const visible = [...selected, ...matches.filter(person => !isChecked(person.id)).slice(0, Math.max(0, 24 - selected.length))];
  container.replaceChildren(...visible.map(person => {
    const label = document.createElement('label');
    label.className = 'roster-check';
    const input = document.createElement('input');
    input.type = 'checkbox';
    input.checked = isChecked(person.id);
    input.addEventListener('change', () => onChange(person.id, input.checked));
    label.append(input, person.name);
    return label;
  }));
  if (!visible.length) container.textContent = query && entries.length ? 'No characters match.' : empty;
  if (visible.length < matches.length) {
    const hint = document.createElement('p');
    hint.className = 'hint roster-limit';
    hint.textContent = `Showing ${visible.length} of ${matches.length}. Search to narrow the list.`;
    container.append(hint);
  }
}

const referenceMember = byId('reference-member');
const referenceSet = byId('episode-reference-set');
const referenceMode = byId('episode-pair');
const referenceNotice = byId('episode-reference-notice');
let referenceRequest = 0;

async function loadSetsForMember() {
  const request = ++referenceRequest;
  const member = referenceMember.value;
  const selected = episode();
  referenceSet.replaceChildren(new Option('Use default photos', ''));
  referenceSet.disabled = true;
  byId('episode-pair-label').hidden = true;
  referenceNotice.textContent = member ? 'Loading reference sets…' : 'Choose a cast member to assign a reference pair.';
  if (!member || !selected) return;
  try {
    const sets = await api(`/api/people/${encodeURIComponent(member)}/reference-sets`);
    if (request !== referenceRequest) return;
    referenceSet.append(...sets.map(set => new Option(set.name, set.id)));
    const choice = selected.references?.[member];
    referenceSet.value = choice?.set_id ?? '';
    referenceMode.value = choice?.mode ?? 'dialogue';
    referenceSet.disabled = sets.length === 0;
    byId('episode-pair-label').hidden = !referenceSet.value;
    referenceNotice.textContent = sets.length ? '' : 'No saved sets for this character. You can generate one on their character page.';
  } catch (error) { if (request === referenceRequest) referenceNotice.textContent = error.message; }
}

function drawReferenceMembers(selected) {
  const active = new Set([...draft.recurring.filter(id => !selected.exclude.includes(id)), ...selected.guests]);
  selected.references ??= {};
  for (const id of Object.keys(selected.references)) if (!active.has(id)) delete selected.references[id];
  const member = referenceMember.value;
  referenceMember.replaceChildren(new Option('Choose a cast member', ''),
    ...people.filter(person => active.has(person.id)).map(person => new Option(person.name, person.id)));
  if (active.has(member)) referenceMember.value = member;
  byId('episode-references').hidden = !active.size;
  loadSetsForMember();
}

referenceMember.addEventListener('change', loadSetsForMember);
function updateMemberReference() {
  const member = referenceMember.value;
  const selected = episode();
  if (!member || !selected) return;
  if (referenceSet.value) selected.references[member] = {set_id: referenceSet.value, mode: referenceMode.value};
  else delete selected.references[member];
  byId('episode-pair-label').hidden = !referenceSet.value;
  markDirty();
}
referenceSet.addEventListener('change', updateMemberReference);
referenceMode.addEventListener('change', updateMemberReference);

function drawEpisode() {
  const selected = episode();
  byId('episode-controls').hidden = !selected;
  if (!selected) return;
  const recurring = new Set(draft.recurring);
  choosePeople(byId('episode-recurring'), people.filter(person => recurring.has(person.id)),
    id => !selected.exclude.includes(id), (id, checked) => {
      toggle(selected.exclude, id, !checked); drawReferenceMembers(selected); markDirty();
    },
    'No recurring characters selected.');
  choosePeople(byId('episode-guests'), people.filter(person => !recurring.has(person.id)),
    id => selected.guests.includes(id), (id, checked) => {
      toggle(selected.guests, id, checked); drawReferenceMembers(selected); markDirty();
    },
    'No additional characters in the library.');
  drawReferenceMembers(selected);
}

function drawRecurring() {
  choosePeople(byId('recurring-cast'), people, id => draft.recurring.includes(id), (id, checked) => {
    toggle(draft.recurring, id, checked);
    for (const item of draft.episodes) {
      if (checked) item.guests = item.guests.filter(value => value !== id);
      else item.exclude = item.exclude.filter(value => value !== id);
    }
    drawEpisode();
    markDirty();
  }, 'Create characters in the library first.');
}

byId('roster-search').addEventListener('input', () => { drawRecurring(); drawEpisode(); });

function drawPlan() {
  byId('show-editor').hidden = !draft;
  if (!draft) { syncControls(); return; }
  byId('show-name').value = draft.name;
  drawRecurring();
  const linked = new Set(draft.episodes.map(item => item.film_id));
  linkFilm.replaceChildren(new Option('Choose a film', ''), ...[...films].filter(([id]) => !linked.has(id))
    .map(([id, name]) => new Option(name, id)));
  if (!linked.has(filmId)) filmId = draft.episodes[0]?.film_id ?? '';
  episodePicker.replaceChildren(...draft.episodes.map(item => new Option(filmLabel(item.film_id), item.film_id)));
  episodePicker.value = filmId;
  drawEpisode();
  syncControls();
}

function selectShow(id) {
  const show = shows.find(item => item.id === id);
  if (draft?.id !== id) filmId = '';
  draft = show ? structuredClone(show) : undefined;
  dirty = false;
  showPicker.replaceChildren(new Option('Choose a show', ''), ...shows.map(item => new Option(item.name, item.id)));
  showPicker.value = id;
  clearPreview();
  drawPlan();
}

showPicker.addEventListener('change', () => selectShow(showPicker.value));
newShow.addEventListener('submit', event => {
  event.preventDefault();
  const name = newShow.elements.name.value;
  action(async () => {
    const show = await api('/api/shows', 'POST', {name});
    shows.push(show);
    newShow.reset();
    selectShow(show.id);
  });
});
byId('show-name').addEventListener('input', event => { draft.name = event.target.value; markDirty(); });
linkFilm.addEventListener('change', syncControls);
byId('link-episode').addEventListener('click', () => {
  filmId = linkFilm.value;
  draft.episodes.push({film_id: filmId, guests: [], exclude: []});
  drawPlan();
  markDirty();
});
episodePicker.addEventListener('change', () => {
  filmId = episodePicker.value;
  clearPreview();
  drawEpisode();
  syncControls();
});
byId('unlink-episode').addEventListener('click', () => {
  draft.episodes = draft.episodes.filter(item => item.film_id !== filmId);
  drawPlan();
  markDirty();
});
byId('discard-plan').addEventListener('click', () => {
  selectShow(draft.id);
  notice.textContent = 'Unsaved changes discarded.';
});
byId('save-plan').addEventListener('click', () => action(async () => {
  const saved = await api(`/api/shows/${draft.id}`, 'PUT', draft);
  shows = shows.map(show => show.id === saved.id ? saved : show);
  selectShow(saved.id);
  notice.textContent = 'Show plan saved.';
}));

function showPreview(data) {
  previewRevision = data.revision;
  byId('preview-film').textContent = data.film;
  byId('existing-cast').textContent = data.existing.length ? `Existing film cast: ${data.existing.join(', ')}` : 'Existing film cast: none';
  const list = byId('planned-cast');
  list.replaceChildren(...data.planned.map(member => {
    const item = document.createElement('li');
    item.textContent = `${member.name} — ${member.status === 'already_cast' ? 'Already in film' : 'Will be added'}${member.reference ? ` · ${member.reference}` : ''}`;
    return item;
  }));
  castPreview.hidden = false;
}
byId('preview-cast').addEventListener('click', () => action(async () => {
  clearPreview();
  showPreview(await api(`${endpoint()}/preview`));
}));
byId('send-episode').addEventListener('click', () => action(async () => {
  const target = endpoint();
  const revision = previewRevision;
  clearPreview();
  const result = await api(`${target}/send`, 'POST', {revision});
  notice.textContent = result.added.length ? `Added to ${result.film}: ${result.added.join(', ')}.`
    : `No cast changes needed in ${result.film}.`;
}));

action(async () => {
  const [plans, library, studio] = await Promise.all([
    api('/api/shows'), api('/api/people'), api('/api/studio/films').catch(error => {
      byId('film-notice').textContent = error.message;
      return [];
    }),
  ]);
  shows = plans;
  people = library.people;
  films = new Map(studio.map(film => [film.id, film.name]));
  selectShow(shows[0]?.id ?? '');
});
