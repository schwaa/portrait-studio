'use strict';

(() => {
  const open = byId('open-video-frame');
  const creating = open.dataset.videoSource === 'create';
  const base = creating ? '/api/video-frames' : `/api/people/${location.pathname.split('/').at(-1)}/video-frames`;
  const dialog = byId('video-frame-dialog');
  const upload = byId('video-frame-upload');
  const save = byId('video-frame-save');
  const preview = byId('video-frame-preview');
  const time = byId('video-frame-time');
  const notice = byId('video-frame-notice');
  const scrub = save.elements.at;
  const submit = save.querySelector('button[type=submit]');
  const marker = {'X-Portrait-Studio': 'person-package'};
  let session, request, previewURL, previewBlob, scrubTimer, generation = 0;
  if (creating) {
    byId('video-frame-name').hidden = true;
    save.elements.name.disabled = true;
    submit.textContent = 'Use this frame';
  }

  async function checked(path, options) {
    const response = await fetch(path, options);
    if (response.ok) return response;
    const error = await response.json().catch(() => ({}));
    throw new Error(typeof error.detail === 'string' ? error.detail : `Video import failed (${response.status}).`);
  }

  function discard(url) {
    if (url) fetch(url, {method: 'DELETE', headers: marker}).catch(() => {});
  }

  function reset() {
    generation++;
    request?.abort();
    clearTimeout(scrubTimer);
    discard(session);
    session = undefined;
    if (previewURL) URL.revokeObjectURL(previewURL);
    previewURL = undefined;
    previewBlob = undefined;
    preview.removeAttribute('src');
    upload.reset();
    save.reset();
    save.hidden = true;
    for (const control of upload.elements) control.disabled = false;
    notice.textContent = '';
  }

  async function showFrame() {
    const id = ++generation;
    request?.abort();
    request = new AbortController();
    const at = Number(scrub.value);
    time.value = `${(at / 1000).toFixed(3)} s${scrub.value === scrub.max ? ' · Last frame' : ''}`;
    submit.disabled = true;
    notice.textContent = 'Reading frame…';
    try {
      const response = await checked(`${session}/preview?at=${at}`, {signal: request.signal});
      const blob = await response.blob();
      if (id !== generation) return;
      if (creating) previewBlob = blob;
      if (previewURL) URL.revokeObjectURL(previewURL);
      previewURL = URL.createObjectURL(blob);
      preview.src = previewURL;
      save.hidden = false;
      submit.disabled = false;
      notice.textContent = '';
    } catch (error) {
      if (id === generation) notice.textContent = error.message;
    }
  }

  open.addEventListener('click', () => dialog.showModal());
  dialog.addEventListener('close', reset);
  upload.addEventListener('submit', async event => {
    event.preventDefault();
    const file = upload.elements.clip.files[0];
    if (!file) return;
    if (file.size > 64 * 1024 * 1024) { notice.textContent = 'Choose a clip no larger than 64 MiB.'; return; }
    const id = ++generation;
    for (const control of upload.elements) control.disabled = true;
    clearTimeout(scrubTimer);
    request?.abort();
    save.hidden = true;
    notice.textContent = 'Uploading clip…';
    try {
      const response = await checked(base, {method: 'POST', headers: marker, body: file});
      const clip = await response.json();
      if (id !== generation) { discard(`${base}/${clip.id}`); return; }
      discard(session);
      session = `${base}/${clip.id}`;
      scrub.max = clip.last_ms;
      scrub.value = clip.last_ms;
      await showFrame();
    } catch (error) {
      if (dialog.open) notice.textContent = error.message;
    } finally {
      if (dialog.open && (id === generation || id + 1 === generation)) {
        for (const control of upload.elements) control.disabled = false;
      }
    }
  });

  scrub.addEventListener('input', () => {
    generation++;
    request?.abort();
    clearTimeout(scrubTimer);
    time.value = `${(Number(scrub.value) / 1000).toFixed(3)} s`;
    submit.disabled = true;
    scrubTimer = setTimeout(showFrame, 220);
  });
  byId('video-frame-last').addEventListener('click', () => {
    clearTimeout(scrubTimer);
    scrub.value = scrub.max;
    showFrame();
  });
  save.addEventListener('submit', async event => {
    event.preventDefault();
    if (!session || submit.disabled) return;
    if (creating) {
      const still = new File([previewBlob], 'video-frame.png', {type: 'image/png'});
      dialog.close();
      document.dispatchEvent(new CustomEvent('create-character-video-frame', {detail: still}));
      return;
    }
    const id = generation;
    const body = JSON.stringify({at: Number(scrub.value), name: save.elements.name.value.trim()});
    for (const control of [...upload.elements, ...save.elements]) control.disabled = true;
    notice.textContent = 'Saving frame…';
    try {
      const response = await checked(`${session}/save`, {method: 'POST', headers: {...marker, 'Content-Type': 'application/json'}, body});
      const job = await response.json();
      document.dispatchEvent(new CustomEvent('character-video-frame-saved', {detail: job}));
      if (id === generation) { session = undefined; dialog.close(); }
    } catch (error) {
      if (id === generation) notice.textContent = error.message;
    } finally {
      for (const control of save.elements) control.disabled = false;
      if (id === generation) for (const control of upload.elements) control.disabled = false;
    }
  });
})();
