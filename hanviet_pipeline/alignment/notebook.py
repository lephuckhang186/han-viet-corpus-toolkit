"""Run a notebook cell with an explicit work configuration."""

import csv
import hashlib
import io
import re
from datetime import datetime, timezone
from pathlib import Path
from hanviet_pipeline.core.config import MA_SACH_PATTERN
from .sentences import sentence_issues

from .service import (
    HEADERS, VERSIONS, WORK_NAME_PATTERN, alignment_audit_dir, clean_book_root, clean_sources_by_work,
    content_line_spans, json_bytes, read_json, require_notes, review_requirements, run_alignment,
    verify_identity, write_protected, xlsx_bytes,
)
from hanviet_pipeline.core.storage import write_json

MODES = {"nguon", "ranh_gioi", "tach", "nhap", "kiem_tra", "xuat"}


def show_alignment(alignment, *, preview=True):
    print("Thư mục duyệt", alignment["audit"])
    for version, status in alignment["status"].items():
        print(version, status, sep=" | ")
    if "unmatched" in alignment:
        print("Số đơn vị chưa ghép", {kind: len(ids) for kind, ids in alignment["unmatched"].items()})
    if "han_gaps" in alignment:
        print("Thiếu cặp theo cột", {kind: len(ids) for kind, ids in alignment["han_gaps"].items()})
        print("Số cặp ranh giới Hán chồng nhau", len(alignment["overlaps"]))
        if preview and alignment["overlaps"]:
            print("Ví dụ", alignment["overlaps"][:5])
    for file in alignment.get("files", []):
        print(file)
    if alignment.get("boundary_review"):
        print("Prompt ranh giới", alignment["boundary_review"]["prompt"])
        print("Kết quả ranh giới", alignment["boundary_review"]["result"])
    if "sentence_issues" in alignment:
        print("Nhóm cần tách theo câu Hán", len(alignment["sentence_issues"]))
    if preview and "rows" in alignment:
        import pandas as pd
        from IPython.display import display

        display(pd.DataFrame([row["cells"] for row in alignment["rows"][:20]], columns=HEADERS))


def show_units(alignment, preview):
    print("Số đơn vị", {kind: len(units) for kind, units in alignment["units"].items()})
    if alignment.get("boundary_blockers"):
        print("ID Hán cần chốt ranh giới trước khi tạo nháp", alignment["boundary_blockers"])
    if preview:
        from IPython.display import display
        import pandas as pd

        for kind, units in alignment["units"].items():
            if units:
                print(kind, alignment["sources"][kind]["sha256"])
                display(pd.DataFrame(units[:20]))


def show_sources(book_root, book, member, work, keyword):
    """Print numbered rows using the same numbering as alignment ranges."""
    sources = clean_sources_by_work(book_root, book, member).get(work, {})
    if not sources:
        raise FileNotFoundError(f"Chưa có TXT sạch cho {book}/{work}.")
    query = keyword.strip().casefold()
    for kind, label in zip(VERSIONS, HEADERS):
        for path in sources.get(kind, []):
            text = path.read_bytes().decode("utf-8-sig")
            spans = content_line_spans(text)
            lines = [(n, text[start:end]) for n, (start, end) in enumerate(spans, 1)
                     if query in text[start:end].casefold()]
            print(f"{label} · {len(lines)}/{len(spans)} dòng", path.name)
            for n, line in lines[:20]:
                print(f"{n:>4}  {line}")


