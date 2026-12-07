from bisect import bisect_right
from difflib import SequenceMatcher
from os.path import commonprefix
import re
import unicodedata


def _fold(text: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(char))


def find_text(text: str, query: str):
    """Return original Unicode character offsets, including combining accents."""
    needle = _fold(query)
    if not needle:
        return
    if text.isascii():
        for match in re.finditer(re.escape(needle), text.lower()):
            yield match.span()
        return
    starts = []
    ends = []
    characters = []
    for match in re.finditer(r".", text, re.DOTALL):
        folded = _fold(match[0])
        if not folded and ends:
            ends[-1] = match.end()
        starts.extend([match.start()] * len(folded))
        ends.extend([match.end()] * len(folded))
        characters.append(folded)
    folded_text = "".join(characters)
    previous_end = 0
    for match in re.finditer(re.escape(needle), folded_text):
        start, end = starts[match.start()], ends[match.end() - 1]
        if start >= previous_end:
            yield start, end
            previous_end = end


def _text_edits(original: str, edited: str):
    # Skip unchanged edges before diffing. Long recordings often have several
    # minutes of identical text before and after the user's changes.
    prefix = len(commonprefix([original, edited]))
    suffix = len(commonprefix([original[prefix:][::-1], edited[prefix:][::-1]]))
    old_end, new_end = len(original) - suffix, len(edited) - suffix
    if prefix:
        yield 0, prefix, 0, prefix
    old = list(re.finditer(r"\S+|\s+", original[prefix:old_end]))
    new = list(re.finditer(r"\S+|\s+", edited[prefix:new_end]))
    old_offsets = [prefix + token.start() for token in old] + [old_end]
    new_offsets = [prefix + token.start() for token in new] + [new_end]
    matcher = SequenceMatcher(a=[token[0] for token in old], b=[token[0] for token in new])
    for _, first, last, start, end in matcher.get_opcodes():
        yield old_offsets[first], old_offsets[last], new_offsets[start], new_offsets[end]
    if suffix:
        yield old_end, len(original), new_end, len(edited)


def retime_edited_text(original: str, edited: str, cues: list[dict]) -> list[dict]:
    """Keep the original audio bounds and remap their character offsets."""
    if not cues or not edited:
        return []
    starts = [cue["from"] for cue in cues]
    ends = [cue["to"] for cue in cues]
    ranges = {}

    def remember(index: int, start: int, end: int) -> None:
        if start < end:
            previous = ranges.get(index)
            ranges[index] = (previous[0] if previous else start, end)

    for first, last, start, end in _text_edits(original, edited):
        if start == end:
            continue
        if first == last:
            following = bisect_right(starts, first)
            previous = max(0, following - 1)
            nearest = previous
            if following < len(starts) and starts[following] - first < max(0, first - ends[previous]):
                nearest = following
            remember(nearest, start, end)
            continue
        index = bisect_right(ends, first)
        while index < len(cues) and starts[index] < last:
            # A replacement spanning several cues keeps them in order and
            # shares the replacement range in proportion to the original.
            left = max(first, starts[index]) - first
            right = min(last, ends[index]) - first
            remember(index, start + left * (end - start) // (last - first),
                     start + right * (end - start) // (last - first))
            index += 1

    updated = []
    for index, (start, end) in sorted(ranges.items()):
        span = edited[start:end]
        if span.strip():
            updated.append({**cues[index], "from": start + len(span) - len(span.lstrip()),
                            "to": start + len(span.rstrip())})
    return updated
