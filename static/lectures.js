const lecturePanel = $('#lecturePanel');
const lectureHistory = $('#lectureHistory');
const historyDialog = $('#lectureHistoryDialog');
const historySidebarToggle = $('#toggleLectureHistorySidebar');
const titleDialog = $('#lectureTitleDialog');
const trashDialog = $('#trashLectureDialog');
const modelToggle = $('#recordingLive');
let liveRequested = modelToggle.checked;
const recordingLanguage = $('#recordingLanguage');
let captureState = { modelReady: false, preparing: false };
let captureTime = performance.now();
let recordingActionPending = false;
let historyEntries = [];
let historySelectionId = null;
let workspaceLectureId = null;
let selectedLectureId = null;
let lectureDetail = null;
let centralSpeakerLectureId = null;
let reprocessJobs = new Map();
const pendingHistoryTranscriptions = new Set();
const lectureModel = $('#lectureModel');
const transcriptSettings = $('#lectureModelControls');
const lectureArticle = $('#lectureTranscript');
const lectureDownload = $('#downloadLectureText');
const lectureDownloadMenu = $('#lectureDownloadMenu');
const finderButton = $('#lectureFinder');
const lecturePlayback = new MediaPlayback($('#lecturePlayback'), lectureArticle, () => {
  historySettingsOpen = false;
  renderLecture();
});
const modelNames = {
  'Whisper Large': 'Whisper Large (Accurate)',
  'Whisper Turbo': 'Whisper Turbo (Fast)',
  Nemotron: 'Nemotron (Real-time)',
};
let queueSignature = '';
let historyRequest = 0;
let detailRequest = 0;
let editingLectureId = null;
let trashLectureId = null;
let lectureNotice = '';
let recordingTimer = null;
let historySettingsOpen = false;
let historySettingsKey = '';

function isReprocessing(job) {
  return job && !['completed', 'failed', 'cancelled'].includes(job.status);
}

function historyJobStatus(job) {
  if (job.status === 'transcribing' && !job.transcription_progress) return t('Preparing the model and media…');
  return statusText(job);
}

function lectureUrl(id) {
  return `/api/library/${encodeURIComponent(id)}`;
}

function lectureDuration(seconds) {
  const total = Math.floor(seconds || 0);
  const minutes = Math.floor(total / 60);
  return `${minutes}:${String(total % 60).padStart(2, '0')}`;
}

function updateRecordingTimer() {
  const capture = captureState.recording;
  if (!capture) return;
  const elapsed = capture.status === 'recording' ? (performance.now() - captureTime) / 1000 : 0;
  $('#recordingTimer').textContent = lectureDuration(capture.duration + elapsed);
}

function renderHistory() {
  $('#lectureHistoryEmpty').classList.toggle('is-hidden', historyEntries.length > 0);
  const rows = new Map(Array.from(lectureHistory.children, (row) => [row.dataset.id, row]));
  for (const [index, entry] of historyEntries.entries()) {
    let row = rows.get(entry.id);
    if (!row) {
      row = document.createElement('li');
      row.dataset.id = entry.id;
      const button = document.createElement('button');
      button.type = 'button';
      button.append(document.createElement('strong'), document.createElement('small'));
      button.onclick = () => selectLecture(entry.id);
      row.append(button);
    }
    const button = row.firstElementChild;
    const date = new Date(entry.created_at * 1000).toLocaleString(interfaceLocale(), {
      dateStyle: 'medium', timeStyle: 'short',
    });
    const state = entry.status === 'interrupted' ? 'Interrupted'
      : entry.status === 'recording' ? 'Recording' : entry.status === 'paused' ? 'Paused'
        : entry.has_transcript ? 'Transcribed' : 'Audio saved';
    const job = reprocessJobs.get(entry.id);
    const activity = isReprocessing(job) ? historyJobStatus(job)
      : pendingHistoryTranscriptions.has(entry.id) ? t('Starting transcription…') : t(state);
    const metadata = [date, entry.duration === null ? '' : lectureDuration(entry.duration), activity].filter(Boolean).join(' · ');
    if (button.firstElementChild.textContent !== entry.title) button.firstElementChild.textContent = entry.title;
    if (button.lastElementChild.textContent !== metadata) button.lastElementChild.textContent = metadata;
    button.setAttribute('aria-pressed', String(entry.id === selectedLectureId));
    if (lectureHistory.children[index] !== row) lectureHistory.insertBefore(row, lectureHistory.children[index] || null);
    rows.delete(entry.id);
  }
  for (const row of rows.values()) row.remove();
}

