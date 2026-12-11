(() => {
  const toolbar = $('#lectureReviewTools');
  const searchBar = $('#lectureSearchBar');
  const searchInput = $('#lectureSearch');
  const historySearch = $('#historySearch');
  const historySearchContent = $('#historySearchContent');
  const historyResults = $('#historySearchResults');
  const historyStatus = $('#historySearchStatus');
  const bookmarkList = $('#lectureBookmarks');
  const editButton = $('#toggleLectureEdit');
  const editForm = $('#lectureEditForm');
  const editActions = $('#lectureEditActions');
  const saveEdit = $('#saveLectureEdit');
  const cancelEdit = $('#cancelLectureEdit');
  const reviewError = $('#lectureReviewError');
  const previous = $('#previousLectureMatch');
  const next = $('#nextLectureMatch');
  const partsRail = $('#lecturePartNavigator');
  const speakerButton = $('#lectureSpeakerButton');
  const speakerDialog = $('#lectureSpeakerDialog');
  let selection = null;
  let detail = null;
  let localMatches = [];
  let activeMatch = -1;
  let localTimer;
  let localRequest = 0;
  let localStatus = '';
  let historyTimer;
  let historyRequest = 0;
  let bookmarkSignature = '';
  let addingBookmark = false;
  let editing = null;
  let saving = false;
  let speakerStatus = null;
  let startSpeakerAnalysis;
  let speakerPoll = null;
  let speakerStarting = false;

  function setExpanded(button, panel, open) {
    button.setAttribute('aria-expanded', String(open));
    panel.classList.toggle('is-hidden', !open);
  }

  function showMatch(index, seek) {
    if (!localMatches.length) return;
    activeMatch = (index + localMatches.length) % localMatches.length;
    const match = localMatches[activeMatch];
    if (seek && match.time !== null) lecturePlayback.seek(match.part, match.time);
    else if (seek && historySidebarToggle && historyDialog.open) lecturePlayback.choosePart(match.part);
    updateSearchControls();
    const mark = lectureArticle.querySelector(`[data-review-match="${activeMatch}"]`);
    if (mark) {
      const viewport = lectureArticle.getBoundingClientRect();
      lectureArticle.scrollBy({
        top: mark.getBoundingClientRect().top - viewport.top - viewport.height * 0.35,
        behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth',
      });
    }
  }

  function updateSearchControls() {
    previous.disabled = next.disabled = !localMatches.length;
    $('#lectureSearchCount').textContent = localMatches.length
      ? t('{number} of {total}', { number: activeMatch + 1, total: localStatus ? `${localMatches.length}+` : localMatches.length })
      : t(localStatus);
    for (const mark of lectureArticle.querySelectorAll('.review-match')) {
      mark.classList.toggle('review-match-active', Number(mark.dataset.reviewMatch) === activeMatch);
    }
  }

  function resetLocalSearch() {
    clearTimeout(localTimer);
    localRequest++;
    localMatches = [];
    activeMatch = -1;
    localStatus = '';
  }

  async function searchLecture(target = null) {
    resetLocalSearch();
    const query = searchInput.value.trim();
    const id = selection;
    if (!query || !id) {
      renderLecture();
      return;
    }
    const request = localRequest;
    localStatus = 'Searching…';
    renderLecture();
    try {
      const { matches, truncated } = await requestJson(`${lectureUrl(id)}/search?q=${encodeURIComponent(query)}`);
      if (request !== localRequest || id !== selection) return;
      localMatches = matches;
      localStatus = matches.length ? (truncated ? 'More matches available' : '') : 'No matches';
      const position = target ? matches.findIndex((match) => match.part === target.part && match.from === target.from) : 0;
      activeMatch = Math.max(position, 0);
      renderLecture();
      if (target && position < 0 && target.time !== null) {
        lecturePlayback.seek(target.part, target.time);
        return;
      }
      showMatch(Math.max(position, 0), Boolean(target));
    } catch (error) {
      if (request !== localRequest) return;
      localStatus = 'Could not search transcripts.';
      updateSearchControls();
    }
  }

  function clearSearchBar() {
    setExpanded($('#toggleLectureSearch'), searchBar, false);
    searchInput.value = '';
    resetLocalSearch();
  }

  $('#toggleLectureSearch').onclick = () => {
    if (searchBar.classList.contains('is-hidden')) {
      setExpanded($('#toggleLectureSearch'), searchBar, true);
      searchInput.focus();
    } else {
      clearSearchBar();
      renderLecture();
    }
  };
  searchInput.oninput = () => {
    clearTimeout(localTimer);
    localRequest++;
    localTimer = setTimeout(searchLecture, 210);
  };
  previous.onclick = () => showMatch(activeMatch - 1, true);
  next.onclick = () => showMatch(activeMatch + 1, true);
  searchInput.onkeydown = (event) => {
    if (event.key === 'Enter' && localMatches.length) {
      event.preventDefault();
      showMatch(activeMatch + (event.shiftKey ? -1 : 1), true);
    }
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      clearSearchBar();
      renderLecture();
      $('#toggleLectureSearch').focus();
    }
  };

  function resultRow(match, query) {
    const row = document.createElement('li');
    const button = document.createElement('button');
    const title = document.createElement('strong');
    button.type = 'button';
    title.textContent = match.title;
    button.append(title);
    if (match.part !== null) {
      const snippet = document.createElement('p');
      const highlight = document.createElement('mark');
      highlight.textContent = match.match;
      snippet.append(match.before, highlight, match.after);
      button.append(snippet);
      if (match.time !== null) {
        const time = document.createElement('small');
        time.textContent = lectureDuration(match.time);
        button.append(time);
      }
    }
    button.onclick = async () => {
      await selectLecture(match.id);
      if (editing || !detail || selection !== match.id || match.part === null) return;
      searchInput.value = query;
      setExpanded($('#toggleLectureSearch'), searchBar, true);
      await searchLecture(match);
    };
    row.append(button);
    return row;
  }

  async function refreshHistorySearch() {
    const request = ++historyRequest;
    const query = historySearch.value.trim();
    historyResults.replaceChildren();
    historySearch.closest('.history-sidebar').classList.toggle('is-searching', !!query);
    historySearchContent.classList.toggle('is-hidden', !query);
    if (!query) return;
    showInterfaceMessage(historyStatus, 'Searching…');
    try {
      const { matches, truncated } = await requestJson(`/api/library/search?q=${encodeURIComponent(query)}`);
      if (request !== historyRequest) return;
      historyResults.replaceChildren(...matches.map((match) => resultRow(match, query)));
      showInterfaceMessage(historyStatus, matches.length ? (truncated ? 'Refine your search to see more results.' : '') : 'No matches');
    } catch (error) {
      if (request === historyRequest) showInterfaceMessage(historyStatus, error.message, 'Could not search transcripts.');
    }
  }

  historySearch.oninput = () => {
    clearTimeout(historyTimer);
    historyRequest++;
    historyTimer = setTimeout(refreshHistorySearch, 240);
  };

  window.addEventListener('transcribo:interface-language', () => {
    historySearch.placeholder = t('Search History');
    searchInput.placeholder = t('Find in transcript');
  });

  function bookmarkRow(bookmark, index, active) {
    const row = document.createElement('div');
    row.className = 'review-bookmark';
    const time = document.createElement('span');
    time.className = 'review-bookmark-time';
    time.textContent = lectureDuration(bookmark.time);
    const jump = document.createElement('button');
    const label = bookmark.title || t('Bookmark {number}', { number: index + 1 });
    jump.type = 'button';
    jump.className = 'review-action review-bookmark-jump';
    jump.append(time, label);
    jump.disabled = active || !lecturePlayback.parts[0]?.url;
    jump.onclick = () => lecturePlayback.seek(0, bookmark.time);
    const rename = document.createElement('button');
    rename.type = 'button';
    rename.className = 'review-action';
    rename.textContent = t('Rename');
    rename.setAttribute('aria-label', t('Rename bookmark {number}', { number: index + 1 }));
    row.append(jump, rename);
    rename.onclick = () => {
      const id = selection;
      const form = document.createElement('form');
      const input = document.createElement('input');
      input.value = bookmark.title;
      input.placeholder = label;
      input.maxLength = 120;
      input.setAttribute('aria-label', t('Bookmark name'));
      const save = document.createElement('button');
      save.className = 'review-action';
      save.textContent = t('Save');
      const cancel = document.createElement('button');
      cancel.type = 'button';
      cancel.className = 'review-action';
      cancel.textContent = t('Cancel');
      cancel.onclick = () => row.replaceChildren(jump, rename);
      form.append(input, save, cancel);
      form.onsubmit = async (event) => {
        event.preventDefault();
        save.disabled = true;
        try {
          await requestJson(`${lectureUrl(id)}/bookmarks`, jsonOptions('PATCH', { id: bookmark.id, title: input.value }));
          if (selection === id) {
            row.replaceChildren(jump, rename);
            await selectLecture(id);
          }
        } catch (error) {
          showInterfaceMessage($('#lectureReviewError'), error.message);
        } finally {
          save.disabled = false;
        }
      };
      row.replaceChildren(form);
      input.focus();
    };
    return row;
  }

  function jsonOptions(method, data) {
    return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) };
  }

  function stopSpeakerPoll() {
    clearTimeout(speakerPoll);
    speakerPoll = null;
  }

  function pollSpeakers(id) {
    if (speakerPoll !== null) return;
    const timer = setTimeout(async () => {
      try {
        const status = await requestJson(`${lectureUrl(id)}/speakers`);
        if (speakerPoll !== timer) return;
        speakerStatus = status;
        if (status.status === 'completed') await selectLecture(id);
      } catch (error) {
        if (speakerPoll === timer) {
          speakerStatus = { available: true, status: 'failed', error: error.message };
        }
      } finally {
        if (speakerPoll === timer) {
          speakerPoll = null;
          if (speakerStatus?.status === 'completed') speakerStatus = null;
          renderLecture();
        }
      }
    }, 1000);
    speakerPoll = timer;
  }

  function renderSpeakerControls(current, active, busy) {
    if (!speakerButton) return false;
    const status = speakerStatus || current?.speaker_analysis;
    const names = Object.keys(current?.speakers || {});
    const running = Boolean(speakerStarting || status?.status === 'running');
    const visible = Boolean((historyDialog.open || centralSpeakerLectureId === current?.id) && !active && status &&
      (names.length || status.available || running || (current?.has_audio && current?.has_transcript)));
    speakerButton.classList.toggle('is-hidden', !visible);
    speakerButton.disabled = !visible || running || Boolean(editing) || busy || (!names.length && !status.available);
    if (names.length) speakerButton.setAttribute('aria-haspopup', 'dialog');
    else speakerButton.removeAttribute('aria-haspopup');
    speakerButton.querySelector('span').textContent = t(names.length ? 'Rename speakers' :
      status?.status === 'failed' ? 'Try speaker analysis again' : 'Distinguish speakers');
    const profile = running || !names.length ? 'Fast32' : current?.speaker_analysis?.profile;
    const badge = $('#lectureSpeakerProfile');
    badge.textContent = t({ Low: 'Live recording model', Fast32: 'File analysis model' }[profile]);
    badge.classList.toggle('is-hidden', !badge.textContent);
    speakerButton.title = names.length ? t('Rename speakers') :
      t(visible && !status.available && status.error ? status.error : 'Uses the file analysis model. The first use may require a download.');
    const message = running ? 'Distinguishing speakers…' : (status?.error || '');
    const progress = $('#lectureSpeakerProgress');
    $('#lectureSpeakerAnalysis').classList.toggle('is-hidden', !visible || !message);
    progress.classList.toggle('is-hidden', !running);
    if (running && Number.isFinite(status?.progress)) progress.value = status.progress;
    else progress.removeAttribute('value');
    const statusMessage = $('#lectureSpeakerStatus');
    const text = running && Number.isFinite(status?.progress)
      ? t('Distinguishing speakers… {percent}%', { percent: Math.round(status.progress) })
      : (message ? interfaceError(message, 'Could not distinguish speakers. Try again.') : '');
    if (statusMessage.textContent !== text) statusMessage.textContent = text;
    statusMessage.classList.toggle('speaker-analysis-error', Boolean(!running && status?.error));
    if (visible && running && !speakerStarting) pollSpeakers(selection);
    else if (!visible) stopSpeakerPoll();
    return visible;
  }

  if (speakerButton) {
    const speakerForm = $('#lectureSpeakerForm');
    const speakerSelect = $('#lectureSpeakerSelect');
    const speakerName = $('#lectureSpeakerName');
    const speakerError = $('#lectureSpeakerError');
    const speakerSave = $('#saveLectureSpeaker');
    const speakerCancel = $('#cancelLectureSpeaker');
    const speakerRetry = $('#reanalyzeLectureSpeakers');

    speakerSelect.onchange = () => {
      speakerName.value = detail?.speakers?.[speakerSelect.value] || '';
      showInterfaceMessage(speakerError, '');
    };
    startSpeakerAnalysis = async () => {
      const id = selection;
      speakerStarting = true;
      renderLecture();
      try {
        const status = await requestJson(`${lectureUrl(id)}/speakers`, jsonOptions('POST', {}));
        if (selection === id) {
          speakerStatus = status;
          if (status.status === 'completed') {
            await selectLecture(id);
            if (selection === id) speakerStatus = null;
          }
        }
      } catch (error) {
        if (selection === id) speakerStatus = { available: true, status: 'failed', error: error.message };
      } finally {
        if (selection === id) {
          speakerStarting = false;
          renderLecture();
        }
      }
    };
    speakerButton.onclick = () => {
      const names = Object.entries(detail?.speakers || {});
      if (!names.length) {
        startSpeakerAnalysis();
        return;
      }
      speakerSelect.replaceChildren(...names.map(([id, name]) => new Option(name, id)));
      speakerSelect.onchange();
      speakerRetry.disabled = !(speakerStatus || detail?.speaker_analysis)?.available;
      const switchingModels = !speakerRetry.disabled && detail?.speaker_analysis?.profile === 'Low';
      $('#speakerReanalysisHint').classList.toggle('is-hidden', !switchingModels);
      if (switchingModels) speakerRetry.setAttribute('aria-describedby', 'speakerReanalysisHint');
      else speakerRetry.removeAttribute('aria-describedby');
      speakerDialog.showModal();
      speakerName.focus();
      speakerName.select();
    };
    speakerRetry.onclick = () => {
      speakerDialog.close();
      startSpeakerAnalysis();
    };
    speakerCancel.onclick = () => speakerDialog.close();
    speakerDialog.addEventListener('cancel', (event) => {
      if (speakerSave.disabled) event.preventDefault();
    });
    speakerForm.onsubmit = async (event) => {
      event.preventDefault();
      const id = selection;
      const name = speakerName.value.trim();
      if (!name) {
        showInterfaceMessage(speakerError, 'Invalid speaker name.');
        return;
      }
      speakerSelect.disabled = speakerSave.disabled = speakerCancel.disabled = true;
      const canRetry = !speakerRetry.disabled;
      speakerRetry.disabled = true;
      speakerName.readOnly = true;
      showInterfaceMessage(speakerError, '');
      try {
        await requestJson(`${lectureUrl(id)}/speakers`, jsonOptions('PATCH', { speaker: Number(speakerSelect.value), name }));
        await selectLecture(id);
        speakerDialog.close();
        speakerButton.focus();
      } catch (error) {
        showInterfaceMessage(speakerError, error.message, 'Could not save the speaker name.');
      } finally {
        speakerSelect.disabled = speakerSave.disabled = speakerCancel.disabled = false;
        speakerRetry.disabled = !canRetry;
        speakerName.readOnly = false;
      }
    };
  }

  $('#markRecording').onclick = async () => {
    const id = selection;
    addingBookmark = true;
    $('#markRecording').disabled = true;
    showInterfaceMessage($('#lectureReviewError'), '');
    try {
      await desktopCall('markRecording');
      if (selection === id) await selectLecture(id);
    } catch (error) {
      showInterfaceMessage($('#lectureReviewError'), error.message);
    } finally {
      addingBookmark = false;
      renderLecture();
    }
  };

  $('#toggleLectureBookmarks').onclick = () => {
    setExpanded($('#toggleLectureBookmarks'), bookmarkList, bookmarkList.classList.contains('is-hidden'));
  };

  function editedParts() {
    return editing?.fields.flatMap(({ input, initial, revision }, index) =>
      input.value === initial ? [] : [{ part: index, revision, text: input.value }]) || [];
  }

  function stopEditing(restoreFocus = true) {
    const scroll = editForm.classList.contains('is-merged') ? editForm.scrollTop : editing.fields[0].input.scrollTop;
    editing = null;
    editForm.replaceChildren();
    showInterfaceMessage(reviewError, '');
    renderLecture();
    lectureArticle.scrollTop = scroll;
    if (restoreFocus) editButton.focus({ preventScroll: true });
  }

  function canLeave() {
    if (!editing) return true;
    if (saving || editedParts().length) {
      showInterfaceMessage(reviewError, saving ? 'Saving…' : 'Save or cancel your edits before leaving.');
      return false;
    }
    stopEditing(false);
    return true;
  }

  editButton.onclick = () => {
    if (editing) {
      canLeave();
      return;
    }
    const scroll = lectureArticle.scrollTop;
    const merged = detail.merged;
    const fields = detail.parts.map(({ text, revision }, index) => {
      const input = document.createElement('textarea');
      input.value = text;
      input.spellcheck = false;
      const label = merged ? t('Part {number}', { number: index + 1 }) : t('Lecture transcript');
      input.setAttribute('aria-label', label);
      if (!merged) {
        editForm.append(input);
      } else {
        const section = document.createElement('section');
        section.className = 'history-transcript-part';
        const heading = document.createElement('h2');
        heading.textContent = label;
        const field = document.createElement('div');
        field.className = 'lecture-edit-field';
        field.dataset.text = input.value;
        input.addEventListener('input', () => { field.dataset.text = input.value; });
        field.append(input);
        section.append(heading, field);
        editForm.append(section);
      }
      return { input, initial: input.value, revision };
    });
    editing = { id: selection, fields };
    editForm.classList.toggle('is-merged', merged);
    historySettingsOpen = false;
    closeLectureDownload();
    clearSearchBar();
    showInterfaceMessage(reviewError, '');
    renderLecture();
    const input = (fields[lecturePlayback.part] || fields[0]).input;
    input.focus({ preventScroll: true });
    if (merged) editForm.scrollTop = scroll;
    else input.scrollTop = scroll;
  };
  cancelEdit.onclick = () => stopEditing();
  editForm.oninput = () => {
    saveEdit.disabled = !editedParts().length;
  };
  editForm.onkeydown = (event) => {
    if (event.key.toLowerCase() === 's' && (event.metaKey || event.ctrlKey)) {
      event.preventDefault();
      if (!saveEdit.disabled) editForm.requestSubmit();
    }
  };
  editForm.onsubmit = async (event) => {
    event.preventDefault();
    const parts = editedParts();
    if (saving || !parts.length) return;
    const { id, fields } = editing;
    saving = saveEdit.disabled = cancelEdit.disabled = true;
    for (const { input } of fields) input.readOnly = true;
    showInterfaceMessage(reviewError, '');
    try {
      await requestJson(`${lectureUrl(id)}/transcript`, jsonOptions('PATCH', { parts }));
      await selectLecture(id);
      stopEditing();
      window.lectureTools.refreshHistorySearch();
    } catch (error) {
      showInterfaceMessage(reviewError, error.message);
    } finally {
      saving = cancelEdit.disabled = false;
      for (const { input } of fields) input.readOnly = false;
      saveEdit.disabled = !editedParts().length;
    }
  };

  if (partsRail) {
    partsRail.onclick = (event) => {
      const button = event.target.closest('button');
      if (!button) return;
      const index = Number(button.dataset.part);
      lecturePlayback.choosePart(index);
      const host = editing ? editForm : lectureArticle;
      const section = host.children[index];
      if (!section?.matches('.history-transcript-part')) return;
      host.scrollBy({
        top: section.getBoundingClientRect().top - host.getBoundingClientRect().top,
        behavior: lecturePlayback.reducedMotion.matches ? 'instant' : 'smooth',
      });
    };
  }

  function renderPartsRail() {
    if (!partsRail) return;
    const count = historyDialog.open && lecturePlayback.parts.length > 1 ? lecturePlayback.parts.length : 0;
    if (partsRail.children.length !== count) {
      partsRail.replaceChildren(...Array.from({ length: count }, createPartButton));
    }
    partsRail.classList.toggle('is-hidden', !count);
    partsRail.parentElement.classList.toggle('has-part-navigator', Boolean(count));
    const host = editing ? editForm : lectureArticle;
    [...partsRail.children].forEach((button, index) => {
      button.dataset.part = index;
      const section = host.children[index];
      if (section?.matches('.history-transcript-part')) section.id = `${host.id}-part-${index + 1}`;
      button.setAttribute('aria-controls', section?.id || lecturePlayback.panel.id);
      const label = t('Part {number}', { number: index + 1 });
      button.setAttribute('aria-label', label);
      button.title = label;
      setCurrentPartButton(button, index === lecturePlayback.part);
    });
  }

  window.lectureTools = {
    canLeave,
    analyzeCentral() {
      if (detail?.speaker_analysis?.available && detail.speaker_analysis.status === 'idle') startSpeakerAnalysis?.();
    },
    select(id) {
      if (id === selection) return;
      selection = id;
      speakerStarting = false;
      speakerStatus = null;
      stopSpeakerPoll();
      clearSearchBar();
      setExpanded($('#toggleLectureBookmarks'), bookmarkList, false);
      showInterfaceMessage($('#lectureReviewError'), '');
    },
    highlights(part) {
      return localMatches.flatMap((match, index) => match.part === part ? [{ from: match.from, to: match.to, index }] : []);
    },
    refreshHistorySearch() {
      if (historySearch.value.trim()) refreshHistorySearch();
    },
    render(current, active, busy) {
      detail = current;
      const hasText = current?.parts?.some((part) => part.text) && !active;
      const canEdit = Boolean(current?.parts?.length) && historyDialog.open && !active;
      const bookmarks = current?.bookmarks || [];
      $('#toggleLectureSearch').classList.toggle('is-hidden', !hasText);
      $('#toggleLectureSearch').disabled = Boolean(editing);
      editButton.classList.toggle('is-hidden', !canEdit);
      const speakerControlsVisible = renderSpeakerControls(current, active, busy);
      editButton.disabled = busy || Boolean(speakerControlsVisible && (speakerStarting ||
        (speakerStatus || current?.speaker_analysis)?.status === 'running'));
      editButton.setAttribute('aria-pressed', String(Boolean(editing)));
      editForm.classList.toggle('is-hidden', !editing);
      editForm.parentElement.classList.toggle('is-editing', Boolean(editing));
      editActions.classList.toggle('is-hidden', !editing);
      saveEdit.disabled = saving || !editedParts().length;
      $('#markRecording').disabled = addingBookmark || active?.status === 'stopping';
      $('#toggleLectureBookmarks').classList.toggle('is-hidden', !bookmarks.length);
      const error = $('#lectureReviewError').textContent;
      toolbar.classList.toggle('is-hidden', !speakerControlsVisible && !hasText && !canEdit && !bookmarks.length && !error);
      $('#lectureBookmarkCount').textContent = bookmarks.length;
      const signature = JSON.stringify([selection, bookmarks, Boolean(active), Boolean(lecturePlayback.parts[0]?.url), document.documentElement.lang]);
      if (signature !== bookmarkSignature) {
        bookmarkSignature = signature;
        bookmarkList.replaceChildren(...bookmarks.map((bookmark, index) => bookmarkRow(bookmark, index, active)));
      }
      renderPartsRail();
      updateSearchControls();
    },
  };
})();
