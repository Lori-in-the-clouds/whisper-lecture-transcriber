const modelManager = $('#modelManager');
const welcomeDialog = $('#welcomeDialog');
const modelRows = [...modelManager.querySelectorAll('[data-model]')];
const finishModels = $('#finishModelSetup');
let adoptReadyModels = false;
const initialReady = new Set();
let setupInProgress = false;
let whisperModelState = {};
let nativeModelState = {};
let nemotronDownloadFailed = false;
let modelDownloadRunning = false;
let readyModelSignature = null;
let microphonePermission = '';
let whisperModelRequest = 0;
let whisperStatusTimer;

function modelAvailability(model) {
  if (model !== 'Nemotron') return whisperModelState[model] || 'unknown';
  if (nativeModelState.modelReady) return 'ready';
  if (Number.isInteger(nativeModelState.downloadProgress)) return 'downloading';
  if (nemotronDownloadFailed) return 'failed';
  return typeof nativeModelState.modelReady === 'boolean' ? 'missing' : 'unknown';
}

function modelEnabled(model) {
  const enabled = desktopPreferences.enabled_models;
  return desktopPreferences.setup_complete && (!Array.isArray(enabled) || enabled.includes(model));
}

function renderModelManager() {
  const ready = [];
  for (const row of modelRows) {
    const { model, modelLabel } = row.dataset;
    const state = modelAvailability(model);
    const checkbox = row.querySelector('input');
    let message = {
      unknown: 'Checking…', ready: 'Already on this Mac', downloading: 'Downloading…',
      failed: 'Download failed', missing: 'Available to download',
    }[state];
    if (model === 'Nemotron' && state === 'downloading') {
      message = t('Downloading · {percent}%', { percent: nativeModelState.downloadProgress });
    } else {
      message = t(message);
    }
    const status = row.querySelector('.model-manager-status');
    if (status.textContent !== message) status.textContent = message;
    if (state === 'ready') {
      if (modelEnabled(model)) ready.push([model, modelLabel]);
      if (modelManager.open && adoptReadyModels && !initialReady.has(model)) {
        checkbox.checked = true;
        initialReady.add(model);
      }
    }
    row.dataset.status = state;
    checkbox.disabled = modelDownloadRunning || ['unknown', 'downloading'].includes(state);
  }
  const selected = modelRows.filter((row) => row.querySelector('input').checked);
  finishModels.disabled = modelDownloadRunning || selected.some((row) => row.querySelector('input').disabled);
  finishModels.textContent = t(modelDownloadRunning ? 'Downloading…' :
    selected.length ? 'Use selected models' : 'Continue without models');
  $('#cancelModelSetup').disabled = modelDownloadRunning;
  const signature = ready.map(([model]) => model).join(',');
  if (signature !== readyModelSignature) {
    readyModelSignature = signature;
    for (const id of ['model', 'lectureModel']) {
      const select = $(`#${id}`);
      const previous = select.value;
      const options = ready.map(([model, label]) => {
        const option = new Option(t(label), model);
        option.dataset.i18n = label;
        return option;
      });
      if (!options.length && id === 'model') {
        const option = new Option(t('No models downloaded'), '');
        option.dataset.i18n = 'No models downloaded';
        options.push(option);
      }
      select.replaceChildren(...options);
      if (ready.some(([model]) => model === previous)) select.value = previous;
      select.disabled = !ready.length;
    }
    $('#batchManageModels').classList.toggle('is-hidden', Boolean(ready.length));
    syncComputeDevice();
    updateQueueButton();
    window.dispatchEvent(new Event('transcribo:models'));
  }
}

function receiveNativeModel(state) {
  if (nativeModelState.revision > state.revision) return;
  const changed = nativeModelState.modelReady !== state.modelReady ||
    nativeModelState.downloadProgress !== state.downloadProgress;
  nativeModelState = state;
  if (changed) renderModelManager();
}

async function refreshWhisperModels(options) {
  clearTimeout(whisperStatusTimer);
  const request = ++whisperModelRequest;
  const state = await requestJson('/api/desktop/models', options);
  if (request !== whisperModelRequest) return;
  whisperModelState = state;
  renderModelManager();
  watchWhisperDownloads();
}

function watchWhisperDownloads() {
  clearTimeout(whisperStatusTimer);
  if (!modelDownloadRunning && Object.values(whisperModelState).includes('downloading')) {
    whisperStatusTimer = setTimeout(() => {
      refreshWhisperModels().catch(watchWhisperDownloads);
    }, 1200);
  }
}

