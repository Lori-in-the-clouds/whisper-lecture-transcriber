// Media players round timestamps when seeking to a segment boundary.
const playbackTimeTolerance = 0.001;

const speakerColors = [
  ['#1d4ed8', '#93c5fd'], ['#9d174d', '#f9a8d4'], ['#047857', '#86efac'],
  ['#6d28d9', '#c4b5fd'], ['#9a3412', '#fdba74'], ['#0e7490', '#67e8f9'],
];

function speakerTurn(speaker, label) {
  const turn = document.createElement('span');
  turn.className = 'speaker-turn';
  if (speaker > 0) {
    const hue = (speaker * 137.508 + 203) % 360;
    const [light, dark] = speakerColors[speaker - 1] || [`hsl(${hue} 70% 29%)`, `hsl(${hue} 70% 71%)`];
    turn.style.setProperty('--speaker-light', light);
    turn.style.setProperty('--speaker-dark', dark);
  }
  const name = document.createElement('strong');
  name.className = 'speaker-label';
  name.textContent = `${label}: `;
  turn.append(name);
  return turn;
}

class MediaPlayback {
  constructor(panel, scrollHost, onPartChange = () => {}) {
    this.panel = panel;
    this.scrollHost = scrollHost;
    this.onPartChange = onPartChange;
    this.audio = panel.querySelector('audio');
    this.video = panel.querySelector('video');
    this.select = panel.querySelector('select');
    this.reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
    this.error = panel.querySelector('.media-error');
    this.displays = new WeakMap();
    this.cues = new Map();
    this.parts = [];
    this.part = 0;
    this.showPartSelect = true;
    this.select.onchange = () => this.choosePart(Number(this.select.value));
    for (const player of [this.audio, this.video]) {
      for (const event of ['timeupdate', 'seeked', 'seeking', 'play', 'ended', 'emptied']) {
        player.addEventListener(event, () => {
          if (player === this.player) this.highlight(event === 'seeking' || event === 'seeked');
        });
      }
      player.addEventListener('error', () => {
        if (player === this.player && player.hasAttribute('src')) this.error.classList.remove('is-hidden');
      });
    }
  }

  setParts(key, parts, initialPart = 0) {
    if (key !== this.key) {
      this.key = key;
      this.part = initialPart;
      this.cues.clear();
    }
    this.parts = parts;
    if (this.part >= parts.length) this.part = 0;
    const labels = parts.map((_, index) => t('Part {number}', { number: index + 1 }));
    const signature = labels.join('|');
    if (this.select.dataset.parts !== signature) {
      this.select.dataset.parts = signature;
      this.select.replaceChildren(...labels.map((label, index) => new Option(label, index)));
    }
    this.updatePlayer();
  }

  choosePart(part) {
    if (!this.parts[part] || part === this.part) return;
    this.part = part;
    this.updatePlayer();
    this.onPartChange();
  }

  updatePlayer() {
    const source = this.parts[this.part];
    this.select.value = this.part;
    const hasInlineSelector = this.showPartSelect && this.parts.length > 1;
    this.select.closest('label').classList.toggle('is-hidden', !hasInlineSelector);
    this.panel.classList.toggle('is-hidden', !source?.url && !hasInlineSelector);
    const player = source?.url ? (source.kind === 'video' ? this.video : this.audio) : null;
    this.player = player;
    for (const element of [this.audio, this.video]) {
      element.classList.toggle('is-hidden', element !== player);
      if (element !== player && element.hasAttribute('src')) {
        element.pause();
        element.removeAttribute('src');
        element.load();
      }
    }
    if (player && player.getAttribute('src') !== source.url) {
      player.src = source.url;
      this.error.classList.add('is-hidden');
    }
    if (!player) this.error.classList.add('is-hidden');
    this.highlight();
  }