async function loadLectureHistory() {
  const request = ++historyRequest;
  try {
    const { entries } = await requestJson('/api/library');
    if (request !== historyRequest) return;
    historyEntries = entries;
    window.lectureTools?.refreshHistorySearch();
    showInterfaceMessage($('#lectureHistoryEmpty'), 'No saved recordings yet.');
    if (historyDialog.open && !selectedLectureId && entries.length) {
      selectLecture(entries[0].id);
      return;
    }
    renderHistory();
    renderLecture();
  } catch (error) {
    if (request === historyRequest) showInterfaceMessage($('#lectureHistoryEmpty'), error.message);
  }
}

function clearLectureSelection() {
  closeLectureDownload();
  selectedLectureId = null;
  lectureDetail = null;
  centralSpeakerLectureId = null;
  lectureNotice = '';
  historySettingsOpen = false;
  lecturePlayback.setParts(null, []);
  renderHistory();
  renderLecture();
}

function showQueuePreview() {
  if (historyDialog.open) workspaceLectureId = null;
  else clearLectureSelection();
}

function openLectureHistory() {
  if (historyDialog.open) return;
  workspaceLectureId = selectedLectureId;
  queuePlayback?.player?.pause();
  $('#historyTranscriptPane').append(lecturePanel);
  historyDialog.showModal();
  const entry = historyEntries.find(({ id }) => id === historySelectionId) || historyEntries[0];
  if (entry) selectLecture(entry.id);
  else clearLectureSelection();
  if (historySidebarToggle) $('#closeLectureHistory').focus({ preventScroll: true });
  loadLectureHistory();
}

function closeLectureHistory() {
  if (window.lectureTools?.canLeave() === false) return;
  closeLectureDownload();
  historySelectionId = selectedLectureId;
  historyDialog.close();
  $('#queuePreview').after(lecturePanel);
  if (workspaceLectureId) selectLecture(workspaceLectureId);
  else clearLectureSelection();
  workspaceLectureId = null;
  $('#showLectureHistory').focus({ preventScroll: true });
}

async function selectLecture(id) {
  if (selectedLectureId !== id) {
    if (window.lectureTools?.canLeave() === false) return;
    closeLectureDownload();
    selectedLectureId = id;
    lectureDetail = null;
    lectureNotice = '';
    historySettingsOpen = false;
  }
  renderHistory();
  renderLecture();
  const request = ++detailRequest;
  try {
    const detail = await requestJson(lectureUrl(id));
    if (request !== detailRequest || selectedLectureId !== id) return;
    lectureDetail = detail;
    renderLecture();
  } catch (error) {
    if (request !== detailRequest || selectedLectureId !== id) return;
    lectureNotice = error.message;
    renderLecture();
  }
}

