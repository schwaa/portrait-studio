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

// Stays empty unless this actor has a saved reference set to choose from.
function photosField(selected, id) {
  const field = node('div', undefined, 'cast-photos');
  if (!draft.recurring.includes(id) || !selected.exclude.includes(id)) fillPhotosField(field, selected, id);
  return field;
}

async function fillPhotosField(field, selected, id) {
  let sets;
  try { sets = await api(`/api/people/${encodeURIComponent(id)}/reference-sets`); }
  catch (error) {
    field.append(node('p', `Could not load this actor’s saved sheets: ${error.message}`, 'hint'));
    return;
  }
  const choice = selected.references?.[id];
  if (!sets.length && !choice) return;
  const select = node('select');
  select.append(new Option('Default photos', ''), ...sets.flatMap(set => [
    new Option(`${set.name}: Close-up + Front`, `${set.id} dialogue`),
    new Option(`${set.name}: Front + Side`, `${set.id} wide`)]));
  if (choice) {
    const value = `${choice.set_id} ${choice.mode}`;
    if (!sets.some(set => set.id === choice.set_id)) select.append(new Option('Missing sheet: choose again', value));
    select.value = value;
  }
  select.addEventListener('change', () => {
    const [set_id, mode] = select.value.split(' ');
    if (set_id) selected.references[id] = {set_id, mode};
    else delete selected.references[id];
    markDirty();
  });
  const label = node('label', 'Photos sent to Studio (optional)');
  label.append(select);
  field.append(label);
}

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
  let photos = photosField(selected, id);
  input.addEventListener('change', () => {
    toggle(selected.exclude, id, !input.checked);
    if (!input.checked) delete selected.references[id];
    // Replaced in place so the checkbox keeps focus.
    const next = photosField(selected, id);
    photos.replaceWith(next);
    photos = next;
    markDirty();
  });
  label.append(input, 'In this episode');
  return castCard(id, 'Regular', label, photos, actionButton('Remove from show', () => {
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
  markDirty();
}

function guestCard(selected, id) {
  return castCard(id, 'Guest',
    pitchField(selected, id, 'role', 'Role', 120),
    pitchField(selected, id, 'why', 'Why this actor fits', 1000, 3),
    photosField(selected, id),
    actionButton('Remove from episode', () => {
      removeGuest(selected, id);
      byId('add-cast').focus();
    }));
}

function drawCast(selected) {
  const active = new Set([...draft.recurring.filter(id => !selected.exclude.includes(id)), ...selected.guests]);
  selected.references ??= {};
  for (const id of Object.keys(selected.references)) if (!active.has(id)) delete selected.references[id];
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
  for (const box of picker.querySelectorAll('.pick-actions')) {
    const [regular, guest] = box.querySelectorAll('button');
    const isRegular = draft.recurring.includes(box.dataset.person);
    const isGuest = selected.guests.includes(box.dataset.person);
    regular.setAttribute('aria-pressed', String(isRegular));
    guest.setAttribute('aria-pressed', String(isGuest));
    regular.disabled = regularsFull && !isRegular;
    guest.disabled = isRegular || (guestsFull && !isGuest);
  }
}

function castButtons(person) {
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
      markDirty();
    }
    syncPicker();
  });
  guest.setAttribute('aria-label', `Guest: ${person.name}`);
  const buttons = node('div', undefined, 'pick-actions');
  buttons.dataset.person = person.id;
  buttons.append(regular, guest);
  return buttons;
}

function pickerCard(person, match, preferred, reason) {
  const photo = match ? (match.id ? `look:${match.id}` : person.canonical_still) : preferred ?? person.canonical_still;
  const image = node('img');
  image.alt = '';
  image.loading = 'lazy';
  image.decoding = 'async';
  image.src = photoUrl(person, photo);
  const info = node('div', undefined, 'person-caption');
  info.append(node('strong', person.name));
  if (match?.id) info.append(node('small', `Match: ${match.name}`, 'match-label'));
  if (reason) info.append(node('small', reason, 'match-reason'));
  const {picked} = casting().compare;
  // The comparison uses whichever photo this actor was last shown with.
  if (picked.has(person.id)) picked.set(person.id, {person, photo});
  const compare = node('label', undefined, 'pick-compare');
  const box = node('input');
  box.type = 'checkbox';
  box.checked = picked.has(person.id);
  box.setAttribute('aria-label', `Compare: ${person.name}`);
  box.addEventListener('change', () => pick(person, photo, box.checked));
  compare.append(box, 'Compare');
  const card = node('div', undefined, 'person');
  card.append(image, info, compare, castButtons(person));
  const item = node('li');
  item.dataset.person = person.id;
  item.dataset.photo = photo;
  item.append(card);
  return item;
}

