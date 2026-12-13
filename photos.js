'use strict';

(() => {
  const rail = byId('alternates');
  const makeDefault = byId('make-default');
  const deleteRender = byId('delete-render');
  const deleteDialog = byId('delete-render-dialog');
  const notice = byId('edit-notice');
  let deletionTarget;
  let stopPolling;

  function personUrl(person) { return personEndpoint(person.id); }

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
    studio.updateGo?.();
    document.dispatchEvent(new CustomEvent('character-photo-selected', {detail: photo}));
  }

  function updateDefaultButton(view) {
    const isDefault = view.photo.id === view.person.defaultPhoto;
    makeDefault.disabled = isDefault || Boolean(view.settingDefault || view.deleting);
    makeDefault.textContent = isDefault ? 'Default photo' : 'Make default';
  }

  makeDefault.addEventListener('click', async () => {
    const view = studio.view;
    if (!view?.photo || view.settingDefault || view.deleting) return;
    const photo = view.photo.id;
    view.settingDefault = true;
    deleteRender.disabled = true;
    updateDefaultButton(view);
    try {
      const result = await api(`${personUrl(view.person)}/default-photo`, {method: 'PUT', body: {photo}});
      view.person.defaultPhoto = result.default_photo;
      if (studio.view === view) {
        const url = new URL(location.href);
        url.searchParams.delete('look');
        url.searchParams.delete('original');
        history.replaceState(null, '', url);
        drawRail(view);
        notice.textContent = 'Default photo updated.';
      }
    } catch (error) {
      if (studio.view === view) notice.textContent = error.message;
    } finally {
      view.settingDefault = false;
      if (studio.view === view) {
        deleteRender.disabled = false;
        updateDefaultButton(view);
      }
    }
  });

  deleteRender.addEventListener('click', () => {
    const view = studio.view;
    if (!view?.photo?.look || view.deleting) return;
    deletionTarget = {view, photo: view.photo};
    byId('delete-render-name').textContent = view.photo.label;
    deleteDialog.showModal();
  });

  byId('confirm-delete-render').addEventListener('click', async () => {
    if (!deletionTarget) return;
    const {view, photo} = deletionTarget;
    if (view !== studio.view || view.deleting) return;
    view.deleting = true;
    deleteRender.disabled = true;
    updateDefaultButton(view);
    deleteDialog.close();
    try {
      await api(`${view.url}/${photo.look.id}`, {method: 'DELETE'});
      view.jobs.delete(photo.look.id);
      if (view !== studio.view) return;
      if (photo.id === view.person.defaultPhoto) view.person.defaultPhoto = view.person.canonical_still;
      if (view.outfit?.personId === view.person.id && view.outfit.id === photo.id) studio.setOutfit(view);
      if (view.photo.id === photo.id) {
        const entries = photos(view.person, view.jobs.values());
        selectPhoto(view, entries.find(entry => entry.id === view.person.defaultPhoto) ?? entries[0], entries);
        rail.querySelector('[aria-pressed="true"]')?.focus();
      } else drawRail(view);
      notice.textContent = 'Render deleted permanently.';
    } catch (error) {
      if (view === studio.view) notice.textContent = error.message;
    } finally {
      view.deleting = false;
      if (view === studio.view) {
        deleteRender.disabled = false;
        updateDefaultButton(view);
      }
    }
  });
  deleteDialog.addEventListener('close', () => { deletionTarget = undefined; });

  studio.photos = photos;
  studio.photoButton = photoButton;
  studio.drawRail = drawRail;
  studio.selectPhoto = selectPhoto;
  studio.personUrl = personUrl;

  document.addEventListener('character-selected', async ({detail: person}) => {
    stopPolling?.();
    if (studio.view) studio.setOutfit?.(studio.view);
    studio.view = undefined;
    for (const reset of studio.resets) reset();
    notice.textContent = '';
    const view = {person, url: `${personUrl(person)}/edits`, jobs: new Map()};
    studio.view = view;
    const originals = photos(person, []);
    const initial = originals.find(photo => photo.id === person.requestedPhoto);
    if (initial) selectPhoto(view, initial, originals);
    try {
      const listing = await api(view.url);
      if (studio.view !== view) return;
      for (const job of listing.jobs) view.jobs.set(job.id, job);
      const entries = photos(person, view.jobs.values());
      if (!view.photo) selectPhoto(view, entries.find(photo => photo.id === person.requestedPhoto)
        ?? entries.find(photo => photo.id === person.defaultPhoto) ?? entries[0], entries);
      else drawRail(view, entries);
      view.workflowInputs = listing.workflow_inputs;
      view.upscaleWorkflows = listing.upscale_workflows;
      for (const ready of studio.ready) ready(view, listing);
      stopPolling = studio.startPolling(view);
    } catch (error) {
      if (studio.view === view) {
        if (!view.photo) selectPhoto(view, originals[0], originals);
        notice.textContent = error.message;
      }
    }
  });
})();