function renderLecture() {
  const selected = selectedLectureId;
  window.lectureTools?.select(selected);
  const active = captureState.recording?.id === selected ? captureState.recording : null;
  const summary = historyEntries.find((entry) => entry.id === selected);
  const entry = lectureDetail?.id === selected ? lectureDetail : summary;
  const inHistory = historyDialog.open;
  lecturePlayback.showPartSelect = !(historySidebarToggle && inHistory);
  lecturePanel.classList.toggle('is-hidden', !selected && !inHistory);
  $('#queuePreview').classList.toggle('is-hidden', Boolean(selected) && !inHistory);
  $('#closeLecture').classList.toggle('is-hidden', inHistory);
  $('#lectureKind').classList.toggle('is-hidden', inHistory);
  if (!selected) {
    lecturePlayback.setParts(null, []);
    window.lectureTools?.render(null, null, false);
    if (inHistory) {
      $('#lectureTitle').textContent = t('Transcript');
      $('#renameLecture').classList.add('is-hidden');
      $('#trashLecture').classList.add('is-hidden');
      $('#recordingControls').classList.add('is-hidden');
      $('#lectureFiles').classList.add('is-hidden');
      $('#lectureStatus').textContent = '';
      $('#lectureTranscript').classList.add('is-hidden');
      $('#lectureEmpty').classList.remove('is-hidden');
      $('#lectureEmpty').textContent = t('Select a recording to read its transcript.');
    }
    return;
  }

  $('#lectureKind').textContent = t(active ? 'RECORDING' : 'HISTORY');
  $('#lectureTitle').textContent = entry?.title || active?.title || t('Lecture');
  $('#renameLecture').classList.remove('is-hidden');
  $('#renameLecture').disabled = !entry && !active;
  $('#recordingControls').classList.toggle('is-hidden', !active);
  $('#lectureFiles').classList.toggle('is-hidden', Boolean(active) || !entry || !(entry.has_audio || entry.has_transcript));
  const paused = active?.status === 'paused';
  const stopping = active?.status === 'stopping';
  $('#recordingControls').classList.toggle('recording-paused', paused || stopping);
  $('#pauseRecording').textContent = t(paused ? 'Resume' : 'Pause');
  $('#pauseRecording').disabled = stopping || recordingActionPending;
  $('#stopRecording').disabled = stopping || recordingActionPending;
  $('#stopRecording').textContent = t(stopping ? 'Saving…' : 'Stop');
  updateRecordingTimer();

  const job = reprocessJobs.get(selected);
  const processing = isReprocessing(job);
  const pending = pendingHistoryTranscriptions.has(selected);
  const canTrash = inHistory && ['completed', 'interrupted'].includes(entry?.status) && !active;
  $('#trashLecture').classList.toggle('is-hidden', !canTrash);
  $('#trashLecture').disabled = processing || pending || captureState.savedTranscription?.id === selected;
  const detail = lectureDetail?.id === selected ? lectureDetail : null;
  const parts = detail?.parts || (detail?.transcript ? [{ text: detail.transcript, cues: [] }] : []);
  const media = entry?.media || (entry?.has_audio ? [{ part: 0, kind: 'audio' }] : []);
  const partCount = active ? 0 : Math.max(parts.length, ...media.map(({ part }) => part + 1), 0);
  lecturePlayback.setParts(active ? null : selected, Array.from({ length: partCount }, (_, index) => {
    const item = media.find(({ part }) => part === index);
    if (!item) return {};
    return { kind: item.kind, url: entry.media ? `${lectureUrl(selected)}/media/${index}` : `${lectureUrl(selected)}/audio` };
  }));
  const part = lecturePlayback.part;
  const source = lecturePlayback.parts[part];
  const canPlay = Boolean(source?.url);
  const attachment = $('#downloadLectureAudio');
  attachment.classList.toggle('is-hidden', !canPlay);
  if (canPlay) {
    attachment.href = `${source.url}?download=1`;
    attachment.textContent = t(source.kind === 'video' ? 'Download video' : 'Download audio');
    attachment.dataset.i18n = source.kind === 'video' ? 'Download video' : 'Download audio';
  }
  $('#relinkLectureMedia').classList.toggle('is-hidden', !detail || !parts[part] || canPlay || Boolean(active));
  renderHistoryTranscription(entry, detail?.parts?.[part], canPlay, job, processing, pending);
  const downloadId = !active && entry?.has_transcript ? selected : '';
  lectureDownload.classList.toggle('is-hidden', !downloadId);
  if (lectureDownload.dataset.entry !== downloadId) {
    closeLectureDownload();
    lectureDownload.dataset.entry = downloadId;
    lectureDownloadMenu.innerHTML = downloadId ? transcriptDownloadLinks(null, downloadId) : '';
  }
  const showFinder = Boolean(!active && (entry?.has_audio || entry?.has_transcript));
  finderButton.classList.toggle('is-hidden', !showFinder);
  const finderLabel = entry?.finder_available ? 'Show in Finder' : 'Organize in Finder…';
  finderButton.dataset.i18n = finderLabel;
  if (finderButton.textContent !== t(finderLabel)) finderButton.textContent = t(finderLabel);

  const text = active?.text || detail?.transcript || '';
  const article = lectureArticle;
  const nearBottom = article.scrollHeight - article.scrollTop - article.clientHeight < 48;
  if (!active && detail?.merged && parts.length) {
    const layout = `${selected}:${parts.length}`;
    if (article.dataset.layout !== layout) {
      article.dataset.layout = layout;
      lecturePlayback.displays.delete(article);
      article.replaceChildren(...parts.map(() => {
        const section = document.createElement('section');
        section.className = 'history-transcript-part';
        section.append(document.createElement('h2'), document.createElement('div'));
        return section;
      }));
    }
    parts.forEach(({ text: partText, cues }, index) => {
      const section = article.children[index];
      section.firstElementChild.textContent = t('Part {number}', { number: index + 1 });
      lecturePlayback.bindText(section.lastElementChild, index, partText, cues, window.lectureTools?.highlights(index), detail.speakers);
    });
  } else {
    delete article.dataset.layout;
    if (active) lecturePlayback.bindLiveText(article, active);
    else lecturePlayback.bindText(article, 0, parts[0]?.text ?? text,
      parts[0]?.cues, window.lectureTools?.highlights(0), detail?.speakers);
  }
  lecturePlayback.highlight();
  article.classList.toggle('is-hidden', !text);
  if (article.dataset.entry !== selected) article.scrollTop = 0;
  else if (active && nearBottom) article.scrollTop = article.scrollHeight;
  article.dataset.entry = selected;
  const empty = $('#lectureEmpty');
  empty.classList.toggle('is-hidden', Boolean(text));
  empty.textContent = t(active ? (active.live && !active.liveError ? 'Live text will appear here.' : 'Recording audio.')
    : !lectureDetail && (!entry || entry.has_transcript) ? 'Loading transcript…' : 'No transcript text.');
  const liveError = active?.liveError || (!entry?.model || entry.model === 'Nemotron' ? entry?.live_error : '');
  const error = lectureNotice || entry?.capture_error;
  $('#lectureStatus').textContent = (error ? interfaceError(error) : '') ||
    (active?.loadingLive ? t('Loading the live model…') : '')
    || (active?.speakerStatus ? interfaceError(active.speakerStatus) : '')
    || (!pending && job?.status === 'failed' ? statusText(job) : '')
    || (liveError ? interfaceError(liveError, 'Live transcription could not continue.') : '')
    || t(modelNames[entry?.model] || entry?.model);
  window.lectureTools?.render(detail, active, Boolean(processing || pending || captureState.savedTranscription?.id === selected));
}