function addPeople(rows) {
  for (const person of rows) {
    if (!peopleById.has(person.id)) people.push(person);
    peopleById.set(person.id, person);
  }
}

const briefInput = byId('picker-brief');
const backToBrowsing = byId('back-to-browsing');
const newFromBrief = byId('new-from-brief');
let pickerPage = 1;
let pickerRequest = 0;
let pickerLoading = false;
let matchAbort;
// null while browsing, the submitted brief while ranking, '' once that brief has been edited.
let matchBrief = null;

function cancelPickerLoad() {
  pickerRequest++;
  matchAbort?.abort();
  pickerLoading = false;
}

function pickerFilters() {
  return Object.fromEntries([...pickerTraits.querySelectorAll('select')]
    .filter(select => select.value).map(select => [select.name, select.value]));
}

async function loadMatches() {
  cancelPickerLoad();
  const request = pickerRequest;
  matchAbort = new AbortController();
  const status = byId('picker-status');
  status.textContent = 'Matching actors…';
  byId('picker-more').hidden = true;
  pickerPeople.replaceChildren();
  pickerLoading = true;
  try {
    const result = await api('/api/casting/matches', {method: 'POST', signal: matchAbort.signal,
      body: {brief: matchBrief, q: pickerSearch.value.trim(), traits: pickerFilters()}});
    if (request !== pickerRequest) return;
    addPeople(result.people);
    pickerPeople.append(...result.people.map(person => pickerCard(person, result.matches[person.id],
      result.default_photos[person.id], result.reasons[person.id])));
    status.textContent = !result.total ? 'No suggested matches. Change the filters or description, or create a new actor.'
      : result.total > result.people.length ? `Top ${result.people.length} of ${result.total} suggested matches`
      : `${result.total} suggested ${result.total === 1 ? 'match' : 'matches'}`;
    syncPicker();
  } catch (error) { if (request === pickerRequest) status.textContent = error.message; }
  if (request === pickerRequest) pickerLoading = false;
}

function refreshPicker() {
  if (matchBrief === null) loadPicker();
  else if (matchBrief) loadMatches();
}

async function loadPicker(page = 1) {
  cancelPickerLoad();
  const request = pickerRequest;
  pickerLoading = true;
  const params = new URLSearchParams({page, limit: 24, ...pickerFilters()});
  if (pickerSearch.value.trim()) params.set('q', pickerSearch.value.trim());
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
    addPeople(library.people);
    pickerPeople.append(...library.people.map(person =>
      pickerCard(person, library.matches[person.id], library.default_photos[person.id])));
    status.textContent = library.total ? `${library.total} ${library.total === 1 ? 'actor' : 'actors'}`
      : params.size > 2 ? 'No actors match. Remove a filter or change the search.' : 'Add actors in the actor library first.';
    more.hidden = pickerPeople.children.length >= library.total;
    syncPicker();
  } catch (error) { if (request === pickerRequest) status.textContent = error.message; }
  if (request === pickerRequest) pickerLoading = false;
}

const COMPARE_LIMIT = 8;
const OUTFIT_BYTES = 16 * 1024 * 1024;
const compareToggle = byId('compare-toggle');
const comparePanel = byId('compare-panel');
const compareNotice = byId('compare-notice');
const outfitText = byId('outfit-text');
const outfitFile = byId('outfit-file');
const outfitPreview = byId('outfit-preview');
const tryOutfit = byId('try-outfit');
// Briefs, shortlists and try-on results per episode, kept only while this page is open.
const castingByEpisode = new Map();
let outfitURL;
let stopComparePolling;
let sending = Promise.resolve();

