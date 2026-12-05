'use strict';

const createForm = byId('create-form');
const importForm = byId('import-form');
const stillInput = byId('stills');
const createSource = byId('create-source');
const folderInput = byId('folder');
const peopleList = byId('people');
const searchForm = byId('search-form');
const search = byId('character-search');
const sort = byId('sort-by');
const facets = byId('search-traits');
const filters = byId('filters');
const toggleFilters = byId('toggle-filters');
const pageForm = byId('page-form');
const resultPane = byId('library-results');
const pageSize = 24;
const restoreKey = 'portrait-studio.library-return';
let page = 1;
let pending;
let searchTimer;
let stills = [];
let canonical;
let videoFrame, videoFrameURL;

byId('new-person').addEventListener('click', () => byId('create-panel').showModal());
byId('import-person').addEventListener('click', () => byId('import-panel').showModal());

const givenNames = ['Avery', 'Amara', 'Arden', 'Cass', 'Cleo', 'Dakota', 'Dara', 'Eden', 'Ellis', 'Emery',
  'Isla', 'Jules', 'Kai', 'Kit', 'Lena', 'Mara', 'Micah', 'Morgan', 'Nico', 'Noor', 'Remy', 'Riley',
  'Rowan', 'Sage', 'Sasha', 'Sky', 'Talia', 'Theo', 'Zara'];
const familyNames = ['Bennett', 'Brooks', 'Chen', 'Costa', 'Cruz', 'Dawson', 'Diaz', 'Ellison', 'Flores',
  'Hart', 'Hayes', 'Ito', 'Khan', 'Kim', 'Lin', 'Mendez', 'Navarro', 'Okafor', 'Patel', 'Reed',
  'Rivera', 'Shah', 'Singh', 'Tan', 'Vale', 'Vega', 'Walker'];
const pickName = names => names[Math.floor(Math.random() * names.length)];
byId('random-name').addEventListener('click', () => {
  const field = createForm.elements.name;
  let suggestion;
  do {
    suggestion = `${pickName(givenNames)} ${pickName(familyNames)}`;
  } while (suggestion === field.value.trim());
  field.value = suggestion;
  if (createSource.value === 'video' && videoFrame) {
    byId('create-notice').textContent = 'Frame ready. Tap Save character to add it to the library.';
  }
});

byId('vision-backfill').addEventListener('click', async event => {
  const button = event.currentTarget;
  const notice = byId('vision-backfill-status');
  button.disabled = true;
  notice.hidden = false;
  notice.textContent = 'Checking the full library for untagged photos…';
  try {
    const response = await fetch('/api/settings/vision/backfill', {method: 'POST',
      headers: {'X-Portrait-Studio': 'person-package'}});
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || 'Could not start Vision backfill.');
    notice.textContent = result.queued
      ? `${result.queued} queued · ${result.skipped} already tagged. Results become searchable as they finish. `
      : `Nothing to queue · ${result.skipped} already tagged. `;
  } catch (error) {
    notice.textContent = `${error.message} `;
  } finally {
    const link = node('a', 'Vision settings and queue');
    link.href = '/vision';
    notice.append(link);
    button.disabled = false;
  }
});

function filterState(open) {
  filters.classList.toggle('filters-open', open);
  toggleFilters.setAttribute('aria-expanded', String(open));
}
toggleFilters.addEventListener('click', () => filterState(toggleFilters.getAttribute('aria-expanded') !== 'true'));
byId('apply-mobile-filters').addEventListener('click', () => {
  filterState(false);
  toggleFilters.focus();
  find(1);
});

function parameters(targetPage) {
  const params = new URLSearchParams();
  if (search.value.trim()) params.set('q', search.value.trim());
  for (const select of facets.querySelectorAll('select')) if (select.value) params.set(select.name, select.value);
  if (sort.value !== 'name') params.set('sort', sort.value);
  if (targetPage !== 1) params.set('page', targetPage);
  return params;
}

function updateChips(params) {
  const chips = byId('active-filters');
  const active = Object.keys(profileLabels).filter(key => params.has(key));
  chips.replaceChildren(...active.map(key => {
    const label = `${profileLabels[key]}: ${traitLabel(params.get(key))}`;
    const chip = node('button', `${label} ×`, 'filter-chip');
    chip.type = 'button';
    chip.setAttribute('aria-label', `Remove ${label}`);
    chip.addEventListener('click', () => { facets.querySelector(`select[name="${key}"]`).value = ''; find(1); });
    return chip;
  }));
  chips.hidden = !active.length;
  toggleFilters.textContent = active.length ? `Filters · ${active.length}` : 'Filters';
  byId('clear-filters').disabled = !active.length;
}