function lectureDownloadOpen() {
  return lectureDownload.getAttribute('aria-expanded') === 'true';
}

function closeLectureDownload() {
  if (!lectureDownloadOpen()) return;
  lectureDownloadMenu.hidePopover?.();
  lectureDownloadMenu.classList.remove('is-open');
  lectureDownload.setAttribute('aria-expanded', 'false');
}

function positionLectureDownload() {
  if (!lectureDownloadOpen()) return;
  const anchor = lectureDownload.getBoundingClientRect();
  const bounds = (historyDialog.open ? historyDialog : lecturePanel).getBoundingClientRect();
  const menu = lectureDownloadMenu.getBoundingClientRect();
  const gap = 7;
  const left = Math.max(bounds.left + gap, Math.min(anchor.left, bounds.right - menu.width - gap));
  const preferredTop = anchor.bottom + menu.height + gap < bounds.bottom
    ? anchor.bottom + gap : anchor.top - menu.height - gap;
  const top = Math.max(bounds.top + gap, Math.min(preferredTop, bounds.bottom - menu.height - gap));
  const origin = lectureDownloadMenu.showPopover ? { left: 0, top: 0 } : lecturePanel.getBoundingClientRect();
  lectureDownloadMenu.style.left = `${left - origin.left}px`;
  lectureDownloadMenu.style.top = `${top - origin.top}px`;
}

lectureDownload.onclick = () => {
  if (lectureDownloadOpen()) return closeLectureDownload();
  lectureDownload.setAttribute('aria-expanded', 'true');
  if (lectureDownloadMenu.showPopover) lectureDownloadMenu.showPopover();
  else lectureDownloadMenu.classList.add('is-open');
  positionLectureDownload();
  lectureDownloadMenu.querySelector('a')?.focus({ preventScroll: true });
};
lectureDownloadMenu.addEventListener('toggle', (event) => {
  if (event.newState === 'closed') lectureDownload.setAttribute('aria-expanded', 'false');
});
lectureDownloadMenu.onclick = (event) => { if (event.target.closest('a')) closeLectureDownload(); };
document.addEventListener('click', (event) => {
  if (!lectureDownload.contains(event.target) && !lectureDownloadMenu.contains(event.target)) closeLectureDownload();
});
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && lectureDownloadOpen()) {
    event.preventDefault();
    closeLectureDownload();
    lectureDownload.focus();
  }
});
window.addEventListener('resize', positionLectureDownload);
document.addEventListener('scroll', positionLectureDownload, true);

finderButton.onclick = async () => {
  const id = selectedLectureId;
  const organized = (lectureDetail || historyEntries.find((entry) => entry.id === id))?.finder_available;
  if (!id) return;
  finderButton.disabled = true;
  try {
    const { path } = await requestJson(`${lectureUrl(id)}/finder`, { method: organized ? 'GET' : 'POST' });
    await desktopCall('showFolder', path);
    if (selectedLectureId === id) await selectLecture(id);
    loadLectureHistory();
  } catch (error) {
    if (selectedLectureId === id) lectureNotice = error.message;
    renderLecture();
  } finally {
    finderButton.disabled = false;
  }
};

