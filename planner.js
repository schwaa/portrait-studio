'use strict';

const CAST_LIMIT = 32;
const EPISODE_LIMIT = 150;
const showPicker = byId('show-picker');
const linkFilm = byId('link-film');
const newShow = byId('new-show');
const newEpisode = byId('new-episode');
const episodeList = byId('episode-list');
const titleInput = byId('episode-title');
const pitchInput = byId('episode-pitch');
const guestSearch = byId('guest-search');
const notice = byId('planner-notice');
const castPreview = byId('cast-preview');
let shows = [];
let people = [];
let peopleById = new Map();
let films = new Map();
let filmsLoading = true;
let filmsError = '';
let draft;
let selectedEpisodeKey = '';
let dirty = false;
let busy = false;
let previewRevision;

function episodeKey(item) { return item.episode_id ? `draft:${item.episode_id}` : `film:${item.film_id}`; }
function episode() { return draft?.episodes.find(item => episodeKey(item) === selectedEpisodeKey); }
function endpoint() { return `/api/shows/${draft.id}/episodes/${encodeURIComponent(episode().film_id)}`; }
function filmLabel(id) { return films.get(id) ?? id; }
function episodeLabel(item) { return item.title || (item.film_id ? filmLabel(item.film_id) : 'Untitled episode'); }
function actor(id) { return peopleById.get(id) ?? {id, name: `${id} (Unavailable)`}; }
function titleMissing() { return Boolean(draft?.episodes.some(item => item.episode_id && !item.title?.trim())); }

function clearPreview() {
  previewRevision = undefined;
  castPreview.hidden = true;
}

function syncControls() {
  const selected = episode();
  showPicker.disabled = busy || dirty;
  for (const input of newShow.elements) input.disabled = busy || dirty;
  for (const id of ['show-controls', 'plan-controls', 'link-controls']) byId(id).disabled = busy;
  const full = draft?.episodes.length >= EPISODE_LIMIT;
  for (const input of newEpisode.elements) input.disabled = full;
  byId('episode-limit').hidden = !full;
  byId('save-actions').hidden = !draft;
  byId('save-plan').disabled = busy || !dirty || !draft?.name.trim() || titleMissing();
  byId('discard-plan').disabled = busy || !dirty;
  byId('link-episode').disabled = !selected || !linkFilm.value;
  byId('unlink-episode').hidden = !selected?.film_id;
  byId('transfer-controls').hidden = !selected?.film_id;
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
  notice.textContent = titleMissing() ? 'Enter an episode title before saving.'
    : 'Unsaved changes. Save the plan before previewing a transfer.';
  syncControls();
}

function toggle(ids, id, checked) {
  if (checked) ids.push(id);
  else ids.splice(ids.indexOf(id), 1);
}

function checkRow(person, checked, onChange) {
  const label = node('label', undefined, 'roster-check');
  const input = node('input');
  input.type = 'checkbox';
  input.checked = checked;
  input.dataset.person = person.id;
  input.addEventListener('change', () => onChange(person.id, input.checked));
  label.append(input, person.name);
  return label;
}

function emptyRow(text) { return node('p', text, 'hint roster-limit'); }

