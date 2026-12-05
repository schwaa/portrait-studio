'use strict';

const form = document.getElementById('vision-form');
const notice = document.getElementById('vision-notice');
const retry = document.getElementById('retry-vision');
const base = '/api/settings/vision';

async function api(path = '', method = 'GET', body) {
  const response = await fetch(base + path, {method,
    headers: {'Content-Type': 'application/json', 'X-Portrait-Studio': 'person-package'},
    body: body === undefined ? undefined : JSON.stringify(body)});
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Could not update Vision settings.');
  return result;
}

function fields() { return {url: form.elements.url.value.trim(), model: form.elements.model.value.trim()}; }

function drawQueue(result) {
  const queue = result.queue;
  document.getElementById('queue-summary').textContent = [
    `${Math.max(0, queue.queued - queue.running)} waiting`, `${queue.running} analyzing`, `${queue.done} complete`,
    `${queue.blocked} need attention`, ...(queue.retrying ? [`${queue.retrying} retrying`] : []),
    ...(!result.url || !result.model ? ['Paused until a server and model are saved'] : []),
  ].join(' · ');
  const error = document.getElementById('queue-error');
  error.hidden = !queue.last_error;
  error.textContent = queue.last_error ?? '';
  retry.disabled = !queue.queued && !queue.blocked;
}

async function refresh() { drawQueue(await api()); }

async function action(button, operation) {
  button.disabled = true;
  try { await operation(); }
  catch (error) { notice.textContent = error.message; }
  finally { if (button !== retry) button.disabled = false; }
}

document.getElementById('test-vision').addEventListener('click', event => action(event.currentTarget, async () => {
  notice.textContent = 'Checking server…';
  const {models} = await api('/test', 'POST', fields());
  document.getElementById('vision-models').replaceChildren(...models.map(id => new Option(id, id)));
  notice.textContent = models.length ? `Connected. ${models.length} models listed; choose an image-capable model.` : 'Connected, but no models were listed.';
}));

form.addEventListener('submit', event => {
  event.preventDefault();
  action(event.submitter, async () => {
    const result = await api('', 'PUT', fields());
    form.elements.url.value = result.url;
    form.elements.model.value = result.model;
    notice.textContent = result.model ? 'Settings saved. Background analysis is enabled.' : 'Settings saved. Background analysis is paused.';
    await refresh();
  });
});

retry.addEventListener('click', event => action(event.currentTarget, async () => {
  await api('/retry', 'POST');
  notice.textContent = 'Waiting and failed photos were requeued.';
  await refresh();
}));

(async () => {
  try {
    const result = await api();
    form.elements.url.value = result.url;
    form.elements.model.value = result.model;
    drawQueue(result);
    setInterval(() => { if (!document.hidden) refresh().catch(() => {}); }, 3000);
  } catch (error) { notice.textContent = error.message; }
})();
