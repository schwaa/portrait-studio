'use strict';

(() => {
  const upscaleDialog = byId('upscale-dialog');
  const upscaleForm = byId('upscale-form');
  const upscaleWorkflow = upscaleForm.elements.workflow;
  const runUpscale = upscaleForm.querySelector('button[type=submit]');
  const saveUpscale = byId('save-upscale');
  const upscaleNotice = byId('upscale-notice');
  const activeStates = new Set(['queued', 'running']);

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
    const source = job ? studio.photos(view.person, view.jobs.values()).find(photo => photo.id === job.still) : view.photo;
    view.upscale = {source, id: job?.id};
    const entries = Object.entries(view.upscaleWorkflows ?? {});
    upscaleWorkflow.replaceChildren(...entries.map(([id, label]) => new Option(label, id)));
    if (job && view.upscaleWorkflows?.[job.workflow]) upscaleWorkflow.value = job.workflow;
    drawUpscale(view);
    upscaleDialog.showModal();
  }

  studio.drawUpscale = drawUpscale;
  studio.openUpscale = openUpscale;
  studio.ready.push(() => { byId('open-upscale').disabled = false; });

  byId('open-upscale').addEventListener('click', () => {
    const view = studio.view;
    if (!view?.photo || view.upscale?.sending) return;
    let pending;
    for (const job of view.jobs.values()) {
      if (job.look_kind === 'upscale' && job.still === view.photo.id && activeStates.has(job.status)) {
        pending = job;
        break;
      }
    }
    openUpscale(view, pending);
  });

  upscaleForm.addEventListener('submit', async event => {
    event.preventDefault();
    const view = studio.view;
    const state = view.upscale;
    if (runUpscale.disabled) return;
    const id = randomId();
    state.id = id;
    state.sending = true;
    runUpscale.disabled = true;
    upscaleNotice.textContent = 'Submitting to ComfyUI…';
    try {
      const job = await api(`${view.url}/upscale`, {method: 'POST', body: {id, still: state.source.id, workflow: upscaleWorkflow.value}});
      state.sending = false;
      if (view === studio.view) studio.acceptJob(view, job);
    } catch (error) {
      state.sending = false;
      if (view === studio.view) {
        drawUpscale(view);
        upscaleNotice.textContent = error.message;
      }
    }
  });

  saveUpscale.addEventListener('click', async () => {
    const view = studio.view;
    const job = view.jobs.get(view.upscale.id);
    saveUpscale.disabled = true;
    try {
      const result = await api(`${view.url}/${job.id}/save`, {method: 'POST', body: {name: `Upscaled · ${job.id.slice(0, 6)}`}});
      if (view === studio.view) {
        view.follow = job.id;
        studio.acceptJob(view, result);
        upscaleDialog.close();
      }
    } catch (error) {
      if (view === studio.view) upscaleNotice.textContent = error.message;
    } finally { saveUpscale.disabled = false; }
  });
})();
