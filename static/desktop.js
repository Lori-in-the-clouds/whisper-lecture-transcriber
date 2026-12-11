const desktopDialog = $('#desktopSettings');
const desktopError = $('#settingsError');
const systemAppearance = matchMedia('(prefers-color-scheme: dark)');
let desktopPreferences = JSON.parse($('#desktopPreferences').textContent);
const settingsTabs = [...desktopDialog.querySelectorAll('[role=tab]')];
let settingsRevision = 0;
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
  for (const option of desktopDialog.querySelectorAll('input[name=theme]')) option.checked = option.value === theme;
  const activeTab = settingsTabs.find(tab => tab.getAttribute('aria-selected') === 'true');
  $('#settingsPageTitle').textContent = desktopDialog.classList.contains('setup-step') ? t('Choose models') : activeTab.textContent.trim();
  const folderDescription = path
    ? 'The saved folder is unavailable. Choose a folder to save new transcripts.'
    : 'The app creates a folder named {name} in the location you choose.';
  $('#outputFolderPath').textContent = available ? path : t(folderDescription, { name: desktopStorage.archiveName });
  $('#setupFolderPath').textContent = $('#outputFolderPath').textContent;
  $('#chooseSetupModels').disabled = !available;
  $('#historyStoragePath').textContent = desktopStorage.history;
  $('#historyStorage').classList.toggle('is-hidden', !desktopStorage.history);
  $('#chooseFolder').textContent = t(available ? 'Change Folder…' : 'Choose Folder…');
  $('#showFolder').classList.toggle('is-hidden', !available);
  if (refreshQueueLanguage) {
    languageSelect.value = language;
    updateFileLanguageDefaults();
  }
  applyDesktopAppearance();
}

function selectSettingsTab(tab) {
  for (const item of settingsTabs) {
    item.setAttribute('aria-selected', String(item === tab));
    item.tabIndex = item === tab ? 0 : -1;
    document.getElementById(item.getAttribute('aria-controls')).hidden = item !== tab;
  }
  showInterfaceMessage(desktopError, '');
  $('#settingsPageTitle').textContent = setupInProgress ? t('Choose models') : tab.textContent.trim();
  desktopDialog.querySelector('.settings-content').scrollTop = 0;
  if (tab.dataset.page === 'advanced') prepareModelManager();
  if (tab.dataset.page === 'about') refreshUpdateState();
}

for (const [index, tab] of settingsTabs.entries()) {
  tab.onclick = () => selectSettingsTab(tab);
  tab.onkeydown = event => {
    const next = {
      ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: settingsTabs.length - 1,
    }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    const target = settingsTabs[(next + settingsTabs.length) % settingsTabs.length];
    target.focus();
    target.click();
  };
}

async function showDesktopSettings(page = 'general') {
  if (welcomeDialog.open || modelDownloadRunning || (setupInProgress && desktopDialog.open)) return;
  if (!desktopDialog.open) {
    desktopDialog.classList.toggle('setup-step', setupInProgress);
    desktopDialog.setAttribute('aria-labelledby', setupInProgress ? 'settingsPageTitle' : 'desktopSettingsHeading');
    delete desktopDialog.dataset.modelsPrepared;
  }
  const tab = settingsTabs.find(item => item.dataset.page === page);
  selectSettingsTab(tab);
  if (!desktopDialog.open) desktopDialog.showModal();
  if (!setupInProgress) tab.focus({ preventScroll: true });
  const revision = ++settingsRevision;
  try {
    const current = await requestJson('/api/desktop/settings');
    if (revision !== settingsRevision) return;
    desktopPreferences = current;
    renderDesktopSettings();
  } catch (error) {
    if (revision === settingsRevision) showInterfaceMessage(desktopError, error.message);
  }
}

async function saveDesktopSettings(changes) {
  settingsRevision++;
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
  const focused = document.activeElement;
  const restoreFocus = control.contains(focused) && focused.matches(':focus-visible');
  control.disabled = true;
  showInterfaceMessage(errorElement, '');
  return Promise.resolve().then(action).catch((error) => {
    showInterfaceMessage(errorElement, error.message || String(error));
    renderDesktopSettings();
  }).finally(() => {
    control.disabled = false;
    if (restoreFocus && document.activeElement === document.body) focused.focus({ preventScroll: true });
  });
}

for (const [id, name] of [['settingsInterfaceLanguage', 'interface_language'], ['settingsLanguage', 'language']]) {
  const control = $(`#${id}`);
  control.onchange = () => settingsAction(control, () => saveDesktopSettings({ [name]: control.value }));
}
$('#settingsTheme').onchange = event => {
  const theme = event.target.value;
  settingsAction($('#settingsTheme'), () => saveDesktopSettings({ theme }));
};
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
$('#settingsButton').onclick = () => showDesktopSettings();
$('#closeSettings').onclick = () => desktopDialog.close();
const guideDialog = $('#guideDialog');
$('#showGuide').onclick = () => guideDialog.showModal();
guideDialog.addEventListener('click', (event) => {
  if (event.target === guideDialog) guideDialog.close();
});
window.addEventListener('transcribo:folder-unavailable', () => showDesktopSettings('archive'));
systemAppearance.addEventListener('change', applyDesktopAppearance);
renderDesktopSettings();
desktopCall('storageInfo').then((storage) => {
  if (typeof storage?.archiveName !== 'string' || typeof storage.history !== 'string') return;
  desktopStorage = storage;
  renderDesktopSettings();
}).catch(() => {});
desktopCall('appearance', desktopPreferences.theme).catch(() => {});
