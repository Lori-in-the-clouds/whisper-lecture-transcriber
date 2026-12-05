const modelManager = $('#modelManager');
const welcomeDialog = $('#welcomeDialog');
const modelRows = [...modelManager.querySelectorAll('[data-model]')];
const downloadModels = $('#downloadSelectedModels');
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

function renderModelManager() {
  const ready = [];
  for (const row of modelRows) {
    const { model, modelLabel } = row.dataset;
    const state = modelAvailability(model);
    const checkbox = row.querySelector('input');
    let message = {
      unknown: 'Checking…', ready: 'Downloaded', downloading: 'Downloading…',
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
      ready.push([model, modelLabel]);
      checkbox.checked = false;
    }
    row.dataset.status = state;
    checkbox.disabled = modelDownloadRunning || !['missing', 'failed'].includes(state);
  }
  downloadModels.disabled = modelDownloadRunning || !modelRows.some((row) => row.querySelector('input:checked:not(:disabled)'));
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
  if (!modelManager.open) modelManager.showModal();
  if (!modelDownloadRunning) {
    refreshWhisperModels().catch((error) => showInterfaceMessage($('#modelManagerError'), error.message));
  }
  desktopCall('recordingState').then(receiveNativeModel).catch((error) => {
    showInterfaceMessage($('#modelManagerError'), error.message);
  });
}

downloadModels.onclick = async () => {
  const selected = modelRows.filter((row) => row.querySelector('input:checked:not(:disabled)'));
  if (!selected.length || modelDownloadRunning) return;
  modelDownloadRunning = true;
  clearTimeout(whisperStatusTimer);
  showInterfaceMessage($('#modelManagerError'), '');
  renderModelManager();
  try {
    for (const row of selected) {
      const model = row.dataset.model;
      try {
        if (model === 'Nemotron') {
          nemotronDownloadFailed = false;
          receiveNativeModel(await desktopCall('downloadNemotron'));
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
      } catch (error) {
        if (model === 'Nemotron') nemotronDownloadFailed = true;
        showInterfaceMessage($('#modelManagerError'), error.message);
        renderModelManager();
      }
    }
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
    $('#chooseSetupModels').disabled = false;
  }
};
$('#chooseSetupModels').onclick = () => {
  welcomeDialog.close();
  showModelManager();
};
welcomeDialog.addEventListener('cancel', (event) => event.preventDefault());
modelManager.addEventListener('cancel', (event) => {
  if (!desktopPreferences.setup_complete) event.preventDefault();
});
$('#finishModelSetup').onclick = async () => {
  const button = $('#finishModelSetup');
  button.disabled = true;
  try {
    const firstRun = !desktopPreferences.setup_complete;
    if (firstRun) await saveDesktopSettings({ setup_complete: true });
    modelManager.close();
    if (firstRun && !desktopPreferences.folder_available) showDesktopSettings();
  } catch (error) {
    showInterfaceMessage($('#modelManagerError'), error.message);
  } finally {
    button.disabled = false;
  }
};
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
  welcomeDialog.showModal();
  desktopCall('microphonePermission').then((permission) => {
    if (!microphonePermission) microphonePermission = permission;
    renderMicrophonePermission();
  }).catch((error) => showInterfaceMessage($('#microphoneStatus'), error.message));
} else if (!desktopPreferences.folder_available) {
  desktopDialog.showModal();
}