def run_book_cell(project, book, work, *, member=None, genre="prose", titles=None,
                  section=None, ranges=None, mode="nhap", keyword="", preview=True,
                  semantic=False, boundaries=None, allow_clc=None, sentence_rows=None,
                  output_root=None, keep_han_lines=None, require_section_ranges=None, tooling=None,
                  allow_bertalign=False, bertalign_model=None):
    if mode not in MODES:
        raise ValueError(f"CHE_DO cần thuộc {sorted(MODES)}.")
    if mode in {"ranh_gioi", "tach", "kiem_tra"} and not semantic:
        raise ValueError(f"Chế độ {mode} cần bật luồng theo ranh giới câu/vế.")
    if not (re.fullmatch(MA_SACH_PATTERN, book) and (not member or re.fullmatch(r"TV\d{2}", member))
            and re.fullmatch(WORK_NAME_PATTERN, work)):
        raise ValueError("Mã tác phẩm, thành viên hoặc số bài/quyển không hợp lệ.")
    if section is not None and not re.fullmatch(WORK_NAME_PATTERN, section):
        raise ValueError("Mã mục không hợp lệ.")

    print("/".join(filter(None, (book, work, member, section))), flush=True)
    if mode == "nguon":
        root = clean_book_root(project, book, member, output_root=output_root)
        show_sources(root, book, member, work, keyword)
        return

    settings = {"genre": genre, "titles": titles or {}, "ranges": ranges}
    if mode == "xuat" and not semantic:
        book_root = clean_book_root(project, book, member, output_root=output_root)
        draft_path = alignment_audit_dir(book_root, member, work, section) / "draft.json"
        if not draft_path.is_file():
            raise FileNotFoundError(f"Chạy CHE_DO = 'nhap' trước để tạo {draft_path}.")
        settings.update(read_json(draft_path).get("settings", {}))
    alignment = run_alignment(project, book, work, member=member, section=section,
                              export=mode == "xuat", semantic=semantic, boundaries=boundaries,
                              segment_only=mode in {"tach", "kiem_tra"}, allow_clc=allow_clc,
                              sentence_rows=sentence_rows, boundary_only=mode == "ranh_gioi",
                              output_root=output_root, keep_han_lines=keep_han_lines,
                              require_section_ranges=require_section_ranges, tooling=tooling,
                              allow_bertalign=allow_bertalign, bertalign_model=bertalign_model,
                              **settings)
    if mode in {"tach", "ranh_gioi"}:
        show_units(alignment, preview)
    elif mode == "kiem_tra":
        path = Path(alignment["audit"]) / "review.json"
        review = read_json(path)
        verify_identity(review, alignment["work"], alignment["fingerprint"])
        if not isinstance(review.get("links"), dict) or set(review["links"]) != {"am", "nghia", "tho"}:
            raise ValueError("review.json cần đủ ba danh sách am, nghia và tho.")
        required = review_requirements(alignment["units"], review["links"], alignment["boundary_warnings"])
        alignment.update(required)
        if alignment["settings"].get("sentence_rows"):
            alignment["sentence_issues"] = sentence_issues(
                alignment["units"], review["links"], review.get("sentence_notes", {}))
        alignment["review"] = str(path)
        alignment["status"]["review"] = f"{path.name} · approved={review.get('approved')}"
    show_alignment(alignment, preview=preview)
    return alignment


def run_book_batch(project, book, selections, *, member=None, mode="nhap", keyword="",
                   semantic=False, allow_clc=None, sentence_rows=None, output_root=None, tooling=None,
                   allow_bertalign=False, bertalign_model=None):
    """Run each configured selection in order using the single-work workflow."""
    labels = ["_".join(filter(None, (item["work"], item.get("section")))) for item in selections]
    if not labels or len(labels) != len(set(labels)):
        raise ValueError("Danh sách chạy hàng loạt phải có ít nhất một bài/mục và mỗi mục chỉ xuất hiện một lần.")
    if mode not in MODES:
        raise ValueError(f"CHE_DO cần thuộc {sorted(MODES)}.")

    results, errors = {}, {}
    for index, (label, selection) in enumerate(zip(labels, selections), 1):
        print(f"\n[{index}/{len(labels)}] {label}", flush=True)
        try:
            options = {"semantic": semantic, "allow_clc": allow_clc, "sentence_rows": sentence_rows,
                       "tooling": tooling, "allow_bertalign": allow_bertalign,
                       "bertalign_model": bertalign_model}
            options.update(selection)
            results[label] = run_book_cell(project, book, **options, member=member,
                                           mode=mode, keyword=keyword, preview=False,
                                           output_root=output_root)
        except (OSError, RuntimeError, ValueError) as error:
            errors[label] = str(error)
            print(f"Lỗi | {error}", flush=True)

    print(f"\nĐã chạy {len(results)}/{len(labels)} bài/mục. Lỗi xử lý: {len(errors)}.")
    return {"results": results, "errors": errors}


