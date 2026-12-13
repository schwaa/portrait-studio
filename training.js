'use strict';

(() => {
  const dialog = byId('training-dialog');
  const form = byId('train-form');
  const photoList = byId('training-photos');
  const picker = byId('training-job');
  const notice = byId('training-notice');
  const status = byId('training-job-status');
  const retry = byId('retry-lora');
  const discard = byId('discard-lora');
  const collect = byId('collect-lora');
  const download = byId('download-lora');
  const studioLink = byId('trainer-studio-link');
  const start = form.querySelector('button[type=submit]');
  const active = new Set(['preparing', 'submitting', 'queued', 'running', 'stopping', 'unconfirmed']);
  const endpoint = `${personEndpoint()}/lora`;
  let studioURL, minPhotos, canonicalStill, jobs = new Map(), timer, version = 0, busy = false;

  const selected = () => [...photoList.querySelectorAll('input:checked')].map(input => input.value);
  const hasActive = () => [...jobs.values()].some(job => active.has(job.status));

  function updateStart() {
    const count = selected().length;
    start.disabled = busy || !studioURL || count < minPhotos || count > 24 || hasActive();
  }

  function drawJob(job) {
    const message = `${job.base_model} · ${job.trigger} · ${job.status} · ${job.step ?? 0}/${job.steps} saved steps`;
    status.textContent = job.error ? `${message}. ${job.error}` : message;
    retry.hidden = job.status !== 'unconfirmed' && (!job.dataset || job.step !== 0 || !['stopped', 'error'].includes(job.status));
    discard.hidden = job.status !== 'unconfirmed';
    collect.hidden = job.status !== 'completed';
    download.hidden = job.status !== 'saved';
    studioLink.hidden = !studioURL;
    if (studioURL) studioLink.href = studioURL;
    if (job.status === 'saved') download.href = `${endpoint}/${job.id}/download`;
    updateStart();
  }

  function drawJobs(selectedID) {
    byId('training-jobs').hidden = !jobs.size;
    picker.replaceChildren(...[...jobs.values()].map(job => new Option(`${job.trigger} · ${new Date(job.created * 1000).toLocaleDateString()}`, job.id)));
    if (selectedID && jobs.has(selectedID)) picker.value = selectedID;
    checkJob();
  }

  async function checkJob() {
    clearTimeout(timer);
    const check = ++version;
    const job = jobs.get(picker.value);
    if (!job || !dialog.open) return;
    drawJob(job);
    if (!hasActive()) return;
    try {
      for (const item of jobs.values()) {
        if (!active.has(item.status)) continue;
        const next = await api(`${endpoint}/${item.id}`);
        if (check !== version) return;
        jobs.set(item.id, next);
      }
      drawJob(jobs.get(picker.value));
    } catch (error) {
      if (check === version) status.textContent = error.message;
    }
    if (check === version && hasActive()) timer = setTimeout(checkJob, 4000);
  }

  document.addEventListener('character-selected', ({detail: person}) => { canonicalStill = person.canonical_still; });
  byId('open-training').addEventListener('click', async () => {
    dialog.showModal();
    notice.textContent = 'Loading training photos…';
    try {
      const data = await api(endpoint);
      const chosen = new Set(selected());
      photoList.replaceChildren(...data.photos.map(photo => {
        const cell = node('label', undefined, 'photo-tile');
        const image = node('img');
        image.src = photo.url;
        image.alt = '';
        image.loading = 'lazy';
        const choice = node('input');
        choice.type = 'checkbox';
        choice.checked = chosen.size ? chosen.has(photo.id) : photo.id === canonicalStill;
        choice.value = photo.id;
        const caption = node('span');
        caption.append(choice, ` ${photo.label}`);
        cell.append(image, caption);
        return cell;
      }));
      studioURL = data.studio_url;
      minPhotos = data.min_photos;
      const connection = byId('training-connection');
      if (studioURL) connection.textContent = 'Uses MiniMax H3 in the connected Imagination Studio.';
      else {
        const link = node('a', 'Configure Imagination Studio');
        link.href = '/studio';
        connection.replaceChildren(link);
      }
      const prior = picker.value;
      jobs = new Map(data.jobs.map(job => [job.id, job]));
      drawJobs(prior);
      updateStart();
      notice.textContent = data.photos.length < minPhotos ? 'Add more portraits, alternate looks, or reference crops.' : '';
    } catch (error) { notice.textContent = error.message; }
  });
  dialog.addEventListener('close', () => { version++; clearTimeout(timer); });
  photoList.addEventListener('change', updateStart);
  picker.addEventListener('change', checkJob);

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (start.disabled) return;
    busy = true;
    updateStart();
    notice.textContent = 'Copying the selected images to Imagination Studio…';
    try {
      const job = await api(endpoint, {method: 'POST', body: {photos: selected(), trigger: form.elements.trigger.value.trim(),
        steps: Number(form.elements.steps.value), size: form.elements.size.value}});
      jobs = new Map([[job.id, job], ...jobs]);
      notice.textContent = job.status === 'unconfirmed' ? 'Submission was not confirmed. Check Imagination Studio before retrying.' : 'Training queued in Imagination Studio.';
      drawJobs(job.id);
    } catch (error) { notice.textContent = error.message; }
    finally { busy = false; updateStart(); }
  });

  retry.addEventListener('click', async () => {
    const id = picker.value;
    busy = retry.disabled = discard.disabled = true;
    updateStart();
    notice.textContent = 'Retrying from the existing Studio dataset…';
    try {
      const job = await api(`${endpoint}/${id}/retry`, {method: 'POST'});
      jobs.set(id, job);
      notice.textContent = job.status === 'unconfirmed' ? 'Retry was not confirmed. Check Imagination Studio.' : 'Training queued in Imagination Studio.';
      drawJobs(id);
    } catch (error) { notice.textContent = error.message; }
    finally { busy = retry.disabled = discard.disabled = false; updateStart(); }
  });

  discard.addEventListener('click', async () => {
    const id = picker.value;
    busy = discard.disabled = retry.disabled = true;
    updateStart();
    notice.textContent = 'Discarding the unconfirmed submission…';
    try {
      const job = await api(`${endpoint}/${id}/discard`, {method: 'POST'});
      jobs.set(id, job);
      notice.textContent = 'Unconfirmed submission discarded.';
      drawJobs(id);
    } catch (error) { notice.textContent = error.message; }
    finally { busy = discard.disabled = retry.disabled = false; updateStart(); }
  });

  collect.addEventListener('click', async () => {
    const id = picker.value;
    collect.disabled = true;
    notice.textContent = 'Downloading the final H3 weights from Imagination Studio…';
    try {
      const job = await api(`${endpoint}/${id}/collect`, {method: 'POST'});
      jobs.set(id, job);
      if (picker.value === id) drawJob(job);
      notice.textContent = 'LoRA saved to this character’s training record.';
    } catch (error) { notice.textContent = error.message; }
    finally { collect.disabled = false; }
  });
})();
