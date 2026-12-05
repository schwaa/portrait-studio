'use strict';

(() => {
  const labels = {'close-up': 'Face close-up', front: 'Full-body front', side: 'Side', back: 'Back'};
  const pairs = {dialogue: ['close-up', 'front'], wide: ['front', 'side']};
  const marker = {'X-Portrait-Studio': 'person-package'};
  const splitDialog = byId('sheet-split-dialog');
  const splitForm = byId('sheet-split-form');
  const splitButton = splitForm.querySelector('button[type=submit]');
  const splitNotice = byId('sheet-split-notice');
  const sheetPreview = byId('sheet-preview');
  const cutInputs = ['cut1', 'cut2', 'cut3'].map(key => splitForm.elements[key]);
  const bottom = splitForm.elements.face_bottom;
  const file = splitForm.elements.file;
  const list = byId('saved-reference-set');
  const castDialog = byId('reference-cast-dialog');
  const castForm = byId('reference-cast-form');
  const castButton = castForm.querySelector('button[type=submit]');
  const generateDialog = byId('sheet-generate-dialog');
  const generateForm = byId('sheet-generate-form');
  const generateButton = generateForm.querySelector('button[type=submit]');
  const generateNotice = byId('sheet-generate-notice');
  const referenceNotice = byId('reference-notice');
  let recropSource;
  let sheetJob;
  let submitting = false;
  const castNotice = byId('reference-cast-notice');
  let person;
  let photo;
  let sheets = [];
  let source;
  let objectUrl;
  let previewVersion = 0;
  let loaded = false;
  let saving = false;
  let casting = false;

  function endpoint() { return `/api/people/${encodeURIComponent(person.id)}/reference-sets`; }

  async function api(path, body) {
    const options = body === undefined ? undefined : {method: 'POST',
      headers: body instanceof FormData ? marker : {...marker, 'Content-Type': 'application/json'},
      body: body instanceof FormData ? body : JSON.stringify(body)};
    const response = await fetch(path, options);
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Could not complete the request.');
    return result;
  }

  function tile(content, label, key) {
    const figure = node('figure');
    figure.dataset.view = key;
    figure.append(content, node('figcaption', label));
    return figure;
  }

  const canvases = Object.keys(labels).map(key => node('canvas'));
  byId('sheet-crops').append(...Object.keys(labels).map((key, i) => tile(canvases[i], labels[key], key)));
  const cuts = () => cutInputs.map(input => Number(input.value));

  function showCrops() {
    if (!loaded) return;
    const boundaries = [0, ...cuts(), 1000];
    const valid = boundaries.slice(1).every((value, i) => value - boundaries[i] >= 70);
    splitButton.disabled = saving || !valid;
    splitNotice.textContent = valid ? '' : 'Keep the cut lines in order with space between them.';
    byId('sheet-crops').hidden = !valid;
    byId('sheet-guide').querySelectorAll('.sheet-line').forEach((line, i) => {
      line.setAttribute('x1', cutInputs[i].value);
      line.setAttribute('x2', cutInputs[i].value);
    });
    const bottomLine = byId('face-bottom-line');
    bottomLine.setAttribute('x2', cutInputs[0].value);
    bottomLine.setAttribute('y1', bottom.value);
    bottomLine.setAttribute('y2', bottom.value);
    if (!valid) return;
    const {naturalWidth: width, naturalHeight: height} = sheetPreview;
    const edges = boundaries.map(point => Math.floor(width * point / 1000));
    canvases.forEach((canvas, i) => {
      const w = edges[i + 1] - edges[i];
      const h = i === 0 ? Math.floor(height * Number(bottom.value) / 1000) : height;
      const scale = Math.min(1, 350 / Math.max(w, h));
      canvas.width = Math.max(1, Math.round(w * scale));
      canvas.height = Math.max(1, Math.round(h * scale));
      canvas.getContext('2d').drawImage(sheetPreview, edges[i], 0, w, h, 0, 0, canvas.width, canvas.height);
    });
  }

  function releasePreview() {
    previewVersion++;
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    objectUrl = undefined;
    loaded = false;
    splitButton.disabled = true;
    sheetPreview.removeAttribute('src');
    byId('sheet-editor').hidden = true;
  }

  async function preview() {
    releasePreview();
    const version = previewVersion;
    const upload = file.files[0];
    source = upload ? undefined : recropSource ?? photo;
    byId('use-selected-sheet').hidden = (!upload && !recropSource) || !photo;
    byId('sheet-source-label').textContent = upload ? `Uploaded sheet: ${upload.name}`
      : source ? `Sheet source: ${source.label}` : 'Choose a photo or upload a sheet.';
    splitNotice.textContent = '';
    if (!upload && !source) return;
    if (upload && upload.size > 32 * 1024 * 1024) {
      splitNotice.textContent = 'Choose a sheet no larger than 32 MiB.';
      return;
    }
    if (upload) objectUrl = URL.createObjectURL(upload);
    sheetPreview.src = objectUrl ?? source.url;
    try {
      await sheetPreview.decode();
      if (version !== previewVersion) return;
      if (Math.min(sheetPreview.naturalWidth, sheetPreview.naturalHeight) < 160 ||
          sheetPreview.naturalWidth * sheetPreview.naturalHeight > 24_000_000) {
        splitNotice.textContent = 'Use a sheet at least 160 px on each side and no larger than 24 megapixels.';
        return;
      }
      byId('sheet-editor').hidden = false;
      loaded = true;
      showCrops();
    } catch (_) {
      if (version === previewVersion) splitNotice.textContent = 'Could not open the sheet image.';
    }
  }

  byId('open-sheet-split').addEventListener('click', () => {
    if (!person || saving) return;
    splitForm.reset();
    recropSource = undefined;
    splitDialog.showModal();
    preview();
  });
  splitDialog.addEventListener('close', releasePreview);
  file.addEventListener('change', preview);
  byId('use-selected-sheet').addEventListener('click', () => { recropSource = undefined; file.value = ''; preview(); });
  for (const input of [...cutInputs, bottom]) input.addEventListener('input', showCrops);
  byId('reset-sheet-cuts').addEventListener('click', () => {
    for (const input of [...cutInputs, bottom]) input.value = input.defaultValue;
    showCrops();
  });

  function setTile(set, key, position) {
    const image = node('img');
    image.src = `${endpoint()}/${set.id}/${key}`;
    image.loading = 'lazy';
    image.alt = '';
    return tile(image, `${position ? `${position}. ` : ''}${labels[key]}`, key);
  }


  byId('adjust-reference-crops').addEventListener('click', () => {
    const set = sheets.find(item => item.id === list.value);
    if (!set || saving) return;
    splitForm.reset();
    recropSource = {id: `sheet:${set.id}`, url: `${endpoint()}/${set.id}/source`, label: set.name};
    splitForm.elements.name.value = `${set.name.slice(0, 88)} · revised`;
    if (set.cuts) cutInputs.forEach((input, i) => { input.value = set.cuts[i]; });
    if (set.face_bottom) bottom.value = set.face_bottom;
    splitDialog.showModal();
    preview();
  });

  function generationControls() {
    generateButton.disabled = submitting || ['queued', 'running'].includes(sheetJob?.status)
      || !generateForm.elements.workflow.value;
  }

  byId('open-sheet-generate').addEventListener('click', () => {
    if (!person) return;
    generateNotice.textContent = ['queued', 'running'].includes(sheetJob?.status)
      ? 'A reference sheet is already being generated.' : '';
    generationControls();
    generateDialog.showModal();
  });
  generateForm.addEventListener('change', generationControls);
  generateForm.addEventListener('submit', async event => {
    event.preventDefault();
    if (generateButton.disabled) return;
    submitting = true;
    generationControls();
    generateNotice.textContent = 'Submitting the default photo to ComfyUI…';
    try {
      const id = [...crypto.getRandomValues(new Uint8Array(16))].map(n => n.toString(16).padStart(2, '0')).join('');
      const result = await api(`/api/people/${encodeURIComponent(person.id)}/edits/generate-sheet`,
        {id, workflow: generateForm.elements.workflow.value});
      document.dispatchEvent(new CustomEvent('character-sheet-submitted', {detail: result}));
      if (['queued', 'running'].includes(result.status)) generateDialog.close();
      else if (result.error) generateNotice.textContent = result.error;
    } catch (error) { generateNotice.textContent = error.message; }
    finally { submitting = false; generationControls(); }
  });

  document.addEventListener('character-sheet-options', event => {
    const entries = Object.entries(event.detail.workflows ?? {});
    generateForm.elements.workflow.replaceChildren(
      ...(!entries.length ? [new Option('No sheet workflow registered', '')] : []),
      ...entries.map(([id, label]) => new Option(label, id)));
    sheetJob = event.detail.latest;
    if (['queued', 'running'].includes(sheetJob?.status)) referenceNotice.textContent = 'Generating a Krea2 reference set…';
    generationControls();
  });
  document.addEventListener('character-sheet-update', async event => {
    const job = event.detail;
    sheetJob = job;
    generationControls();
    if (['queued', 'running'].includes(job.status)) referenceNotice.textContent = 'Generating a Krea2 reference set…';
    else if (job.reference_set) {
      try {
        sheets = await api(endpoint());
        updateSets(job.reference_set);
        referenceNotice.textContent = 'Krea2 sheet and four crops saved. The default photo has not changed.';
      } catch (error) { referenceNotice.textContent = error.message; }
    } else if (job.error) referenceNotice.textContent = job.error;
  });

  function redrawSaved() {
    const set = sheets.find(item => item.id === list.value);
    byId('reference-sets-panel').hidden = !set;
    if (!set) return;
    byId('full-sheet-link').href = `${endpoint()}/${set.id}/source`;
    byId('saved-reference-views').replaceChildren(...set.views.map(view => setTile(set, view.key)));
  }

  function updateSets(preferred) {
    list.replaceChildren(...sheets.map(item => new Option(item.name, item.id)));
    if (preferred) list.value = preferred;
    redrawSaved();
  }

  splitForm.addEventListener('submit', async event => {
    event.preventDefault();
    if (splitButton.disabled) return;
    const data = new FormData();
    data.set('name', splitForm.elements.name.value);
    data.set('cuts', JSON.stringify(cuts()));
    data.set('face_bottom', bottom.value);
    if (source) data.set('photo', source.id);
    else data.set('file', file.files[0]);
    saving = true;
    splitButton.disabled = true;
    splitNotice.textContent = 'Saving the sheet and four crops…';
    try {
      const result = await api(endpoint(), data);
      sheets.unshift(result);
      updateSets(result.id);
      if (splitDialog.open) splitDialog.close();
      byId('reference-notice').textContent = 'Reference set saved. The default photo has not changed.';
      byId('reference-sets-panel').scrollIntoView({block: 'start'});
    } catch (error) { splitNotice.textContent = error.message; }
    finally { saving = false; splitButton.disabled = !loaded; }
  });

  let castSet;
  function drawPair() {
    const pair = pairs[castForm.elements.mode.value];
    byId('reference-cast-pair').replaceChildren(...pair.map((key, i) => setTile(castSet, key, i + 1)));
    castButton.disabled = casting || !castForm.elements.film.value;
  }

  byId('open-reference-cast').addEventListener('click', async () => {
    if (casting) return;
    castSet = sheets.find(item => item.id === list.value);
    if (!castSet) return;
    castForm.reset();
    castForm.elements.film.replaceChildren(new Option('Choose a film', ''));
    byId('reference-cast-name').textContent = `${person.name} · ${castSet.name}`;
    castNotice.textContent = 'Loading films…';
    drawPair();
    castDialog.showModal();
    try {
      const films = await api('/api/studio/films');
      if (!castDialog.open) return;
      castForm.elements.film.append(...films.map(film => new Option(film.name, film.id)));
      castNotice.textContent = films.length ? '' : 'Create a film in Imagination Studio first.';
    } catch (error) { castNotice.textContent = error.message; }
  });

  castForm.addEventListener('change', drawPair);
  castForm.addEventListener('submit', async event => {
    event.preventDefault();
    if (castButton.disabled) return;
    casting = true;
    castButton.disabled = true;
    castNotice.textContent = 'Copying references to Imagination Studio…';
    try {
      const result = await api(`${endpoint()}/${castSet.id}/cast`, {film_id: castForm.elements.film.value, mode: castForm.elements.mode.value});
      castNotice.textContent = result.status === 'already_cast' ? `Already in ${result.film}. Existing cast was not changed.` : `Cast in ${result.film}.`;
    } catch (error) { castNotice.textContent = error.message; }
    finally { casting = false; castButton.disabled = !castForm.elements.film.value; }
  });

  list.addEventListener('change', redrawSaved);
  document.addEventListener('character-photo-selected', event => { photo = event.detail; });
  document.addEventListener('character-selected', async event => {
    person = event.detail;
    if (!person) return;
    try {
      sheets = await api(endpoint());
      const params = new URLSearchParams(location.search);
      const requested = params.get('sheet');
      const batch = params.get('batch');
      const matched = sheets.some(set => set.id === requested);
      updateSets(matched ? requested : undefined);
      if (matched) {
        byId('reference-sets-panel').scrollIntoView({block: 'start'});
        if (/^[a-f0-9]{32}$/.test(batch ?? '')) {
          const link = byId('reference-batch-link');
          link.href = `/batches?${new URLSearchParams({batch})}`;
          link.hidden = false;
        }
      }
    }
    catch (error) { byId('reference-notice').textContent = error.message; }
  });
})();