def approve_review(alignment, reason):
    """Apply an explicit approval to the draft shown by the verification cell."""
    if not reason.strip() or alignment.get("boundary_blockers"):
        raise ValueError("Cần lý do duyệt và ranh giới đã chốt.")
    audit = Path(alignment["audit"])
    path = audit / "review.json"
    draft, review = read_json(audit / "draft.json"), read_json(path)
    for record in (draft, review):
        verify_identity(record, alignment["work"], alignment["fingerprint"])
    if any(draft[field] != alignment[field] for field in ("units", "sources")):
        raise ValueError("Bản nháp khác nguồn hoặc đơn vị vừa kiểm tra.")
    if not isinstance(review.get("links"), dict) or set(review["links"]) != {"am", "nghia", "tho"}:
        raise ValueError("Bản duyệt cần đủ ba danh sách âm, nghĩa, thơ.")
    required = review_requirements(alignment["units"], review["links"], alignment.get("boundary_warnings", {}))
    if required["overlaps"]:
        raise ValueError("Còn nhóm Hán chồng ranh giới.")
    if alignment["settings"].get("sentence_rows"):
        notes = review.get("sentence_notes", {})
        require_notes(notes, {i for issue in sentence_issues(alignment["units"], {}) for i in issue["han_ids"]},
                      "sentence_notes")
        if sentence_issues(alignment["units"], review["links"], notes):
            raise ValueError("Còn hàng chứa nhiều câu Hán.")
    require_notes(review.get("skipped", {}), {i for ids in required["unmatched"].values() for i in ids}, "skipped")
    require_notes(review.get("han_gap_notes", {}), required["han_gap_keys"], "han_gap_notes")
    require_notes(review.get("boundary_notes", {}), required["boundary_warnings"], "boundary_notes")
    if review.get("approved") is True:
        return path
    previous = path.read_bytes()
    if read_json(path) != review:
        raise ValueError("Review thay đổi trong lúc kiểm tra. Chạy lại phần kiểm tra.")
    identity = hashlib.sha256(previous).hexdigest()[:16]
    backup = audit / "history" / f"review_before_approval_{identity}.json"
    write_protected({backup: previous})
    review["approved"] = True
    review["approval"] = {"basis": reason, "at": datetime.now(timezone.utc).isoformat(),
                          "previous_file": str(backup)}
    write_json(path, review)
    return path


def merge_exports(batch, output, name, *, expected=()):
    """Read back each reviewed TSV and write one versioned CSV/XLSX and index."""
    if not re.fullmatch(MA_SACH_PATTERN, name):
        raise ValueError("Tên bảng tổng dùng chữ, số, dấu gạch hoặc gạch dưới.")
    rows, index = [], []
    errors = dict(batch["errors"])
    for label, result in batch["results"].items():
        try:
            table, = (Path(file) for file in result["files"] if file.endswith("_parallel.tsv"))
            with table.open(encoding="utf-8-sig", newline="") as stream:
                values = list(csv.reader(stream, delimiter="\t", quoting=csv.QUOTE_NONE))
            if values != [row["cells"] for row in result["rows"]] or any(len(row) != len(HEADERS) for row in values):
                raise ValueError(f"TSV khác bản vừa xác minh: {table}")
            index.append(dict(work=result["work"], fingerprint=result["fingerprint"], source=str(table),
                              review=str(Path(result["audit"]) / "review.json"), start=len(rows) + 2, count=len(values)))
            rows.extend(values)
        except (OSError, KeyError, TypeError, ValueError) as error:
            errors[label] = str(error)
    for label in sorted(set(expected) - batch["results"].keys() - errors.keys()):
        errors[label] = "Chưa xuất bài/mục đã khai báo."
    if not rows:
        raise ValueError(f"Chưa có hàng hợp lệ để gộp: {errors}")
    output = Path(output)
    buffer = io.StringIO(newline="")
    csv.writer(buffer).writerows([HEADERS, *rows])
    data = buffer.getvalue().encode("utf-8-sig")
    excel = xlsx_bytes("DONG_HANG", HEADERS, rows)
    report = {"complete": not errors, "rows": len(rows), "index": index, "errors": errors,
              "rows_with_meaning": sum(bool(row[2].strip()) for row in rows)}
    version = 1
    while True:
        suffix = "partial_" if errors else ""
        stem = f"{name}_parallel_{suffix}v{version:02d}"
        files = {output / f"{stem}.csv": data, output / f"{stem}.xlsx": excel,
                 output / f"{stem}.json": json_bytes(report)}
        if all(not path.exists() or path.read_bytes() == content for path, content in files.items()):
            break
        version += 1
    write_protected(files)
    return {**report, "files": [str(path) for path in files]}
