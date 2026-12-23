'use strict';

const byId = id => document.getElementById(id);
const profileLabels = {safety: 'Content rating', gender: 'Gender', hair_color: 'Hair color', eye_color: 'Eye color',
  skin_tone: 'Skin tone', build: 'Build', height: 'Height'};
let profileOptions;
const studio = {view: undefined, resets: [], ready: []};

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function traitLabel(value) {
  return ['sfw', 'nsfw'].includes(value) ? value.toUpperCase() : value[0].toUpperCase() + value.slice(1);
}

function profileFields(container, values = {}, filter = false) {
  container.replaceChildren(...Object.entries(profileLabels).map(([key, name]) => {
    const label = node('label', name);
    const select = node('select');
    select.name = key;
    if (filter) select.add(new Option('Any', ''));
    for (const value of profileOptions[key]) select.add(new Option(traitLabel(value), value));
    if (values[key]) select.value = values[key];
    label.append(select);
    return label;
  }));
}

function stillUrl(person, path) {
  return `/api/people/${encodeURIComponent(person.id)}/stills/${encodeURIComponent(path.split('/')[1])}`;
}

function photoUrl(person, photo) {
  return photo.startsWith('look:') ? `/api/people/${person.id}/edits/${photo.slice(5)}/thumbnail`
    : `${stillUrl(person, photo)}/thumbnail`;
}

function personIdFromPath() {
  const segment = location.pathname.split('/').filter(Boolean).at(-1) || '';
  try { return decodeURIComponent(segment); }
  catch { return segment; }
}

function personEndpoint(id = personIdFromPath(), suffix = '') {
  return `/api/people/${encodeURIComponent(id)}${suffix}`;
}

const givenNames = ['Avery', 'Amara', 'Arden', 'Cass', 'Cleo', 'Dakota', 'Dara', 'Eden', 'Ellis', 'Emery',
  'Isla', 'Jules', 'Kai', 'Kit', 'Lena', 'Mara', 'Micah', 'Morgan', 'Nico', 'Noor', 'Remy', 'Riley',
  'Rowan', 'Sage', 'Sasha', 'Sky', 'Talia', 'Theo', 'Zara'];
const familyNames = ['Bennett', 'Brooks', 'Chen', 'Costa', 'Cruz', 'Dawson', 'Diaz', 'Ellison', 'Flores',
  'Hart', 'Hayes', 'Ito', 'Khan', 'Kim', 'Lin', 'Mendez', 'Navarro', 'Okafor', 'Patel', 'Reed',
  'Rivera', 'Shah', 'Singh', 'Tan', 'Vale', 'Vega', 'Walker'];

// A random name that differs from `current`.
function randomName(current = '') {
  const pick = names => names[Math.floor(Math.random() * names.length)];
  let suggestion;
  do {
    suggestion = `${pick(givenNames)} ${pick(familyNames)}`;
  } while (suggestion === current.trim());
  return suggestion;
}

function randomId() {
  return [...crypto.getRandomValues(new Uint8Array(16))].map(value => value.toString(16).padStart(2, '0')).join('');
}

function detailMessage(data, status) {
  const detail = data && typeof data === 'object' ? data.detail : undefined;
  if (typeof detail === 'string' && detail) return detail;
  if (Array.isArray(detail)) {
    const parts = detail.map(item => {
      if (!item || typeof item !== 'object') return '';
      const loc = Array.isArray(item.loc) ? item.loc.filter(part => !['body', 'query', 'path'].includes(part)).join('.') : '';
      const msg = item.msg || '';
      return loc && msg ? `${loc}: ${msg}` : msg || loc;
    }).filter(Boolean);
    if (parts.length) return parts.join('; ');
  }
  return `Request failed (${status}).`;
}

async function api(url, {method = 'GET', body, signal, marker = 'person-package', blob = false} = {}) {
  const verb = method.toUpperCase();
  const headers = {};
  if (verb !== 'GET' && verb !== 'HEAD') headers['X-Portrait-Studio'] = marker;
  let payload;
  if (body instanceof FormData || body instanceof Blob) payload = body;
  else if (typeof body === 'string') {
    headers['Content-Type'] = 'application/json';
    payload = body;
  } else if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    payload = JSON.stringify(body);
  }
  const response = await fetch(url, {method: verb, headers, body: payload, signal});
  if (blob && response.ok) return response.blob();
  if (!blob && (response.status === 204 || response.status === 205)) return null;
  const text = await response.text();
  let data = null;
  if (text) {
    try { data = JSON.parse(text); }
    catch { if (!blob) data = text; }
  }
  if (!response.ok) throw Object.assign(new Error(detailMessage(data, response.status)), {status: response.status});
  return data;
}

let profileHandler;
function onShowProfile(handler) { profileHandler = handler; }
function showProfile(person, look) { profileHandler?.(person, look); }

function pollWhileVisible(ms, work, first = ms) {
  let timer, stopped = false, running = false, soon = false;
  const onVisible = () => { if (!document.hidden && !stopped) arm(0); };
  const arm = delay => {
    clearTimeout(timer);
    if (!stopped) timer = setTimeout(step, delay);
  };
  const step = async () => {
    if (running) { soon = true; return; }
    running = true;
    try { if (!document.hidden) await work(); }
    finally {
      running = false;
      if (!stopped) arm(soon ? 0 : ms);
      soon = false;
    }
  };
  document.addEventListener('visibilitychange', onVisible);
  arm(first);
  return () => {
    stopped = true;
    clearTimeout(timer);
    document.removeEventListener('visibilitychange', onVisible);
  };
}

function renderNav() {
  const nav = document.querySelector('header.bar > nav');
  if (!nav) return;
  const path = location.pathname;
  const here = href => {
    if (href === '/') return path === '/' || path === '/planner';
    if (href === '/library' && path.startsWith('/characters/')) return true;
    return path === href || path.startsWith(`${href}/`);
  };
  const links = [
    ['/', 'Shows & episodes'], ['/library', 'Actor library'], ['/batches', 'Batches'],
    ['/workflows', 'Workflows'], ['/vision', 'Vision'], ['/studio', 'Connection'],
  ];
  nav.replaceChildren(...links.map(([href, label]) => {
    const link = document.createElement('a');
    link.href = href;
    link.textContent = label;
    if (here(href)) link.setAttribute('aria-current', 'page');
    return link;
  }));
}

renderNav();
