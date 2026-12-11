const automaticUpdates = $('#automaticUpdates');
const releaseNotesSwitch = $('#showReleaseNotes');
const updateButton = $('#checkForUpdates');
const updateStatus = $('#updateStatus');
const releaseHighlights = $('#releaseHighlights');
let updateState;
let updateRecording = false;

function renderUpdates() {
  const state = updateState;
  const status = updateRecording ? 'recording' : state?.status || 'unavailable';
  const labels = {
    idle: 'Ready to check for updates.',
    recording: 'You can check after recording.',
    checking: 'Checking for updates…',
    available: 'Version {version} is available.',
    current: 'You’re up to date.',
    incompatible: 'The latest version isn’t compatible with this Mac.',
    empty: 'No releases published on this channel yet.',
    unavailable: 'Couldn’t check for updates. Try again later.',
  };
  updateStatus.dataset.status = status;
  updateStatus.textContent = t(labels[status], { version: state?.availableVersion });
  updateButton.textContent = t(status === 'available' ? 'Review update…' : status === 'unavailable' ? 'Try again' : 'Check now');
  updateButton.disabled = updateRecording || !!state?.busy || status === 'checking';
  automaticUpdates.disabled = releaseNotesSwitch.disabled = !state;
  if (!state) return;
  automaticUpdates.checked = state.automatic;
  releaseNotesSwitch.checked = state.highlights;
  $('#desktopVersion').textContent = t('Version {version}', { version: state.version });
  $('.beta-label').hidden = state.channel !== 'beta';
  $('#updateChannel').textContent = state.channel === 'beta' ? 'Beta' : t('Stable');
  $('#lastCheck').textContent = state.lastCheck ? t('Last checked {date}', {
    date: new Intl.DateTimeFormat(interfaceLocale(), { dateStyle: 'medium', timeStyle: 'short' }).format(state.lastCheck),
  }) : t('No checks yet');
}

async function refreshUpdateState(action = 'updateState', value) {
  showInterfaceMessage(desktopError, '');
  try {
    updateState = await desktopCall(action, value);
    updateRecording = Boolean(updateState.recording);
  } catch {
    updateState = undefined;
    if (action !== 'updateState') showInterfaceMessage(desktopError, 'Could not contact the updater.');
  }
  renderUpdates();
}

function expandHighlights(expanded) {
  releaseHighlights.hidden = !expanded;
  $('#toggleHighlights').setAttribute('aria-expanded', String(expanded));
  if (expanded) releaseHighlights.scrollIntoView({ block: 'nearest' });
}

for (const [control, action] of [[automaticUpdates, 'setAutomaticUpdates'], [releaseNotesSwitch, 'setReleaseNotes']]) {
  control.onchange = () => {
    control.disabled = true;
    refreshUpdateState(action, control.checked ? 'on' : 'off');
  };
}
updateButton.onclick = () => {
  updateButton.disabled = true;
  refreshUpdateState(updateState?.status === 'available' ? 'reviewUpdate' : 'checkForUpdates');
};
$('#viewGitHub').onclick = event => settingsAction(event.currentTarget, () => desktopCall('openGitHub'));
$('#toggleHighlights').onclick = () => expandHighlights(releaseHighlights.hidden);
desktopDialog.addEventListener('close', () => expandHighlights(false));
window.addEventListener('transcribo:updates', ({ detail }) => {
  updateState = detail;
  updateRecording = Boolean(detail.recording);
  renderUpdates();
});
window.addEventListener('transcribo:interface-language', renderUpdates);
window.addEventListener('transcribo:recording', ({ detail }) => {
  if (updateRecording === Boolean(detail.recording)) return;
  updateRecording = Boolean(detail.recording);
  renderUpdates();
});

desktopCall('showReleaseNotesOnLaunch', desktopPreferences.setup_complete ? 'configured' : 'new').then(show => {
  if (show !== true || document.querySelector('dialog[open]') || updateRecording) return;
  showDesktopSettings('about');
  expandHighlights(true);
}).catch(() => {});