function renderHistoryTranscription(entry, part, canPlay, job, processing, pending) {
  const hasModels = Boolean(lectureModel.options.length);
  const busy = processing || pending;
  const showSettings = canPlay && hasModels && historySettingsOpen && !busy;
  const toggle = $('#showTranscriptSettings');
  toggle.dataset.i18n = part?.text && !part.cues?.length ? 'Transcribe again to sync…' : 'Transcribe…';
  toggle.textContent = t(toggle.dataset.i18n);
  toggle.classList.toggle('is-hidden', !canPlay || !hasModels || busy);
  toggle.setAttribute('aria-expanded', String(showSettings));
  transcriptSettings.classList.toggle('is-hidden', !showSettings);
  $('#historyManageModels').classList.toggle('is-hidden', !canPlay || hasModels);
  lectureModel.disabled = busy || !hasModels;
  $('#reprocessLecture').disabled = !lectureModel.value || busy;
  $('#lectureDeviceField').classList.toggle('is-hidden', lectureModel.value === 'Nemotron');
  const key = `${entry?.id}:${lecturePlayback.part}:${part?.language || entry?.language}`;
  if (historySettingsKey !== key) {
    historySettingsKey = key;
    const language = $('#lectureLanguage');
    language.value = part?.language || entry?.language || 'auto';
    if (!language.value) language.value = 'auto';
  }
  const progress = $('#lectureProgress');
  progress.classList.toggle('is-hidden', !busy);
  if (!busy) return;
  const label = processing ? historyJobStatus(job) : t('Starting transcription…');
  $('#lectureProgressLabel').textContent = processing && entry?.merged
    ? `${t('Part {number}', { number: job.recording_part + 1 })} · ${label}` : label;
  const bar = $('#lectureProgressBar');
  const percent = job?.phase === 'preprocessing' ? job.preprocessing_progress : job?.transcription_progress;
  if (percent > 0 || job?.status === 'paused') bar.value = percent;
  else bar.removeAttribute('value');
  $('#stopLectureJob').classList.toggle('is-hidden', !processing || job.status === 'stopping');
}

function renderRecordingControls() {
  const state = captureState;
  const capture = state.recording;
  $('#startRecording').classList.toggle('record-button-active', capture?.status === 'recording');
  $('#recordButtonLabel').textContent = t(capture ? (capture.status === 'paused' ? 'Recording paused' : 'Recording') : 'Record');
  $('#startRecording').disabled = window.archiveUI?.busy() || recordingActionPending || state.switchingVariant || Boolean(state.savedTranscription || (state.importing && modelToggle.checked && state.modelReady));
  const liveReady = modelEnabled('Nemotron') && state.modelReady;
  modelToggle.checked = capture ? Boolean(capture.live) : Boolean(liveReady && liveRequested);
  modelToggle.disabled = !liveReady || Boolean(capture);
  const liveSpeakers = $('#liveSpeakers');
  let speakerNotice = '';
  if (liveSpeakers) {
    $('#liveSpeakersOption').classList.toggle('is-hidden', !state.liveSpeakersAvailable);
    liveSpeakers.checked = Boolean(state.liveSpeakersEnabled);
    liveSpeakers.disabled = !modelToggle.checked || Boolean(capture) || recordingActionPending;
    if (modelToggle.checked && state.liveSpeakersEnabled) {
      speakerNotice = state.liveSpeakersPreparing ? 'Preparing speaker model…'
        : state.liveSpeakersPreparationFailed ? 'Could not distinguish speakers. Try again.' : '';
    }
  }
  if (state.recordingLanguages?.length && recordingLanguage.options.length === 1) {
    recordingLanguage.replaceChildren(...state.recordingLanguages.map(({ label, code }) => new Option(t(label), code)));
  }
  for (const [index, { label }] of (state.recordingLanguages || []).entries()) {
    const option = recordingLanguage.options[index];
    if (option.text !== t(label)) option.text = t(label);
  }
  if (state.recordingLanguage) recordingLanguage.value = state.recordingLanguage;
  recordingLanguage.disabled = Boolean(capture) || recordingActionPending;
  const downloading = Number.isInteger(state.downloadProgress);
  const prepare = $('#prepareRecordingModel');
  prepare.classList.toggle('is-hidden', liveReady && ((state.modelLoaded && !state.preparing) || !modelToggle.checked));
  prepare.disabled = state.preparing || Boolean(capture || state.savedTranscription || state.importing);
  prepare.textContent = t(downloading ? 'Downloading…' : state.preparing ? 'Loading…'
    : liveReady ? 'Load live model' : 'Manage models…');
  prepare.title = t(liveReady ? 'Load the saved model before recording' : 'Manage models…');
  const ready = Boolean(modelToggle.checked && liveReady && state.modelLoaded && !state.preparing &&
    (!liveSpeakers || !state.liveSpeakersEnabled || state.liveSpeakersReady));
  const modelStatus = downloading ? t('Downloading the live model · {percent}%', { percent: state.downloadProgress })
    : liveSpeakers && !state.preparing ? t(speakerNotice || (ready ? (state.quickLive ? 'Ready to record · 560 ms' : 'Ready to record.') : ''))
    : t(state.preparing ? 'Loading the saved model. You can start recording.' : liveReady && state.modelLoaded ? 'Live model ready.' : '');
  const status = $('#liveModelStatus');
  status.classList.toggle('is-ready', ready);
  if (status.textContent !== modelStatus) status.textContent = modelStatus;
}

