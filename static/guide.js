(() => {
  const dialog = $('#guideDialog');
  const topics = [
    {
      id: "record",
      group: "Getting started",
      label: "Record live",
      title: "Record a lesson",
      icon: "M9 5a3 3 0 0 1 6 0v7a3 3 0 0 1-6 0zM5 11v1a7 7 0 0 0 14 0v-1m-7 8v3m-3 0h6",
      action: "live",
      alt: "Recording controls and live text on the left, spoken language on the right.",
      steps: [
        "In **Settings → Advanced**, select **Nemotron** and click **Use selected models**. Connect to the internet for the first download.",
        "On the right, turn on **Live transcript** and choose the **Spoken language**. Click **Record** at the top and allow microphone access if asked.",
        "Use **Pause** and **Resume** during breaks. Click **Stop** to save the recording in **History**.",
      ],
      tip: "Just need the audio? Turn off Live transcript before you record. You can transcribe it later from History.",
      duration: 13,
    },
    {
      id: "files",
      group: "Getting started",
      label: "Audio and video",
      title: "Transcribe an MP3 or MP4",
      icon: "M3 6a2 2 0 0 1 2-2h4l3 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM12 17v-6m-3 3 3-3 3 3",
      action: "files",
      alt: "An MP4 file being dragged to the transcription queue.",
      steps: [
        "Drag the recording into the panel on the right or click **Choose audio or video files**. Videos need an audio track.",
        "Choose the language and a **Model**. Try **Whisper Turbo** for speed, **Whisper Large** for accuracy or **Nemotron** for the same model you use live.",
        "Leave **Keep the original audio and video** on for playback in History. Scroll down to **Add to queue**. Follow progress on the left.",
      ],
      tip: "If there’s background noise, enable Audio preprocessing and start with Gentle. For clear recordings, leave it off to save time.",
      duration: 10,
    },
    {
      id: "voices",
      group: "Getting started",
      label: "Speakers",
      title: "Tell speakers apart",
      icon: "M12 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM2 20v-1a5 5 0 0 1 5-5h2a5 5 0 0 1 5 5v1m2-16a4 4 0 0 1 0 8m1 2a5 5 0 0 1 5 5v1",
      action: "history",
      alt: "Speaker 1 and Speaker 2 in different colors, with the Rename speakers button.",
      steps: [
        "Before recording, turn on **Distinguish speakers** under **Live transcript**. The live recording model adds a color and a label to each voice. Words may appear first.",
        "For MP3 or MP4, turn on **Distinguish speakers** below the file model before adding to the queue. For a saved transcript, use the same button in **History**. Both use the file analysis model.",
        "In **History**, click **Rename speakers**, select Speaker 1, type a name and click **Save**. The name changes throughout the transcript and in new exports.",
      ],
      tip: "Download both voice models separately in Settings → Advanced. Reanalyze speakers uses the file model even for a live recording.",
      duration: 10,
    },
    {
      id: "history",
      group: "Review your work",
      label: "History and playback",
      title: "Follow the text as you play",
      icon: "M3 10a9 9 0 1 1 2 8M3 4v6h6m3-3v5l4 2",
      action: "history",
      alt: "A video in History with the current sentence underlined.",
      steps: [
        "Click the **clock** at the top and choose a recording on the right. Hide the list with the button next to the close button to give the transcript more space.",
        "Press **Play**. As the audio or video plays, the transcript scrolls and underlines the phrase you’re hearing.",
        "Click a phrase to return to that point. To find an important moment later, use **Add bookmark** while recording, then open **Bookmarks** in History.",
      ],
      tip: "If you only have text, choose Link original file. If prompted, transcribe again to sync the words with playback.",
    },
    {
      id: "edit",
      group: "Review your work",
      label: "Search and edit",
      title: "Find and correct a word",
      icon: "M15 10a6 6 0 1 1-12 0 6 6 0 0 1 12 0Zm-1.5 4.5L21 22",
      action: "history",
      alt: "A search result highlighted in the transcript, with the edit pencil next to the magnifying glass.",
      steps: [
        "Use **Search History** to look across all recordings. Select a result to open the lecture.",
        "To search only this recording, click the **magnifying glass** above the transcript. Type a word and use the arrows to move between matches.",
        "Click the **pencil next to the magnifying glass**, place the cursor in the text and type. Choose **Save** to keep your changes or **Cancel** to discard them.",
      ],
      tip: "The pencil next to the title renames the recording and its folder. Removing a lesson from History leaves the files in Finder.",
      duration: 12,
    },
    {
      id: "parts",
      group: "Review your work",
      label: "Merge files",
      title: "Combine parts of a lesson",
      icon: "M6 3H4a2 2 0 0 0-2 2v3a2 2 0 0 0 2 2h3V3ZM7 14H4a2 2 0 0 0-2 2v3a2 2 0 0 0 2 2h3Zm4-8 5 6-5 6m5-6h6",
      action: "files",
      alt: "One transcript containing two numbered parts.",
      steps: [
        "Add the audio and video files together. Drag the rows into the order you want and check the language for each file.",
        "Enable **Merge transcripts**, enter a title, then click **Add to queue**. The transcript will contain a numbered section for each file.",
        "In History, use the **short bars beside the text** to switch parts and select the matching audio or video.",
      ],
      tip: "Keep the original files enabled to have all the source recordings together in the same lesson folder.",
    },
    {
      id: "retry",
      group: "Review your work",
      label: "Transcribe again",
      title: "Try another model or language",
      icon: "M3 10a9 9 0 0 1 15-5l3 3m0-5v5h-5m5 6a9 9 0 0 1-15 5l-3-3m0 5v-5h5",
      action: "history",
      alt: "Transcription settings in History with language, model and audio cleaning.",
      steps: [
        "In **History**, open a recording with audio or video and click **Transcribe…**. If you have edited the text, download a copy first.",
        "Choose the spoken **Language** and a **Model**. For background noise, open **Advanced options** and enable **Audio cleaning**.",
        "Press **Start transcription** and watch the progress bar. You can stop the job from here.",
      ],
      tip: "Missing a model? Select it under Settings → Advanced and confirm with Use selected models.",
    },
    {
      id: "archive",
      group: "Review your work",
      label: "Save and export",
      title: "Find your files and export text",
      icon: "M12 3v12m-5-5 5 5 5-5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4",
      action: "archive",
      alt: "Download menu with plain text, Markdown and HTML formats.",
      steps: [
        "Under **Settings → Archive**, click **Open library…**. Choose the folder containing your lesson folders. History will load them automatically.",
        "Use **Show in Finder** to see a lesson. Rename it in History to change its folder name. Each title must be unique in that library.",
        "Choose **Download** for plain text (TXT), Markdown or HTML. Use **Download audio** or **Download video** for the recording itself.",
      ],
      tip: "Use **Copy library…** to transfer lessons, speakers and bookmarks to an empty location. A TXT alone has no playback timing. Use **Check now** to check for changes or conflicts.",
    },
    {
      id: "models",
      group: "Personalize",
      label: "Models and battery",
      title: "Get ready to work offline",
      icon: "M8 5h8a3 3 0 0 1 3 3v8a3 3 0 0 1-3 3H8a3 3 0 0 1-3-3V8a3 3 0 0 1 3-3ZM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3",
      action: "advanced",
      alt: "Advanced settings with the three selectable transcription models.",
      steps: [
        "A model is what turns speech into text. In **Settings → Advanced**, select one or more. Choose **Nemotron** if you want to see the words live.",
        "Click **Use selected models** while connected to the internet. Only downloaded and enabled models appear in the menus.",
        "Before class, try a short recording. Listen back in **History** to check the volume and move your Mac closer to the speaker if necessary.",
      ],
      tip: "For longer battery life, stay in standard mode. Where available, Faster text shows words sooner but may use more battery and miss punctuation.",
    },
    {
      id: "settings",
      group: "Personalize",
      label: "Language and theme",
      title: "Personalize Transcribo",
      icon: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18v18m3-16v14m3-12v10",
      action: "appearance",
      alt: "The three theme previews in Appearance.",
      steps: [
        "Click the **gear** or press **⌘ ,**. In **General**, choose English or Italian for the app. You can also set a default language for imported files.",
        "For a live recording, set **Spoken language** on the main screen. This can be different from the app language.",
        "In **Appearance**, select **Light**, **Dark** or **System**. The change is saved immediately.",
      ],
      tip: "Run setup again in General to revisit the microphone, archive and models. For blocked microphone access, open System Settings → Privacy & Security → Microphone.",
      duration: 10,
    },
    {
      id: "updates",
      group: "Personalize",
      label: "Updates",
      title: "Check for updates",
      icon: "M12 3a9 9 0 1 0 0 18 9 9 0 1 0 0-18ZM11 11h1v5m-1 0h3m-2-9v.4",
      action: "about",
      alt: "Update preferences with the channel, last check and Check now button.",
      steps: [
        "Open **Settings → About** to see your version. Review the introduction, read **What’s new**, or open the project on GitHub.",
        "Turn on **Automatically check for updates** or click **Check now** when you’re online and not recording. You choose when to install an update.",
        "Enable **Show what’s new after an update** to read the changes the first time you open a new version.",
      ],
      tip: "Beta and stable versions have separate channels. If the beta channel is unavailable, you can still record and transcribe with your downloaded models.",
    },
  ].filter(topic => topic.id !== 'voices' || $('#liveSpeakers'));
  const destinations = {
    live: 'Go to live controls', files: 'Go to files', history: 'Open History',
    archive: 'Open Archive', advanced: 'Open Advanced', appearance: 'Open Appearance', about: 'Open About',
  };
  const nav = $('#guideTopics');
  const search = $('#guideQuery');
  const page = $('#guidePage');
  const preview = $('#guidePreview');
  const image = $('#guideImage');
  const video = $('#guideVideo');
  const expand = $('#guideExpand');
  const notice = $('#guideMediaNotice');
  const action = $('#guideAction');
  const prev = $('#guidePrev');
  const next = $('#guideNext');
  let active = topics[0];
  let matches = topics;

  // Keep the text selectable. Only the marked control names are emphasized.
  function step(text) {
    const row = document.createElement('li');
    t(text).split('**').forEach((part, index) => {
      if (index % 2) {
        const name = document.createElement('strong');
        name.textContent = part;
        row.append(name);
      } else row.append(part);
    });
    return row;
  }

  function buildIndex() {
    nav.replaceChildren();
    let group;
    for (const topic of topics) {
      if (group !== topic.group) {
        group = topic.group;
        const heading = document.createElement('h3');
        heading.textContent = t(group);
        nav.append(heading);
      }
      const button = document.createElement('button');
      button.type = 'button';
      button.setAttribute('aria-controls', 'guidePage');
      button.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"
        stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${topic.icon}"/></svg>`;
      button.append(t(topic.label));
      button.onclick = () => select(topic);
      topic.button = button;
      nav.append(button);
    }
    search.placeholder = t('Search the guide');
  }

  function setExpanded(value) {
    dialog.classList.toggle('guide-expanded', value);
    expand.setAttribute('aria-pressed', String(value));
    expand.title = t(value ? 'Reduce preview' : 'Expand preview');
    expand.setAttribute('aria-label', expand.title);
  }

  function resetVideo() {
    if (video.hasAttribute('src')) {
      video.pause();
      video.removeAttribute('src');
      video.load();
    }
    video.hidden = true;
    preview.hidden = false;
  }

  function mediaPath(ext) {
    return dialog.dataset.media + document.documentElement.lang + '/' + active.id + '.' + ext;
  }

  function select(topic, reveal = false) {
    resetVideo();
    active = topic;
    setExpanded(false);
    for (const item of topics) {
      if (item === active) item.button.setAttribute('aria-current', 'page');
      else item.button.removeAttribute('aria-current');
    }
    if (reveal) topic.button.scrollIntoView({ block: 'nearest' });
    $('#guideTitle').textContent = t(topic.title);
    notice.textContent = '';
    image.alt = t(topic.alt);
    image.src = mediaPath('png');
    const play = t('Watch demo · {topic}', { topic: t(topic.title) });
    preview.setAttribute('aria-label', topic.duration ? play : t('Expand preview') + ' · ' + image.alt);
    video.setAttribute('aria-label', play);
    $('#guidePlay').hidden = !topic.duration;
    $('#guideDuration').textContent = topic.duration ? '0:' + topic.duration : '';
    $('#guideSteps').replaceChildren(...topic.steps.map(step));
    $('#guideHint').textContent = t(topic.tip);
    action.querySelector('span').textContent = t(destinations[topic.action]);
    const index = topics.indexOf(topic);
    $('#guidePosition').textContent = (index + 1) + ' / ' + topics.length;
    prev.disabled = index === 0;
    next.disabled = index === topics.length - 1;
    prev.title = index ? t(topics[index - 1].title) : '';
    next.title = next.disabled ? '' : t(topics[index + 1].title);
    page.scrollTop = 0;
  }

  const normalize = value => value.toLocaleLowerCase().normalize('NFD').replace(/\p{M}|\*/gu, '');
  function filter() {
    const words = normalize(search.value.trim()).split(/\s+/);
    matches = topics.filter(topic => {
      const content = normalize([topic.label, topic.title, ...topic.steps, topic.tip].map(text => t(text)).join(' '));
      return words.every(word => content.includes(word));
    });
    for (const topic of topics) topic.button.hidden = !matches.includes(topic);
    for (const heading of nav.querySelectorAll('h3')) heading.hidden = !!search.value.trim();
    $('#guideNoResults').hidden = matches.length > 0;
    nav.hidden = !matches.length;
    nav.scrollTop = 0;
    if (matches.length && !matches.includes(active)) select(matches[0]);
  }

  function browse(offset) {
    if (search.value) {
      search.value = '';
      filter();
    }
    const topic = topics[topics.indexOf(active) + offset];
    if (topic) select(topic, true);
  }
  prev.onclick = () => browse(-1);
  next.onclick = () => browse(1);
  search.oninput = filter;
  $('#guideClear').onclick = () => {
    search.value = '';
    filter();
    search.focus();
  };
  search.onkeydown = event => {
    if ((event.key === 'Enter' || event.key === 'ArrowDown') && matches.length) {
      event.preventDefault();
      matches[0].button.focus();
      select(matches[0]);
    }
  };
  nav.onkeydown = event => {
    const index = matches.findIndex(topic => topic.button === event.target);
    if (index < 0) return;
    const target = { ArrowUp: index - 1, ArrowDown: index + 1, Home: 0, End: matches.length - 1 }[event.key];
    if (target === undefined) return;
    event.preventDefault();
    const topic = matches[(target + matches.length) % matches.length];
    topic.button.focus();
    select(topic);
  };
  function toggleSize() {
    setExpanded(!dialog.classList.contains('guide-expanded'));
    page.scrollTop = 0;
    expand.focus({ preventScroll: true });
  }
  expand.onclick = toggleSize;
  preview.onclick = async () => {
    if (!active.duration) return toggleSize();
    notice.textContent = '';
    const src = mediaPath('mp4');
    video.src = src;
    video.hidden = false;
    preview.hidden = true;
    video.focus({ preventScroll: true });
    try {
      await video.play();
    } catch (error) {
      if (error.name === 'AbortError' || video.getAttribute('src') !== src) return;
      resetVideo();
      notice.textContent = t('The demo is unavailable. Follow the steps below.');
    }
  };
  image.onerror = () => { notice.textContent = t('Preview unavailable.'); };
  video.onended = () => {
    const focused = document.activeElement === video;
    resetVideo();
    if (focused) preview.focus({ preventScroll: true });
  };
  dialog.addEventListener('keydown', event => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'f') {
      event.preventDefault();
      setExpanded(false);
      search.focus();
      search.select();
    } else if (event.key === 'Escape' && dialog.classList.contains('guide-expanded')) {
      event.preventDefault();
      toggleSize();
    } else if (event.key === 'Escape' && event.target === search && search.value) {
      event.preventDefault();
      $('#guideClear').click();
    }
  });
  action.onclick = () => {
    dialog.close();
    if (active.action === 'history') $('#showLectureHistory').click();
    else if (active.action === 'files' || active.action === 'live') {
      setDrawer(true);
      const target = active.action === 'live' ? $('.recording-settings') : $('#dropzone');
      target.scrollIntoView({ block: 'center' });
    } else showDesktopSettings(active.action);
  };
  $('#showGuide').onclick = () => {
    search.value = '';
    buildIndex();
    filter();
    dialog.showModal();
    select(active, true);
  };
  $('#guideClose').onclick = () => dialog.close();
  dialog.addEventListener('click', event => {
    if (event.target === dialog) dialog.close();
  });
  dialog.addEventListener('close', () => {
    resetVideo();
    setExpanded(false);
  });
  window.addEventListener('transcribo:interface-language', () => {
    if (!dialog.open) return;
    buildIndex();
    filter();
    select(active, true);
  });
})();
