'use strict';

const marker = {'X-Portrait-Studio': 'person-package'};
const collator = new Intl.Collator(undefined, {numeric: true, sensitivity: 'base'});
const picture = /\.(png|jpe?g|webp)$/i;
const importer = byId('batch-import');
const mode = byId('import-mode');
const prepare = byId('prepare-form');
const search = byId('batch-search');
const batchKind = byId('batch-kind');
const workflow = byId('batch-workflow');
const modifier = byId('batch-modifier');
const runs = byId('batch-runs');
const statusFilter = byId('batch-status-filter');
const selected = new Set();
const importButton = importer.querySelector('button[type=submit]');
const prepareButton = prepare.querySelector('button[type=submit]');
let importing = false;
let starting = false;
let searchVersion = 0;
let refreshVersion = 0;
let searchTimer;
let page = 1;
let people = [];
let workflows = {};
const workflowsByKind = {};
const sheetLabels = {'close-up': 'Face close-up', front: 'Full-body front', side: 'Side', back: 'Back'};
let lastBatchError = false;
let batch;
let shown = 40;

async function api(path, method = 'GET', body) {
  const headers = {...marker};
  if (body !== undefined && !(body instanceof FormData)) {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(body);
  }
  const response = await fetch(path, {method, headers, body});
  const data = await response.json();
  if (!response.ok) throw Object.assign(new Error(typeof data.detail === 'string' ? data.detail : 'Could not complete the request.'),
    {status: response.status});
  return data;
}

function ordinaryName(name) { return (name.replace(/[_-]+/g, ' ').trim() || 'Untitled character').slice(0, 200); }

function groupFolders(files) {
  const groups = new Map();
  const packages = new Map();
  const pathOf = file => file.webkitRelativePath.split('/');
  for (const file of files) {
    const parts = pathOf(file);
    if (parts.at(-1) !== 'person.json') continue;
    parts.pop();
    packages.set(parts.join('/'), {name: parts.at(-1), package: true, files: []});
  }
  for (const file of files) {
    const path = file.webkitRelativePath;
    const parts = pathOf(file);
    let dir = parts.slice(0, -1).join('/');
    while (dir && !packages.has(dir)) dir = dir.slice(0, Math.max(0, dir.lastIndexOf('/')));
    if (dir) {
      packages.get(dir).files.push([file, path.slice(dir.length + 1)]);
      continue;
    }
    if (!picture.test(file.name)) continue;
    const key = parts.length > 2 ? parts[1] : '';
    if (!groups.has(key)) groups.set(key, {name: ordinaryName(key || parts[0]), files: []});
    groups.get(key).files.push([file, path]);
  }
  return [...packages.values(), ...groups.values()];
}

function groupedFiles() {
  return mode.value === 'folders' ? groupFolders(byId('batch-folder').files)
    : [...byId('batch-files').files].filter(file => picture.test(file.name)).map(file => ({
      name: ordinaryName(file.name.replace(picture, '')), files: [[file, file.name]],
    }));
}

function updateImport() {
  const folders = mode.value === 'folders';
  byId('folder-choice').hidden = !folders;
  byId('file-choice').hidden = folders;
  byId('import-help').hidden = !folders;
  const count = groupedFiles().length;
  byId('import-preview').textContent = count ? `${count.toLocaleString()} character ${count === 1 ? 'entry' : 'entries'} ready to import.`
    : 'Choose PNG, JPEG, or WebP photos, or a folder of person packages.';
  importButton.disabled = importing || !count;
}
for (const control of [mode, byId('batch-folder'), byId('batch-files')]) control.addEventListener('change', updateImport);

function importOne(entry) {
  const data = new FormData();
  if (!entry.package) {
    entry.files.sort((a, b) => collator.compare(a[1], b[1]));
    const front = entry.files.findIndex(([photo]) => /(?:^|[\s_-])(front|canonical)(?:[.\s_-]|$)/i.test(photo.name));
    data.set('name', entry.name);
    data.set('canonical_index', Math.max(0, front));
  }
  for (const [file, path] of entry.files) data.append('files', file, entry.package ? path : file.name);
  return api(`/api/people/${entry.package ? 'import' : 'import-photos'}`, 'POST', data);
}