function characterUrl(id, look, original = false) {
  const params = new URLSearchParams();
  if (location.search) params.set('library', location.search.slice(1));
  if (look) params.set('look', look);
  if (original) params.set('original', '1');
  return `/characters/${encodeURIComponent(id)}${params.size ? `?${params}` : ''}`;
}

function renderPeople(library) {
  peopleList.replaceChildren(...library.people.map(person => {
    const match = library.matches[person.id];
    const preferred = library.default_photos[person.id];
    const photo = match ? (match.id ? `look:${match.id}` : person.canonical_still) : preferred ?? person.canonical_still;
    const link = node('a', undefined, 'person');
    link.href = characterUrl(person.id, match?.id, Boolean(match && !match.id));
    link.dataset.person = person.id;
    link.setAttribute('aria-label', person.name);
    const image = node('img');
    image.alt = '';
    image.loading = 'lazy';
    image.decoding = 'async';
    image.src = photo.startsWith('look:') ? `/api/people/${person.id}/edits/${photo.slice(5)}/thumbnail`
      : `${stillUrl(person, photo)}/thumbnail`;
    const info = node('div', undefined, 'person-caption');
    info.append(node('strong', person.name), node('small', match ? `Match: ${match.name}` :
      `${person.stills.length} reference ${person.stills.length === 1 ? 'photo' : 'photos'}`, match ? 'match-label' : 'hint'));
    link.append(image, info);
    link.addEventListener('click', event => {
      if (!event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
        sessionStorage.setItem(restoreKey, JSON.stringify({query: location.search, top: scrollY, id: person.id}));
      }
    });
    const item = node('li');
    item.append(link);
    return item;
  }));
}

function restorePosition() {
  const raw = sessionStorage.getItem(restoreKey);
  if (!raw) return;
  sessionStorage.removeItem(restoreKey);
  const state = JSON.parse(raw);
  if (state.query !== location.search) return;
  requestAnimationFrame(() => {
    peopleList.querySelector(`[data-person="${CSS.escape(state.id)}"]`)?.focus({preventScroll: true});
    scrollTo(0, state.top);
  });
}

async function loadPeople(params, targetPage, restore = false) {
  pending?.abort();
  const controller = new AbortController();
  pending = controller;
  const request = new URLSearchParams(params);
  request.set('page', targetPage);
  request.set('limit', pageSize);
  resultPane.setAttribute('aria-busy', 'true');
  try {
    const response = await fetch(`/api/people?${request}`, {signal: controller.signal});
    if (!response.ok) throw new Error('Could not load the library. Try searching again.');
    const library = await response.json();
    if (pending !== controller) return;
    if (!profileOptions) {
      profileOptions = library.profile_options;
      const valid = Object.fromEntries([...params].filter(([key, value]) => profileOptions[key]?.includes(value)));
      profileFields(facets, valid, true);
    }
    page = library.page;
    const current = parameters(page);
    history.replaceState(null, '', current.size ? `/?${current}` : '/');
    updateChips(current);
    renderPeople(library);
    const unavailable = library.unavailable ? ` · ${library.unavailable} unavailable` : '';
    byId('result-count').textContent = `${library.total.toLocaleString()} ${library.total === 1 ? 'character' : 'characters'}${unavailable}`;
    const empty = byId('empty');
    empty.hidden = library.total > 0;
    empty.textContent = current.has('q') || [...current.keys()].some(key => key in profileLabels)
      ? 'No characters match. Try a different search or remove a filter.'
      : 'No characters yet. Create one or import a person package.';
    const pages = Math.max(1, Math.ceil(library.total / pageSize));
    byId('pagination').hidden = pages === 1;
    byId('previous-page').disabled = page <= 1;
    byId('next-page').disabled = page >= pages;
    pageForm.elements.page.value = page;
    pageForm.elements.page.max = pages;
    byId('page-total').textContent = `of ${pages}`;
    if (restore) restorePosition();
  } catch (error) {
    if (error.name !== 'AbortError') byId('result-count').textContent = error.message;
  } finally {
    if (pending === controller) resultPane.setAttribute('aria-busy', 'false');
  }
}

function find(targetPage, top = false) {
  clearTimeout(searchTimer);
  const params = parameters(targetPage);
  updateChips(params);
  if (top) resultPane.scrollIntoView({block: 'start'});
  loadPeople(params, targetPage);
}

searchForm.addEventListener('submit', event => { event.preventDefault(); find(1); });
search.addEventListener('input', () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => find(1), 250);
});
facets.addEventListener('change', () => find(1));
sort.addEventListener('change', () => find(1));
byId('clear-filters').addEventListener('click', () => {
  for (const select of facets.querySelectorAll('select')) select.value = '';
  find(1);
});
byId('previous-page').addEventListener('click', () => find(page - 1, true));
byId('next-page').addEventListener('click', () => find(page + 1, true));
pageForm.addEventListener('submit', event => { event.preventDefault(); find(Number(pageForm.elements.page.value), true); });