function casting() {
  const selected = episode();
  const key = `${draft.id}/${selected.episode_id ?? selected.film_id}`;
  if (!castingByEpisode.has(key)) {
    castingByEpisode.set(key, {brief: '', compare: {on: false, picked: new Map(), mode: 'text', text: '', file: null, rows: []}});
  }
  return castingByEpisode.get(key);
}

function drawShortlist() {
  const {picked, rows} = casting().compare;
  byId('compare-count').textContent = `${picked.size} of ${COMPARE_LIMIT} actors selected`;
  byId('compare-shortlist').replaceChildren(...[...picked.values()].map(({person}) => {
    const button = actionButton(`${person.name} ×`, () => {
      pick(person, '', false);
      compareToggle.focus();
    });
    button.setAttribute('aria-label', `Remove ${person.name} from comparison`);
    const item = node('li');
    item.append(button);
    return item;
  }));
  for (const item of picker.querySelectorAll('li[data-person]')) {
    item.querySelector('.pick-compare input').checked = picked.has(item.dataset.person);
  }
  tryOutfit.textContent = `Try outfit on ${picked.size} ${picked.size === 1 ? 'actor' : 'actors'}`;
  tryOutfit.disabled = !picked.size || rows.some(row => ['waiting', 'submitting'].includes(row.status));
}

function pick(person, photo, checked) {
  const {picked} = casting().compare;
  compareNotice.textContent = '';
  if (!checked) picked.delete(person.id);
  else if (picked.size < COMPARE_LIMIT) picked.set(person.id, {person, photo});
  else compareNotice.textContent = `Compare up to ${COMPARE_LIMIT} actors. Remove one to add another.`;
  drawShortlist();
}

function drawOutfit() {
  const {mode, text, file} = casting().compare;
  for (const radio of comparePanel.querySelectorAll('input[name=outfit-mode]')) radio.checked = radio.value === mode;
  byId('outfit-text-field').hidden = mode !== 'text';
  byId('outfit-file-field').hidden = mode !== 'image';
  outfitText.value = text;
  if (outfitURL) URL.revokeObjectURL(outfitURL);
  outfitURL = mode === 'image' && file ? URL.createObjectURL(file) : undefined;
  outfitPreview.hidden = !outfitURL;
  if (outfitURL) outfitPreview.querySelector('img').src = outfitURL;
}

function editsUrl(row, suffix = '') { return personEndpoint(row.person.id, `/edits${suffix}`); }

function updateRow(row) {
  const view = row.view;
  const label = {waiting: 'Waiting to send…', submitting: 'Sending…', queued: 'Queued', running: 'Rendering…',
    done: row.saved ? 'Saved as a look.' : 'Done. Not saved.', failed: 'Failed.', unknown: 'Submission not confirmed.'}[row.status];
  view.status.textContent = row.error ? `${label} ${row.error}` : label;
  view.result.hidden = row.status !== 'done';
  if (row.status === 'done' && !view.image.hasAttribute('src')) view.image.src = editsUrl(row, `/${row.id}/preview`);
  view.retry.hidden = row.status !== 'failed' && !row.lost;
  view.save.hidden = row.status !== 'done';
  view.name.disabled = view.saveButton.disabled = row.saved || row.saving;
}

function photoFigure(caption, image) {
  const figure = node('figure');
  figure.append(image, node('figcaption', caption));
  return figure;
}

