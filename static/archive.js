(() => {
  const watch = $('#watchLibrary');
  const status = $('#archiveStatus');
  const controls = ['chooseFolder', 'transferLibrary', 'rescanLibrary', 'watchLibrary'].map(id => document.getElementById(id));
  let state = {}, working = false, timer, pending = false;

  function render() {
    const { output_folder: path, folder_available: available } = desktopPreferences;
    $('#archiveName').textContent = path?.split('/').pop() || t('Choose Folder…');
    $('#archiveDetails').textContent = state.count == null ? '' :
      t('{count} lessons · {size}', { count: state.count, size: state.size >= 1073741824 ?
        (state.size / 1073741824).toLocaleString(interfaceLocale(), { maximumFractionDigits: 2 }) + ' GB' :
        state.size ? formatBytes(state.size) : '0 KB' });
    controls.forEach(button => { button.disabled = working || (!path && button !== $('#chooseFolder')); });
    $('#transferLibrary').disabled ||= !available;
    const progress = $('#archiveProgress');
    progress.hidden = !working;
    if (state.total) {
      progress.max = state.total;
      progress.value = state.done;
    } else progress.removeAttribute('value');
    const warning = state.error || (path && !available ? 'Library unavailable. Reconnect the drive or choose another folder.' : '');
    const problems = state.issues?.length;
    $('#tab-archive').classList.toggle('archive-alert', Boolean(problems || warning));
    status.dataset.state = working || !path ? '' : warning || problems ? 'warning' : 'ok';
    status.textContent = working ? t(state.action === 'transfer' ? 'Copying and verifying…' : 'Checking lessons…') +
      (state.total ? '  ' + state.done + ' / ' + state.total : '') :
      warning ? interfaceError(warning) : problems ? t('Some lessons need attention') :
      t(!path ? 'Choose Folder…' : state.checked ? 'Library up to date' : 'Ready to check');
    $('#archiveChecked').textContent = state.checked ? t('Last check · {date}', {
      date: new Date(state.checked * 1000).toLocaleString(interfaceLocale(), { dateStyle: 'short', timeStyle: 'short' }),
    }) : '';
    $('#archiveWarnings').replaceChildren(...(state.issues || []).map(issue => {
      const row = document.createElement('div'), label = document.createElement('div');
      row.className = 'pref-row';
      const name = document.createElement('strong'), detail = document.createElement('small');
      name.textContent = issue.title;
      detail.textContent = interfaceError(issue.reason);
      label.append(name, detail);
      row.append(label);
      if (issue.id && (issue.reason.startsWith('This title') || issue.reason.startsWith('Use 1–120'))) {
        row.append(actionButton('Rename', async () => {
          desktopDialog.close();
          historySelectionId = issue.id;
          openLectureHistory();
          await selectLecture(issue.id);
          $('#renameLecture').click();
        }));
      } else if (issue.id && issue.reason.startsWith('The text in Finder')) {
        detail.textContent = t('Finder has a different text. You can save the History version and keep the external text as a separate TXT.');
        row.append(actionButton('Keep both texts', () => sync('keep', { id: issue.id })));
      }
      return row;
    }));
  }

  function actionButton(title, handler) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'settings-button';
    button.disabled = working;
    button.textContent = t(title);
    button.onclick = () => settingsAction(button, handler);
    return button;
  }

  async function observe() {
    const path = watch.checked ? desktopPreferences.output_folder : null;
    if (await desktopCall('watchArchive', path) === false) {
      state.error = 'Automatic checks are unavailable. Use Check now.';
      render();
    }
  }

  async function sync(action, values = {}, background = false) {
    if (working || recordingActionPending || captureState.recording || captureState.savedTranscription) {
      if (background) { pending = true; return; }
      throw Error('Wait for recording, transcription or library synchronization to finish.');
    }
    const before = desktopPreferences.output_folder;
    working = true;
    renderRecordingControls();
    pending = false;
    state = { ...state, action, total: 0 };
    render();
    try {
      state = await requestJson('/api/archive', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action, ...values }),
      });
      while (state.running) {
        render();
        await new Promise(resolve => setTimeout(resolve, 220));
        state = await requestJson('/api/archive');
      }
      desktopPreferences = state.settings;
      if (before !== desktopPreferences.output_folder) {
        settingsRevision++;
        historySelectionId = workspaceLectureId = null;
        clearLectureSelection();
      }
      renderDesktopSettings();
      await observe();
      await loadLectureHistory();
      if (lectureDetail && historyEntries.find(e => e.id === selectedLectureId)?.title !== lectureDetail.title) {
        lectureDetail = { ...lectureDetail, title: historyEntries.find(e => e.id === selectedLectureId)?.title || lectureDetail.title };
        renderLecture();
      }
      if (state.error && !background) throw Error(state.error);
    } catch (error) {
      if (!background) throw error;
      if (error.status === 409) pending = true;
      else state.error = error.message;
    } finally {
      working = false;
      renderRecordingControls();
      render();
      if (pending) schedule();
    }
  }

  function schedule() {
    clearTimeout(timer);
    if (watch.checked && desktopPreferences.output_folder) {
      timer = setTimeout(() => sync('scan', {}, true), 1600);
    }
  }
  window.archiveUI = { render, open: path => sync('open', { path }), busy: () => working };
  for (const [id, action] of [['chooseFolder', 'open'], ['transferLibrary', 'transfer']]) {
    const button = document.getElementById(id);
    button.onclick = () => settingsAction(button, async () => {
      const path = await desktopCall('chooseFolder', desktopPreferences.output_folder);
      if (path) await sync(action, { path });
    });
  }
  $('#rescanLibrary').onclick = () => settingsAction($('#rescanLibrary'), () => sync('scan'));
  watch.onchange = async () => {
    try {
      await requestJson('/api/archive', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ automatic: watch.checked }) });
    } catch (error) {
      watch.checked = !watch.checked;
      showInterfaceMessage(desktopError, error.message);
      return;
    }
    clearTimeout(timer);
    observe().catch(() => {});
    if (watch.checked) schedule();
  };
  window.addEventListener('transcribo:archive-change', schedule);
  window.addEventListener('transcribo:interface-language', render);
  window.addEventListener('transcribo:recording', () => {
    if (pending && !captureState.recording) schedule();
  });
  window.addEventListener('focus', () => {
    if (desktopPreferences.output_folder && !desktopPreferences.folder_available) schedule();
  });

  function validateInput(input, error, merge) {
    let delay, request = 0;
    function update(message, invalid) {
      showInterfaceMessage(error, message);
      input.dataset.invalid = String(invalid);
      input.setAttribute('aria-invalid', String(Boolean(message)));
      if (merge) updateQueueButton();
      else $('#saveLectureTitle').disabled = invalid;
    }
    function check() {
      const current = ++request;
      clearTimeout(delay);
      if (merge && !mergeFiles.checked) return update('', false);
      const title = input.value.trim();
      update('', true);
      if (!title) return update('Enter a title between 1 and 120 characters.', true);
      delay = setTimeout(async () => {
        try {
          await requestJson('/api/archive/title', { method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ title, id: merge ? null : editingLectureId }) });
          if (current === request) update('', false);
        } catch (err) {
          if (current === request) update(err.message, true);
        }
      }, 160);
    }
    input.addEventListener('input', check);
    if (merge) mergeFiles.addEventListener('change', check);
  }
  validateInput($('#lectureTitleInput'), $('#lectureTitleError'), false);
  validateInput($('#mergeName'), $('#mergeNameError'), true);
  render();
  observe().catch(() => {});
  if (desktopPreferences.output_folder && watch.checked) sync('scan', {}, true);
})();
