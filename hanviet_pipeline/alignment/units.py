"""Source offsets for the sentence and clause boundaries used in alignment."""

import csv
import re
import unicodedata
from functools import lru_cache


GENRES = {"poetry", "prose", "phu", "mixed"}
ABBREVIATION = re.compile(r"\b(?:TS|GS|PGS|ThS|TP|Q|tr|vd)\.$", re.I)
CLOSING = dict(zip('（(「『“‘«［【[', '）)」』”’»］】]'))
QUOTE_END = set('」』”’»')
HAN_END = "。！？；"
VIET_END = ".!?…;"
HAN_TOKEN = re.compile(r"\[MASK\]|[^\W\d_]")
AM_TOKEN = re.compile(r"\[MASK\]|[^\W\d_]+")


def inline_delimiters(text, start, end):
    """Protect short, balanced spans. An orphan OCR quote cannot hide later stops."""
    opened, pairs = [], {}
    for index in range(start, end):
        char = text[index]
        if char == "\f":
            opened.clear()
        elif char in CLOSING:
            opened.append((index, CLOSING[char]))
        elif opened and char == opened[-1][1]:
            left, _ = opened.pop()
            if index - left <= 400:
                pairs[left] = index
    return pairs


def sentence_spans(text, start, end, kind, *, split_quotes=False):
    """Suggest boundaries in punctuation, keeping OCR line wraps within a unit."""
    mark = HAN_END if kind == "han" else VIET_END
    closing = set(CLOSING.values()) | {'"'}
    cursor, index = start, start
    pairs = inline_delimiters(text, start, end)
    stack = []
    trailing_note = False
    while index < end:
        char = text[index]
        if index in pairs:
            stack.append(pairs[index])
        elif stack and index == stack[-1]:
            stack.pop()

        stop = index + 1
        if char in mark:
            while stop < end and text[stop] in mark:
                stop += 1
            if stack:
                is_quote = len(stack) == 1 and text[stack[0]] in QUOTE_END
                closes_quote = is_quote and stop == stack[0]
                if not closes_quote and not (split_quotes and is_quote):
                    index = stop
                    continue
                if closes_quote:
                    stack.pop()
            while stop < end and text[stop] in closing:
                stop += 1
            if kind != "han" and (
                (stop < end and not (text[stop].isspace() or text[stop].isupper()))
                or (char == "." and ABBREVIATION.search(text[max(cursor, index - 5):stop]))
            ):
                index = stop
                continue
            suffix = re.match(r"[ \t]+(?=[（(])", text[stop:end]) if kind != "han" else None
            if suffix and stop + suffix.end() in pairs:
                trailing_note = True
                index = stop
                continue
        elif char in "）)" and trailing_note and not stack:
            trailing_note = False
            following = text[stop:end].lstrip()
            if following and not following[0].isupper():
                index = stop
                continue
        else:
            index = stop
            continue

        if text[cursor:stop].strip():
            yield cursor, stop
        cursor = index = stop

    if text[cursor:end].strip():
        yield cursor, end


def reviewed_spans(text, start, end, cuts):
    """Use explicitly reviewed offsets within the selected body of one version."""
    if not isinstance(cuts, list) or any(type(cut) is not int for cut in cuts):
        raise ValueError("cuts cần là danh sách offset ký tự.")
    bounds = [start, *cuts, end]
    spans = list(zip(bounds, bounds[1:]))
    if any(left >= right or not text[left:right].strip() for left, right in spans):
        raise ValueError("Ranh giới phải tăng dần, nằm trong phạm vi và tạo đơn vị có nội dung.")
    return spans


@lru_cache(maxsize=4)
def phonetic_dictionary(path, modified, size):
    # Reload if the local dictionary changes while the notebook is open.
    readings = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            char = row["SinoNom"].strip()
            sound = unicodedata.normalize("NFC", row["QuocNgu"].strip()).casefold()
            if len(char) == 1 and sound:
                readings.setdefault(sound, set()).add(char)
    return readings


def phonetic_cuts(text, han, am, dictionary):
    """Locate Việt boundaries by unique readings on both sides of the Hán cut."""
    if len(am) < 2 or not dictionary.is_file():
        return {}
    info = dictionary.stat()
    readings = phonetic_dictionary(dictionary, info.st_mtime_ns, info.st_size)
    start, end = han[0]["start"], han[-1]["end"]
    matches = list(HAN_TOKEN.finditer(text, start, end))
    chars = [match.group() for match in matches]
    sounds = [AM_TOKEN.findall(unicodedata.normalize("NFC", unit["text"]).casefold()) for unit in am]
    cuts = []
    for index in range(1, len(am)):
        left, right = sounds[index - 1:index + 1]
        for width in (4, 3, 2):
            if min(len(left), len(right)) < width:
                continue
            choices = [readings.get(sound, set()) for sound in (*left[-width:], *right[:width])]
            if not all(choices):
                continue
            hits = [i + width for i in range(len(chars) - len(choices) + 1)
                    if all(chars[i + delta] in options for delta, options in enumerate(choices))]
            if len(hits) == 1:
                offset = matches[hits[0]].start()
                cuts.append((offset, {"kind": "am", "viet_id": am[index]["id"], "words_each_side": width}))
                break
            if hits:
                break  # A shorter context cannot distinguish repeated matches.

    highest = [start]
    for offset, _ in cuts:
        highest.append(max(highest[-1], offset))
    lowest = end
    ordered = {}
    for (offset, evidence), previous in zip(reversed(cuts), reversed(highest[:-1])):
        if previous < offset < lowest:
            ordered[offset] = evidence
        lowest = min(lowest, offset)
    return ordered


def boundary_warnings(units, genre, reviewed):
    """Surface prose units where punctuation alone gives weak boundaries."""
    warnings, blockers = {}, []
    for kind, members in units.items():
        if genre == "poetry" or kind == "tho" or kind in reviewed:
            continue
        for unit in members:
            if unit.get("verse"):
                continue
            text = unit["text"]
            length = sum(char.isalpha() for char in text) if kind == "han" else len(text.split())
            if length > (80 if kind == "han" else 100):
                unit_id = unit["id"]
                warnings[unit_id] = "Đơn vị dài, kiểm tra chỗ thiếu dấu câu và ranh giới câu/vế."
                if kind == "han":
                    blockers.append(unit_id)
            elif kind == "han" and not any(mark in text for mark in HAN_END):
                warnings[unit["id"]] = "Hán thiếu dấu cuối câu. Đối chiếu trước khi chốt ranh giới."
            if "boundary_from" in unit and unit["id"] not in blockers:
                warnings[unit["id"]] = "Ranh giới Hán suy từ câu/vế Việt. Đối chiếu ngữ cảnh hai bản."
    return warnings, blockers
