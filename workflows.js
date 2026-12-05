(() => {
  const route = '/api/settings/workflows';
  const headers = {'Content-Type': 'application/json', 'X-Portrait-Studio': 'person-package'};
  const endpoint = document.getElementById('endpoint-form');
  const form = document.getElementById('workflow-form');
  const bindings = document.getElementById('workflow-bindings');
  const button = document.getElementById('save-workflow');
  const notice = document.getElementById('settings-notice');
  const list = document.getElementById('registered');
  let graph;

  async function api(path, method, body) {
    const response = await fetch(path, body === undefined ? undefined : {method, headers, body});
    const value = await response.json();
    if (!response.ok) throw new Error(typeof value.detail === 'string' ? value.detail : 'Could not save settings.');
    return value;
  }

  function render(presets) {
    list.replaceChildren(...presets.map(preset => {
      const item = document.createElement('li');
      const roles = Object.entries(preset.bindings).filter(([, value]) => value).map(([name, value]) => `${name}: ${value}`);
      const kind = {outfit: 'Outfit swap', appearance: 'Appearance edit', sheet: 'Krea2 character sheet', upscale: 'Photo upscale'}[preset.kind];
      item.textContent = `${preset.name} · ${kind} · Not tested · ${preset.revision.slice(0, 8)} — ${roles.join(', ')}`;
      return item;
    }));
  }

  api(route).then(settings => {
    endpoint.elements.url.value = settings.url;
    render(settings.presets);
  }).catch(error => { notice.textContent = error.message; });

  endpoint.addEventListener('submit', async event => {
    event.preventDefault();
    try {
      const settings = await api(`${route}/endpoint`, 'PUT', JSON.stringify({url: endpoint.elements.url.value}));
      endpoint.elements.url.value = settings.url;
      notice.textContent = 'Saved standalone endpoint.';
    } catch (error) { notice.textContent = error.message; }
  });

  form.elements.file.addEventListener('change', async () => {
    const file = form.elements.file.files[0];
    button.disabled = true;
    bindings.hidden = true;
    graph = undefined;
    if (!file) return;
    try {
      if (file.size > 1024 * 1024) throw new Error('Workflow upload must be at most 1 MiB.');
      const raw = await file.text();
      const parsed = JSON.parse(raw);
      if (file !== form.elements.file.files[0]) return;
      const nodes = Object.entries(parsed || {});
      if (!nodes.length || nodes.some(([, value]) => !value?.class_type || !value.inputs || Array.isArray(value.inputs) || typeof value.inputs !== 'object')) {
        throw new Error('Export the graph in ComfyUI API format, not the editor format.');
      }
      for (const role of ['image', 'outfit', 'prompt', 'seed', 'output']) {
        const choices = [new Option(role === 'image' || role === 'output' ? 'Choose…' : 'Not used', '')];
        for (const [id, value] of nodes) {
          if (role === 'output') choices.push(new Option(`${id} · ${value._meta?.title || value.class_type}`, id));
          else for (const [field, input] of Object.entries(value.inputs)) {
            if (role === 'seed' ? Number.isInteger(input) : typeof input === 'string') {
              choices.push(new Option(`${id} · ${value._meta?.title || value.class_type} · ${field}`, `${id}:${field}`));
            }
          }
        }
        form.elements[role].replaceChildren(...choices);
      }
      graph = raw;
      bindings.hidden = false;
      button.disabled = false;
      notice.textContent = '';
    } catch (error) {
      if (file === form.elements.file.files[0]) notice.textContent = error.message;
    }
  });

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (!graph) return;
    button.disabled = true;
    try {
      const map = {};
      for (const key of ['image', 'outfit', 'prompt', 'seed', 'output']) {
        if (form.elements[key].value) map[key] = form.elements[key].value;
      }
      const metadata = JSON.stringify({name: form.elements.name.value, kind: form.elements.kind.value, bindings: map});
      // Preserve the uploaded graph's large integer parameters rather than re-serializing through JS Numbers.
      const saved = await api(route, 'POST', `${metadata.slice(0, -1)},"graph":${graph}}`);
      form.reset();
      graph = undefined;
      bindings.hidden = true;
      notice.textContent = `Registered ${saved.name}. Not tested.`;
      render((await api(route)).presets);
    } catch (error) { notice.textContent = error.message; }
    finally { button.disabled = !graph; }
  });
})();
