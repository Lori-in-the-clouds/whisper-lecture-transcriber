import math
import re
import unicodedata


def _normalized(text: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFKC", text).casefold() if char.isalnum())


def timed_cues(text: str, words: list[dict], *, group_words: bool = True) -> list[dict]:
    """Map decoder timings back to the original text, then group readable phrases."""
    tokens = [
        match for match in re.finditer(r"\[UNTRANSCRIBED AUDIO [^\]]+\]|\S+", text)
        if not match[0].startswith("[UNTRANSCRIBED AUDIO ") and _normalized(match[0])
    ]
    normalized = [_normalized(token[0]) for token in tokens]
    cursor = 0
    cues = []
    cue = None
    count = 0
    previous_index = -2
    previous_end = 0.0
    for word in words:
        if not isinstance(word, dict) or not isinstance(word.get("word"), str):
            continue
        start, end = word.get("startTime"), word.get("endTime")
        if (type(start) not in (int, float) or type(end) not in (int, float)
                or not math.isfinite(start) or not math.isfinite(end) or start < 0 or end < start):
            continue
        key = _normalized(word["word"])
        if not key:
            continue
        index = next((index for index in range(cursor, min(len(tokens), cursor + 5)) if normalized[index] == key), None)
        if index is None:
            continue
        token = tokens[index]
        cursor = index + 1
        if not group_words:
            cues.append({"from": token.start(), "to": token.end(), "start": start, "end": max(end, start + 0.001)})
            continue
        if end < previous_end - 0.1 and index != previous_index + 1:
            continue
        separate = (cue is None or index != previous_index + 1 or start - previous_end > 0.75
                    or count >= 12 or end - cue["start"] > 4
                    or text[cue["to"] - 1] in ".?!…" or not text[cue["to"]:token.start()].isspace())
        if separate:
            start = max(start, previous_end)
            cue = {"from": token.start(), "to": token.end(), "start": start, "end": max(end, start + 0.06)}
            cues.append(cue)
            count = 1
        else:
            cue["to"] = token.end()
            cue["end"] = max(cue["end"], end)
            count += 1
        previous_end = cue["end"]
        previous_index = index
    return cues
