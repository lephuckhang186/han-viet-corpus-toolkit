"""Prepare and review four-version alignments from the per-work clean TXT files."""

import hashlib
import io
import json
import os
import re
import unicodedata
from datetime import datetime
from pathlib import Path

from ten_file import MA_BAI_PATTERN, MA_SACH_PATTERN, doc_ten_tac_pham
from .alignment_backends import CLCCacheMiss, CLCTextMismatch, align_clc, clc_request, run_lab
from .bertalign_notebook import DEFAULT_MODEL, align_bertalign
from .alignment_units import GENRES, HAN_END, boundary_warnings, phonetic_cuts, reviewed_spans, sentence_spans
from .sentence_alignment import boundary_prompt, checked_result, missing_boundaries, sentence_issues
# from .alignment_backends import align_bert, align_vecalign, load_embedding_model


VERSIONS = {
    "han": "han",
    "am": "viet/dich_am",
    "nghia": "viet/dich_nghia",
    "tho": "viet/dich_tho",
}
HEADERS = ("Hán", "Dịch âm", "Dịch nghĩa", "Dịch thơ")
WORK_NAME_PATTERN = MA_BAI_PATTERN
LEGACY_WORK_NAME_PATTERN = r"(?:(?:bai|quyen)[0-9]+|loi_tua|de_tu)"


