'use strict';

const url = byId('url');
const key = byId('key');
const button = byId('test');
const result = byId('result');
const films = byId('films');

const messages = {
  not_configured: 'Studio not configured. Set studio.url in config.toml and restart Portrait Studio.',
  key_not_required: 'Studio allows access without a key. On a trusted private network, set studio.auth to "none" to connect without one.',
  key_required: 'Studio denied access without a key. Check its access settings or switch studio.auth to "required" and supply a key.',
  key_missing: 'Studio is reachable and requires a key. Set IMAGINATION_STUDIO_ACCESS_KEY and restart Portrait Studio.',
  https_required: 'Studio is reachable. Use HTTPS or an encrypted tunnel before sending the access key.',
  unreachable: 'Could not reach Studio. Check the address, network, and TLS certificate.',
  key_rejected: 'Studio rejected the access key.',
  unexpected_response: 'Studio did not return a valid Slate film list.',
};

api('/api/studio/config').then(config => {
  url.textContent = config.url || 'Not configured';
  key.textContent = config.auth === 'none' ? 'Not used' : config.key_configured ? 'Configured' : 'Not configured';
  if (!config.url) result.textContent = messages.not_configured;
  button.disabled = !config.url;
}).catch(() => {
  url.textContent = key.textContent = 'Unavailable';
  result.textContent = 'Could not load Portrait Studio configuration.';
});

button.addEventListener('click', async () => {
  button.disabled = true;
  result.textContent = 'Checking Studio…';
  films.hidden = true;
  films.replaceChildren();
  try {
    const check = await api('/api/studio/test', {method: 'POST', marker: 'connection-test'});
    if (check.status === 'connected') {
      result.textContent = check.films.length ? 'Connected — Slate films' : 'Connected — no Slate films yet.';
      for (const film of check.films) films.append(node('li', film.name));
      films.hidden = !check.films.length;
    } else {
      result.textContent = messages[check.status] || 'Could not test the connection.';
    }
  } catch {
    result.textContent = 'Could not reach the Portrait Studio backend.';
  } finally {
    button.disabled = false;
  }
});