function thumbnail(person) {
  const image = node('img', undefined, 'actor-thumb');
  image.alt = '';
  image.loading = 'lazy';
  image.decoding = 'async';
  if (person.canonical_still) image.src = `${stillUrl(person, person.canonical_still)}/thumbnail`;
  return image;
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

function drawReturning(selected) {
  const container = byId('episode-recurring');
  container.replaceChildren(...draft.recurring.map(id => checkRow(actor(id), !selected.exclude.includes(id), (id, checked) => {
    toggle(selected.exclude, id, !checked);
    drawReferenceMembers(selected);
    markDirty();
  })));
  if (!draft.recurring.length) container.append(emptyRow('No show regulars yet.'));
}

function pitchField(selected, id, key, label, maxLength, rows) {
  const wrapper = node('label', label);
  const input = node(rows ? 'textarea' : 'input');
  if (rows) input.rows = rows;
  input.name = key;
  input.maxLength = maxLength;
  input.value = selected.guest_pitches?.[id]?.[key] ?? '';
  input.addEventListener('input', () => {
    selected.guest_pitches ??= {};
    const pitch = selected.guest_pitches[id] ??= {role: '', why: ''};
    pitch[key] = input.value;
    if (!pitch.role.trim() && !pitch.why.trim()) delete selected.guest_pitches[id];
    markDirty();
  });
  wrapper.append(input);
  return wrapper;
}

function removeGuest(selected, id) {
  toggle(selected.guests, id, false);
  delete selected.guest_pitches?.[id];
  delete selected.references?.[id];
  drawGuests(selected);
  drawReferenceMembers(selected);
  markDirty();
  guestSearch.focus();
}

function drawGuests(selected) {
  const container = byId('episode-guests');
  container.replaceChildren(...selected.guests.map(id => {
    const person = actor(id);
    const card = node('fieldset', undefined, 'guest-card');
    card.dataset.person = id;
    const remove = node('button', `Remove ${person.name}`, 'secondary');
    remove.type = 'button';
    remove.addEventListener('click', () => removeGuest(selected, id));
    card.append(node('legend', person.name), thumbnail(person),
      pitchField(selected, id, 'role', 'Role', 120),
      pitchField(selected, id, 'why', 'Why this actor fits', 1000, 3),
      remove);
    return card;
  }));
  if (!selected.guests.length) container.textContent = 'No guest stars yet.';
  drawCandidates(selected);
}

function drawCandidates(selected) {
  const full = selected.guests.length >= CAST_LIMIT;
  byId('guest-limit').hidden = !full;
  const taken = new Set([...draft.recurring, ...selected.guests]);
  const query = guestSearch.value.trim().toLowerCase();
  const matches = people.filter(person => !taken.has(person.id)
    && (!query || `${person.name}\n${person.description ?? ''}`.toLowerCase().includes(query)));
  const visible = matches.slice(0, 24);
  const container = byId('guest-candidates');
  container.replaceChildren(...visible.map(person => {
    const label = node('label', undefined, 'guest-pick');
    const input = node('input');
    input.type = 'checkbox';
    input.disabled = full;
    input.setAttribute('aria-label', `Add ${person.name}`);
    input.addEventListener('change', () => {
      selected.guests.push(person.id);
      drawGuests(selected);
      drawReferenceMembers(selected);
      markDirty();
      byId('episode-guests').querySelector(`[data-person="${CSS.escape(person.id)}"] [name="role"]`).focus();
    });
    label.append(thumbnail(person), node('span', person.name), input);
    return label;
  }));
  if (!visible.length) container.append(emptyRow(people.length ? 'No available actors match.' : 'Add actors in the actor library first.'));
  if (visible.length < matches.length) {
    container.append(node('p', `Showing ${visible.length} of ${matches.length}. Search to narrow the list.`, 'hint roster-limit'));
  }
}

function drawRecurring() {
  const query = byId('roster-search').value.trim().toLowerCase();
  const missing = draft.recurring.filter(id => !peopleById.has(id)).map(actor);
  const matches = [...missing, ...people].filter(person => !query || person.name.toLowerCase().includes(query));
  const regulars = new Set(draft.recurring);
  const selected = matches.filter(person => regulars.has(person.id));
  const visible = [...selected,
    ...matches.filter(person => !regulars.has(person.id)).slice(0, Math.max(0, 24 - selected.length))];
  const container = byId('recurring-cast');
  container.replaceChildren(...visible.map(person => checkRow(person, regulars.has(person.id), setRegular)));
  if (!visible.length) container.append(emptyRow(people.length ? 'No actors match.' : 'Add actors in the actor library first.'));
  if (visible.length < matches.length) {
    container.append(node('p', `Showing ${visible.length} of ${matches.length}. Search to narrow the list.`, 'hint roster-limit'));
  }
  syncRegularLimit();
}

// Updates the cap in place so a click never reorders the list under the pointer or drops focus.
function syncRegularLimit() {
  const full = draft.recurring.length >= CAST_LIMIT;
  byId('regular-limit').hidden = !full;
  for (const input of byId('recurring-cast').querySelectorAll('input')) input.disabled = full && !input.checked;
}

function setRegular(id, checked) {
  toggle(draft.recurring, id, checked);
  for (const item of draft.episodes) {
    if (checked) {
      item.guests = item.guests.filter(value => value !== id);
      delete item.guest_pitches?.[id];
    } else {
      item.exclude = item.exclude.filter(value => value !== id);
      if (!item.guests.includes(id)) delete item.references?.[id];
    }
  }
  syncRegularLimit();
  drawEpisode();
  markDirty();
}

function drawEpisodeList() {
  episodeList.replaceChildren(...draft.episodes.map(item => {
    const key = episodeKey(item);
    const button = node('button', undefined, 'secondary');
    button.type = 'button';
    button.dataset.key = key;
    if (key === selectedEpisodeKey) button.setAttribute('aria-current', 'true');
    button.append(node('span', episodeLabel(item)), node('small', item.film_id ? 'Linked' : 'Draft', 'hint'));
    button.addEventListener('click', () => {
      selectedEpisodeKey = key;
      clearPreview();
      drawPlan();
      focusEpisodeButton();
    });
    const row = node('li');
    row.append(button);
    return row;
  }));
}

function focusEpisodeButton() { episodeList.querySelector('[aria-current]')?.focus(); }

function updateEpisodeLabels() {
  const labels = new Map(draft?.episodes.map(item => [episodeKey(item), episodeLabel(item)]));
  for (const button of episodeList.querySelectorAll('button')) {
    button.firstChild.textContent = labels.get(button.dataset.key);
  }
}

function drawHandoff() {
  const selected = episode();
  byId('handoff').hidden = !selected;
  if (!selected) return;
  const linked = new Set(draft.episodes.map(item => item.film_id));
  const eligible = [...films].filter(([id]) => !linked.has(id));
  linkFilm.replaceChildren(new Option(filmsLoading ? 'Loading Studio projects…' : 'Choose a Studio project', ''),
    ...eligible.map(([id, name]) => new Option(name, id)));
  linkFilm.disabled = !eligible.length;
  titleInput.placeholder = selected.film_id ? filmLabel(selected.film_id) : '';
  const status = byId('film-notice');
  status.textContent = selected.film_id ? `Linked to ${filmLabel(selected.film_id)}. ` : '';
  if (filmsLoading) status.append('Loading Studio projects…');
  else if (filmsError) {
    const connection = node('a', 'Check the Studio connection');
    connection.href = '/studio';
    status.append(`${filmsError} `, connection);
  } else if (!films.size) status.append('No Studio projects found. Create a project in Imagination Studio before linking.');
}

function drawEpisode() {
  const selected = episode();
  byId('episode-pane').hidden = !selected;
  drawHandoff();
  const empty = byId('empty-plan');
  empty.hidden = Boolean(selected);
  empty.textContent = draft ? 'Add an episode to start its pitch and cast.' : 'Create a show to start planning an episode.';
  if (!selected) return;
  titleInput.value = selected.title ?? '';
  pitchInput.value = selected.pitch ?? '';
  drawReturning(selected);
  drawGuests(selected);
  drawReferenceMembers(selected);
}

function drawPlan() {
  byId('show-panel').hidden = !draft;
  if (draft) {
    byId('show-name').value = draft.name;
    if (!episode()) selectedEpisodeKey = draft.episodes[0] ? episodeKey(draft.episodes[0]) : '';
    drawRecurring();
    drawEpisodeList();
  }
  drawEpisode();
  syncControls();
}

function selectShow(id) {
  const show = shows.find(item => item.id === id);
  if (draft?.id !== id) selectedEpisodeKey = '';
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
    const show = await api('/api/shows', {method: 'POST', body: {name}});
    shows.push(show);
    newShow.reset();
    selectShow(show.id);
  });
});
newEpisode.addEventListener('submit', event => {
  event.preventDefault();
  const title = newEpisode.elements.title.value.trim();
  if (!title) { notice.textContent = 'Enter an episode title.'; return; }
  const item = {episode_id: randomId(), film_id: null, title, pitch: '', guests: [], exclude: [],
    references: {}, guest_pitches: {}};
  draft.episodes.push(item);
  selectedEpisodeKey = episodeKey(item);
  newEpisode.reset();
  drawPlan();
  markDirty();
  pitchInput.focus();
});
byId('show-name').addEventListener('input', event => { draft.name = event.target.value; markDirty(); });
titleInput.addEventListener('input', () => {
  episode().title = titleInput.value;
  updateEpisodeLabels();
  markDirty();
});
pitchInput.addEventListener('input', () => { episode().pitch = pitchInput.value; markDirty(); });

