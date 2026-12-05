(() => {
  const form = byId('edit-form');
  const notice = byId('edit-notice');
  const editDialog = byId('edit-dialog');
  const editDialogNotice = byId('edit-dialog-notice');
  const jobHistory = byId('job-history');
  const go = byId('go-edit');
  const rail = byId('alternates');
  const makeDefault = byId('make-default');
  const deleteRender = byId('delete-render');
  const deleteDialog = byId('delete-render-dialog');
  const upscaleDialog = byId('upscale-dialog');
  const upscaleForm = byId('upscale-form');
  const upscaleWorkflow = upscaleForm.elements.workflow;
  const runUpscale = upscaleForm.querySelector('button[type=submit]');
  const saveUpscale = byId('save-upscale');
  const upscaleNotice = byId('upscale-notice');
  let deletionTarget;
  const gallery = byId('outfit-gallery');
  const gallerySearch = byId('gallery-search');
  const galleryCharacter = byId('gallery-character');
  const galleryPhotos = byId('gallery-photos');
  const galleryNotice = byId('gallery-notice');
  const marker = {'X-Portrait-Studio': 'person-package'};
  const referenceWorkflow = 'qwen-outfit-reference';
  const activeStates = new Set(['queued', 'running']);
  const summaries = {
    'qwen-edit': 'Apply your instruction to the selected photo and add the result to this character.',
    'qwen-outfit': 'Put the described outfit on the selected person. Keep their face, pose, and background.',
    [referenceWorkflow]: 'Copy the outfit onto the selected person. Keep their face, pose, and background.',
  };
  let current;
  let timer;
  let galleryPeople = [];
  let galleryVersion = 0;
  let galleryTimer;

  async function api(url, body) {
    const options = body === undefined ? undefined : {
      method: 'POST',
      headers: body instanceof FormData ? marker : {...marker, 'Content-Type': 'application/json'},
      body: body instanceof FormData ? body : JSON.stringify(body),
    };
    const response = await fetch(url, options);
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Could not complete the request.');
    return result;
  }

  function compareImage(side, url) {
    const image = byId(`upscale-${side}`);
    if (image.getAttribute('src') !== url) {
      byId(`upscale-${side}-size`).textContent = '';
      if (url) image.src = url;
      else image.removeAttribute('src');
    }
    byId(`upscale-${side}-panel`).hidden = !url;
  }

  for (const side of ['source', 'result']) {
    byId(`upscale-${side}`).addEventListener('load', ({currentTarget: image}) => {
      byId(`upscale-${side}-size`).textContent = `${image.naturalWidth} × ${image.naturalHeight}`;
    });
  }

  function drawUpscale(view) {
    const state = view.upscale;
    const job = view.jobs.get(state.id);
    const complete = job?.status === 'done';
    const active = activeStates.has(job?.status);
    compareImage('source', state.source?.url);
    compareImage('result', complete ? `${view.url}/${job.id}/preview` : null);
    upscaleForm.hidden = active || complete || job?.status === 'unknown';
    saveUpscale.hidden = !complete || job.saved;
    runUpscale.disabled = !upscaleWorkflow.value || !state.source || state.sending;
    upscaleNotice.textContent = job?.error || job?.poll_error || (complete
      ? state.source ? 'Compare the two photos. Saving an alternate won’t change the default.' : 'The source photo is no longer in this library.'
      : active ? 'Upscaling on ComfyUI…'
        : upscaleWorkflow.value ? '' : 'Register a photo upscale workflow and configure standalone ComfyUI first.');
  }

  function openUpscale(view, job) {
    const source = job ? photos(view.person, view.jobs.values()).find(photo => photo.id === job.still) : view.photo;
    view.upscale = {source, id: job?.id};
    const entries = Object.entries(view.upscaleWorkflows ?? {});
    upscaleWorkflow.replaceChildren(...entries.map(([id, label]) => new Option(label, id)));
    if (job && view.upscaleWorkflows?.[job.workflow]) upscaleWorkflow.value = job.workflow;
    drawUpscale(view);
    upscaleDialog.showModal();
  }

  byId('open-upscale').addEventListener('click', () => {
    if (!current?.photo || current.upscale?.sending) return;
    let pending;
    for (const job of current.jobs.values()) {
      if (job.look_kind === 'upscale' && job.still === current.photo.id && activeStates.has(job.status)) {
        pending = job;
        break;
      }
    }
    openUpscale(current, pending);
  });

  upscaleForm.addEventListener('submit', async event => {
    event.preventDefault();
    const view = current;
    const state = view.upscale;
    if (runUpscale.disabled) return;
    const id = [...crypto.getRandomValues(new Uint8Array(16))].map(value => value.toString(16).padStart(2, '0')).join('');
    const payload = {id, still: state.source.id, workflow: upscaleWorkflow.value};
    state.id = id;
    state.sending = true;
    runUpscale.disabled = true;
    upscaleNotice.textContent = 'Submitting to ComfyUI…';
    try {
      const job = await api(`${view.url}/upscale`, payload);
      state.sending = false;
      if (view === current) acceptJob(view, job);
    } catch (error) {
      state.sending = false;
      if (view === current) {
        drawUpscale(view);
        upscaleNotice.textContent = error.message;
      }
    }
  });

  saveUpscale.addEventListener('click', async () => {
    const view = current;
    const job = view.jobs.get(view.upscale.id);
    saveUpscale.disabled = true;
    try {
      const result = await api(`${view.url}/${job.id}/save`, {name: `Upscaled · ${job.id.slice(0, 6)}`});
      if (view === current) {
        view.follow = job.id;
        acceptJob(view, result);
        upscaleDialog.close();
      }
    } catch (error) {
      if (view === current) upscaleNotice.textContent = error.message;
    } finally { saveUpscale.disabled = false; }
  });

  byId('open-edit').addEventListener('click', () => {
    if (current?.photo) editDialog.showModal();
  });

  const personUrl = person => `/api/people/${encodeURIComponent(person.id)}`;
  const activePreset = () => current?.workflowInputs?.[form.elements.workflow.value];
  const isReference = () => form.elements.workflow.value === referenceWorkflow || Boolean(activePreset()?.reference);

  function photos(person, jobs) {
    const originals = person.stills.map((id, index) => ({id, url: stillUrl(person, id),
      label: id === person.canonical_still ? 'Original · Canonical' : `Original · Reference ${index + 1}`}));
    const looks = [...jobs].filter(job => job.saved).map(look => ({id: `look:${look.id}`, look,
      url: `${personUrl(person)}/edits/${look.id}/preview`, label: look.name}));
    return [originals.find(photo => photo.id === person.canonical_still),
      ...originals.filter(photo => photo.id !== person.canonical_still), ...looks];
  }

  function photoButton(photo, action, pressed) {
    const button = node('button', undefined, 'photo-tile');
    button.type = 'button';
    if (pressed !== undefined) button.setAttribute('aria-pressed', String(pressed));
    const img = node('img');
    img.alt = '';
    img.loading = 'lazy';
    img.src = photo.url;
    button.append(img, node('span', photo.label));
    button.addEventListener('click', action);
    return button;
  }

  function drawRail(view, entries = photos(view.person, view.jobs.values())) {
    rail.replaceChildren(...entries.map(photo => {
      const button = photoButton(photo, () => {
        view.follow = undefined;
        selectPhoto(view, photo, entries);
        rail.querySelector('[aria-pressed="true"]')?.focus();
      }, photo.id === view.photo?.id);
      if (photo.id === view.person.defaultPhoto) {
        button.dataset.default = 'true';
        button.setAttribute('aria-description', 'Default photo');
      }
      return button;
    }));
  }

  function selectPhoto(view, photo, entries) {
    view.photo = photo;
    const image = byId('selected-photo');
    image.src = photo.url;
    image.alt = `${view.person.name} — ${photo.label}`;
    byId('person-input').src = photo.url;
    byId('selected-caption').textContent = photo.label;
    updateDefaultButton(view);
    deleteRender.hidden = !photo.look;
    deleteRender.disabled = Boolean(view.deleting || view.settingDefault);
    const downloadLook = byId('download-look');
    downloadLook.hidden = !photo.look;
    if (photo.look) downloadLook.href = `${view.url}/${photo.look.id}/download`;
    showProfile(view.person, photo.look);
    drawRail(view, entries);
    updateGo();
    document.dispatchEvent(new CustomEvent('character-photo-selected', {detail: photo}));
  }

  function updateDefaultButton(view) {
    const isDefault = view.photo.id === view.person.defaultPhoto;
    makeDefault.disabled = isDefault || Boolean(view.settingDefault || view.deleting);
    makeDefault.textContent = isDefault ? 'Default photo' : 'Make default';
  }

  makeDefault.addEventListener('click', async () => {
    const view = current;
    if (!view?.photo || view.settingDefault || view.deleting) return;
    const photo = view.photo.id;
    view.settingDefault = true;
    deleteRender.disabled = true;
    updateDefaultButton(view);
    try {
      const response = await fetch(`${personUrl(view.person)}/default-photo`, {method: 'PUT',
        headers: {...marker, 'Content-Type': 'application/json'}, body: JSON.stringify({photo})});
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || 'Could not change the default photo.');
      view.person.defaultPhoto = result.default_photo;
      if (current === view) {
        const url = new URL(location.href);
        url.searchParams.delete('look');
        url.searchParams.delete('original');
        history.replaceState(null, '', url);
        drawRail(view);
        notice.textContent = 'Default photo updated.';
      }
    } catch (error) {
      if (current === view) notice.textContent = error.message;
    } finally {
      view.settingDefault = false;
      if (current === view) {
        deleteRender.disabled = false;
        updateDefaultButton(view);
      }
    }
  });

  const castDialog = byId('cast-dialog');
  const castForm = byId('cast-form');
  const castPhotos = byId('cast-photos');
  const castNotice = byId('cast-notice');
  const castSubmit = byId('submit-cast');
  const castFilm = castForm.elements.film;
  const castFront = castForm.elements.front;
  let castView;

  function updateCast() {
    for (const checkbox of castPhotos.querySelectorAll('input')) {
      checkbox.disabled = checkbox.value === castFront.value;
      if (checkbox.disabled) checkbox.checked = true;
    }
    castSubmit.disabled = !castFilm.value || !castFront.value || Boolean(castView?.casting);
  }

  castForm.addEventListener('change', updateCast);
  byId('close-cast').addEventListener('click', () => castDialog.close());
  byId('open-cast').addEventListener('click', async () => {
    const view = current;
    if (!view?.photo || view.casting) return;
    castView = view;
    byId('cast-person').textContent = view.person.name;
    castNotice.textContent = 'Loading films…';
    castFilm.replaceChildren(new Option('Choose a film', ''));
    const entries = photos(view.person, view.jobs.values());
    castFront.replaceChildren(...entries.map(photo => new Option(photo.label, photo.id)));
    castFront.value = view.photo.id;
    castPhotos.replaceChildren(...entries.map(photo => {
      const checkbox = node('input');
      checkbox.type = 'checkbox';
      checkbox.value = photo.id;
      checkbox.checked = !photo.look || photo.id === view.photo.id;
      const image = node('img');
      image.src = photo.url;
      image.alt = '';
      const label = node('label', undefined, 'cast-photo');
      label.append(checkbox, image, node('span', photo.label));
      return label;
    }));
    updateCast();
    castDialog.showModal();
    try {
      const films = await api('/api/studio/films');
      if (castView !== view || !castDialog.open) return;
      castFilm.append(...films.map(film => new Option(film.name, film.id)));
      castNotice.textContent = films.length ? '' : 'Create a film in Imagination Studio first.';
    } catch (error) {
      if (castView === view && castDialog.open) castNotice.textContent = error.message;
    }
  });

  castForm.addEventListener('submit', async event => {
    event.preventDefault();
    const view = castView;
    if (view !== current || castSubmit.disabled) return;
    const photoIds = [castFront.value, ...Array.from(castPhotos.querySelectorAll('input:checked:not(:disabled)'), input => input.value)];
    if (photoIds.length > 32) {
      castNotice.textContent = 'Choose no more than 32 reference photos.';
      return;
    }
    view.casting = true;
    updateCast();
    castNotice.textContent = 'Copying the character to Imagination Studio…';
    try {
      const result = await api(`${personUrl(view.person)}/cast`, {film_id: castFilm.value, photos: photoIds});
      if (castView === view) castNotice.textContent = result.status === 'already_cast'
        ? `Already in ${result.film}. The existing cast member was not changed.`
        : `Cast in ${result.film}.`;
    } catch (error) {
      if (castView === view) castNotice.textContent = error.message;
    } finally {
      view.casting = false;
      if (castView === view) updateCast();
    }
  });

  deleteRender.addEventListener('click', () => {
    if (!current?.photo?.look || current.deleting) return;
    deletionTarget = {view: current, photo: current.photo};
    byId('delete-render-name').textContent = current.photo.label;
    deleteDialog.showModal();
  });

  byId('confirm-delete-render').addEventListener('click', async () => {
    if (!deletionTarget) return;
    const {view, photo} = deletionTarget;
    if (view !== current || view.deleting) return;
    view.deleting = true;
    deleteRender.disabled = true;
    updateDefaultButton(view);
    deleteDialog.close();
    try {
      const response = await fetch(`${view.url}/${photo.look.id}`, {method: 'DELETE', headers: marker});
      if (!response.ok) {
        const result = await response.json();
        throw new Error(typeof result.detail === 'string' ? result.detail : 'Could not delete this render.');
      }
      view.jobs.delete(photo.look.id);
      if (view !== current) return;
      if (photo.id === view.person.defaultPhoto) view.person.defaultPhoto = view.person.canonical_still;
      if (view.outfit?.personId === view.person.id && view.outfit.id === photo.id) setOutfit(view);
      if (view.photo.id === photo.id) {
        const entries = photos(view.person, view.jobs.values());
        selectPhoto(view, entries.find(entry => entry.id === view.person.defaultPhoto) ?? entries[0], entries);
        rail.querySelector('[aria-pressed="true"]')?.focus();
      } else drawRail(view);
      notice.textContent = 'Render deleted permanently.';
    } catch (error) {
      if (view === current) notice.textContent = error.message;
    } finally {
      view.deleting = false;
      if (view === current) {
        deleteRender.disabled = false;
        updateDefaultButton(view);
      }
    }
  });
  deleteDialog.addEventListener('close', () => { deletionTarget = undefined; });

  function updateGo() {
    go.disabled = !current?.photo || current.sending || (isReference() && !current.outfit);
  }

  function showWorkflow() {
    const value = form.elements.workflow.value;
    const reference = isReference();
    const preset = activePreset();
    byId('workflow-summary').textContent = preset
      ? `${reference ? summaries[referenceWorkflow] : 'Apply the registered workflow to the selected photo.'} Runs on standalone ComfyUI.${preset.seed ? '' : ' This preset has no configurable seed.'}`
      : summaries[value] || '';
    byId('image-inputs').hidden = !reference;
    byId('edit-instruction').hidden = reference || Boolean(preset);
    form.elements.prompt.disabled = reference || Boolean(preset);
    byId('edit-modifier').hidden = Boolean(preset && !preset.modifier);
    form.elements.modifier.disabled = Boolean(preset && !preset.modifier);
    byId('instruction-label').textContent = value === 'qwen-outfit' ? 'Describe the new outfit' : 'Instruction';
    form.elements.prompt.placeholder = value === 'qwen-outfit' ? 'Dark green jacket and black trousers' : 'Change the hair to auburn';
    updateGo();
  }
  form.elements.workflow.addEventListener('change', showWorkflow);

  function setOutfit(view, outfit) {
    if (view.outfit?.file) URL.revokeObjectURL(view.outfit.url);
    view.outfit = outfit;
    if (!outfit?.file) form.elements.outfit.value = '';
    const image = byId('outfit-input');
    image.hidden = !outfit;
    if (outfit) image.src = outfit.url;
    else image.removeAttribute('src');
    byId('outfit-caption').textContent = outfit ? outfit.label : 'No outfit selected.';
    byId('clear-outfit').hidden = !outfit;
    updateGo();
  }
  byId('clear-outfit').addEventListener('click', () => setOutfit(current));
  form.elements.outfit.addEventListener('change', () => {
    const file = form.elements.outfit.files[0];
    if (!file || !current) return;
    if (file.size > 16 * 1024 * 1024 || !['image/png', 'image/jpeg', 'image/webp'].includes(file.type)) {
      form.elements.outfit.value = '';
      editDialogNotice.textContent = 'Choose a PNG, JPEG, or WebP outfit photo up to 16 MiB.';
      return;
    }
    editDialogNotice.textContent = '';
    setOutfit(current, {file, url: URL.createObjectURL(file), label: file.name});
  });

  async function showGalleryPhotos(view) {
    const version = ++galleryVersion;
    const person = galleryPeople.find(entry => entry.id === galleryCharacter.value);
    if (!person) return;
    galleryPhotos.replaceChildren();
    galleryNotice.textContent = 'Loading photos…';
    try {
      const listing = person.id === view.person.id ? {jobs: view.jobs.values()} : await api(`${personUrl(person)}/edits`);
      if (current !== view || version !== galleryVersion || !gallery.open) return;
      galleryPhotos.replaceChildren(...photos(person, listing.jobs).map(photo => photoButton(photo, () => {
        setOutfit(view, {personId: person.id, id: photo.id, url: photo.url, label: `${person.name} — ${photo.label}`});
        editDialogNotice.textContent = '';
        gallery.close();
      })));
      galleryNotice.textContent = '';
    } catch (error) {
      if (version === galleryVersion && gallery.open) galleryNotice.textContent = error.message;
    }
  }

  galleryCharacter.addEventListener('change', () => showGalleryPhotos(current));
  gallery.addEventListener('close', () => { galleryVersion++; clearTimeout(galleryTimer); });

  async function searchGallery(view) {
    const version = ++galleryVersion;
    const query = gallerySearch.value.trim();
    galleryPhotos.replaceChildren();
    galleryNotice.textContent = 'Loading characters…';
    try {
      const params = new URLSearchParams({q: query, page: 1, limit: 24});
      const listing = query ? await api(`/api/people?${params}`) : {people: [view.person]};
      if (view !== current || version !== galleryVersion || !gallery.open) return;
      galleryPeople = listing.people;
      galleryCharacter.replaceChildren(...galleryPeople.map(person => new Option(person.name, person.id)));
      if (galleryPeople.length) await showGalleryPhotos(view);
      if (!galleryPeople.length) galleryNotice.textContent = 'No characters match.';
      else if (gallery.open && gallerySearch.value.trim() === query && listing.total > listing.people.length) {
        galleryNotice.textContent = `Showing ${listing.people.length} of ${listing.total}. Refine the search to narrow it down.`;
      }
    } catch (error) {
      if (version === galleryVersion && gallery.open) galleryNotice.textContent = error.message;
    }
  }

  gallerySearch.addEventListener('input', () => {
    clearTimeout(galleryTimer);
    galleryVersion++;
    galleryTimer = setTimeout(() => searchGallery(current), 250);
  });
  byId('open-gallery').addEventListener('click', () => {
    if (!current) return;
    gallerySearch.value = '';
    gallery.showModal();
    searchGallery(current);
  });

  function acceptJob(view, job) {
    const previous = view.jobs.get(job.id);
    if (previous) view.jobs.set(job.id, job);
    else view.jobs = new Map([[job.id, job], ...view.jobs]);
    if (job.saved && !previous?.saved) {
      if (view.follow === job.id) {
        view.follow = undefined;
        selectPhoto(view, {id: `look:${job.id}`, url: `${view.url}/${job.id}/preview`, label: job.name, look: job});
        notice.textContent = 'New photo added to alternates.';
      } else drawRail(view);
    }
    drawJob(view, job);
    if (job.look_kind === 'upscale' && upscaleDialog.open && view.upscale?.id === job.id) drawUpscale(view);
    if (job.look_kind === 'sheet') document.dispatchEvent(new CustomEvent('character-sheet-update', {detail: job}));
  }

  document.addEventListener('character-video-frame-saved', ({detail: job}) => {
    if (!current) return;
    current.follow = job.id;
    acceptJob(current, job);
  });

  function drawJob(view, job) {
    if (job.look_kind === 'sheet' && job.reference_set) {
      byId('edit-jobs').querySelector(`[data-job="${job.id}"]`)?.remove();
      jobHistory.hidden = !byId('edit-jobs').children.length;
      return;
    }
    const url = `${view.url}/${job.id}`;
    const cards = byId('edit-jobs');
    const previous = cards.querySelector(`[data-job="${job.id}"]`);
    if (job.saved) {
      previous?.remove();
      jobHistory.hidden = !cards.children.length;
      return;
    }
    const card = node('article', undefined, 'job-status');
    card.dataset.job = job.id;
    const workflow = job.backend === 'comfyui' ? job.model + ' · ComfyUI'
      : job.workflow === 'qwen-edit' ? 'Appearance edit' : 'Outfit swap';
    if (job.status !== 'done') card.append(node('strong', `${workflow} · ${job.status}`));
    if (job.poll_error || job.error) card.append(node('p', job.poll_error || job.error));
    if (job.status === 'unknown') {
      const check = node('button', 'Check renderer queue', 'secondary');
      check.addEventListener('click', async () => {
        check.disabled = true;
        try {
          const latest = await api(url);
          if (view === current) acceptJob(view, latest);
        } catch (error) {
          if (view === current) notice.textContent = error.message;
        } finally { check.disabled = false; }
      });
      card.append(check);
    } else if (job.status === 'done' && job.look_kind === 'upscale') {
      const compare = node('button', 'Compare upscale preview', 'secondary');
      compare.type = 'button';
      compare.addEventListener('click', () => openUpscale(view, job));
      card.append(node('p', workflow), compare);
    } else if (job.status === 'done') {
      const image = node('img', undefined, 'edit-preview');
      image.alt = 'Earlier edit preview';
      image.loading = 'lazy';
      image.src = `${url}/preview`;
      const save = node('button', 'Add earlier preview to alternates', 'secondary');
      save.addEventListener('click', async () => {
        save.disabled = true;
        try {
          const saved = await api(`${url}/save`, {name: `${workflow} · ${job.id.slice(0, 6)}`, profile: {}});
          if (view === current) {
            view.follow = job.id;
            acceptJob(view, saved);
          }
        } catch (error) {
          if (view === current) notice.textContent = error.message;
        } finally { save.disabled = false; }
      });
      const disclosure = node('details');
      disclosure.append(node('summary', `Earlier unsaved preview · ${workflow}`), image, save);
      card.append(disclosure);
    }
    if (previous) previous.replaceWith(card);
    else cards.prepend(card);
    jobHistory.hidden = false;
  }

  document.addEventListener('character-sheet-submitted', event => {
    if (current) acceptJob(current, event.detail);
  });

  async function tick(view) {
    if (current !== view) return;
    try {
      for (const job of view.jobs.values()) {
        if (!activeStates.has(job.status)) continue;
        const latest = await api(`${view.url}/${job.id}`);
        if (current !== view) return;
        if (latest.status !== job.status || latest.poll_error !== job.poll_error) acceptJob(view, latest);
      }
    } catch (error) {
      if (current === view) notice.textContent = error.message;
    } finally {
      if (current === view) timer = setTimeout(() => tick(view), 2000);
    }
  }

  document.addEventListener('character-selected', async ({detail: person}) => {
    clearTimeout(timer);
    if (current) setOutfit(current);
    current = undefined;
    if (gallery.open) gallery.close();
    if (castDialog.open) castDialog.close();
    form.hidden = true;
    byId('edit-jobs').replaceChildren();
    notice.textContent = '';
    form.reset();
    if (!person) return;
    const view = {person, url: `${personUrl(person)}/edits`, jobs: new Map()};
    current = view;
    const originals = photos(person, []);
    const initial = originals.find(photo => photo.id === person.requestedPhoto);
    if (initial) selectPhoto(view, initial, originals);
    try {
      const listing = await api(view.url);
      if (current !== view) return;
      for (const job of listing.jobs) view.jobs.set(job.id, job);
      const entries = photos(person, view.jobs.values());
      if (!view.photo) selectPhoto(view, entries.find(photo => photo.id === person.requestedPhoto)
        ?? entries.find(photo => photo.id === person.defaultPhoto) ?? entries[0], entries);
      else drawRail(view, entries);
      view.workflowInputs = listing.workflow_inputs;
      view.upscaleWorkflows = listing.upscale_workflows;
      byId('open-upscale').disabled = false;
      form.elements.workflow.replaceChildren(...Object.entries(listing.workflows).map(([id, label]) => new Option(label, id)));
      form.hidden = !listing.enabled;
      editDialogNotice.textContent = listing.enabled ? '' : 'Configure Imagination Studio or register a standalone ComfyUI workflow.';
      showWorkflow();
      for (const job of listing.jobs.toReversed()) drawJob(view, job);
      document.dispatchEvent(new CustomEvent('character-sheet-options', {
        detail: {workflows: listing.sheet_workflows, latest: listing.jobs.find(job => job.look_kind === 'sheet')},
      }));
      tick(view);
    } catch (error) {
      if (current === view) {
        if (!view.photo) selectPhoto(view, originals[0], originals);
        notice.textContent = error.message;
      }
    }
  });

  form.addEventListener('submit', async event => {
    event.preventDefault();
    const view = current;
    if (!view?.photo || view.sending || (isReference() && !view.outfit)) return;
    const id = [...crypto.getRandomValues(new Uint8Array(16))].map(n => n.toString(16).padStart(2, '0')).join('');
    const workflow = form.elements.workflow.value;
    const reference = isReference();
    const payload = {id, still: view.photo.id, workflow, auto_add: true,
      modifier: form.elements.modifier.disabled ? '' : form.elements.modifier.value};
    view.follow = id;
    view.sending = true;
    updateGo();
    editDialogNotice.textContent = activePreset() ? 'Submitting to standalone ComfyUI…' : 'Submitting to Imagination Studio…';
    try {
      let job;
      if (reference && view.outfit.file) {
        const data = new FormData();
        for (const [key, value] of Object.entries(payload)) data.append(key, value);
        data.append('outfit', view.outfit.file);
        job = await api(`${view.url}/reference`, data);
      } else if (reference) {
        job = await api(`${view.url}/reference`, {...payload, gallery: {person_id: view.outfit.personId, photo: view.outfit.id}});
      } else {
        job = await api(view.url, {...payload, prompt: form.elements.prompt.disabled ? '' : form.elements.prompt.value});
      }
      if (current === view) {
        if (activeStates.has(job.status) || job.saved) {
          editDialog.close();
          editDialogNotice.textContent = '';
          if (!job.saved) notice.textContent = 'Queued. The result will appear in Photos & looks.';
        } else editDialogNotice.textContent = job.error || 'Check Render activity for the status of this job.';
        acceptJob(view, job);
      }
    } catch (error) {
      if (current === view) editDialogNotice.textContent = `${error.message} Check Render activity before retrying.`;
    } finally {
      view.sending = false;
      if (current === view) updateGo();
    }
  });
})();