function receiveRecordingState(state) {
  if (state.revision < captureState.revision) return;
  const previous = captureState.recording;
  const savedId = captureState.savedTranscription?.id;
  captureState = state;
  captureTime = performance.now();
  const capture = state.recording;
  if (capture?.status === 'recording' && recordingTimer === null) {
    recordingTimer = setInterval(updateRecordingTimer, 500);
  } else if (capture?.status !== 'recording' && recordingTimer !== null) {
    clearInterval(recordingTimer);
    recordingTimer = null;
  }
  renderRecordingControls();
  if (savedId && !state.savedTranscription && !pendingHistoryTranscriptions.has(savedId)) {
    loadLectureHistory();
    if (selectedLectureId === savedId) selectLecture(savedId);
  }
  if (capture && !previous) {
    if (historyDialog.open) workspaceLectureId = capture.id;
    else selectLecture(capture.id);
    loadLectureHistory();
  } else if (!capture && previous) {
    if (selectedLectureId === previous.id) selectLecture(previous.id);
    loadLectureHistory();
  } else {
    renderLecture();
  }
}

async function recordAction(action, value) {
  if (recordingActionPending) return;
  recordingActionPending = true;
  $('#startRecording').disabled = true;
  recordingLanguage.disabled = true;
  showInterfaceMessage($('#recordingNotice'), '');
  lectureNotice = '';
  renderLecture();
  try {
    receiveRecordingState(await desktopCall(action, value));
  } catch (error) {
    lectureNotice = error.message || String(error);
    showInterfaceMessage($('#recordingNotice'), lectureNotice);
    if (!selectedLectureId) setDrawer(true);
  } finally {
    recordingActionPending = false;
    renderRecordingControls();
    if (captureState.recordingLanguage) recordingLanguage.value = captureState.recordingLanguage;
    recordingLanguage.disabled = Boolean(captureState.recording);
    renderLecture();
  }
}

$('#startRecording').onclick = () => {
  if (window.archiveUI?.busy()) return;
  if (captureState.recording) selectLecture(captureState.recording.id);
  else recordAction('startRecording', modelToggle.checked && !modelToggle.disabled ? 'live' : 'audio');
};
$('#showLectureHistory').onclick = openLectureHistory;
$('#closeLectureHistory').onclick = closeLectureHistory;
if ($('#liveSpeakers')) {
  $('#liveSpeakers').onchange = async (event) => {
    try {
      receiveRecordingState(await desktopCall('setLiveSpeakers', event.target.checked ? 'on' : 'off'));
    } catch (error) {
      showInterfaceMessage($('#recordingNotice'), error.message);
      renderRecordingControls();
    }
  };
  $('#previewSpeakers').onclick = async (event) => {
    const id = event.currentTarget.dataset.entry;
    queuePlayback?.player?.pause();
    centralSpeakerLectureId = id;
    await selectLecture(id);
    if (selectedLectureId === id) window.lectureTools?.analyzeCentral();
  };
}
if (historySidebarToggle) {
  historySidebarToggle.onclick = () => {
    const collapsed = historyDialog.classList.toggle('history-sidebar-collapsed');
    const message = collapsed ? 'Show recording list' : 'Hide recording list';
    historySidebarToggle.setAttribute('aria-expanded', String(!collapsed));
    historySidebarToggle.dataset.i18nAriaLabel = historySidebarToggle.dataset.i18nTitle = message;
    historySidebarToggle.setAttribute('aria-label', t(message));
    historySidebarToggle.title = t(message);
  };
}
historyDialog.addEventListener('click', (event) => {
  if (event.target === historyDialog) closeLectureHistory();
});
historyDialog.addEventListener('cancel', (event) => {
  event.preventDefault();
  closeLectureHistory();
});
$('#closeLecture').onclick = showQueuePreview;
$('#pauseRecording').onclick = () => recordAction(captureState.recording?.status === 'paused' ? 'resumeRecording' : 'pauseRecording');
$('#stopRecording').onclick = () => recordAction('stopRecording');
$('#prepareRecordingModel').onclick = async () => {
  if (!captureState.modelReady || !modelEnabled('Nemotron')) {
    showModelManager();
    return;
  }
  const control = $('#prepareRecordingModel');
  control.disabled = true;
  showInterfaceMessage($('#recordingNotice'), '');
  try {
    receiveRecordingState(await desktopCall('prepareRecordingModel'));
  } catch (error) {
    showInterfaceMessage($('#recordingNotice'), error.message || String(error));
  } finally {
    control.disabled = captureState.preparing || Boolean(captureState.recording || captureState.savedTranscription || captureState.importing);
  }
};