function showModelManager() {
  if (!modelManager.open) {
    initialReady.clear();
    adoptReadyModels = desktopPreferences.setup_complete && !Array.isArray(desktopPreferences.enabled_models);
    for (const row of modelRows) {
      row.querySelector('input').checked = desktopPreferences.enabled_models?.includes(row.dataset.model) || false;
    }
    showInterfaceMessage($('#modelManagerError'), '');
    modelManager.showModal();
    renderModelManager();
  }
  if (!modelDownloadRunning) {
    refreshWhisperModels().catch((error) => showInterfaceMessage($('#modelManagerError'), error.message));
  }
  desktopCall('recordingState').then(receiveNativeModel).catch((error) => {
    showInterfaceMessage($('#modelManagerError'), error.message);
  });
}

finishModels.onclick = async () => {
  if (modelDownloadRunning) return;
  const selected = modelRows.filter((row) => row.querySelector('input').checked).map((row) => row.dataset.model);
  adoptReadyModels = false;
  modelDownloadRunning = true;
  clearTimeout(whisperStatusTimer);
  showInterfaceMessage($('#modelManagerError'), '');
  renderModelManager();
  try {
    for (const model of selected) {
      if (modelAvailability(model) === 'ready') continue;
      if (model === 'Nemotron') {
        nemotronDownloadFailed = false;
        try {
          receiveNativeModel(await desktopCall('downloadNemotron'));
        } catch (error) {
          nemotronDownloadFailed = true;
          throw error;
        }
      } else {
        await refreshWhisperModels({
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ model }),
        });
        while (modelAvailability(model) === 'downloading') {
          await new Promise((resolve) => setTimeout(resolve, 900));
          await refreshWhisperModels();
        }
      }
      if (modelAvailability(model) !== 'ready') throw new Error('Could not download every selected model. Try again.');
    }
    await saveDesktopSettings({ enabled_models: selected, ...(setupInProgress ? { setup_complete: true } : {}) });
    setupInProgress = false;
    modelManager.close();
  } catch (error) {
    showInterfaceMessage($('#modelManagerError'), error.message);
  } finally {
    modelDownloadRunning = false;
    renderModelManager();
    watchWhisperDownloads();
  }
};

function renderMicrophonePermission() {
  const request = $('#requestMicrophone');
  request.classList.toggle('is-hidden', ['granted', 'denied'].includes(microphonePermission));
  $('#microphoneStatus').textContent = t({
    granted: 'Microphone access granted.',
    denied: 'Microphone access is off. You can enable it later in System Settings.',
  }[microphonePermission]);
}

$('#requestMicrophone').onclick = async () => {
  const control = $('#requestMicrophone');
  control.disabled = true;
  $('#chooseSetupModels').disabled = true;
  try {
    microphonePermission = await desktopCall('requestMicrophone');
    renderMicrophonePermission();
  } catch (error) {
    showInterfaceMessage($('#microphoneStatus'), error.message);
  } finally {
    control.disabled = false;
    $('#chooseSetupModels').disabled = !desktopPreferences.folder_available;
  }
};
$('#chooseSetupModels').onclick = () => {
  welcomeDialog.close();
  showModelManager();
};
function openSetup() {
  setupInProgress = true;
  $('#cancelWelcomeSetup').classList.toggle('is-hidden', !desktopPreferences.setup_complete);
  renderDesktopSettings();
  welcomeDialog.showModal();
  desktopCall('microphonePermission').then((permission) => {
    if (!microphonePermission) microphonePermission = permission;
    renderMicrophonePermission();
  }).catch((error) => showInterfaceMessage($('#setupFolderError'), error.message));
}

function closeWelcome() {
  setupInProgress = false;
  welcomeDialog.close();
}

$('#reopenSetup').onclick = () => {
  desktopDialog.close();
  openSetup();
};
$('#cancelWelcomeSetup').onclick = closeWelcome;
welcomeDialog.addEventListener('cancel', (event) => {
  event.preventDefault();
  if (desktopPreferences.setup_complete) closeWelcome();
});
function cancelModelSetup() {
  modelManager.close();
  if (setupInProgress) openSetup();
}
$('#cancelModelSetup').onclick = cancelModelSetup;
modelManager.addEventListener('cancel', (event) => {
  event.preventDefault();
  if (!modelDownloadRunning) cancelModelSetup();
});
for (const id of ['settingsManageModels', 'batchManageModels', 'historyManageModels']) {
  $(`#${id}`).onclick = showModelManager;
}
modelManager.addEventListener('change', renderModelManager);
window.addEventListener('transcribo:recording', ({ detail }) => receiveNativeModel(detail));
window.addEventListener('transcribo:interface-language', () => {
  renderModelManager();
  renderMicrophonePermission();
});
renderModelManager();
refreshWhisperModels().catch(() => {});
desktopCall('recordingState').then(receiveNativeModel).catch(() => {});
if (!desktopPreferences.setup_complete) {
  openSetup();
} else if (!desktopPreferences.folder_available) {
  desktopDialog.showModal();
}
