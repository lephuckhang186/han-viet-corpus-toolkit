"""Source-offset checks and comparison utilities for alignment review."""

import hashlib
import json
from pathlib import Path

from hanviet_pipeline.alignment import backends
from hanviet_pipeline.alignment import service as alignment


def review_coverage(units, links):
    result = {}
    for kind in ("am", "nghia", "tho"):
        pairs = alignment.validate_links(links[kind], units["han"], units[kind], kind)
        if not units[kind]:
            result[kind] = {"available": False}
            continue
        used_han = {uid for link in pairs for uid in link["han_ids"]}
        used_viet = {uid for link in pairs for uid in link[f"{kind}_ids"]}
        result[kind] = {
            "available": True,
            "groups": len(pairs),
            "unlinked_han": [u["id"] for u in units["han"] if u["id"] not in used_han],
            "unlinked_viet": [u["id"] for u in units[kind] if u["id"] not in used_viet],
        }
    rows = alignment.make_rows(units, links)
    exported = {uid: tuple(row["han_ids"]) for row in rows for uid in row["han_ids"]}
    widened = {}
    for pairs in links.values():
        for link in pairs:
            ids = tuple(link["han_ids"])
            row = exported[ids[0]]
            if row != ids:
                widened.setdefault(row, set()).add(ids)
    return {
        "columns": result,
        "rows": len(rows),
        "coalesced_rows": [
            {"han_ids": list(row), "narrower_spans": [list(ids) for ids in sorted(narrower)]}
            for row, narrower in widened.items()
        ],
    }


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def read_checked_text(project, source):
    data = (project / source["file"]).read_bytes()
    if sha256(data) != source["sha256"]:
        raise ValueError(f'Nguồn đã đổi SHA-256: {source["file"]}')
    return data.decode("utf-8-sig")


def reviewed_excerpt(text, old_units, first, last, cuts=(), *, start_after=None, end_after=None):
    """Re-segment an explicit source interval at reviewed literal anchors."""
    if not 1 <= first <= last <= len(old_units):
        raise ValueError("Khoảng đơn vị mẫu nằm ngoài bản nháp.")
    start, end = old_units[first - 1]["start"], old_units[last - 1]["end"]
    region = text[start:end]

    def offset(anchor):
        if not anchor or region.count(anchor) != 1:
            raise ValueError(f"Mốc phải xuất hiện đúng một lần trong mẫu: {anchor!r}")
        return start + region.index(anchor) + len(anchor)

    left = start if start_after is None else offset(start_after)
    right = end if end_after is None else offset(end_after)
    boundaries = [left, *(offset(anchor) for anchor in cuts), right]
    if any(a >= b for a, b in zip(boundaries, boundaries[1:])):
        raise ValueError("Mốc tách phải theo thứ tự và nằm trong đoạn mẫu.")
    prefix = old_units[0]["id"].rsplit("/", 1)[0]
    units = []
    for index, (a, b) in enumerate(zip(boundaries, boundaries[1:]), 1):
        raw = text[a:b]
        a += len(raw) - len(raw.lstrip())
        b -= len(raw) - len(raw.rstrip())
        if a >= b:
            raise ValueError("Mốc tách tạo đơn vị trống.")
        units.append({
            "id": f"{prefix}/pilot-{index:04}",
            "text": alignment.clean_spacing(text[a:b]),
            "start": a,
            "end": b,
            "part": text.count("\f", 0, a) + 1,
        })
    return units


def cached_clc(path, units):
    if not Path(path).is_file():
        return {"state": "missing", "links": [], "rejected": []}
    saved = alignment.read_json(path)
    han, viet = (alignment.public_units(units[k]) for k in ("han", "nghia"))
    body = backends.clc_request(han, viet)
    request_hash = sha256(json.dumps([backends.CLC_ALIGNMENT_URL, body], sort_keys=True).encode())
    if saved.get("request_sha256") != request_hash:
        return {"state": "stale", "links": [], "rejected": []}
    try:
        links, rejected = backends.clc_partial_response(saved.get("response"), han, viet)
    except ValueError as error:
        return {"state": "invalid", "links": [], "rejected": [{"reason": str(error)}]}
    alignment.validate_links(links, han, viet, "nghia")
    return {"state": "matching", "links": links, "rejected": rejected}


def link_spans(units, links, kind):
    """Represent groups by source coordinates so IDs can change between trials."""
    positions = {u["id"]: (u["start"], u["end"]) for group in units.values() for u in group}
    return {
        (positions[pair["han_ids"][0]][0], positions[pair["han_ids"][-1]][1],
         positions[pair[f"{kind}_ids"][0]][0], positions[pair[f"{kind}_ids"][-1]][1])
        for pair in links
    }


def score_spans(links, reference, scope):
    """Count exact/missing/excess groups touching either side of a reviewed scope."""
    a, b, c, d = scope
    in_scope = {span for span in links if (a < span[1] and span[0] < b) or (c < span[3] and span[2] < d)}
    return {"exact": len(in_scope & reference), "missing": len(reference - in_scope),
            "excess": len(in_scope - reference)}


def draft_excerpt(text, units, start, end):
    """Clip draft units to the same evaluation window without changing internal boundaries."""
    result = []
    for unit in units:
        a, b = max(start, unit["start"]), min(end, unit["end"])
        raw = text[a:b]
        if raw.strip():
            a += len(raw) - len(raw.lstrip())
            b -= len(raw) - len(raw.rstrip())
            result.append({**unit, "start": a, "end": b, "part": text.count("\f", 0, a) + 1,
                           "text": alignment.clean_spacing(text[a:b])})
    return result