const initial = new URLSearchParams(location.search);
search.value = initial.get('q') ?? '';
sort.value = initial.get('sort') === 'name-desc' ? 'name-desc' : 'name';
initial.set('sort', sort.value);
const initialPage = Number(initial.get('page'));
loadPeople(initial, Number.isSafeInteger(initialPage) && initialPage > 0 ? initialPage : 1, true);
function renderOrder() {
  const list = byId('still-order');
  list.replaceChildren(...stills.map((file, index) => {
    const item = node('li');
    const label = node('label', undefined, 'canonical');
    const radio = node('input');
    radio.type = 'radio';
    radio.name = 'canonical-choice';
    radio.checked = file === canonical;
    radio.addEventListener('change', () => { canonical = file; });
    label.append(radio, ' Canonical');
    item.append(node('span', file.name, 'filename'), label);
    for (const [offset, direction] of [[-1, 'up'], [1, 'down']]) {
      const button = node('button', direction === 'up' ? '↑' : '↓', 'secondary move');
      button.type = 'button';
      button.setAttribute('aria-label', `Move ${file.name} ${direction}`);
      const next = index + offset;
      button.disabled = next < 0 || next >= stills.length;
      button.addEventListener('click', () => {
        [stills[index], stills[next]] = [stills[next], stills[index]];
        renderOrder();
        const buttons = list.children[next].querySelectorAll('button');
        (buttons[offset === -1 ? 0 : 1].disabled ? buttons[offset === -1 ? 1 : 0] : buttons[offset === -1 ? 0 : 1]).focus();
      });
      item.append(button);
    }
    return item;
  }));
}

stillInput.addEventListener('change', () => {
  stills = Array.from(stillInput.files);
  canonical = stills[0];
  renderOrder();
});

function updateCreateSource() {
  const fromVideo = createSource.value === 'video';
  byId('create-photo-source').hidden = fromVideo;
  byId('create-video-source').hidden = !fromVideo;
  stillInput.disabled = fromVideo;
  stillInput.required = !fromVideo;
  byId('create-notice').textContent = '';
}
createSource.addEventListener('change', updateCreateSource);
updateCreateSource();

document.addEventListener('create-character-video-frame', ({detail: frame}) => {
  videoFrame = frame;
  if (videoFrameURL) URL.revokeObjectURL(videoFrameURL);
  videoFrameURL = URL.createObjectURL(frame);
  const preview = byId('create-frame-preview');
  preview.querySelector('img').src = videoFrameURL;
  preview.hidden = false;
  byId('create-frame-status').textContent = 'Frame selected as the canonical portrait.';
  const name = createForm.elements.name;
  const hasName = Boolean(name.value.trim());
  byId('create-notice').textContent = hasName
    ? 'Frame ready. Tap Save character to add it to the library.'
    : 'Frame ready. Enter a name, then tap Save character.';
  const next = hasName ? createForm.querySelector('button[type="submit"]') : name;
  next.focus({preventScroll: true});
  next.scrollIntoView({block: 'center'});
});

async function send(form, route, body) {
  const notice = byId(form === createForm ? 'create-notice' : 'import-notice');
  const button = form.querySelector('button[type="submit"]');
  button.disabled = true;
  notice.textContent = 'Saving…';
  try {
    const response = await fetch(route, {method: 'POST', headers: {'X-Portrait-Studio': 'person-package'}, body});
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Could not save the character.');
    location.assign(characterUrl(result.id));
  } catch (error) {
    notice.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

createForm.addEventListener('submit', event => {
  event.preventDefault();
  const fromVideo = createSource.value === 'video';
  if (fromVideo && !videoFrame) {
    byId('create-notice').textContent = 'Choose a frame from a video first.';
    byId('open-video-frame').focus();
    return;
  }
  const body = new FormData();
  body.append('name', createForm.elements.name.value);
  body.append('description', createForm.elements.description.value);
  body.append('canonical_index', String(fromVideo ? 0 : stills.indexOf(canonical)));
  if (fromVideo) body.append('files', videoFrame);
  else for (const file of stills) body.append('files', file);
  send(createForm, '/api/people/create', body);
});

importForm.addEventListener('submit', event => {
  event.preventDefault();
  const body = new FormData();
  for (const file of folderInput.files) {
    const relative = file.webkitRelativePath;
    if (!relative.includes('/')) {
      byId('import-notice').textContent = 'Choose the package folder, not individual files.';
      return;
    }
    body.append('files', file, relative.slice(relative.indexOf('/') + 1));
  }
  send(importForm, '/api/people/import', body);
});
