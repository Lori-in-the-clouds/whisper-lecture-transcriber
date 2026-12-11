"""Assign transcript ranges to anonymous speakers on a shared audio timeline."""

import math
from bisect import bisect_left, bisect_right
from itertools import accumulate


SPEAKER_COLORS = ("#1d4ed8", "#9d174d", "#047857", "#6d28d9", "#9a3412", "#0e7490")


def speaker_color(number: int) -> str:
    if number <= len(SPEAKER_COLORS):
        return SPEAKER_COLORS[number - 1]
    hue = (number * 137.508 + 203) % 360
    return f"hsl({hue:.1f} 70% 29%)"


def _is_time(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def _valid_turns(turns: list[dict]) -> list[tuple[float, float, str]]:
    spans = []
    for turn in turns:
        if not isinstance(turn, dict):
            continue
        start, end, speaker = (turn.get(key) for key in ("start", "end", "speaker"))
        if _is_time(start) and _is_time(end) and start < end and isinstance(speaker, str) and speaker:
            spans.append((start, end, speaker))
    return sorted(spans, key=lambda span: (span[0], span[1], span[2]))


def _speaker_overlap(spans, start: float, end: float) -> dict[str, float]:
    # Intervals are sorted. Track their union per speaker to handle duplicated
    # output across model windows without giving that speaker extra weight.
    overlap = {}
    seen_ends = {}
    for first, last, speaker in spans:
        left, right = max(first, start, seen_ends.get(speaker, 0.0)), min(last, end)
        if left < right:
            overlap[speaker] = overlap.get(speaker, 0.0) + right - left
            seen_ends[speaker] = right
    return overlap


def _group_words(text: str, words: list[dict]) -> list[dict]:
    cues = []
    count = 0
    for word in words:
        previous = cues[-1] if cues else None
        split = (
            previous is None
            or previous.get("speaker") != word.get("speaker")
            or previous.get("uncertain") != word.get("uncertain")
            or word["start"] - previous["end"] > 0.75
            or count >= 12
            or word["end"] - previous["start"] > 4
            or text[previous["to"] - 1] in ".?!…"
            or not text[previous["to"]:word["from"]].isspace()
        )
        if split:
            start = max(word["start"], previous["end"]) if previous else word["start"]
            cues.append({**word, "start": start, "end": max(word["end"], start + 0.001)})
            count = 1
        else:
            previous["to"] = word["to"]
            previous["end"] = max(previous["end"], word["end"])
            count += 1
    return cues


def assign_speakers(cues_by_part: list[list[dict]], turns: list[dict],
                    offsets: list[float | None] | None = None, *,
                    approximate: bool | list[bool] = False,
                    texts: list[str] | None = None, smooth_live_gaps: bool = False) -> tuple[list[list[dict]], dict[str, str]]:
    """Return local playback cues and labels based on the joined audio timeline.

    An offset of None leaves a part without audio untouched. Word-level cues
    are grouped after attribution when the associated part texts are supplied.
    """
    spans = _valid_turns(turns)
    if not spans:
        return cues_by_part, {}
    starts = [first for first, _, _ in spans]
    seen_ends = list(accumulate((last for _, last, _ in spans), max))
    order = dict.fromkeys(speaker for _, _, speaker in spans)
    numbers = {speaker: index for index, speaker in enumerate(order, 1)}
    if offsets is None:
        offsets = [0.0] * len(cues_by_part)
    if isinstance(approximate, bool):
        approximate = [approximate] * len(cues_by_part)

    result = []
    for index, cues in enumerate(cues_by_part):
        offset = offsets[index]
        if offset is None:
            result.append(cues)
            continue
        assigned = []
        gaps = []
        for cue in cues:
            start, end = cue["start"] + offset, cue["end"] + offset
            first = bisect_right(seen_ends, start)
            last = bisect_left(starts, end)
            overlap = _speaker_overlap(spans[first:last], start, end)
            ranked = sorted(overlap, key=lambda speaker: (-overlap[speaker], numbers[speaker]))
            updated = {key: value for key, value in cue.items() if key not in {"speaker", "uncertain"}}
            if not ranked or overlap[ranked[0]] < (end - start) * 0.5:
                updated["uncertain"] = True
                if smooth_live_gaps and not ranked and end - start <= 0.30:
                    gaps.append(len(assigned))
            else:
                leading = overlap[ranked[0]]
                competing = overlap[ranked[1]] if len(ranked) > 1 else 0
                if competing < 0.75 * leading:
                    updated["speaker"] = numbers[ranked[0]]
                if competing >= (0.15 if approximate[index] else 0.25) * leading:
                    updated["uncertain"] = True
            assigned.append(updated)
        # Mirror the microphone preview. Never smooth competing voices or
        # fill a longer pause between otherwise identical labels.
        for gap in gaps:
            if gap == 0 or gap == len(assigned) - 1:
                continue
            left, current, right = assigned[gap - 1:gap + 2]
            if (left.get("speaker") and left["speaker"] == right.get("speaker")
                    and not left.get("uncertain") and not right.get("uncertain")
                    and current["start"] - left["end"] <= 0.20 and right["start"] - current["end"] <= 0.20):
                current["speaker"] = left["speaker"]
                current.pop("uncertain")
        if texts is not None and not approximate[index]:
            assigned = _group_words(texts[index], assigned)
        result.append(assigned)
    used = {cue["speaker"] for cues in result for cue in cues if "speaker" in cue}
    return result, {str(number): f"Speaker {number}" for number in sorted(used)}
