'use strict';

const form = byId('vision-form');
const notice = byId('vision-notice');
const retry = byId('retry-vision');
const base = '/api/settings/vision';

function fields() { return {url: form.elements.url.value.trim(), model: form.elements.model.value.trim()}; }

function drawQueue(result) {
  const queue = result.queue;
  byId('queue-summary').textContent = [
    `${Math.max(0, queue.queued - queue.running)} waiting`, `${queue.running} analyzing`, `${queue.done} complete`,
    `${queue.blocked} need attention`, ...(queue.retrying ? [`${queue.retrying} retrying`] : []),
    ...(!result.url || !result.model ? ['Paused until a server and model are saved'] : []),
  ].join(' · ');
  const error = byId('queue-error');
  error.hidden = !queue.last_error;
  error.textContent = queue.last_error ?? '';
  retry.disabled = !queue.queued && !queue.blocked;
}

async function refresh() { drawQueue(await api(base)); }

async function action(button, operation) {
  button.disabled = true;
  try { await operation(); }
  catch (error) { notice.textContent = error.message; }
  finally { if (button !== retry) button.disabled = false; }
}

byId('test-vision').addEventListener('click', event => action(event.currentTarget, async () => {
  notice.textContent = 'Checking server…';
  const {models} = await api(`${base}/test`, {method: 'POST', body: fields()});
  byId('vision-models').replaceChildren(...models.map(id => new Option(id, id)));
  notice.textContent = models.length ? `Connected. ${models.length} models listed; choose an image-capable model.` : 'Connected, but no models were listed.';
}));

form.addEventListener('submit', event => {
  event.preventDefault();
  action(event.submitter, async () => {
    const result = await api(base, {method: 'PUT', body: fields()});
    form.elements.url.value = result.url;
    form.elements.model.value = result.model;
    notice.textContent = result.model ? 'Settings saved. Background analysis is enabled.' : 'Settings saved. Background analysis is paused.';
    await refresh();
  });
});

retry.addEventListener('click', event => action(event.currentTarget, async () => {
  await api(`${base}/retry`, {method: 'POST'});
  notice.textContent = 'Waiting and failed photos were requeued.';
  await refresh();
}));

(async () => {
  try {
    const result = await api(base);
    form.elements.url.value = result.url;
    form.elements.model.value = result.model;
    drawQueue(result);
  } catch (error) { notice.textContent = error.message; }
  pollWhileVisible(3000, async () => {
    try { await refresh(); }
    catch (error) { notice.textContent = error.message; }
  });
})();