let rosterTimer;
byId('roster-search').addEventListener('input', () => {
  clearTimeout(rosterTimer);
  rosterTimer = setTimeout(() => { if (draft) drawRecurring(); }, 200);
});
let guestTimer;
guestSearch.addEventListener('input', () => {
  clearTimeout(guestTimer);
  guestTimer = setTimeout(() => {
    const selected = episode();
    if (selected) drawCandidates(selected);
  }, 200);
});

linkFilm.addEventListener('change', syncControls);
byId('link-episode').addEventListener('click', () => {
  const selected = episode();
  selected.film_id = linkFilm.value;
  selectedEpisodeKey = episodeKey(selected);
  drawEpisodeList();
  drawHandoff();
  markDirty();
});
byId('unlink-episode').addEventListener('click', () => {
  const selected = episode();
  // A legacy row is identified only by its film, so give it a draft identity before removing the link.
  if (!selected.episode_id) {
    // Cut by code point so an emoji is never split in half.
    selected.title ||= [...filmLabel(selected.film_id)].slice(0, 120).join('');
    selected.episode_id = randomId();
  }
  selected.film_id = null;
  selectedEpisodeKey = episodeKey(selected);
  titleInput.value = selected.title;
  drawEpisodeList();
  drawHandoff();
  markDirty();
  // The unlink button is now hidden; keep keyboard users in the handoff.
  if (linkFilm.disabled) focusEpisodeButton();
  else linkFilm.focus();
});
byId('delete-episode').addEventListener('click', () => {
  if (!confirm('Delete this episode from the show plan?')) return;
  draft.episodes = draft.episodes.filter(item => episodeKey(item) !== selectedEpisodeKey);
  drawPlan();
  markDirty();
  if (episode()) focusEpisodeButton();
  else newEpisode.elements.title.focus();
});
byId('discard-plan').addEventListener('click', () => {
  selectShow(draft.id);
  notice.textContent = 'Unsaved changes discarded.';
});
byId('save-plan').addEventListener('click', () => action(async () => {
  const saved = await api(`/api/shows/${draft.id}`, {method: 'PUT', body: draft});
  shows = shows.map(show => show.id === saved.id ? saved : show);
  selectShow(saved.id);
  notice.textContent = 'Show plan saved.';
}));
window.addEventListener('beforeunload', event => {
  if (!dirty) return;
  event.preventDefault();
  event.returnValue = '';
});