function rowElement(row) {
  if (row.view) return row.view.item;
  const original = node('img');
  original.alt = `${row.person.name}, current photo`;
  original.src = row.photo.startsWith('look:') ? editsUrl(row, `/${row.photo.slice(5)}/preview`) : stillUrl(row.person, row.photo);
  const image = node('img');
  image.alt = `${row.person.name}, wearing the outfit`;
  const result = photoFigure('Try-on', image);
  const pair = node('div', undefined, 'compare-pair');
  pair.append(photoFigure('Current', original), result);
  const status = node('p');
  status.setAttribute('role', 'status');
  const retry = actionButton('Retry', () => {
    Object.assign(row, {id: randomId(), lost: false});
    queueRow(row);
    drawShortlist();
  });
  retry.setAttribute('aria-label', `Retry: ${row.person.name}`);
  const label = node('label', 'Look name');
  const name = node('input');
  name.maxLength = 120;
  name.value = 'Casting outfit';
  label.append(name);
  const saveButton = actionButton('Save look', async () => {
    row.saving = true;
    updateRow(row);
    try {
      const job = await api(editsUrl(row, `/${row.id}/save`), {method: 'POST', body: {name: name.value.trim() || 'Casting outfit'}});
      row.saved = job.saved;
      row.error = '';
    } catch (error) { row.error = error.message; }
    row.saving = false;
    updateRow(row);
  });
  saveButton.setAttribute('aria-label', `Save look: ${row.person.name}`);
  const save = node('div');
  save.append(label, saveButton);
  const item = node('li', undefined, 'compare-row');
  item.append(node('strong', row.person.name), pair, status, retry, save, castButtons(row.person));
  row.view = {item, status, result, image, retry, save, name, saveButton};
  updateRow(row);
  return item;
}

function drawResults() {
  byId('compare-results').replaceChildren(...casting().compare.rows.map(rowElement));
}

function drawCompare() {
  const {on} = casting().compare;
  comparePanel.hidden = !on;
  picker.classList.toggle('comparing', on);
  compareToggle.setAttribute('aria-expanded', String(on));
  compareNotice.textContent = '';
  outfitFile.value = '';
  drawOutfit();
  drawResults();
  drawShortlist();
}

function applyJob(row, job) {
  Object.assign(row, {status: job.status, error: job.error || job.poll_error || '', saved: Boolean(job.saved)});
}

async function sendRow(row) {
  row.status = 'submitting';
  updateRow(row);
  const {mode, text, file} = row.outfit;
  let url = editsUrl(row);
  let body = {id: row.id, still: row.photo, prompt: text, workflow: 'qwen-outfit', auto_add: false};
  if (mode === 'image') {
    url += '/reference';
    body = new FormData();
    for (const [key, value] of Object.entries({id: row.id, still: row.photo, workflow: 'qwen-outfit-reference', auto_add: 'false'})) {
      body.append(key, value);
    }
    body.append('outfit', file);
  }
  try { applyJob(row, await api(url, {method: 'POST', body})); }
  catch (error) {
    // Only a rejection proves nothing was queued; otherwise polling checks this same ID.
    row.status = error.status >= 400 && error.status < 500 ? 'failed' : 'unknown';
    row.error = error.message;
  }
  updateRow(row);
  if (picker.open) drawShortlist();
}

// One upload at a time, in the order they were requested.
function queueRow(row) {
  Object.assign(row, {status: 'waiting', error: ''});
  updateRow(row);
  sending = sending.then(() => sendRow(row));
}

async function pollRows() {
  for (const row of casting().compare.rows) {
    if (row.lost || !['queued', 'running', 'unknown'].includes(row.status)) continue;
    try { applyJob(row, await api(editsUrl(row, `/${row.id}`))); }
    catch (error) {
      row.lost = error.status === 404;
      row.error = row.lost ? 'Check Imagination Studio before retrying.' : error.message;
    }
    updateRow(row);
  }
}

function watchRows() {
  stopComparePolling?.();
  stopComparePolling = pollWhileVisible(2000, pollRows, 0);
}

