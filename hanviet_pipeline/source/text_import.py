"""Tách lớp chữ PDF thành các bản văn theo vùng hoặc khoảng ký tự đã kiểm tra."""

import hashlib
import re
from pathlib import Path

from hanviet_pipeline.core.config import CAC_BAN, MA_BAI_PATTERN, MA_SACH_PATTERN, ten_tac_pham, ten_vung

from hanviet_pipeline.core.models import Box
from hanviet_pipeline.core.storage import backup, json_bytes, sha256, write_protected
from .pdf import extract_text


def import_pdf_text(pdf, book_root, code, selections):
    """Lưu TXT thô, trang PDF, vùng cắt và vị trí của mỗi dòng."""
    if not re.fullmatch(MA_SACH_PATTERN, code) or not selections:
        raise ValueError("Cần mã tác phẩm và danh sách vùng nhập TXT.")
    pdf, book_root = Path(pdf).resolve(), Path(book_root).resolve()
    pdf_sha256 = sha256(pdf)
    archive = book_root / "01_nguon" / "chung" / "ban_goc" / pdf.name
    files, sources = {}, []
    for selection in selections:
        work, kind, page = (selection[key] for key in ("work", "kind", "page"))
        if not re.fullmatch(MA_BAI_PATTERN, work) or kind not in CAC_BAN or page < 1:
            raise ValueError(f"Vùng TXT không hợp lệ: {selection}")
        box = Box(*selection.get("box", (0, 0, 1, 1)))
        original = extract_text(pdf, page, box)
        start, end = selection.get("chars", (0, len(original)))
        if not 0 <= start < end <= len(original):
            raise ValueError(f"Khoảng ký tự ngoài vùng PDF trang {page}.")
        version = selection.get("version", 1)
        stem = ten_tac_pham(code, work, kind, version)
        name = ten_vung(selection.get("sequence", page), page)
        path = book_root / "02_ocr_tho" / CAC_BAN[kind][1] / stem / f"{name}.txt"
        if path in files:
            raise ValueError(f"Trùng phần TXT: {path}. Đặt sequence riêng cho từng vùng.")
        selected = original[start:end]
        if not selected.strip():
            raise ValueError(f"Vùng đã chọn không có chữ ở trang {page}.")
        files[path] = selected.encode("utf-8")
        lines, offset = [], start
        for number, line in enumerate(selected.split("\n"), 1):
            lines.append({"raw_line": number, "original_line": original.count("\n", 0, offset) + 1,
                          "original_start": offset, "original_end": offset + len(line)})
            offset += len(line) + 1
        sources.append({"file": path.relative_to(book_root.parent).as_posix(), "kind": kind,
                        "pdf_page": page, "box": box.as_list(), "original_source": str(pdf),
                        "backup": archive.relative_to(book_root).as_posix(),
                        "original_sha256": pdf_sha256, "sha256": hashlib.sha256(files[path]).hexdigest(),
                        "rows": lines})
    if sha256(pdf) != pdf_sha256 or backup(pdf, archive) != pdf_sha256:
        raise ValueError("PDF đã thay đổi trong lúc trích chữ.")
    files[book_root / "05_quan_ly" / "pdf_text_sources.json"] = json_bytes({"sources": sources})
    write_protected(files)
    return sources