function showPreview(data) {
  previewRevision = data.revision;
  byId('preview-film').textContent = data.film;
  byId('existing-cast').textContent = data.existing.length ? `Existing film cast: ${data.existing.join(', ')}` : 'Existing film cast: none';
  const list = byId('planned-cast');
  list.replaceChildren(...data.planned.map(member => {
    return node('li', `${member.name} — ${member.status === 'already_cast' ? 'Already in film' : 'Will be added'}${member.reference ? ` · ${member.reference}` : ''}`);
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
  const result = await api(`${target}/send`, {method: 'POST', body: {revision}});
  notice.textContent = result.added.length ? `Added to ${result.film}: ${result.added.join(', ')}.`
    : `No cast changes needed in ${result.film}.`;
}));

// Studio can be slow or absent; local planning never waits for it.
api('/api/studio/films')
  .then(list => { films = new Map(list.map(film => [film.id, film.name])); })
  .catch(error => { filmsError = error.message; })
  .finally(() => {
    filmsLoading = false;
    updateEpisodeLabels();
    drawHandoff();
    syncControls();
  });
action(async () => {
  const [plans, library] = await Promise.all([api('/api/shows'), api('/api/people')]);
  shows = plans;
  people = library.people;
  peopleById = new Map(people.map(person => [person.id, person]));
  selectShow(shows[0]?.id ?? '');
});