def json_bytes(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def clean_spacing(text):
    return " ".join(text.split())


def content_line_spans(text):
    return [match.span() for match in re.finditer(r"[^\r\n\f]+", text) if match.group().strip()]


def split_prose(text, start, end, kind):
    """Split on sentence punctuation while retaining original TXT offsets."""
    pattern = r"[。！？；]+[」』”’]*" if kind == "han" else r"[.!?…]+[\"”’»)]*(?=\s|$)"
    if kind == "nghia":
        # OCR can glue sentences across a period, for example "kịp.Vậy".
        pattern += r"|(?<=[^\W\d_]{2})\.(?=[^\W\d_])"
    cursor = start
    for mark in re.finditer(pattern, text[start:end]):
        stop = start + mark.end()
        if kind == "nghia" and stop < end and not (text[stop].isspace() or text[stop].isupper()):
            continue
        prefix = text[start + mark.start() - min(mark.start(), 10):stop]
        if kind != "han" and re.search(r"\b(?:TS|GS|PGS|ThS|TP|Q|tr|vd)\.$", prefix, re.I):
            continue
        if text[cursor:stop].strip():
            yield cursor, stop
        cursor = stop
    if text[cursor:end].strip():
        yield cursor, end


def segment(text, kind, id_prefix, genre, titles=0, line_range=None, *,
            keep_lines=False, semantic=False, cuts=None, projected=None, verse_lines=None):
    lines = content_line_spans(text)
    if line_range is not None:
        first, last = line_range
        if not 1 <= first <= last <= len(lines):
            raise ValueError(f"Khoảng dòng {line_range} nằm ngoài file {kind}.")
        lines = lines[first - 1:last]
    if not 0 <= titles < len(lines):
        raise ValueError(f"Số dòng tiêu đề không hợp lệ cho {kind}.")
    lines = lines[titles:]
    start, end = lines[0][0], lines[-1][1]
    verse_start = verse_end = -1
    if semantic:
        if genre == "poetry" or kind == "tho":
            if cuts is not None:
                raise ValueError(f"Bản {kind} theo dòng thơ nên không dùng cuts.")
            spans = lines
        elif cuts is not None:
            spans = reviewed_spans(text, start, end, cuts)
        elif verse_lines is not None:
            if (genre != "mixed" or not isinstance(verse_lines, list) or len(verse_lines) != 2
                    or any(type(line) is not int for line in verse_lines)):
                raise ValueError(f"verse_lines của {kind} cần hai số dòng trong bài mixed.")
            first_line = (line_range[0] if line_range else 1) + titles
            first, last = (line - first_line for line in verse_lines)
            if not 0 <= first <= last < len(lines):
                raise ValueError(f"verse_lines của {kind} nằm ngoài phần nội dung.")
            verse_start, verse_end = lines[first][0], lines[last][1]
            spans = [*sentence_spans(text, start, verse_start, kind), *lines[first:last + 1],
                     *sentence_spans(text, verse_end, end, kind)]
        else:
            spans = sentence_spans(text, start, end, kind)
    else:
        # Preserve the units of existing reviews.
        use_lines = keep_lines or genre == "poetry" or (
            kind == "han" and not re.search(r"[。！？；]", text[start:end]))
        spans = lines if use_lines else split_prose(text, start, end, kind)
    if projected:
        projected_spans = []
        for left, right in spans:
            body = text[left:right].strip()
            offsets = sorted(offset for offset in projected if left < offset < right)
            if offsets and (not any(mark in body for mark in HAN_END) or len(body) > 80):
                new_bounds = [left, *offsets, right]
                projected_spans.extend((a, b) for a, b in zip(new_bounds, new_bounds[1:]) if text[a:b].strip())
            else:
                projected_spans.append((left, right))
        spans = projected_spans
    units = []
    for index, (start, end) in enumerate(spans, 1):
        start += len(text[start:end]) - len(text[start:end].lstrip())
        if semantic:
            end = start + len(text[start:end].rstrip())
        units.append({
            "id": f"{id_prefix}/{kind}/{index:04}",
            "text": clean_spacing(text[start:end]),
            "start": start,
            "end": end,
            "part": text.count("\f", 0, start) + 1,
        })
        if verse_start <= start < end <= verse_end:
            units[-1]["verse"] = True
        if projected and start in projected:
            units[-1]["boundary_from"] = projected[start]
    return units


def clean_book_root(project, book, member=None, *, output_root=None):
    from runpy import run_path

    project = Path(project)
    topic = run_path(str(project / "ten_file.py"))["MA_DE_TAI"]
    if output_root is not None:
        return Path(output_root).resolve() / f"{topic}_{book}"
    if member:
        override = os.environ.get(f"NLP_OUTPUT_ROOT_{member}")
        root = Path(override) if override else project / "san_pham" / member
        return root / f"{topic}_{book}"
    return project / "san_pham" / f"{topic}_{book}"


def source_reference(project, path):
    """Giữ đường dẫn tương đối cũ; dùng tuyệt đối khi output ở ổ khác."""
    try:
        return path.relative_to(project).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def clean_sources_by_work(book_root, book, member=None):
    """Index the per-work TXT files, keeping all hits so duplicates can be reported."""
    works = {}
    for kind, folder in VERSIONS.items():
        for path in sorted((book_root / "03_text_sach" / folder).glob(f"{book}_*.txt")):
            parsed = doc_ten_tac_pham(path.stem, book)
            if parsed and path.is_file() and parsed[0] == member:
                work = parsed[1]
                if member:
                    match = re.match(rf"({LEGACY_WORK_NAME_PATTERN})(?:_|$)", work)
                    if not match:
                        continue
                    work = match[1]
                works.setdefault(work, {}).setdefault(kind, []).append(path)
    return works


def alignment_audit_dir(book_root, member, work, section=None, *, semantic=False):
    selection = f"{work}_{section}" if section else work
    root = book_root / "05_quan_ly" / ("dong_hang_moi" if semantic else "dong_hang")
    return root.joinpath(*filter(None, (member, selection)))


def meaning_cuts(audit, work, texts, sources, viet_units):
    """Transfer a Vietnamese boundary only at adjoining reviewed spans of both texts."""
    if not viet_units:
        return {}
    try:
        draft, review = (read_json(audit / name) for name in ("draft.json", "review.json"))
        verify_identity(review, work, draft["fingerprint"])
        if review.get("approved") is not True:
            return {}
        old = draft["units"]
        if any(draft["sources"].get(kind) != sources[kind] for kind in ("han", "nghia")):
            return {}
        links = validate_links(review["links"]["nghia"], old["han"], old["nghia"], "nghia")
    except (OSError, ValueError, KeyError):
        return {}
    han = {unit["id"]: unit for unit in old["han"]}
    viet = {unit["id"]: unit for unit in old["nghia"]}
    starts = {unit["start"]: unit["id"] for unit in viet_units}
    cuts = {}
    for previous, current in zip(links, links[1:]):
        left = han[previous["han_ids"][-1]]["end"]
        right = han[current["han_ids"][0]]["start"]
        vi_left = viet[previous["nghia_ids"][-1]]["end"]
        vi_right = viet[current["nghia_ids"][0]]["start"]
        if (vi_right in starts and left <= right and vi_left <= vi_right
                and not texts["han"][left:right].strip() and not texts["nghia"][vi_left:vi_right].strip()):
            cuts[right] = {"kind": "nghia", "viet_id": starts[vi_right]}
    return cuts


def load_work(project, book, work, member, genre, titles, section=None, ranges=None, *,
              semantic=False, boundaries=None, output_root=None, keep_han_lines=None,
              require_section_ranges=None):
    work_pattern = LEGACY_WORK_NAME_PATTERN if member else WORK_NAME_PATTERN
    if not re.fullmatch(MA_SACH_PATTERN, book) or not re.fullmatch(work_pattern, work):
        raise ValueError("Mã sách hoặc bài/quyển không hợp lệ.")
    if (member and not re.fullmatch(r"TV\d{2}", member)) or (section and not re.fullmatch(WORK_NAME_PATTERN, section)):
        raise ValueError("Mã thành viên hoặc mục không hợp lệ.")
    if genre not in (GENRES if semantic else {"poetry", "prose"}):
        raise ValueError(f"Thể loại không hợp lệ: {genre}.")
    if bool(section) != bool(ranges):
        raise ValueError("Khi chọn một mục, khai báo cả section và ranges.")
    legacy_ranges = bool(member and book == "CPO_09")
    if (legacy_ranges if require_section_ranges is None else require_section_ranges) and (
            not section or not {"han", "nghia"} <= ranges.keys()):
        raise ValueError("Cần mã mục và khoảng dòng Hán/Việt có cùng phạm vi nội dung.")
    if keep_han_lines is None:
        keep_han_lines = legacy_ranges

    book_root = clean_book_root(project, book, member, output_root=output_root)
    work_sources = clean_sources_by_work(book_root, book, member).get(work, {})
    boundaries = boundaries or {}
    if not isinstance(boundaries, dict) or boundaries.keys() - work_sources.keys():
        raise ValueError("Ranh giới khai báo một bản văn không có TXT nguồn.")
    id_prefix = "/".join(filter(None, (book, work, member, section)))
    units, sources, texts = {}, {}, {}
    for kind in VERSIONS:
        paths = work_sources.get(kind, [])
        if len(paths) > 1:
            raise ValueError(f"Có nhiều TXT cho {id_prefix}/{kind}: {paths}")
        if paths:
            if ranges is not None and kind not in ranges:
                raise ValueError(f"Chưa khai báo khoảng dòng tương ứng cho {kind} trong {id_prefix}.")
            data = paths[0].read_bytes()
            sources[kind] = {
                "file": source_reference(project, paths[0]),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
            cuts = verse_lines = None
            if kind in boundaries:
                entry = boundaries[kind]
                if (not isinstance(entry, dict) or entry.get("sha256") != sources[kind]["sha256"]
                        or set(entry) not in ({"sha256", "cuts"}, {"sha256", "verse_lines"})
                        or not isinstance(entry.get("cuts", entry.get("verse_lines")), list)):
                    raise ValueError(f"Ranh giới {kind} cần cuts hoặc verse_lines và đúng SHA-256.")
                cuts, verse_lines = entry.get("cuts"), entry.get("verse_lines")
            texts[kind] = data.decode("utf-8-sig")
            units[kind] = segment(texts[kind], kind, id_prefix, genre,
                                  titles.get(kind, 0), (ranges or {}).get(kind),
                                  keep_lines=keep_han_lines and kind == "han",
                                  semantic=semantic, cuts=cuts, verse_lines=verse_lines)
        else:
            units[kind] = []
    if not units["han"]:
        raise FileNotFoundError(f"Chưa có TXT Hán sạch: {id_prefix}")
    if not any(units[kind] for kind in ("am", "nghia", "tho")):
        raise ValueError(f"Chưa có phiên bản Việt để dóng: {id_prefix}")
    if semantic and genre != "poetry" and "han" not in boundaries:
        # Âm is near character-by-character. Nghĩa needs reviewed correspondence.
        if units["am"]:
            projected = phonetic_cuts(texts["han"], units["han"], units["am"],
                                      project / "dict" / "QuocNgu_SinoNom_TongHop3.csv")
        else:
            audit = alignment_audit_dir(book_root, member, work, section)
            projected = meaning_cuts(audit, id_prefix, texts, sources, units["nghia"])
        if projected:
            units["han"] = segment(texts["han"], "han", id_prefix, genre, titles.get("han", 0),
                                   (ranges or {}).get("han"), semantic=True, projected=projected)
    identity = {"sources": sources, "units": units}
    if semantic:
        identity.update(flow="semantic", genre=genre, reviewed=sorted(boundaries))
    fingerprint = hashlib.sha256(json_bytes(identity)).hexdigest()
    return book_root, id_prefix, units, sources, fingerprint


def public_units(units):
    return [{"id": item["id"], "text": item["text"]} for item in units]


def lab_text(text, kind):
    """Strip punctuation on the comparison copy, preserving [MASK] and tone marks."""
    chunks = re.split(r"(\[MASK\])", unicodedata.normalize("NFC", text))
    separator = "" if kind == "han" else " "
    for i in range(0, len(chunks), 2):
        chunks[i] = "".join(separator if unicodedata.category(c)[0] in "PS" else c for c in chunks[i])
    return separator.join("".join(chunks).split())


def phonetic_links(han, am):
    """Propose adjacent spans by length before the Lab's character alignment."""
    glyphs = [len(re.sub(r"\[MASK\]", "□", lab_text(u["text"], "han"))) for u in han]
    syllables = [len(lab_text(u["text"], "am").split()) for u in am]
    steps = ((1, 1), (1, 2), (2, 1), (1, 0), (0, 1))
    costs = {(0, 0): 0}
    back = {}
    for i in range(len(han) + 1):
        for j in range(len(am) + 1):
            if (i, j) == (0, 0):
                continue
            candidates = []
            for a, b in steps:
                if i < a or j < b:
                    continue
                size_h, size_a = sum(glyphs[i-a:i]), sum(syllables[j-b:j])
                if a and b and size_h and size_a:
                    cost = abs(size_h - size_a) / max(size_h, size_a) + (0.1 if a != b else 0)
                elif a and b:
                    continue
                else:
                    cost = 0.7
                if (i-a, j-b) in costs:
                    candidates.append((costs[i-a, j-b] + cost, (a, b)))
            costs[i, j], back[i, j] = min(candidates, key=lambda candidate: candidate[0])
    links = []
    i, j = len(han), len(am)
    while i or j:
        a, b = back[i, j]
        if a and b:
            links.append({"han_ids": [u["id"] for u in han[i-a:i]],
                          "am_ids": [u["id"] for u in am[j-b:j]]})
        i, j = i-a, j-b
    return links[::-1]


def indices(ids, lookup):
    if not isinstance(ids, list) or not ids or any(not isinstance(i, str) or i not in lookup for i in ids):
        raise ValueError(f"Danh sách ID không hợp lệ: {ids}")
    values = [lookup[i] for i in ids]
    if values != list(range(values[0], values[0] + len(values))):
        raise ValueError(f"Các ID phải liền nhau và theo đúng thứ tự: {ids}")
    return values


def validate_links(links, han, viet, kind):
    if not isinstance(links, list):
        raise ValueError(f"Danh sách liên kết {kind} không hợp lệ.")
    han_ids = {u["id"]: i for i, u in enumerate(han)}
    viet_ids = {u["id"]: i for i, u in enumerate(viet)}
    previous_han = previous_viet = -1
    for link in links:
        if not isinstance(link, dict):
            raise ValueError(f"Liên kết {kind} phải là một object.")
        h = indices(link.get("han_ids"), han_ids)
        v = indices(link.get(f"{kind}_ids"), viet_ids)
        if h[0] <= previous_han or v[0] <= previous_viet:
            raise ValueError(f"Liên kết {kind} trùng hoặc chéo thứ tự.")
        previous_han, previous_viet = h[-1], v[-1]
    return links


def alignment_issues(units, links):
    """Find different Hán intervals that overlap and Hán gaps per available version."""
    positions = {unit["id"]: i for i, unit in enumerate(units["han"])}
    intervals, gaps = [], {}
    for kind in ("am", "nghia", "tho"):
        selected = validate_links(links.get(kind, []), units["han"], units[kind], kind)
        seen = set()
        for link in selected:
            ids = link["han_ids"]
            seen.update(ids)
            intervals.append((positions[ids[0]], positions[ids[-1]], kind, ids))
        if units[kind]:
            gaps[kind] = [unit_id for unit_id in positions if unit_id not in seen]

    overlaps, active = [], []
    for first, last, kind, ids in sorted(intervals):
        active = [entry for entry in active if entry[1] >= first]
        for left, right, other, other_ids in active:
            if (left, right) != (first, last):
                overlaps.append({other: other_ids, kind: ids})
        active.append((first, last, kind, ids))
    return {"overlaps": overlaps, "han_gaps": gaps}


def make_rows(units, links, *, semantic=False):
    if semantic:
        issues = alignment_issues(units, links)
        if issues["overlaps"]:
            raise ValueError("Các cột còn chồng ranh giới Hán. Sửa theo overlaps trước khi xuất.")
    han_position = {u["id"]: i for i, u in enumerate(units["han"])}
    text = {u["id"]: u["text"] for entries in units.values() for u in entries}
    ranges = []
    for kind in ("am", "nghia", "tho"):
        validate_links(links.get(kind, []), units["han"], units[kind], kind)
        for link in links.get(kind, []):
            first, last = (han_position[link["han_ids"][i]] for i in (0, -1))
            ranges.append((first, last, kind, link[f"{kind}_ids"]))
    if semantic and ranges:
        # A missing translation must not remove its Hán source from the export.
        # Review still requires an explicit skipped reason for these units.
        covered = {i for first, last, _, _ in ranges for i in range(first, last + 1)}
        ranges.extend((i, i, "", []) for i in range(len(units["han"])) if i not in covered)
    groups = []
    for first, last, kind, target in sorted(ranges):
        if groups and first <= groups[-1]["end"]:
            group = groups[-1]
            group["end"] = max(group["end"], last)
            if kind:
                group[kind].extend(target)
        else:
            group = dict(start=first, end=last, am=[], nghia=[], tho=[])
            if kind:
                group[kind].extend(target)
            groups.append(group)
    rows = []
    for group in groups:
        ids = [u["id"] for u in units["han"][group["start"]:group["end"] + 1]]
        rows.append({
            "han_ids": ids,
            "cells": [" ".join(text[i] for i in selected)
                      for selected in (ids, group["am"], group["nghia"], group["tho"])],
        })
    return rows


def unmatched_ids(units, links):
    used = {kind: set() for kind in VERSIONS}
    for kind in ("am", "nghia", "tho"):
        for link in links.get(kind, []):
            used["han"].update(link["han_ids"])
            used[kind].update(link[f"{kind}_ids"])
    return {kind: [u["id"] for u in members if u["id"] not in used[kind]]
            for kind, members in units.items()}


def verify_identity(record, work, fingerprint):
    if record.get("work") != work or record.get("fingerprint") != fingerprint:
        raise ValueError("Mã bài hoặc dấu vân tay văn bản không khớp. Lấy lại JSON hiện tại.")


def write_protected(files):
    for path, data in files.items():
        if path.exists() and path.read_bytes() != data:
            raise FileExistsError(f"Đã có bản xuất khác nội dung: {path}")
    for path, data in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(data)


def xlsx_bytes(sheet_name, headers, rows):
    import xlsxwriter

    output = io.BytesIO()
    with xlsxwriter.Workbook(output, {"in_memory": True}) as workbook:
        workbook.set_properties({"created": datetime(2000, 1, 1)})
        sheet = workbook.add_worksheet(sheet_name)
        sheet.freeze_panes(1, 0)
        sheet.set_column(0, len(headers) - 1, 38)
        for row_no, row in enumerate([headers, *rows]):
            for col_no, text in enumerate(row):
                if sheet.write_string(row_no, col_no, text) != 0:
                    raise ValueError(f"Dữ liệu vượt giới hạn Excel ở {sheet_name}, hàng {row_no + 1}, cột {col_no + 1}.")
    return output.getvalue()


def require_notes(notes, required, label):
    if (not isinstance(notes, dict) or set(notes) != set(required)
            or any(not isinstance(note, str) or not note.strip() for note in notes.values())):
        raise ValueError(f"Ghi lý do ở {label} cho đúng các ID còn cần rà.")


def review_requirements(units, links, warnings):
    issues = alignment_issues(units, links)
    missing = unmatched_ids(units, links)
    han_missing = set(missing["han"])
    return {**issues, "unmatched": missing, "boundary_warnings": warnings,
            "han_gap_keys": [f"{kind}:{unit_id}" for kind, ids in issues["han_gaps"].items()
                             for unit_id in ids if unit_id not in han_missing]}


def export_reviewed(folder, stem, work, units, review, diagnostics, *,
                    semantic=False, warnings=None, sentence_rows=False):
    if not isinstance(review.get("links"), dict) or set(review["links"]) != {"am", "nghia", "tho"}:
        raise ValueError("review.json cần đủ ba danh sách liên kết am, nghia và tho.")
    if sentence_rows:
        punctuation = review.get("sentence_notes", {})
        actual_issues = sentence_issues(units, {})
        require_notes(punctuation, {i for issue in actual_issues for i in issue["han_ids"]}, "sentence_notes")
        if sentence_issues(units, review["links"], punctuation):
            raise ValueError("Cần tách mỗi câu Hán thành một hàng. Xem sentence_issues ở kiem_tra.")
    rows = make_rows(units, review["links"], semantic=semantic)
    if not rows:
        raise ValueError("Bảng duyệt chưa có cặp hợp lệ.")
    missing = unmatched_ids(units, review["links"])
    expected = {unit_id for ids in missing.values() for unit_id in ids}
    skipped = review.get("skipped", {})
    if not isinstance(skipped, dict) or set(skipped) != expected or any(not isinstance(note, str) or not note.strip()
                                        for note in skipped.values()):
        raise ValueError("Ghi lý do ở skipped cho từng ID chưa dóng trong bảng duyệt.")
    gap_notes = {}
    if semantic:
        required = review_requirements(units, review["links"], warnings)
        gap_notes = review.get("han_gap_notes", {})
        require_notes(gap_notes, required["han_gap_keys"], "han_gap_notes")
        require_notes(review.get("boundary_notes", {}), warnings or {}, "boundary_notes")
    cells = [r["cells"] for r in rows]
    lookup = {u["id"]: (kind, u["text"]) for kind, members in units.items() for u in members}
    note_rows = [[work, lookup[i][1] if lookup[i][0] == "han" else "",
                  lookup[i][1] if lookup[i][0] != "han" else "", "MISSING", reason]
                 for i, reason in skipped.items()]
    for key, reason in gap_notes.items():
        kind, unit_id = key.split(":", 1)
        note_rows.append([work, lookup[unit_id][1], "", f"Thiếu cặp {kind}", reason])
    if semantic:
        for unit_id, reason in review.get("boundary_notes", {}).items():
            kind, unit_text = lookup[unit_id]
            note_rows.append([work, unit_text if kind == "han" else "",
                              unit_text if kind != "han" else "", f"Ranh giới {kind}", reason])
    if sentence_rows:
        for unit_id, reason in review.get("sentence_notes", {}).items():
            note_rows.append([work, lookup[unit_id][1], "", "Dấu câu OCR", reason])
    note_rows.extend([work, entry["han"], entry["am"],
                      f"Lab ghi nhận {entry['mismatch_count']} vị trí chưa khớp", entry["suggestion"]]
                     for entry in diagnostics)
    for kind in ("am", "nghia", "tho"):
        if not units[kind]:
            note_rows.append([work, "", "", "Thiếu phiên bản", f"Nguồn hiện không có bản {kind}."])
        for link in review["links"].get(kind, []):
            if link.get("note"):
                note_rows.append([work, " ".join(lookup[i][1] for i in link["han_ids"]),
                                  " ".join(lookup[i][1] for i in link[f"{kind}_ids"]),
                                  "Ghi chú dóng hàng", clean_spacing(str(link["note"]))])
    files = {
        folder / f"{stem}_parallel.tsv": "".join("\t".join(row) + "\n" for row in cells).encode("utf-8"),
        folder / f"{stem}_parallel.xlsx": xlsx_bytes("DONG_HANG", HEADERS, cells),
        folder / "notes.xlsx": xlsx_bytes("NOTES", ("Tên tác phẩm", "Câu Hán", "Câu Việt", "Lỗi", "Chỉnh sửa"), note_rows),
    }
    write_protected(files)
    return rows, [str(path) for path in files]


def propose_meaning(han, nghia, response_path, previous_cache, *, allow_clc):
    if previous_cache is None:
        if allow_clc is False:
            return align_clc(han, nghia, response_path=response_path, offline=True), response_path
        return align_clc(han, nghia, response_path=response_path), response_path
    for cache in (response_path, previous_cache):
        try:
            return align_clc(han, nghia, response_path=cache, offline=True), cache
        except CLCCacheMiss:
            continue
        except CLCTextMismatch as error:
            error.response_path = cache
            raise
    return align_clc(han, nghia, response_path=response_path, offline=not allow_clc), response_path


def run_alignment(project, book, work, *, member=None, genre="poetry", titles=None,
                  section=None, ranges=None, export=False, semantic=False, boundaries=None,
                  segment_only=False, allow_clc=None, sentence_rows=None, boundary_only=False,
                  output_root=None, keep_han_lines=None, require_section_ranges=None, tooling=None,
                  allow_bertalign=False, bertalign_model=None):
    project = Path(project).resolve()
    titles = titles or {}
    root, work_id, units, sources, fingerprint = load_work(
        project, book, work, member, genre, titles, section, ranges,
        semantic=semantic, boundaries=boundaries, output_root=output_root,
        keep_han_lines=keep_han_lines, require_section_ranges=require_section_ranges)
    if sentence_rows is None:
        sentence_rows = semantic and bool(member) and book == "CPO_09"
    if sentence_rows and (not semantic or genre != "prose"):
        raise ValueError("Luồng mỗi câu Hán một hàng cần văn xuôi và semantic=True.")
    if boundary_only and not sentence_rows:
        raise ValueError("Chế độ ranh_gioi cần bật mỗi câu Hán một hàng.")
    boundary_review = None
    boundary_evidence = {}
    punctuation_notes = {}
    effective_boundaries = boundaries or {}
    if sentence_rows:
        texts = {}
        for kind, source in sources.items():
            data = (project / source["file"]).read_bytes()
            if hashlib.sha256(data).hexdigest() != source["sha256"]:
                raise ValueError(f"TXT {kind} thay đổi trong lúc tạo hồ sơ ranh giới.")
            texts[kind] = data.decode("utf-8-sig")
        prompt = boundary_prompt(work_id, fingerprint, sources, units, texts)
        base = alignment_audit_dir(root, member, work, section, semantic=True)
        boundary_folder = base / "ranh_gioi" / fingerprint
        boundary_review = {"prompt": str(boundary_folder / "prompt.json"),
                           "result": str(boundary_folder / "result.json")}
        result_path = Path(boundary_review["result"])
        if result_path.is_file():
            result = read_json(result_path)
            def checked_segment(kind, cuts):
                return segment(texts[kind], kind, work_id, genre, titles.get(kind, 0),
                               (ranges or {}).get(kind), semantic=True, cuts=cuts)
            effective_boundaries = checked_result(result, prompt, checked_segment)
            boundary_evidence = result["han_notes"]
            root, work_id, units, sources, fingerprint = load_work(
                project, book, work, member, genre, titles, section, ranges,
                semantic=True, boundaries=effective_boundaries, output_root=output_root,
                keep_han_lines=keep_han_lines, require_section_ranges=require_section_ranges)
            punctuation_notes = {
                unit["id"]: result["han_punctuation_notes"][str(unit["start"])]
                for unit in units["han"] if str(unit["start"]) in result.get("han_punctuation_notes", {})
            }
        fingerprint = hashlib.sha256(json_bytes({
            "segmentation": fingerprint, "row_unit": "han_sentence",
        })).hexdigest()
        if boundary_only:
            write_protected({Path(boundary_review["prompt"]): json_bytes(prompt)})
    selection = work if section is None else f"{work}_{section}"
    audit = alignment_audit_dir(root, member, work, section)
    previous_cache = None
    output = root / "04_dong_hang" / selection
    if semantic:
        previous_cache = audit / "clc_response.json"
        audit = alignment_audit_dir(root, member, work, section, semantic=True) / fingerprint
        output = root / "04_dong_hang_moi" / selection
    identity = {"work": work_id, "fingerprint": fingerprint}
    review_path = audit / "review.json"
    han = public_units(units["han"])
    settings = {"genre": genre, "titles": titles, "ranges": ranges}
    report = {**identity, "sources": sources, "units": units, "audit": str(audit), "settings": settings}
    warnings, blockers = {}, []
    if semantic:
        settings.update(semantic=True, boundaries=boundaries or {})
        reviewed = {kind for kind, entry in effective_boundaries.items() if "cuts" in entry}
        warnings, blockers = boundary_warnings(units, genre, reviewed)
        report["boundary_warnings"] = warnings
        report["boundary_blockers"] = blockers
    if sentence_rows:
        settings["sentence_rows"] = True
        report["boundary_review"] = boundary_review
        report["boundary_evidence"] = boundary_evidence
        report["sentence_notes"] = punctuation_notes
        report["sentence_issues"] = sentence_issues(units, {}, punctuation_notes)
        blockers = list(dict.fromkeys([*blockers, *missing_boundaries(units, effective_boundaries),
                                      *(i for issue in report["sentence_issues"] for i in issue["han_ids"])]))
        report["boundary_blockers"] = blockers
    if segment_only or boundary_only:
        return {**report, "status": {"units": f"Thể loại {genre}. Có {len(warnings)} đơn vị cần rà ranh giới."}}
    if blockers:
        raise ValueError("Hán có khối dài cần chốt ranh giới trước khi dóng: " + ", ".join(blockers))
    tools_root = Path(tooling) if tooling else root.parent / "05_quan_ly" / "alignment_tools"

    if export:
        if not review_path.is_file():
            raise FileNotFoundError(f"Chưa có bản duyệt: {review_path}")
        review = read_json(review_path)
        verify_identity(review, work_id, fingerprint)
        if review.get("approved") is not True:
            raise ValueError("Duyệt liên kết trong review.json rồi đặt approved=true.")
        draft = read_json(audit / "draft.json")
        verify_identity(draft, work_id, fingerprint)
        rows, files = export_reviewed(output, f"{book}_{selection}", work_id, units,
                                      review, draft["lab_diagnostics"],
                                      semantic=semantic, warnings=warnings, sentence_rows=sentence_rows)
        return {**report, "status": {"export": f"Đã xuất {len(rows)} hàng đã duyệt."},
                "rows": rows, "files": files}

    audit.mkdir(parents=True, exist_ok=True)
    links = {kind: [] for kind in ("am", "nghia", "tho")}
    diagnostics, status = [], {}
    if units["am"]:
        am_by_id = {u["id"]: u["text"] for u in units["am"]}
        han_by_id = {u["id"]: u["text"] for u in units["han"]}
        links["am"] = phonetic_links(units["han"], units["am"])
        pairs = [{"ID": link["han_ids"][0],
                  "HanNom": lab_text(" ".join(han_by_id[i] for i in link["han_ids"]), "han"),
                  "DichAm": lab_text(" ".join(am_by_id[i] for i in link["am_ids"]), "am")}
                 for link in links["am"]]
        if pairs:
            dict_root = project / "dict"
            dictionaries = (dict_root / "QuocNgu_SinoNom_TongHop3.csv", dict_root / "SinoNom_Similar_Dic_v2.csv")
            for path in dictionaries:
                if not path.is_file():
                    raise FileNotFoundError(path)
            results, statistics = run_lab(tools_root / "SN-QN-alignment" / "align_texts.py", dictionaries,
                                          audit / "lab", pairs)
            for pair, result in zip(pairs, results):
                mismatch_count = statistics[pair["ID"]]["hannom_error_count"]
                if mismatch_count or (pair["HanNom"], pair["DichAm"]) != (result["HanNom"], result["DichAm"]):
                    diagnostics.append({"id": pair["ID"], "han": pair["HanNom"], "am": pair["DichAm"],
                                        "mismatch_count": mismatch_count,
                                        "suggestion": f'{result["HanNom"]} / {result["DichAm"]}'})
        status["am"] = f"Lab đã xử lý {len(pairs)} nhóm. Có {len(diagnostics)} nhóm cần xem đề xuất."
    else:
        status["am"] = "Nguồn chưa có bản dịch âm."

    meaning = {}
    chosen = None
    if units["nghia"]:
        nghia = public_units(units["nghia"])
        (audit / "clc_request.json").write_bytes(json_bytes(clc_request(han, nghia)))
        response_path = audit / "clc_response.json"
        try:
            candidate, response_path = propose_meaning(han, nghia, response_path, previous_cache, allow_clc=allow_clc)
            candidate = validate_links(candidate, han, nghia, "nghia")
        except CLCTextMismatch as error:
            mismatch_path = audit / "clc_mismatch.json"
            details = error.details
            if semantic:
                response_path = getattr(error, "response_path", response_path)
                details = {**details, "clc_response_file": source_reference(project, response_path)}
            mismatch_path.write_bytes(json_bytes({**identity, **details}))
            status["CLC"] = f"Chưa có kết quả: {error} Xem {mismatch_path.name} trong thư mục duyệt."
        except (ImportError, OSError, RuntimeError, ValueError) as error:
            status["CLC"] = f"Chưa có kết quả: {error}"
        else:
            if semantic:
                report["clc_response_file"] = source_reference(project, response_path)
            if candidate:
                meaning["CLC"] = candidate
            status["CLC"] = f"{len(candidate)} nhóm Hán–nghĩa đề xuất."
        if not meaning and allow_bertalign:
            try:
                candidate, needs_review = align_bertalign(
                    han, nghia, model_name=bertalign_model or DEFAULT_MODEL,
                    single_han=sentence_rows)
                candidate = validate_links(candidate, han, nghia, "nghia")
            except (ImportError, OSError, RuntimeError, ValueError) as error:
                status["Bertalign"] = f"Chưa có kết quả: {error}"
            else:
                report["bertalign_needs_review"] = needs_review
                if candidate:
                    meaning["Bertalign"] = candidate
                status["Bertalign"] = (f"{len(candidate)} nhóm Hán–nghĩa đề xuất; "
                                        f"{len(needs_review)} nhóm cần rà thủ công.")
        if meaning:
            chosen = next(iter(meaning))
            links["nghia"] = meaning[chosen]
            status["nghia"] = f"Đề xuất từ {chosen}. Cần duyệt nội dung."
        else:
            status["nghia"] = "Có bản dịch nghĩa, đang chờ dóng."
    else:
        status["nghia"] = "Nguồn chưa có dịch nghĩa. Ô dịch nghĩa để trống."

    if units["tho"]:
        prompt = {
            **identity,
            "instruction": ("Ghép câu/khổ thơ đã có với đoạn Hán cùng nghĩa. Trả work, fingerprint và "
                            "links gồm han_ids, tho_ids, note. Dùng ID từ danh sách, theo thứ tự. "
                            "Bỏ liên kết chưa đủ căn cứ và ghi chú riêng khi cần."),
            "han": han, "tho": public_units(units["tho"]),
        }
        (audit / "poetry_prompt.json").write_bytes(json_bytes(prompt))
        poetry_path = audit / "poetry_result.json"
        if poetry_path.is_file():
            poetry = read_json(poetry_path)
            verify_identity(poetry, work_id, fingerprint)
            links["tho"] = validate_links(poetry.get("links"), units["han"], units["tho"], "tho")
            status["tho"] = f"{len(links['tho'])} nhóm đọc từ {poetry_path.name} trong thư mục duyệt."
        else:
            status["tho"] = "Có prompt theo ID, chờ poetry_result.json."
    else:
        status["tho"] = "Nguồn chưa có dịch thơ."

    issues = review_requirements(units, links, warnings) if semantic else {}
    rows = [] if issues.get("overlaps") else make_rows(units, links)
    missing = unmatched_ids(units, links)
    draft = {**report, "links": links, "rows": rows, "unmatched": missing, "status": status,
             "meaning_candidates": meaning, "meaning_backend": chosen, "lab_diagnostics": diagnostics}
    template = {**identity, "approved": False, "links": links,
                "skipped": {i: "" for ids in missing.values() for i in ids}}
    if semantic:
        draft.update(issues)
        template["boundary_notes"] = dict.fromkeys(warnings, "")
        template["han_gap_notes"] = dict.fromkeys(issues["han_gap_keys"], "")
    if sentence_rows:
        template["sentence_notes"] = punctuation_notes
        draft["sentence_issues"] = sentence_issues(units, links, punctuation_notes)
        if draft["sentence_issues"]:
            draft["rows"] = []
    (audit / "draft.json").write_bytes(json_bytes(draft))
    (audit / "review_template.json").write_bytes(json_bytes(template))
    return draft
