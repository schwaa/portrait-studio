'use strict';

(() => {
  const form = byId('edit-form');
  const editDialog = byId('edit-dialog');
  const editDialogNotice = byId('edit-dialog-notice');
  const go = byId('go-edit');
  const gallery = byId('outfit-gallery');
  const gallerySearch = byId('gallery-search');
  const galleryCharacter = byId('gallery-character');
  const galleryPhotos = byId('gallery-photos');
  const galleryNotice = byId('gallery-notice');
  const referenceWorkflow = 'qwen-outfit-reference';
  const summaries = {
    'qwen-edit': 'Apply your instruction to the selected photo and add the result to this character.',
    'qwen-outfit': 'Put the described outfit on the selected person. Keep their face, pose, and background.',
    [referenceWorkflow]: 'Copy the outfit onto the selected person. Keep their face, pose, and background.',
  };
  let galleryPeople = [];
  let galleryVersion = 0;
  let galleryTimer;

  const activePreset = () => studio.view?.workflowInputs?.[form.elements.workflow.value];
  const isReference = () => form.elements.workflow.value === referenceWorkflow || Boolean(activePreset()?.reference);

  function updateGo() {
    const view = studio.view;
    go.disabled = !view?.photo || view.sending || (isReference() && !view.outfit);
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

  studio.setOutfit = setOutfit;
  studio.updateGo = updateGo;
  studio.resets.push(() => {
    if (gallery.open) gallery.close();
    form.hidden = true;
    form.reset();
    editDialogNotice.textContent = '';
  });
  studio.ready.push((view, listing) => {
    form.elements.workflow.replaceChildren(...Object.entries(listing.workflows).map(([id, label]) => new Option(label, id)));
    form.hidden = !listing.enabled;
    editDialogNotice.textContent = listing.enabled ? '' : 'Configure Imagination Studio or register a standalone ComfyUI workflow.';
    showWorkflow();
  });

  form.elements.workflow.addEventListener('change', showWorkflow);
  byId('open-edit').addEventListener('click', () => {
    if (studio.view?.photo) editDialog.showModal();
  });
  byId('clear-outfit').addEventListener('click', () => setOutfit(studio.view));
  form.elements.outfit.addEventListener('change', () => {
    const file = form.elements.outfit.files[0];
    if (!file || !studio.view) return;
    if (file.size > 16 * 1024 * 1024 || !['image/png', 'image/jpeg', 'image/webp'].includes(file.type)) {
      form.elements.outfit.value = '';
      editDialogNotice.textContent = 'Choose a PNG, JPEG, or WebP outfit photo up to 16 MiB.';
      return;
    }
    editDialogNotice.textContent = '';
    setOutfit(studio.view, {file, url: URL.createObjectURL(file), label: file.name});
  });

  async function showGalleryPhotos(view) {
    const version = ++galleryVersion;
    const person = galleryPeople.find(entry => entry.id === galleryCharacter.value);
    if (!person) return;
    galleryPhotos.replaceChildren();
    galleryNotice.textContent = 'Loading photos…';
    try {
      const listing = person.id === view.person.id ? {jobs: view.jobs.values()} : await api(`${studio.personUrl(person)}/edits`);
      if (studio.view !== view || version !== galleryVersion || !gallery.open) return;
      galleryPhotos.replaceChildren(...studio.photos(person, listing.jobs).map(photo => studio.photoButton(photo, () => {
        setOutfit(view, {personId: person.id, id: photo.id, url: photo.url, label: `${person.name} — ${photo.label}`});
        editDialogNotice.textContent = '';
        gallery.close();
      })));
      galleryNotice.textContent = '';
    } catch (error) {
      if (version === galleryVersion && gallery.open) galleryNotice.textContent = error.message;
    }
  }

  galleryCharacter.addEventListener('change', () => showGalleryPhotos(studio.view));
  gallery.addEventListener('close', () => { galleryVersion++; clearTimeout(galleryTimer); });

  async function searchGallery(view) {
    const version = ++galleryVersion;
    const query = gallerySearch.value.trim();
    galleryPhotos.replaceChildren();
    galleryNotice.textContent = 'Loading characters…';
    try {
      const params = new URLSearchParams({q: query, page: 1, limit: 24});
      const listing = query ? await api(`/api/people?${params}`) : {people: [view.person]};
      if (view !== studio.view || version !== galleryVersion || !gallery.open) return;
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
    galleryTimer = setTimeout(() => searchGallery(studio.view), 250);
  });
  byId('open-gallery').addEventListener('click', () => {
    if (!studio.view) return;
    gallerySearch.value = '';
    gallery.showModal();
    searchGallery(studio.view);
  });

  form.addEventListener('submit', async event => {
    event.preventDefault();
    const view = studio.view;
    if (!view?.photo || view.sending || (isReference() && !view.outfit)) return;
    const id = randomId();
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
        job = await api(`${view.url}/reference`, {method: 'POST', body: data});
      } else if (reference) {
        job = await api(`${view.url}/reference`, {method: 'POST', body: {...payload, gallery: {person_id: view.outfit.personId, photo: view.outfit.id}}});
      } else {
        job = await api(view.url, {method: 'POST', body: {...payload, prompt: form.elements.prompt.disabled ? '' : form.elements.prompt.value}});
      }
      if (studio.view === view) {
        if (['queued', 'running'].includes(job.status) || job.saved) {
          editDialog.close();
          editDialogNotice.textContent = '';
          if (!job.saved) byId('edit-notice').textContent = 'Queued. The result will appear in Photos & looks.';
        } else editDialogNotice.textContent = job.error || 'Check Render activity for the status of this job.';
        studio.acceptJob(view, job);
      }
    } catch (error) {
      if (studio.view === view) editDialogNotice.textContent = `${error.message} Check Render activity before retrying.`;
    } finally {
      view.sending = false;
      if (studio.view === view) updateGo();
    }
  });
})();