  // The microphone has no seek targets. Keep completed turns and append to
  // the active one without replacing the document on each partial result.
  bindLiveText(container, { id, text = '', speakerCues = [], speakers = {} }) {
    const previous = this.displays.get(container);
    const key = id + ':' + document.documentElement.lang;
    const cache = previous?.liveKey === key ? previous : { liveKey: key, text: '', offsets: [0], runs: [] };
    if (cache !== previous) container.replaceChildren();
    this.cues.clear();
    // Swift offsets count Unicode scalars, JS slices use UTF-16 code units.
    const { offsets, runs } = cache;
    if (!text.startsWith(cache.text)) offsets.length = 1;
    for (const char of text.slice(offsets.at(-1))) offsets.push(offsets.at(-1) + char.length);
    cache.text = text;
    const next = [];
    let cursor = 0;
    const add = (label, speaker, end) => {
      if (end <= cursor) return;
      const last = next.at(-1);
      if (last && last.label === label && last.speaker === speaker) last.end = end;
      else next.push({ label, speaker, start: cursor, end });
      cursor = end;
    };
    const gap = end => {
      const last = next.at(-1);
      if (last && !/[\p{L}\p{N}]/u.test(text.slice(offsets[cursor], offsets[end]))) {
        add(last.label, last.speaker, end);
      } else add('', null, end);
    };
    for (const cue of speakerCues) {
      if (cue.from < cursor || cue.to <= cue.from || cue.to >= offsets.length) continue;
      gap(cue.from);
      const name = speakers[cue.speaker] || '';
      const uncertain = t('Speaker uncertain');
      const label = cue.uncertain ? (name ? `${name} (${uncertain})` : uncertain) : name;
      add(label, cue.speaker, cue.to);
    }
    gap(offsets.length - 1);
    next.forEach(({ label, speaker, start, end }, index) => {
      let run = runs[index];
      if (!run || run.label !== label || run.speaker !== speaker) {
        const content = document.createTextNode('');
        const node = label ? speakerTurn(speaker, label) : content;
        if (label) node.append(content);
        if (run) run.node.replaceWith(node);
        else container.append(node);
        run = runs[index] = { label, speaker, node, content };
      }
      const value = text.slice(offsets[start], offsets[end]);
      if (run.content.data !== value) {
        if (value.startsWith(run.content.data)) run.content.appendData(value.slice(run.content.length));
        else run.content.data = value;
      }
    });
    while (runs.length > next.length) runs.pop().node.remove();
    this.displays.set(container, cache);
  }

