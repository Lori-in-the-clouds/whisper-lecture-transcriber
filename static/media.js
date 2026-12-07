// Media players round timestamps when seeking to a segment boundary.
const playbackTimeTolerance = 0.001;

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
    this.select.closest('label').classList.toggle('is-hidden', this.parts.length < 2);
    this.panel.classList.toggle('is-hidden', !source?.url && this.parts.length < 2);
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

  bindText(container, part, text, cues = [], highlights = []) {
    const playable = Boolean(this.parts[part]?.url);
    const signature = JSON.stringify([this.key, part, playable, text, cues, highlights, document.documentElement.lang]);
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
    for (const cue of playable ? cues : []) {
      if (!Number.isInteger(cue.from) || !Number.isInteger(cue.to) || cue.from < cursor ||
          cue.to <= cue.from || cue.to > characters.length || cue.end <= cue.start) continue;
      appendText(fragment, cursor, cue.from);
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
      fragment.append(button);
      buttons.push({ ...cue, button });
      cursor = cue.to;
    }
    appendText(fragment, cursor, characters.length);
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