importer.addEventListener('submit', async event => {
  event.preventDefault();
  if (importing) return;
  const entries = groupedFiles();
  importing = true;
  for (const control of importer.querySelectorAll('input, select, button')) control.disabled = true;
  const report = [];
  let added = 0, duplicates = 0, failed = 0;
  const notice = byId('import-status');
  try {
    for (const [i, entry] of entries.entries()) {
      notice.textContent = `Importing ${i + 1} of ${entries.length}: ${entry.name}`;
      try {
        const person = await importOne(entry);
        if (selected.size < 1000) selected.add(person.id);
        added++;
        report.push(`Imported: ${person.name}`);
      } catch (error) {
        if (error.status === 409) { duplicates++; report.push(`Skipped duplicate: ${entry.name}`); }
        else { failed++; report.push(`Failed: ${entry.name} — ${error.message}`); }
      }
    }
    notice.textContent = `${added} imported · ${duplicates} duplicates skipped · ${failed} failed.`;
    byId('import-log').value = report.join('\n');
    byId('import-report').hidden = false;
    if (added) await findPeople(1);
  } finally {
    importing = false;
    for (const control of importer.querySelectorAll('input, select')) control.disabled = false;
    updateImport();
    updateSelection();
  }
});

function updateSelection() {
  byId('selection-count').textContent = `${selected.size.toLocaleString()} selected`;
  byId('clear-selection').disabled = !selected.size;
  byId('select-page').disabled = !people.some(person => !selected.has(person.id)) || selected.size >= 1000;
  byId('batch-modifier-field').hidden = !workflows[workflow.value]?.modifier;
  prepareButton.disabled = starting || !selected.size || !workflow.value;
  batchKind.disabled = starting;
  workflow.disabled = starting;
  prepareButton.textContent = batchKind.value === 'sheet' ? 'Generate reference sheets' : 'Start preparation';
}

function drawPeople() {
  byId('batch-people').replaceChildren(...people.map(person => {
    const label = node('label', undefined, 'roster-check');
    const input = node('input');
    input.type = 'checkbox';
    input.checked = selected.has(person.id);
    input.addEventListener('change', () => {
      if (input.checked && selected.size < 1000) selected.add(person.id);
      else if (!input.checked) selected.delete(person.id);
      input.checked = selected.has(person.id);
      updateSelection();
    });
    label.append(input, person.name);
    return label;
  }));
  updateSelection();
}

async function findPeople(target) {
  const version = ++searchVersion;
  try {
    const params = new URLSearchParams({q: search.value.trim(), page: target, limit: '18'});
    const result = await api(`/api/people?${params}`);
    if (version !== searchVersion) return;
    page = result.page;
    people = result.people;
    drawPeople();
    const pages = Math.max(1, Math.ceil(result.total / result.limit));
    byId('batch-page').textContent = result.total ? `Page ${page} of ${pages}` : 'No characters match';
    byId('batch-prev').disabled = page <= 1;
    byId('batch-next').disabled = page >= pages;
  } catch (error) {
    if (version === searchVersion) byId('prepare-status').textContent = error.message;
  }
}

search.addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => findPeople(1), 240); });
byId('batch-prev').addEventListener('click', () => findPeople(page - 1));
byId('batch-next').addEventListener('click', () => findPeople(page + 1));
byId('select-page').addEventListener('click', () => {
  for (const person of people) if (selected.size < 1000) selected.add(person.id);
  drawPeople();
});
byId('clear-selection').addEventListener('click', () => { selected.clear(); drawPeople(); });
workflow.addEventListener('change', updateSelection);

function showWorkflowChoices(selectedWorkflow) {
  const sheets = batchKind.value === 'sheet';
  workflows = workflowsByKind[batchKind.value] ?? {};
  const entries = Object.entries(workflows);
  workflow.replaceChildren(new Option(entries.length ? 'Choose a workflow'
    : sheets ? 'No sheet workflows registered' : 'No single-photo workflows registered', ''),
    ...entries.map(([id, preset]) => new Option(preset.name, id)));
  if (selectedWorkflow && workflows[selectedWorkflow]) workflow.value = selectedWorkflow;
  byId('batch-kind-hint').textContent = sheets
    ? 'Uses each character’s default photo. Saves the full Krea2 sheet and four labeled crops as a reference set.'
    : 'Uses each character’s default photo. Saves the results as alternates.';
  updateSelection();
}
batchKind.addEventListener('change', () => showWorkflowChoices());

function sheetLink(item) {
  const params = new URLSearchParams({sheet: item.id, batch: batch.id});
  return `/characters/${encodeURIComponent(item.person)}?${params}`;
}

function previewSheet(item) {
  byId('batch-sheet-title').textContent = `${item.name} · Reference crops`;
  byId('batch-sheet-open').href = sheetLink(item);
  byId('batch-sheet-views').replaceChildren(...Object.entries(sheetLabels).map(([key, label]) => {
    const figure = node('figure');
    const image = node('img');
    image.alt = '';
    image.src = `/api/people/${encodeURIComponent(item.person)}/reference-sets/${item.id}/${key}`;
    figure.append(image, node('figcaption', label));
    return figure;
  }));
  byId('batch-sheet-preview').showModal();
}