  bindText(container, part, text, cues = [], highlights = [], speakers) {
    const playable = Boolean(this.parts[part]?.url);
    const hasSpeakerTurns = Boolean(speakers && cues.some(({ speaker, uncertain }) => speaker || uncertain));
    const signature = JSON.stringify([this.key, part, playable, text, cues, highlights, speakers, document.documentElement.lang]);
    const previous = this.displays.get(container);
    if (previous?.signature === signature) {
      this.cues.set(part, previous.buttons);
      return;
    }
    const fragment = document.createDocumentFragment();
    const characters = Array.from(text);
    const buttons = [];
    let cursor = 0;
    let matchIndex = 0;
    let activeTurn = null;
    let currentSpeaker = null;
    const appendText = (parent, start, end) => {
      while (matchIndex < highlights.length && highlights[matchIndex].to <= start) matchIndex++;
      for (let index = matchIndex; index < highlights.length && highlights[index].from < end; index++) {
        const match = highlights[index];
        const first = Math.max(start, match.from);
        const last = Math.min(end, match.to);
        if (first >= last) continue;
        parent.append(localizeTranscriptText(characters.slice(start, first).join('')));
        const mark = document.createElement('mark');
        mark.className = 'review-match';
        mark.dataset.reviewMatch = match.index;
        mark.textContent = characters.slice(first, last).join('');
        parent.append(mark);
        start = last;
      }
      parent.append(localizeTranscriptText(characters.slice(start, end).join('')));
    };
    for (const cue of playable || hasSpeakerTurns ? cues : []) {
      if (!Number.isInteger(cue.from) || !Number.isInteger(cue.to) || cue.from < cursor ||
          cue.to <= cue.from || cue.to > characters.length || cue.end <= cue.start) continue;
      if (hasSpeakerTurns) {
        const speaker = cue.speaker || (cue.uncertain ? 0 : null);
        const key = `${speaker}:${Boolean(cue.uncertain)}`;
        const gapHasWords = /[\p{L}\p{N}]/u.test(characters.slice(cursor, cue.from).join(''));
        const continues = activeTurn && currentSpeaker === key && !gapHasWords;
        appendText(activeTurn && !gapHasWords ? activeTurn : fragment, cursor, cue.from);
        if (!continues) {
          const label = speakers[speaker] || `Speaker ${speaker}`;
          const uncertain = t('Speaker uncertain');
          activeTurn = speaker === null ? null : speakerTurn(speaker,
            speaker === 0 ? uncertain : cue.uncertain ? `${label} (${uncertain})` : label);
          if (activeTurn) fragment.append(activeTurn);
        }
        currentSpeaker = key;
      } else {
        appendText(fragment, cursor, cue.from);
      }
      const target = activeTurn || fragment;
      if (!playable) {
        appendText(target, cue.from, cue.to);
        cursor = cue.to;
        continue;
      }
      const button = document.createElement('span');
      button.className = 'transcript-cue';
      button.tabIndex = 0;
      button.setAttribute('role', 'button');
      appendText(button, cue.from, cue.to);
      button.title = t('Jump to {time}', { time: this.timestamp(cue.start) });
      button.onclick = () => this.seek(part, cue.start);
      button.onkeydown = (event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          this.seek(part, cue.start);
        }
      };
      target.append(button);
      buttons.push({ ...cue, button });
      cursor = cue.to;
    }
    const trailingTurn = activeTurn && !/[\p{L}\p{N}]/u.test(characters.slice(cursor).join(''));
    appendText(trailingTurn ? activeTurn : fragment, cursor, characters.length);
    container.replaceChildren(fragment);
    this.displays.set(container, { signature, buttons });
    this.cues.set(part, buttons);
  }

  timestamp(time) {
    const seconds = Math.floor(time);
    return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
  }

  seek(part, time) {
    const playing = Boolean(this.player && !this.player.paused);
    this.choosePart(part);
    const player = this.player;
    if (!player) return;
    const source = player.getAttribute('src');
    const jump = () => {
      if (this.player !== player || player.getAttribute('src') !== source) return;
      player.currentTime = time;
      if (playing && player.paused) player.play().catch(() => {});
      this.highlight();
    };
    if (player.readyState) jump();
    else player.addEventListener('loadedmetadata', jump, { once: true });
  }

  highlight(seeking = false) {
    const cues = this.cues.get(this.part) || [];
    const time = this.player && !this.player.ended ? this.player.currentTime + playbackTimeTolerance : -1;
    let left = 0;
    let right = cues.length;
    while (left < right) {
      const middle = (left + right) >> 1;
      if (cues[middle].start <= time) left = middle + 1;
      else right = middle;
    }
    const cue = cues[left - 1];
    const active = cue && time < cue.end ? cue.button : null;
    if (active !== this.active) {
      this.active?.classList.remove('is-spoken');
      this.active = active;
    } else if (!seeking) return;
    if (!active) return;
    active.classList.add('is-spoken');
    if (!this.player || (this.player.paused && !seeking)) return;
    const viewport = this.scrollHost.getBoundingClientRect();
    const line = active.getBoundingClientRect();
    const height = this.scrollHost.clientHeight;
    if (height && (seeking || line.top < viewport.top || line.bottom > viewport.top + height * 0.76)) {
      this.scrollHost.scrollTo({
        top: this.scrollHost.scrollTop + line.top - viewport.top - height * 0.38,
        behavior: seeking || this.reducedMotion.matches ? 'instant' : 'smooth',
      });
    }
  }
}
