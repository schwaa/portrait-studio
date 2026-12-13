'use strict';

(() => {
  const jobHistory = byId('job-history');
  const notice = byId('edit-notice');
  const activeStates = new Set(['queued', 'running']);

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
    const workflow = job.backend === 'comfyui' ? `${job.model} · ComfyUI`
      : job.workflow === 'qwen-edit' ? 'Appearance edit' : 'Outfit swap';
    if (job.status !== 'done') card.append(node('strong', `${workflow} · ${job.status}`));
    if (job.poll_error || job.error) card.append(node('p', job.poll_error || job.error));
    if (job.status === 'unknown') {
      const check = node('button', 'Check renderer queue', 'secondary');
      check.addEventListener('click', async () => {
        check.disabled = true;
        try {
          const latest = await api(url);
          if (view === studio.view) studio.acceptJob(view, latest);
        } catch (error) {
          if (view === studio.view) notice.textContent = error.message;
        } finally { check.disabled = false; }
      });
      card.append(check);
    } else if (job.status === 'done' && job.look_kind === 'upscale') {
      const compare = node('button', 'Compare upscale preview', 'secondary');
      compare.type = 'button';
      compare.addEventListener('click', () => studio.openUpscale(view, job));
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
          const saved = await api(`${url}/save`, {method: 'POST', body: {name: `${workflow} · ${job.id.slice(0, 6)}`, profile: {}}});
          if (view === studio.view) {
            view.follow = job.id;
            studio.acceptJob(view, saved);
          }
        } catch (error) {
          if (view === studio.view) notice.textContent = error.message;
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

  function acceptJob(view, job) {
    const previous = view.jobs.get(job.id);
    if (previous) view.jobs.set(job.id, job);
    else view.jobs = new Map([[job.id, job], ...view.jobs]);
    if (job.saved && !previous?.saved) {
      if (view.follow === job.id) {
        view.follow = undefined;
        studio.selectPhoto(view, {id: `look:${job.id}`, url: `${view.url}/${job.id}/preview`, label: job.name, look: job});
        notice.textContent = 'New photo added to alternates.';
      } else studio.drawRail(view);
    }
    drawJob(view, job);
    if (job.look_kind === 'upscale' && byId('upscale-dialog').open && view.upscale?.id === job.id) studio.drawUpscale(view);
    if (job.look_kind === 'sheet') document.dispatchEvent(new CustomEvent('character-sheet-update', {detail: job}));
  }

  studio.acceptJob = acceptJob;
  studio.startPolling = view => pollWhileVisible(2000, async () => {
    if (studio.view !== view) return;
    try {
      for (const job of view.jobs.values()) {
        if (!activeStates.has(job.status)) continue;
        const latest = await api(`${view.url}/${job.id}`);
        if (studio.view !== view) return;
        if (latest.status !== job.status || latest.poll_error !== job.poll_error) acceptJob(view, latest);
      }
    } catch (error) {
      if (studio.view === view) notice.textContent = error.message;
    }
  }, 0);

  studio.resets.push(() => {
    byId('edit-jobs').replaceChildren();
    jobHistory.hidden = true;
  });
  studio.ready.push((view, listing) => {
    for (const job of listing.jobs.toReversed()) drawJob(view, job);
    document.dispatchEvent(new CustomEvent('character-sheet-options', {
      detail: {workflows: listing.sheet_workflows, latest: listing.jobs.find(job => job.look_kind === 'sheet')},
    }));
  });

  document.addEventListener('character-sheet-submitted', event => {
    if (studio.view) acceptJob(studio.view, event.detail);
  });
  document.addEventListener('character-video-frame-saved', ({detail: job}) => {
    if (!studio.view) return;
    studio.view.follow = job.id;
    acceptJob(studio.view, job);
  });
})();
