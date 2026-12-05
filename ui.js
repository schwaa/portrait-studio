'use strict';

const byId = id => document.getElementById(id);
const profileLabels = {safety: 'Content rating', gender: 'Gender', hair_color: 'Hair color', eye_color: 'Eye color',
  skin_tone: 'Skin tone', build: 'Build', height: 'Height'};
let profileOptions;

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function traitLabel(value) {
  return ['sfw', 'nsfw'].includes(value) ? value.toUpperCase() : value[0].toUpperCase() + value.slice(1);
}

function profileFields(container, values = {}, filter = false) {
  container.replaceChildren(...Object.entries(profileLabels).map(([key, name]) => {
    const label = node('label', name);
    const select = node('select');
    select.name = key;
    if (filter) select.add(new Option('Any', ''));
    for (const value of profileOptions[key]) select.add(new Option(traitLabel(value), value));
    if (values[key]) select.value = values[key];
    label.append(select);
    return label;
  }));
}

function stillUrl(person, path) {
  return `/api/people/${encodeURIComponent(person.id)}/stills/${encodeURIComponent(path.split('/')[1])}`;
}
