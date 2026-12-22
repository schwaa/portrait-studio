'use strict';

const profileForm = byId('profile-form');
const profileButton = profileForm.querySelector('button');
const profileNotice = byId('profile-notice');
let profileVersion = 0;
let profileUrl;
let profileLook;
let profileBaseline;
const descriptionForm = byId('description-form');
const descriptionDialog = byId('description-dialog');
const descriptionText = byId('description');
const personApi = personEndpoint();
const analyzeButton = byId('analyze-photo');
const analyzeNotice = byId('analyze-photo-status');
let selectedForVision;
let visionTicket;

document.addEventListener('character-photo-selected', ({detail: photo}) => {
  selectedForVision = photo;
  visionTicket = undefined;
  analyzeButton.disabled = false;
  analyzeNotice.textContent = '';
});


analyzeButton.addEventListener('click', async () => {
  const photo = selectedForVision;
  const ticket = visionTicket = {};
  const endpoint = `${personApi}/vision`;
  const statusUrl = `${endpoint}?${new URLSearchParams({photo: photo.id})}`;
  analyzeButton.disabled = true;
  analyzeNotice.textContent = 'Queued for Vision…';
  try {
    await api(endpoint, {method: 'POST', body: {photo: photo.id}});
    while (ticket === visionTicket) {
      const result = await api(statusUrl);
      if (ticket !== visionTicket) return;
      if (result.status === 'done') {
        showDescription(result.description);
        if (photo.look) photo.look.profile = result.profile;
        renderProfile(result.profile);
        if (profileBaseline) {
          for (const key of Object.keys(profileLabels)) {
            const field = profileForm.elements[key];
            if (field?.value === profileBaseline[key]) field.value = result.profile[key];
          }
          profileBaseline = result.profile;
        }
        analyzeNotice.textContent = 'Vision finished. Existing values were kept.';
        return;
      }
      if (result.status !== 'queued' && result.status !== 'running') {
        throw new Error(result.error || 'Vision did not finish for this photo.');
      }
      analyzeNotice.textContent = result.status === 'running' ? 'Analyzing this photo…'
        : result.error ? `${result.error} Vision will retry.` : 'Queued for Vision…';
      await new Promise(resolve => setTimeout(resolve, 1000));
    }
  } catch (error) {
    if (ticket === visionTicket) analyzeNotice.textContent = error.message;
  } finally {
    if (ticket === visionTicket) analyzeButton.disabled = false;
  }
});

function showDescription(text) {
  descriptionText.textContent = text;
  descriptionText.hidden = !text;
}

byId('open-description').addEventListener('click', () => {
  descriptionForm.elements.description.value = descriptionText.textContent;
  byId('description-notice').textContent = '';
  descriptionDialog.showModal();
});

descriptionForm.addEventListener('submit', async event => {
  event.preventDefault();
  const button = descriptionForm.querySelector('button');
  button.disabled = true;
  try {
    const result = await api(`${personApi}/description`, {method: 'PUT', body: {description: descriptionForm.elements.description.value}});
    showDescription(result.description);
    descriptionDialog.close();
  } catch (error) {
    byId('description-notice').textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

function renderProfile(profile) {
  byId('profile-summary').replaceChildren(...Object.entries(profileLabels).map(([key, name]) => {
    const pair = node('div');
    pair.append(node('dt', name), node('dd', traitLabel(profile[key])));
    return pair;
  }));
}

onShowProfile(async (person, look) => {
  const version = ++profileVersion;
  profileLook = look;
  profileUrl = `/api/people/${encodeURIComponent(person.id)}${look ? `/edits/${look.id}` : ''}/profile`;
  profileButton.disabled = true;
  byId('profile-summary').textContent = 'Loading profile…';
  byId('profile-traits').replaceChildren();
  profileNotice.textContent = '';
  byId('profile-title').textContent = look ? 'Edit look profile' : 'Edit original profile';
  try {
    let profile = look?.profile;
    if (!look) {
      profile = await api(profileUrl);
    }
    if (version !== profileVersion) return;
    profileBaseline = profile;
    renderProfile(profile);
    profileFields(byId('profile-traits'), profile);
    profileButton.disabled = false;
  } catch (error) {
    if (version === profileVersion) byId('profile-summary').textContent = error.message;
  }
});

profileForm.addEventListener('submit', async event => {
  event.preventDefault();
  const version = profileVersion;
  profileButton.disabled = true;
  try {
    const values = Object.fromEntries(Object.keys(profileLabels).filter(key => profileForm.elements[key].value !== profileBaseline[key])
      .map(key => [key, profileForm.elements[key].value]));
    const result = await api(profileUrl, {method: 'PUT', body: values});
    if (version !== profileVersion) return;
    if (profileLook) profileLook.profile = result.profile;
    profileBaseline = profileLook ? result.profile : result;
    renderProfile(profileBaseline);
    profileFields(byId('profile-traits'), profileBaseline);
    profileNotice.textContent = 'Profile saved.';
    byId('profile-editor').open = false;
    byId('edit-notice').textContent = 'Profile saved.';
  } catch (error) {
    if (version === profileVersion) profileNotice.textContent = error.message;
  } finally {
    if (version === profileVersion) profileButton.disabled = false;
  }
});

document.addEventListener('DOMContentLoaded', async () => {
  const params = new URLSearchParams(location.search);
  const library = new URLSearchParams(params.get('library') ?? '');
  byId('back-library').href = library.size ? `/library?${library}` : '/library';
  const notice = byId('character-notice');
  try {
    const data = await api(personApi);
    profileOptions = data.profile_options;
    const person = data.person;
    byId('person-name').textContent = person.name;
    showDescription(person.description);
    document.title = `${person.name} · Portrait Studio`;
    byId('download').href = `${personApi}/download`;
    notice.hidden = true;
    byId('detail').hidden = false;
    const requestedPhoto = params.get('look') ? `look:${params.get('look')}`
      : params.has('original') ? person.canonical_still : data.default_photo;
    document.dispatchEvent(new CustomEvent('character-selected', {detail: {
      ...person, defaultPhoto: data.default_photo, requestedPhoto,
    }}));
  } catch (error) {
    notice.textContent = error.message;
  }
});
