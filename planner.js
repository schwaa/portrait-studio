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
const picker = byId('cast-picker');
const pickerSearch = byId('picker-search');
const pickerTraits = byId('picker-traits');
const pickerPeople = byId('picker-people');
const renameShow = byId('rename-show');
const showNewShow = byId('show-new-show');
const showNewEpisode = byId('show-new-episode');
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
  showNewShow.disabled = busy || dirty;
  renameShow.disabled = busy;
  showNewEpisode.disabled = busy || full;
  for (const input of newEpisode.elements) input.disabled = busy || full;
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

function reveal(button, panel, open) {
  panel.hidden = !open;
  button.setAttribute('aria-expanded', String(open));
  if (open) panel.querySelector('input').focus();
}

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

function castCard(id, kind, ...content) {
  const person = actor(id);
  const card = node('fieldset', undefined, 'cast-card');
  card.dataset.person = id;
  card.append(node('legend', `${person.name} · ${kind}`), thumbnail(person), ...content);
  return card;
}

function actionButton(text, onClick) {
  const button = node('button', text, 'secondary');
  button.type = 'button';
  button.addEventListener('click', onClick);
  return button;
}

function regularCard(selected, id) {
  const label = node('label', undefined, 'roster-check');
  const input = node('input');
  input.type = 'checkbox';
  input.checked = !selected.exclude.includes(id);
  input.addEventListener('change', () => {
    toggle(selected.exclude, id, !input.checked);
    drawReferenceMembers(selected);
    markDirty();
  });
  label.append(input, 'In this episode');
  return castCard(id, 'Regular', label, actionButton('Remove from show', () => {
    setRegular(id, false);
    byId('add-cast').focus();
  }));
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
  if (selected.guest_pitches?.[id]
    && !confirm(`Remove ${actor(id).name} and delete their role notes for this episode?`)) return;
  toggle(selected.guests, id, false);
  delete selected.guest_pitches?.[id];
  delete selected.references?.[id];
  drawCast(selected);
  drawReferenceMembers(selected);
  markDirty();
}

function guestCard(selected, id) {
  return castCard(id, 'Guest',
    pitchField(selected, id, 'role', 'Role', 120),
    pitchField(selected, id, 'why', 'Why this actor fits', 1000, 3),
    actionButton('Remove from episode', () => {
      removeGuest(selected, id);
      byId('add-cast').focus();
    }));
}

function drawCast(selected) {
  const container = byId('episode-cast');
  container.replaceChildren(...draft.recurring.map(id => regularCard(selected, id)),
    ...selected.guests.map(id => guestCard(selected, id)));
  if (!container.children.length) container.append(node('p', 'No cast yet.', 'hint'));
}

// Updates buttons in place so a click never redraws the grid or drops focus.
function syncPicker() {
  const selected = episode();
  if (!selected) return;
  const regularsFull = draft.recurring.length >= CAST_LIMIT;
  const guestsFull = selected.guests.length >= CAST_LIMIT;
  byId('regular-limit').hidden = !regularsFull;
  byId('guest-limit').hidden = !guestsFull;
  for (const item of pickerPeople.children) {
    const [regular, guest] = item.querySelectorAll('button');
    const isRegular = draft.recurring.includes(item.dataset.person);
    const isGuest = selected.guests.includes(item.dataset.person);
    regular.setAttribute('aria-pressed', String(isRegular));
    guest.setAttribute('aria-pressed', String(isGuest));
    regular.disabled = regularsFull && !isRegular;
    guest.disabled = isRegular || (guestsFull && !isGuest);
  }
}

function pickerCard(person, match, preferred) {
  const photo = match ? (match.id ? `look:${match.id}` : person.canonical_still) : preferred ?? person.canonical_still;
  const image = node('img');
  image.alt = '';
  image.loading = 'lazy';
  image.decoding = 'async';
  image.src = photoUrl(person, photo);
  const info = node('div', undefined, 'person-caption');
  info.append(node('strong', person.name));
  if (match?.id) info.append(node('small', `Match: ${match.name}`, 'match-label'));
  const regular = actionButton('Regular', () => {
    setRegular(person.id, !draft.recurring.includes(person.id));
    syncPicker();
  });
  regular.setAttribute('aria-label', `Regular: ${person.name}`);
  const guest = actionButton('Guest', () => {
    const selected = episode();
    if (selected.guests.includes(person.id)) removeGuest(selected, person.id);
    else {
      selected.guests.push(person.id);
      drawCast(selected);
      drawReferenceMembers(selected);
      markDirty();
    }
    syncPicker();
  });
  guest.setAttribute('aria-label', `Guest: ${person.name}`);
  const buttons = node('div', undefined, 'pick-actions');
  buttons.append(regular, guest);
  const card = node('div', undefined, 'person');
  card.append(image, info, buttons);
  const item = node('li');
  item.dataset.person = person.id;
  item.append(card);
  return item;
}