$('#renameLecture').onclick = () => {
  editingLectureId = selectedLectureId;
  $('#lectureTitleInput').value = $('#lectureTitle').textContent;
  showInterfaceMessage($('#lectureTitleError'), '');
  titleDialog.showModal();
  $('#lectureTitleInput').dispatchEvent(new Event('input'));
  $('#lectureTitleInput').select();
};

$('#trashLecture').onclick = () => {
  if (window.lectureTools?.canLeave() === false) return;
  trashLectureId = selectedLectureId;
  $('#trashLectureTitle').textContent = $('#lectureTitle').textContent;
  showInterfaceMessage($('#trashLectureError'), '');
  trashDialog.showModal();
};
$('#cancelTrashLecture').onclick = () => trashDialog.close();
trashDialog.addEventListener('cancel', (event) => {
  if ($('#confirmTrashLecture').disabled) event.preventDefault();
});
$('#confirmTrashLecture').onclick = async () => {
  const id = trashLectureId;
  if (!id) return;
  $('#confirmTrashLecture').disabled = $('#cancelTrashLecture').disabled = true;
  showInterfaceMessage($('#trashLectureError'), '');
  try {
    await requestJson(lectureUrl(id), { method: 'DELETE' });
    if (historySelectionId === id) historySelectionId = null;
    if (workspaceLectureId === id) workspaceLectureId = null;
    historyEntries = historyEntries.filter((entry) => entry.id !== id);
    if (selectedLectureId === id) clearLectureSelection();
    trashDialog.close();
    await loadLectureHistory();
  } catch (error) {
    showInterfaceMessage($('#trashLectureError'), error.message);
  } finally {
    $('#confirmTrashLecture').disabled = $('#cancelTrashLecture').disabled = false;
  }
};
$('#cancelLectureTitle').onclick = () => titleDialog.close();
$('#lectureTitleForm').onsubmit = async (event) => {
  event.preventDefault();
  const id = editingLectureId;
  const title = $('#lectureTitleInput').value.trim();
  if (!id || $('#saveLectureTitle').disabled) return;
  if (!title) {
    showInterfaceMessage($('#lectureTitleError'), 'Enter a title between 1 and 120 characters.');
    $('#lectureTitleInput').focus();
    return;
  }
  $('#saveLectureTitle').disabled = true;
  try {
    const entry = await requestJson(lectureUrl(id), {
      method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ title }),
    });
    if (selectedLectureId === id) lectureDetail = entry;
    titleDialog.close();
    renderLecture();
    loadLectureHistory();
  } catch (error) {
    showInterfaceMessage($('#lectureTitleError'), error.message);
  } finally {
    $('#saveLectureTitle').disabled = false;
  }
};