compareToggle.addEventListener('click', () => {
  const {compare} = casting();
  compare.on = !compare.on;
  drawCompare();
  syncPicker();
});
byId('compare-all').addEventListener('click', () => {
  const {picked} = casting().compare;
  let left = 0;
  for (const item of pickerPeople.children) {
    const id = item.dataset.person;
    if (picked.has(id)) continue;
    if (picked.size < COMPARE_LIMIT) picked.set(id, {person: actor(id), photo: item.dataset.photo});
    else left++;
  }
  compareNotice.textContent = left
    ? `Compare up to ${COMPARE_LIMIT} actors: ${left} visible ${left === 1 ? 'actor was' : 'actors were'} left unchecked.` : '';
  drawShortlist();
});
for (const radio of comparePanel.querySelectorAll('input[name=outfit-mode]')) {
  radio.addEventListener('change', () => { casting().compare.mode = radio.value; drawOutfit(); });
}
outfitText.addEventListener('input', () => { casting().compare.text = outfitText.value; });
outfitFile.addEventListener('change', () => {
  const file = outfitFile.files[0];
  const usable = file && ['image/png', 'image/jpeg', 'image/webp'].includes(file.type) && file.size <= OUTFIT_BYTES;
  compareNotice.textContent = file && !usable ? 'Choose a PNG, JPEG, or WebP outfit photo up to 16 MiB.' : '';
  casting().compare.file = usable ? file : null;
  if (!usable) outfitFile.value = '';
  drawOutfit();
});
tryOutfit.addEventListener('click', () => {
  const {compare} = casting();
  const outfit = Object.freeze({mode: compare.mode, text: compare.text.trim(), file: compare.file});
  if (outfit.mode === 'text' ? !outfit.text : !outfit.file) {
    compareNotice.textContent = outfit.mode === 'text' ? 'Describe the outfit first.' : 'Choose an outfit photo first.';
    return;
  }
  compareNotice.textContent = '';
  compare.rows = [...compare.picked.values()].map(({person, photo}) =>
    ({person, photo, outfit, id: randomId(), status: 'waiting', error: '', saved: false}));
  drawResults();
  compare.rows.forEach(queueRow);
  drawShortlist();
  syncPicker();
});

let newActorEpisode;
function openPicker() {
  const state = casting();
  matchBrief = null;
  backToBrowsing.hidden = true;
  briefInput.value = state.brief;
  if (newActorEpisode !== state) {
    newActorEpisode = state;
    byId('new-actor').hidden = true;
    byId('new-actor-list').replaceChildren();
  }
  drawCompare();
  picker.showModal();
  syncPicker();
  loadPicker();
  watchRows();
}

picker.addEventListener('close', () => {
  if (picker.open) return;
  const interrupted = pickerLoading;
  cancelPickerLoad();
  clearTimeout(pickerTimer);
  pickerLoading = interrupted;
  stopComparePolling?.();
});

briefInput.addEventListener('input', () => {
  casting().brief = briefInput.value;
  if (matchBrief === null) return;
  matchBrief = '';
  cancelPickerLoad();
  pickerPeople.replaceChildren();
  byId('picker-status').textContent = 'Description changed. Click Find matches again.';
});
byId('find-matches').addEventListener('click', () => {
  const brief = briefInput.value.trim();
  if (!brief) {
    byId('picker-status').textContent = 'Enter a character description to find matches.';
    briefInput.focus();
    return;
  }
  matchBrief = brief;
  backToBrowsing.hidden = false;
  loadMatches();
});
backToBrowsing.addEventListener('click', () => {
  matchBrief = null;
  backToBrowsing.hidden = true;
  loadPicker();
  briefInput.focus();
});
newFromBrief.addEventListener('click', () => {
  let saved;
  picker.close();
  openActorGeneration({
    description: briefInput.value.trim(),
    onSave: person => {
      saved = person;
      addPeople([person]);
      byId('new-actor-list').replaceChildren(pickerCard(person));
      byId('new-actor').hidden = false;
      syncPicker();
    },
    onClose: () => {
      picker.showModal();
      syncPicker();
      if (pickerLoading) refreshPicker();
      watchRows();
      (saved ? byId('new-actor-list').querySelector('.pick-actions button:not(:disabled)') : newFromBrief)?.focus();
    },
  });
});

function setRegular(id, checked) {
  const affected = draft.episodes.filter(item => checked ? item.guest_pitches?.[id]
    : item.exclude.includes(id) || item.references?.[id]).map(episodeLabel);
  const loss = checked ? 'guest role notes' : 'photo and skip choices';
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

byId('add-cast').addEventListener('click', openPicker);
let pickerTimer;
pickerSearch.addEventListener('input', () => {
  clearTimeout(pickerTimer);
  cancelPickerLoad();
  pickerLoading = true;
  // Ranking calls the model, so wait longer for typing to stop.
  pickerTimer = setTimeout(refreshPicker, matchBrief === null ? 200 : 600);
});
pickerTraits.addEventListener('change', refreshPicker);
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
