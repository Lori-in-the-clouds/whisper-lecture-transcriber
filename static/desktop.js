const desktopDialog = $('#desktopSettings');
const desktopError = $('#settingsError');
const systemAppearance = matchMedia('(prefers-color-scheme: dark)');
let desktopPreferences = JSON.parse($('#desktopPreferences').textContent);
let desktopVersion = '';
let desktopStorage = { archiveName: 'Transcribo', history: '' };

function desktopCall(action, value) {
  return window.webkit.messageHandlers.transcribo.postMessage({ action, value: value ?? null });
}

function applyDesktopAppearance() {
  const { theme } = desktopPreferences;
  document.documentElement.dataset.appearance = theme === 'system'
    ? (systemAppearance.matches ? 'dark' : 'light')
    : theme;
}

function renderDesktopSettings({ refreshQueueLanguage = false } = {}) {
  const { language, theme, output_folder: path, folder_available: available } = desktopPreferences;
  $('#settingsLanguage').value = language;
  $('#settingsInterfaceLanguage').value = desktopPreferences.interface_language || 'en';
  $('#settingsTheme').value = theme;
  const folderDescription = path
    ? 'The saved folder is unavailable. Choose a folder to save new transcripts.'
    : 'The app creates a folder named {name} in the location you choose.';
  $('#outputFolderPath').textContent = available ? path : t(folderDescription, { name: desktopStorage.archiveName });
  $('#setupFolderPath').textContent = $('#outputFolderPath').textContent;
  $('#chooseSetupModels').disabled = !available;
  $('#historyStoragePath').textContent = desktopStorage.history;
  $('#historyStorage').classList.toggle('is-hidden', !desktopStorage.history);
  $('#chooseFolder').textContent = t(available ? 'Change Folder…' : 'Choose Folder…');
  $('#desktopVersion').textContent = desktopVersion ? t('Version {version}', { version: desktopVersion }) : '';
  $('#showFolder').classList.toggle('is-hidden', !available);
  $('#useDocumentsFolder').classList.toggle('is-hidden', available);
  if (refreshQueueLanguage) {
    languageSelect.value = language;
    updateFileLanguageDefaults();
  }
  applyDesktopAppearance();
}

async function showDesktopSettings() {
  if (!desktopDialog.open) desktopDialog.showModal();
  try {
    desktopPreferences = await requestJson('/api/desktop/settings');
    renderDesktopSettings();
  } catch (error) {
    showInterfaceMessage(desktopError, error.message);
  }
}

async function saveDesktopSettings(changes) {
  desktopPreferences = await requestJson('/api/desktop/settings', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(changes),
  });
  if ('interface_language' in changes) {
    applyInterfaceLanguage(desktopPreferences.interface_language);
    await desktopCall('interfaceLanguage', desktopPreferences.interface_language);
  }
  renderDesktopSettings({ refreshQueueLanguage: 'language' in changes });
  if ('theme' in changes) await desktopCall('appearance', desktopPreferences.theme);
}

function settingsAction(control, action, errorElement = desktopError) {
  control.disabled = true;
  showInterfaceMessage(errorElement, '');
  return Promise.resolve().then(action).catch((error) => {
    showInterfaceMessage(errorElement, error.message || String(error));
    renderDesktopSettings();
  }).finally(() => { control.disabled = false; });
}

for (const [id, name] of [['settingsInterfaceLanguage', 'interface_language'], ['settingsLanguage', 'language'], ['settingsTheme', 'theme']]) {
  const control = $(`#${id}`);
  control.onchange = () => settingsAction(control, () => saveDesktopSettings({ [name]: control.value }));
}
for (const [id, action, errorElement] of [
  ['chooseFolder', 'chooseFolder'], ['useDocumentsFolder', 'useDocumentsFolder'],
  ['chooseSetupFolder', 'chooseFolder', $('#setupFolderError')],
  ['useSetupDocumentsFolder', 'useDocumentsFolder', $('#setupFolderError')],
]) {
  const button = $(`#${id}`);
  button.onclick = () => settingsAction(button, async () => {
    const path = await desktopCall(action, desktopPreferences.output_folder);
    if (path) {
      await saveDesktopSettings({ output_folder: path });
      showInterfaceMessage($('#formError'), '');
    }
  }, errorElement);
}
$('#showFolder').onclick = () => settingsAction($('#showFolder'), () => desktopCall('showFolder', desktopPreferences.output_folder));
$('#showHistoryStorage').onclick = () => settingsAction($('#showHistoryStorage'), () => desktopCall('showFolder', desktopStorage.history));
$('#checkForUpdates').onclick = () => settingsAction($('#checkForUpdates'), () => desktopCall('checkForUpdates'));
$('#settingsButton').onclick = showDesktopSettings;
const guideDialog = $('#guideDialog');
$('#showGuide').onclick = () => guideDialog.showModal();
guideDialog.addEventListener('click', (event) => {
  if (event.target === guideDialog) guideDialog.close();
});
window.addEventListener('transcribo:folder-unavailable', showDesktopSettings);
systemAppearance.addEventListener('change', applyDesktopAppearance);
renderDesktopSettings();
desktopCall('version').then((version) => {
  desktopVersion = version;
  $('#desktopVersion').textContent = t('Version {version}', { version });
}).catch(() => {});
desktopCall('storageInfo').then((storage) => {
  if (typeof storage?.archiveName !== 'string' || typeof storage.history !== 'string') return;
  desktopStorage = storage;
  renderDesktopSettings();
}).catch(() => {});
desktopCall('appearance', desktopPreferences.theme).catch(() => {});