async function loadRuns(current = new URLSearchParams(location.search).get('batch')) {
  const recent = await api('/api/batches');
  runs.replaceChildren(new Option('Choose a batch', ''), ...recent.map(run => new Option(`${run.name} · ${run.id.slice(0, 6)}`, run.id)));
  runs.value = current || recent[0]?.id || '';
  await refreshBatch();
}

const states = {waiting: 'Waiting', rendering: 'Rendering', done: 'Complete', failed: 'Failed', unknown: 'Unconfirmed'};
const needsAttention = item => item.status === 'failed' || item.status === 'unknown';
function drawBatch() {
  const items = batch?.items ?? [];
  const counts = Object.fromEntries(Object.keys(states).map(key => [key, 0]));
  for (const item of items) counts[item.status]++;
  byId('batch-summary').textContent = batch ? `${counts.done}/${items.length} complete · ${counts.rendering} rendering · ${counts.waiting} waiting · ${counts.failed + counts.unknown} need attention` : 'No batch selected.';
  const filter = statusFilter.value;
  const visible = items.filter(item => filter === 'issue' ? needsAttention(item) : !filter || item.status === filter);
  byId('batch-results').replaceChildren(...visible.slice(0, shown).map(item => {
    const row = node('li');
    const link = node('a', item.name);
    const sheet = batch.kind === 'sheet' && item.status === 'done';
    link.href = sheet ? sheetLink(item)
      : `/characters/${encodeURIComponent(item.person)}${item.status === 'done' ? `?look=${item.id}` : ''}`;
    row.append(link, ` · ${states[item.status] ?? item.status}`);
    if (sheet) {
      const review = node('button', 'Preview crops', 'secondary batch-preview-button');
      review.type = 'button';
      review.setAttribute('aria-label', `Preview crops for ${item.name}`);
      review.addEventListener('click', () => previewSheet(item));
      row.append(review);
    }
    if (item.error) row.append(node('p', item.error, 'hint'));
    return row;
  }));
  byId('select-failed').hidden = !counts.failed;
  byId('batch-more').hidden = visible.length <= shown;
}

async function refreshBatch() {
  const id = runs.value;
  const version = ++refreshVersion;
  if (!id) { batch = undefined; drawBatch(); return; }
  try {
    const result = await api(`/api/batches/${id}`);
    if (version === refreshVersion) {
      const changed = lastBatchError || batch?.id !== result.id || batch.items.length !== result.items.length
        || batch.items.some((item, i) => item.status !== result.items[i].status || item.error !== result.items[i].error);
      batch = result;
      lastBatchError = false;
      const url = new URL(location.href);
      if (url.searchParams.get('batch') !== result.id) {
        url.searchParams.set('batch', result.id);
        history.replaceState(null, '', url);
      }
      if (changed) drawBatch();
    }
  } catch (error) {
    if (version === refreshVersion) {
      lastBatchError = true;
      byId('batch-summary').textContent = error.message;
    }
  }
}

runs.addEventListener('change', () => { shown = 40; refreshBatch(); });
statusFilter.addEventListener('change', () => { shown = 40; drawBatch(); });
byId('batch-more').addEventListener('click', () => { shown += 40; drawBatch(); });
byId('select-failed').addEventListener('click', () => {
  selected.clear();
  for (const item of batch.items) if (item.status === 'failed') selected.add(item.person);
  batchKind.value = batch.kind;
  showWorkflowChoices(batch.workflow);
  modifier.value = batch.modifier;
  drawPeople();
  byId('prepare-status').textContent = 'Failed characters selected. Adjust the workflow or start again.';
  prepare.scrollIntoView({block: 'start'});
});

prepare.addEventListener('submit', async event => {
  event.preventDefault();
  if (prepareButton.disabled) return;
  const notice = byId('prepare-status');
  starting = true;
  updateSelection();
  try {
    const result = await api('/api/batches', 'POST', {kind: batchKind.value, workflow: workflow.value, people: [...selected],
      modifier: workflows[workflow.value]?.modifier ? modifier.value : ''});
    notice.textContent = 'Preparation started. See Render progress below.';
    shown = 40;
    await loadRuns(result.id);
  } catch (error) { notice.textContent = error.message; }
  finally { starting = false; updateSelection(); }
});

async function init() {
  updateImport();
  updateSelection();
  findPeople(1);
  try {
    [workflowsByKind.photo, workflowsByKind.sheet] = await Promise.all([
      api('/api/batches/workflows'), api('/api/batches/workflows?kind=sheet'),
    ]);
    showWorkflowChoices();
    await loadRuns();
    setInterval(() => { if (!document.hidden && runs.value) refreshBatch(); }, 2000);
  } catch (error) { byId('prepare-status').textContent = error.message; }
}
init();