lectureModel.onchange = renderLecture;
$('#showTranscriptSettings').onclick = () => {
  if (window.lectureTools?.canLeave() === false) return;
  historySettingsOpen = !historySettingsOpen;
  renderLecture();
  if (historySettingsOpen) lectureModel.focus();
};
$('#lecturePreprocessing').onchange = () => {
  const enabled = $('#lecturePreprocessing').checked;
  $('#lectureCleaningOptions').classList.toggle('is-hidden', !enabled);
  $('#lecturePreprocessMode').disabled = !enabled;
  $('#lectureKeepProcessed').disabled = !enabled;
};
transcriptSettings.onsubmit = async (event) => {
  event.preventDefault();
  if (window.lectureTools?.canLeave() === false) return;
  const id = selectedLectureId;
  if (!id || !lectureModel.value || pendingHistoryTranscriptions.has(id)) return;
  const settings = {
    model: lectureModel.value, language: $('#lectureLanguage').value, part: lecturePlayback.part,
    compute_device: $('#lectureDevice').value, use_preprocessing: $('#lecturePreprocessing').checked,
    preprocessing_mode: $('#lecturePreprocessMode').value,
    keep_processed_audio: $('#lecturePreprocessing').checked && $('#lectureKeepProcessed').checked,
  };
  pendingHistoryTranscriptions.add(id);
  historySettingsOpen = false;
  lectureNotice = '';
  renderHistory();
  renderLecture();
  try {
    const { job } = await requestJson(`${lectureUrl(id)}/transcribe`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(settings),
    });
    if (reprocessJobs.get(id)?.id !== job.id) reprocessJobs.set(id, job);
  } catch (error) {
    if (selectedLectureId === id) lectureNotice = error.message;
  } finally {
    pendingHistoryTranscriptions.delete(id);
    renderHistory();
    renderLecture();
  }
};
$('#stopLectureJob').onclick = async () => {
  const job = reprocessJobs.get(selectedLectureId);
  if (!isReprocessing(job)) return;
  const queued = ['queued', 'ready'].includes(job.status);
  try {
    await requestJson(`/api/jobs/${job.id}${queued ? '' : '/stop'}`, { method: queued ? 'DELETE' : 'POST' });
  } catch (error) {
    if (selectedLectureId === job.recording_id) {
      lectureNotice = error.message;
      renderLecture();
    }
  }
};
$('#relinkLectureMedia').onclick = () => $('#relinkLectureInput').click();
$('#relinkLectureInput').onchange = async (event) => {
  const input = event.target;
  const file = input.files[0];
  const id = selectedLectureId;
  if (!file || !id) return;
  input.value = '';
  const body = new FormData();
  body.append('file', file, file.name);
  $('#relinkLectureMedia').disabled = true;
  lectureNotice = '';
  try {
    await requestJson(`${lectureUrl(id)}/media/${lecturePlayback.part}`, { method: 'POST', body });
    if (selectedLectureId === id) await selectLecture(id);
    loadLectureHistory();
  } catch (error) {
    if (selectedLectureId === id) lectureNotice = error.message;
  } finally {
    $('#relinkLectureMedia').disabled = false;
    renderLecture();
  }
};

window.addEventListener('transcribo:queue-preview', showQueuePreview);
window.addEventListener('transcribo:queue', ({ detail }) => {
  const archives = detail.jobs.filter((job) => job.library_id).map((job) => job.library_id);
  const nextJobs = new Map(detail.jobs.filter((job) => job.recording_id).map((job) => [job.recording_id, job]));
  const signature = JSON.stringify([archives, detail.merged_library_ids, Array.from(nextJobs, ([id, job]) => [id, job.id, job.status])]);
  const previous = reprocessJobs.get(selectedLectureId);
  reprocessJobs = nextJobs;
  if (signature !== queueSignature) {
    queueSignature = signature;
    loadLectureHistory();
    const next = nextJobs.get(selectedLectureId);
    if (next?.status === 'completed' && (previous?.id !== next.id || previous?.status !== 'completed')) {
      selectLecture(selectedLectureId);
    }
  }
  if (historyDialog.open) renderHistory();
  if (selectedLectureId) renderLecture();
});
window.addEventListener('transcribo:recording', ({ detail }) => receiveRecordingState(detail));
window.addEventListener('transcribo:models', () => {
  renderRecordingControls();
  renderLecture();
  updateLiveModelPreference();
});
window.addEventListener('transcribo:interface-language', () => {
  renderRecordingControls();
  renderHistory();
  renderLecture();
  if (selectedLectureId && lectureDetail?.merged) selectLecture(selectedLectureId);
});
function updateLiveModelPreference() {
  desktopCall('setLiveEnabled', liveRequested && modelEnabled('Nemotron') ? 'on' : 'off').then(receiveRecordingState).catch((error) => {
    showInterfaceMessage($('#recordingNotice'), error.message || String(error));
  });
}
modelToggle.onchange = () => {
  liveRequested = modelToggle.checked;
  updateLiveModelPreference();
};
recordingLanguage.onchange = () => recordAction('setRecordingLanguage', recordingLanguage.value);
updateLiveModelPreference();
loadLectureHistory();
