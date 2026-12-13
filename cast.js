'use strict';

(() => {
  const castDialog = byId('cast-dialog');
  const castForm = byId('cast-form');
  const castPhotos = byId('cast-photos');
  const castNotice = byId('cast-notice');
  const castSubmit = byId('submit-cast');
  const castFilm = castForm.elements.film;
  const castFront = castForm.elements.front;
  const referenceDialog = byId('reference-cast-dialog');
  const referenceForm = byId('reference-cast-form');
  const referenceButton = referenceForm.querySelector('button[type=submit]');
  const referenceNotice = byId('reference-cast-notice');
  const pairs = {dialogue: ['close-up', 'front'], wide: ['front', 'side']};
  let castView;
  let castSet;
  let casting = false;

  async function loadFilms(select, notice, open = () => true) {
    notice.textContent = 'Loading films…';
    const films = await api('/api/studio/films');
    if (!open()) return;
    select.append(...films.map(film => new Option(film.name, film.id)));
    notice.textContent = films.length ? '' : 'Create a film in Imagination Studio first.';
  }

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
    const view = studio.view;
    if (!view?.photo || view.casting) return;
    castView = view;
    byId('cast-person').textContent = view.person.name;
    castNotice.textContent = 'Loading films…';
    castFilm.replaceChildren(new Option('Choose a film', ''));
    const entries = studio.photos(view.person, view.jobs.values());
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
      await loadFilms(castFilm, castNotice, () => castView === view && castDialog.open);
    } catch (error) {
      if (castView === view && castDialog.open) castNotice.textContent = error.message;
    }
  });

  castForm.addEventListener('submit', async event => {
    event.preventDefault();
    const view = castView;
    if (view !== studio.view || castSubmit.disabled) return;
    const photoIds = [castFront.value, ...Array.from(castPhotos.querySelectorAll('input:checked:not(:disabled)'), input => input.value)];
    if (photoIds.length > 32) {
      castNotice.textContent = 'Choose no more than 32 reference photos.';
      return;
    }
    view.casting = true;
    updateCast();
    castNotice.textContent = 'Copying the character to Imagination Studio…';
    try {
      const result = await api(`${studio.personUrl(view.person)}/cast`, {method: 'POST', body: {film_id: castFilm.value, photos: photoIds}});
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

  function drawPair() {
    const pair = pairs[referenceForm.elements.mode.value];
    byId('reference-cast-pair').replaceChildren(...pair.map((key, i) => studio.setTile(castSet, key, i + 1)));
    referenceButton.disabled = casting || !referenceForm.elements.film.value;
  }

  byId('open-reference-cast').addEventListener('click', async () => {
    if (casting || !studio.person) return;
    castSet = studio.sheets?.find(item => item.id === byId('saved-reference-set').value);
    if (!castSet) return;
    referenceForm.reset();
    referenceForm.elements.film.replaceChildren(new Option('Choose a film', ''));
    byId('reference-cast-name').textContent = `${studio.person.name} · ${castSet.name}`;
    referenceNotice.textContent = 'Loading films…';
    drawPair();
    referenceDialog.showModal();
    try {
      await loadFilms(referenceForm.elements.film, referenceNotice, () => referenceDialog.open);
    } catch (error) { if (referenceDialog.open) referenceNotice.textContent = error.message; }
  });

  referenceForm.addEventListener('change', drawPair);
  referenceForm.addEventListener('submit', async event => {
    event.preventDefault();
    if (referenceButton.disabled || !studio.person) return;
    casting = true;
    referenceButton.disabled = true;
    referenceNotice.textContent = 'Copying references to Imagination Studio…';
    try {
      const result = await api(`${personEndpoint(studio.person.id)}/reference-sets/${castSet.id}/cast`,
        {method: 'POST', body: {film_id: referenceForm.elements.film.value, mode: referenceForm.elements.mode.value}});
      referenceNotice.textContent = result.status === 'already_cast'
        ? `Already in ${result.film}. Existing cast was not changed.`
        : `Cast in ${result.film}.`;
    } catch (error) { referenceNotice.textContent = error.message; }
    finally { casting = false; referenceButton.disabled = !referenceForm.elements.film.value; }
  });

  studio.resets.push(() => { if (castDialog.open) castDialog.close(); });
})();
