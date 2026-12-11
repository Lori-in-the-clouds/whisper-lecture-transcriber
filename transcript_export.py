"""Serialize completed transcripts without changing their live plain-text content."""

from collections.abc import Sequence
from html import escape

from speaker_diarization import speaker_color


OUTPUT_MIME_TYPES = {
    "txt": "text/plain; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "html": "text/html; charset=utf-8",
}


def _speaker_runs(text: str, cues: list[dict]):
    """Keep contiguous same-speaker cues in one turn, with all text present."""
    cursor = 0
    run = None
    for cue in cues:
        speaker, uncertain = cue.get("speaker"), cue.get("uncertain", False)
        if not speaker and not uncertain:
            continue
        start, end = cue["from"], cue["to"]
        if not cursor <= start < end <= len(text):
            continue
        same_turn = run and (speaker, uncertain) == run[2:] and not text[cursor:start].strip()
        if same_turn:
            run = (run[0], end, speaker, uncertain)
        else:
            if run:
                yield text[run[0]:run[1]], run[2], run[3]
            if text[cursor:start].strip():
                yield text[cursor:start], None, False
            run = (start, end, speaker, uncertain)
        cursor = end
    if run:
        yield text[run[0]:run[1]], run[2], run[3]
    if text[cursor:].strip():
        yield text[cursor:], None, False


def _render_speakers(text: str, cues: list[dict], labels: dict[str, str], *,
                     html: bool, uncertain_label: str) -> str:
    if not any(cue.get("speaker") or cue.get("uncertain") for cue in cues):
        return escape(text) if html else text
    lines = []
    for passage, speaker, uncertain in _speaker_runs(text, cues):
        label = labels.get(str(speaker), f"Speaker {speaker}") if speaker else ""
        if uncertain:
            label = f"{label} ({uncertain_label})" if label else uncertain_label
        passage = passage.strip()
        if not html:
            lines.append(f"{label}: {passage}" if label else passage)
        elif not label:
            lines.append(escape(passage))
        else:
            color = speaker_color(speaker) if speaker else "#4b5563"
            lines.append(f'<span class="speaker-turn" style="color:{color}">'
                         f'<strong>{escape(label)}:</strong> {escape(passage)}</span>')
    return "\n".join(lines)


def render_transcript(texts: Sequence[str], output_format: str = "txt", *,
                      merged: bool = False, title: str = "Transcript",
                      language: str = "auto", part_languages: Sequence[str] | None = None,
                      part_heading: str = "Part {number}",
                      speaker_cues: list[list[dict]] | None = None,
                      speakers: dict[str, str] | None = None,
                      uncertain_label: str = "Speaker uncertain") -> str:
    if output_format not in OUTPUT_MIME_TYPES:
        raise ValueError("Unsupported output format")
    texts = [text.strip() for text in texts]
    if output_format in {"txt", "md"}:
        sections = []
        for index, text in enumerate(texts, 1):
            heading = ""
            if merged:
                label = part_heading.format(number=index)
                heading = (f"# {label}\n\n" if output_format == "md" else
                           f"-----------------\n{label}\n-----------------\n\n")
            cues = speaker_cues[index - 1] if speaker_cues and index <= len(speaker_cues) else []
            sections.append(heading + _render_speakers(text, cues, speakers or {}, html=False,
                                                      uncertain_label=uncertain_label))
        return "\n\n".join(sections) + "\n"

    sections = []
    for index, text in enumerate(texts, 1):
        heading = f"<h1>{escape(part_heading.format(number=index))}</h1>\n" if merged else ""
        part_language = part_languages[index - 1] if part_languages is not None else "auto"
        part_lang = f' lang="{escape(part_language, quote=True)}"' if part_language != "auto" else ""
        cues = speaker_cues[index - 1] if speaker_cues and index <= len(speaker_cues) else []
        content = _render_speakers(text, cues, speakers or {}, html=True, uncertain_label=uncertain_label)
        sections.append(f'<section>\n{heading}<div class="transcript"{part_lang}>{content}</div>\n</section>')
    lang = f' lang="{escape(language, quote=True)}"' if language != "auto" else ""
    content = "\n".join(sections)
    return f'''<!doctype html>
<html{lang}>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<style>
body {{ max-width: 800px; margin: 48px auto; padding: 0 24px; color: #1d1d1f;
       background: #fff; font: 17px/1.7 system-ui, sans-serif; }}
section + section {{ margin-top: 48px; }}
h1 {{ font-size: 1.7em; line-height: 1.2; break-after: avoid; }}
.transcript {{ white-space: pre-wrap; overflow-wrap: anywhere; }}
@media print {{ body {{ max-width: none; margin: 0; padding: 0; font-size: 12pt; }} }}
</style>
</head>
<body>
{content}
</body>
</html>
'''