let pickerPage = 1;
let pickerRequest = 0;
async function loadPicker(page = 1) {
  const request = ++pickerRequest;
  const params = new URLSearchParams({page, limit: 24});
  if (pickerSearch.value.trim()) params.set('q', pickerSearch.value.trim());
  for (const select of pickerTraits.querySelectorAll('select')) if (select.value) params.set(select.name, select.value);
  const status = byId('picker-status');
  const more = byId('picker-more');
  status.textContent = 'Loading actors…';
  more.hidden = true;
  if (page === 1) pickerPeople.replaceChildren();
  try {
    const library = await api(`/api/people?${params}`);
    if (request !== pickerRequest) return;
    if (!profileOptions) {
      profileOptions = library.profile_options;
      profileFields(pickerTraits, {}, true);
    }
    pickerPage = library.page;
    for (const person of library.people) {
      if (!peopleById.has(person.id)) people.push(person);
      peopleById.set(person.id, person);
    }
    pickerPeople.append(...library.people.map(person =>
      pickerCard(person, library.matches[person.id], library.default_photos[person.id])));
    status.textContent = library.total ? `${library.total} ${library.total === 1 ? 'actor' : 'actors'}`
      : params.size > 2 ? 'No actors match. Remove a filter or change the search.' : 'Add actors in the actor library first.';
    more.hidden = pickerPeople.children.length >= library.total;
    syncPicker();
  } catch (error) { if (request === pickerRequest) status.textContent = error.message; }
}

function setRegular(id, checked) {
  const affected = draft.episodes.filter(item => checked ? item.guest_pitches?.[id]
    : item.exclude.includes(id) || item.references?.[id]).map(episodeLabel);
  const loss = checked ? 'guest role notes' : 'reference set and skip choices';
  if (affected.length && !confirm(`This deletes ${actor(id).name}'s ${loss} in: ${affected.join(', ')}. Continue?`)) return;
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
  drawCast(selected);
  drawReferenceMembers(selected);
}

function drawPlan() {
  byId('show-panel').hidden = !draft;
  renameShow.hidden = !draft;
  if (draft) {
    byId('show-name').value = draft.name;
    if (!episode()) selectedEpisodeKey = draft.episodes[0] ? episodeKey(draft.episodes[0]) : '';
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
  byId('show-controls').hidden = true;
  renameShow.setAttribute('aria-expanded', 'false');
  newShow.hidden = shows.length > 0;
  showNewShow.setAttribute('aria-expanded', String(!newShow.hidden));
  newEpisode.hidden = !draft || draft.episodes.length > 0;
  showNewEpisode.setAttribute('aria-expanded', String(!newEpisode.hidden));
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
  reveal(showNewEpisode, newEpisode, false);
  drawPlan();
  markDirty();
  pitchInput.focus();
});
renameShow.addEventListener('click', () => reveal(renameShow, byId('show-controls'), byId('show-controls').hidden));
showNewShow.addEventListener('click', () => reveal(showNewShow, newShow, newShow.hidden));
showNewEpisode.addEventListener('click', () => reveal(showNewEpisode, newEpisode, newEpisode.hidden));
byId('show-name').addEventListener('input', event => { draft.name = event.target.value; markDirty(); });
titleInput.addEventListener('input', () => {
  episode().title = titleInput.value;
  updateEpisodeLabels();
  markDirty();
});
pitchInput.addEventListener('input', () => { episode().pitch = pitchInput.value; markDirty(); });

byId('add-cast').addEventListener('click', () => {
  picker.showModal();
  loadPicker();
});
let pickerTimer;
pickerSearch.addEventListener('input', () => {
  clearTimeout(pickerTimer);
  pickerTimer = setTimeout(() => loadPicker(), 200);
});
pickerTraits.addEventListener('change', () => loadPicker());
byId('picker-more').addEventListener('click', () => loadPicker(pickerPage + 1));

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
  else showNewEpisode.focus();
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
