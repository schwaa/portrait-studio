'use strict';

(() => {
  const dialog = byId('actor-generator');
  const form = byId('generator-form');
  const nameInput = byId('generator-name');
  const descriptionInput = byId('generator-description');
  const generate = byId('generator-generate');
  const save = byId('generator-save');
  const list = byId('generator-candidates');
  const status = byId('generator-status');
  const notice = byId('generator-notice');
  // Kept for the life of the page so closing the dialog never loses a render in progress.
  const session = {description: '', id: '', status: '', error: '', images: [], selected: ''};
  const passed = {};
  let opener = {};
  let stopPolling;
  let submitting = false;
  let saving = false;

  const pending = () => ['queued', 'running', 'unknown'].includes(session.status);
  const current = () => descriptionInput.value.trim() === session.description;

  function draw() {
    const images = current() ? session.images : [];
    if (list.dataset.images !== images.join()) {
      list.dataset.images = images.join();
      list.replaceChildren(...images.map((url, index) => {
        const button = node('button', undefined, 'candidate');
        button.type = 'button';
        button.dataset.url = url;
        button.setAttribute('aria-label', `Candidate ${index + 1}`);
        const image = node('img');
        image.alt = '';
        image.src = url;
        button.append(image);
        button.addEventListener('click', () => { session.selected = url; draw(); });
        const item = node('li');
        item.append(button);
        return item;
      }));
    }
    for (const button of list.querySelectorAll('button')) {
      button.setAttribute('aria-pressed', String(button.dataset.url === session.selected));
    }
    const busy = submitting || (current() && ['queued', 'running'].includes(session.status));
    generate.disabled = busy;
    generate.textContent = images.length ? 'Generate 4 more' : 'Generate 4';
    save.hidden = !images.length;
    save.disabled = saving || !images.includes(session.selected);
    if (submitting) status.textContent = 'Submitting…';
    else if (!current()) {
      status.textContent = session.images.length || pending()
        ? 'Description changed. Generate again to get candidates for it.' : '';
    } else {
      const progress = {queued: 'Queued in Imagination Studio…', running: 'Rendering…',
        done: 'Choose a candidate, then save.'}[session.status] ?? '';
      status.textContent = session.error || progress;
    }
  }

  function apply(job) {
    if (job.id !== session.id) return;
    session.status = job.status;
    session.error = job.error || '';
    session.images.push(...job.images.filter(url => !session.images.includes(url)));
  }

  async function poll() {
    const id = session.id;
    try { apply(await api(`/api/actor-generations/${id}`)); }
    catch (error) {
      if (id !== session.id) return;
      // 404 means the request never reached Portrait Studio's records, so nothing can be recovered.
      if (error.status === 404) session.status = 'failed';
      session.error = error.status === 404
        ? 'The generation was not recorded. Check Imagination Studio before retrying.' : error.message;
    }
    draw();
    if (!pending()) stop();
  }

  function stop() {
    stopPolling?.();
    stopPolling = undefined;
  }

  function start() {
    stop();
    if (dialog.open && pending()) stopPolling = pollWhileVisible(2000, poll, 0);
  }

  form.addEventListener('submit', async event => {
    event.preventDefault();
    const description = descriptionInput.value.trim();
    if (!description || submitting) return;
    stop();
    if (description !== session.description) session.images = [];
    Object.assign(session, {description, id: randomId(), status: '', error: '', selected: ''});
    submitting = true;
    notice.textContent = '';
    draw();
    const id = session.id;
    try {
      apply(await api('/api/actor-generations', {method: 'POST', body: {id, description}}));
    } catch (error) {
      // A rejected request created nothing; anything else may have, so keep checking this ID.
      session.status = error.status >= 400 && error.status < 500 ? 'failed' : 'unknown';
      session.error = error.message;
    }
    submitting = false;
    draw();
    start();
  });

  descriptionInput.addEventListener('input', () => {
    session.selected = '';
    draw();
  });

  byId('generator-random').addEventListener('click', () => { nameInput.value = randomName(nameInput.value); });

  // Enter in the name field means "save this one", never another render.
  nameInput.addEventListener('keydown', event => {
    if (event.key !== 'Enter') return;
    event.preventDefault();
    if (!save.hidden && !save.disabled) save.click();
  });

  save.addEventListener('click', async () => {
    const name = nameInput.value.trim();
    if (!name) {
      notice.textContent = 'Enter a name before saving.';
      nameInput.focus();
      return;
    }
    const {onSave} = opener;
    // The field stays editable during the download; keep the description that made this picture.
    const {description, selected} = session;
    saving = true;
    notice.textContent = 'Saving…';
    draw();
    try {
      const blob = await api(selected, {blob: true});
      const suffix = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp'}[blob.type];
      if (!suffix) throw new Error('Studio returned an unsupported image type.');
      const body = new FormData();
      body.append('name', name);
      body.append('description', description);
      body.append('canonical_index', '0');
      body.append('files', new File([blob], `actor.${suffix}`, {type: blob.type}));
      const person = await api('/api/people/create', {method: 'POST', body});
      session.selected = '';
      nameInput.value = '';
      notice.textContent = '';
      onSave?.(person);
      dialog.close();
    } catch (error) {
      notice.textContent = error.message;
    }
    saving = false;
    draw();
  });

  dialog.addEventListener('close', () => {
    stop();
    const {onClose} = opener;
    opener = {};
    onClose?.();
  });

  window.openActorGeneration = ({name = '', description = '', onSave, onClose}) => {
    // Only a value the caller changed replaces what was typed in the generator.
    if (name && name !== passed.name) nameInput.value = passed.name = name;
    if (description !== passed.description) descriptionInput.value = passed.description = description;
    opener = {onSave, onClose};
    notice.textContent = '';
    dialog.showModal();
    draw();
    start();
  };
})();
