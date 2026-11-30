"""Đọc OCR thô, làm sạch có truy vết và xuất mỗi bản văn theo từng bài."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from zipfile import ZipFile
import csv
import hashlib
import io
import json
import re
import unicodedata

from hanviet_pipeline.core.config import MA_SACH_PATTERN, doc_ten_tac_pham, ten_tac_pham
from .quality import clean_review_flags, repeated_regions


PUNCTUATION_REPLACEMENTS = {}
KNOWN_NON_CONTENT_LINES = {}
CHARACTER_FILTERS = {}
NATIVE_VIET_FIXES = set()
REMOVE_PERCENT_NOTE_MARKERS = False
CHARACTER_MODES = {"preserve", "letters", "latin", "han"}


def configure(*, input_path, output_root, topic, codes, kinds, run_name, dictionary,
              input_granularity="parts", punctuation=None, known_non_content=None,
              character_filters=None, native_viet_fixes=(), remove_percent_notes=False,
              excluded_work_keys=(), pdf_sources=None, source_images_root=None, work_title=""):
    global INPUT_PATH, OUTPUT_ROOT, TOPIC_CODE, SELECTED_CODES, SELECTED_KINDS
    global RUN_NAME, DICT_PATH, REVIEW_CSV, INPUT_GRANULARITY, SOURCE_IMAGES_ROOT
    global PUNCTUATION_REPLACEMENTS, KNOWN_NON_CONTENT_LINES, CHARACTER_FILTERS
    global NATIVE_VIET_FIXES, REMOVE_PERCENT_NOTE_MARKERS, EXCLUDED_WORK_KEYS, PDF_SOURCES, WORK_TITLE
    if input_granularity not in {"parts", "merged"}:
        raise ValueError("INPUT_GRANULARITY cần là parts hoặc merged.")
    if any(not re.fullmatch(MA_SACH_PATTERN, item) for item in (*codes, topic, run_name)):
        raise ValueError("Mã sách, mã đề tài hoặc tên lượt làm sạch không hợp lệ.")
    if not set(kinds) <= TEXT_FOLDERS.keys() or set(character_filters or ()) - TEXT_FOLDERS.keys():
        raise ValueError("Bản văn trong cấu hình làm sạch không hợp lệ.")
    if set((character_filters or {}).values()) - CHARACTER_MODES:
        raise ValueError(f"Chế độ lọc ký tự cần thuộc {sorted(CHARACTER_MODES)}.")
    INPUT_PATH, OUTPUT_ROOT = Path(input_path).resolve(), Path(output_root).resolve()
    SOURCE_IMAGES_ROOT = Path(source_images_root).resolve() if source_images_root else INPUT_PATH
    TOPIC_CODE, RUN_NAME, DICT_PATH = topic, run_name, Path(dictionary)
    SELECTED_CODES, SELECTED_KINDS = set(codes), set(kinds)
    REVIEW_CSV = OUTPUT_ROOT / "05_quan_ly" / RUN_NAME / "duyet_lam_sach.csv"
    INPUT_GRANULARITY = input_granularity
    PUNCTUATION_REPLACEMENTS, KNOWN_NON_CONTENT_LINES = punctuation or {}, known_non_content or {}
    CHARACTER_FILTERS = character_filters or {}
    NATIVE_VIET_FIXES = set(native_viet_fixes)
    REMOVE_PERCENT_NOTE_MARKERS = remove_percent_notes
    EXCLUDED_WORK_KEYS, PDF_SOURCES = set(excluded_work_keys), pdf_sources or {}
    WORK_TITLE = work_title
    return REVIEW_CSV


# 2.1 Đọc TXT và ánh xạ về ảnh/PDF
def sha256(data):
    return hashlib.sha256(data).hexdigest()


def natural_key(text):
    return [int(s) if s.isdigit() else s.casefold() for s in re.split(r"(\d+)", text)]



def describe_source(name):
    parts = PurePosixPath(name.replace("\\", "/")).parts
    if not name.lower().endswith(".txt") or "05_quan_ly" in parts:
        return None
    stage = next((p for p in ("02_ocr_tho", "01_nguon") if p in parts), None)
    if stage is None:
        return None
    pos = parts.index(stage)
    if pos < 1:
        return None
    code = parts[pos - 1].removeprefix(TOPIC_CODE + "_")
    tail = parts[pos + 1:]
    if code not in SELECTED_CODES or not tail:
        return None
    if tail[0] == "han":
        kind, depth = "han", 2
    elif len(tail) > 1 and tail[0] == "viet":
        kind, depth = tail[1], 3
    else:
        return None
    if kind not in SELECTED_KINDS or len(tail) != depth + (stage == "02_ocr_tho"):
        return None
    filename = parts[-1]
    if stage == "02_ocr_tho" and filename.endswith("_ocr_tho.txt") != (INPUT_GRANULARITY == "merged"):
        return None
    stem = parts[-2] if stage == "02_ocr_tho" else Path(filename).stem
    parsed = doc_ten_tac_pham(stem, code)
    if not parsed or parsed[2] != kind:
        return None
    _, work, _, version = parsed
    work = re.sub(r"_tv\d{2}(?=_|$)", "", work, flags=re.IGNORECASE)
    return dict(code=code, kind=kind, work=ten_tac_pham(code, work, kind, version),
                original_stem=stem, stage=stage)


def read_sources(path):
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Chưa có đầu vào: {path}. Đặt INPUT_PATH đúng thư mục/ZIP OCR.")
    if path.is_dir():
        entries = [(p.relative_to(path).as_posix(), p) for p in path.rglob("*.txt")]
        get_bytes = lambda item: item.read_bytes()
        archive = None
    elif path.suffix.lower() == ".zip":
        archive = ZipFile(path)
        entries = [(p.filename, p) for p in archive.infolist() if not p.is_dir()]
        get_bytes = archive.read
    else:
        raise ValueError("INPUT_PATH phải là thư mục hoặc ZIP.")
    sources, identities, work_stages = [], set(), {}
    try:
        for name, item in sorted(entries, key=lambda pair: natural_key(pair[0])):
            info = describe_source(name)
            if info is None:
                continue
            if (info["code"], info["kind"], info["work"]) in EXCLUDED_WORK_KEYS:
                continue
            work_key = (info["code"], info["kind"], info["work"])
            stage = info["stage"]
            if work_stages.setdefault(work_key, stage) != stage:
                raise ValueError(f"Trùng nguồn TXT trực tiếp và OCR cho {info['work']}.")
            part = PurePosixPath(name).name if stage == "02_ocr_tho" else ""
            identity = (*work_key, part)
            if identity in identities:
                raise ValueError(f"Nguồn trùng nhiều lượt chạy: {name}. Chọn một thư mục OCR.")
            identities.add(identity)
            raw = get_bytes(item)
            sources.append(dict(info, relative_path=name, text=raw.decode("utf-8-sig"),
                                source_sha256=sha256(raw)))
    finally:
        if archive is not None:
            archive.close()
    if not sources:
        raise ValueError("Không tìm thấy TXT đúng cấu trúc. Kiểm tra INPUT_PATH và INPUT_GRANULARITY.")
    return sources


def attach_native_vietnamese_pages(source, root):
    text_path = PurePosixPath(source["relative_path"])
    book = PurePosixPath(*text_path.parts[:text_path.parts.index("01_nguon")])
    index = root / book / "05_quan_ly" / "nguon_tho_viet.json"
    if not index.is_file():
        return
    relative = text_path.relative_to(book).as_posix()
    exports = json.loads(index.read_text(encoding="utf-8"))["exports"]
    pages = next((entry["pages"] for entry in exports if entry["file"] == relative), [])
    segments = source["text"].split("\f")
    if len(segments) == len(pages) and all(
            sha256(segment.encode("utf-8")) == page["selected_sha256_utf8"]
            for segment, page in zip(segments, pages)):
        source["review_pages"] = [dict(pdf_page=page["pdf_page"]) for page in pages]


def attach_review_pages(sources, root):
    """Gắn trang theo manifest và chỉ dùng tọa độ khi TXT/ảnh khớp bản OCR."""
    root = Path(root)
    manifest = root / "05_quan_ly" / "ghep_theo_tac_pham.json"
    entries = json.loads(manifest.read_text(encoding="utf-8")) if manifest.is_file() else []
    by_work = {(r["work"], r["sha256"]): r["source_files"]
               for r in entries if r.get("status") == "merged"}
    for source in sources:
        if source["stage"] == "01_nguon":
            attach_native_vietnamese_pages(source, root)
            continue
        text_path = PurePosixPath(source["relative_path"])
        segments = source["text"].split("\f")
        names = by_work.get((source["original_stem"], source["source_sha256"]))
        if not text_path.name.endswith("_ocr_tho.txt") and len(segments) == 1:
            names = [text_path.with_suffix(".png").name]
        if not names or len(names) != len(segments):
            continue
        source["review_pages"] = []
        stage = text_path.parts.index("02_ocr_tho")
        book = text_path.parts[stage - 1]
        version_folder = text_path.parts[stage + 1:-1]
        for segment, source_name in zip(segments, names):
            image_name = PurePosixPath(source_name).name
            part = root / text_path.parent / Path(image_name).with_suffix(".txt")
            image_folder = Path(*version_folder)
            possible_images = (
                SOURCE_IMAGES_ROOT / book / "01_nguon" / image_folder / image_name,
                SOURCE_IMAGES_ROOT / f"{TOPIC_CODE}_{source['code']}" / "01_nguon" / image_folder / image_name,
                SOURCE_IMAGES_ROOT / book / "01_nguon" / image_folder.parent / source["original_stem"] / image_name,
                SOURCE_IMAGES_ROOT / f"{TOPIC_CODE}_{source['code']}" / "01_nguon" / image_folder.parent / source["original_stem"] / image_name,
            )
            image = next((path for path in possible_images if path.is_file()), possible_images[0])
            page_match = re.search(r"_pdfp(\d+)\.png$", image_name)
            metadata = part.with_suffix(".meta.json")
            meta = json.loads(metadata.read_text(encoding="utf-8")) if metadata.is_file() else {}
            local = meta.get("source", {}).get("local_path")
            if local:
                original = Path(local).resolve()
                if original.is_relative_to(SOURCE_IMAGES_ROOT) and original.is_file():
                    image = original
            valid_image = image if image.is_file() else None
            polygons = {}
            ocr_flags = {}
            if meta and part.is_file() and valid_image:
                part_bytes = part.read_bytes()
                if (sha256(part_bytes) == meta["output_hashes"]["txt"]
                    and part_bytes.decode("utf-8-sig") == segment
                    and sha256(image.read_bytes()) == meta["identity"]["source_sha256"]):
                    reading_map = meta["review"].get("reading_map", [])
                    if len(segment.split("\n")) == len(reading_map):
                        polygons = {row["txt_line"]: row["polygon"] for row in reading_map}
                        recognition = part.with_suffix(".json")
                        if recognition.is_file() and sha256(recognition.read_bytes()) == meta["output_hashes"].get("json"):
                            data = json.loads(recognition.read_text(encoding="utf-8")).get("res", {})
                            for entry in reading_map:
                                model_index = entry.get("index_model")
                                if not isinstance(model_index, int):
                                    continue
                                flags = []
                                scores = data.get("rec_scores", [])
                                score = scores[model_index] if model_index < len(scores) else None
                                if score is None:
                                    flags.append("ocr_unknown_confidence")
                                elif score < 0.80:  # Cùng ngưỡng mặc định của notebook OCR.
                                    flags.append("ocr_low_confidence")
                                details = data.get("line_details", [])
                                if model_index < len(details):
                                    flags += ["ocr_" + flag for flag in details[model_index].get("flags", [])]
                                if meta["review"].get("layout_flags"):
                                    flags.append("ocr_layout_check")
                                ocr_flags[entry["txt_line"]] = flags
            source["review_pages"].append(dict(pdf_page=int(page_match[1]) if page_match else None,
                source_image=valid_image.relative_to(SOURCE_IMAGES_ROOT).as_posix() if valid_image else "",
                polygons=polygons, ocr_flags=ocr_flags))


def checked_output_path(relative):
    relative = Path(relative)
    if relative.anchor or ".." in relative.parts:
        raise ValueError(f"Đường dẫn đầu ra không hợp lệ: {relative}")
    target = OUTPUT_ROOT.resolve() / relative
    if target.resolve() != target or target.is_symlink():
        raise ValueError(f"Đích đầu ra bị chuyển hướng: {target}")
    return target


# 3.1 Các quy tắc dùng chung
def normalize_latin(text):
    result, pending = [], []
    for ch in text:
        is_latin = "LATIN" in unicodedata.name(ch, "")
        is_mark = unicodedata.category(ch).startswith("M")
        if is_latin or (is_mark and pending):
            pending.append(ch)
        else:
            if pending:
                result.append(unicodedata.normalize("NFC", "".join(pending)))
                pending = []
            result.append(ch)
    if pending:
        result.append(unicodedata.normalize("NFC", "".join(pending)))
    return "".join(result)


def normalize_spaces(line):
    line = "".join(" " if c == "\t" or unicodedata.category(c) == "Zs" else c for c in line)
    line = re.sub(r" +", " ", line).strip(" ")
    return line


def word_spans(text):
    start = None
    for i, ch in enumerate(text + " "):
        inside = unicodedata.category(ch)[0] in "LMN"
        if inside and start is None:
            start = i
        elif not inside and start is not None:
            yield start, i, text[start:i]
            start = None


def suffix_digit_suggestion(text):
    # Chỉ gợi ý xóa hậu tố số; không sửa số đứng riêng hoặc số chen giữa chữ.
    edits = []
    for start, end, token in word_spans(text):
        split = len(token)
        while split and token[split - 1].isdigit():
            split -= 1
        prefix = token[:split]
        if split < len(token) and any(c.isalpha() for c in prefix) and not any(c.isdigit() for c in prefix):
            edits.append((start + split, end))
    for start, end in reversed(edits):
        text = text[:start] + text[end:]
    return text


def load_pronunciation_vocabulary(path):
    path = Path(path)
    if not path.is_file():
        print("Không có từ điển tại DICT_PATH; bỏ thống kê ngoài từ điển.")
        return set()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames or "QuocNgu" not in reader.fieldnames:
            raise ValueError("Từ điển cần cột QuocNgu.")
        return {normalize_latin(row["QuocNgu"].strip()).casefold() for row in reader}



EMPTY_BRACKETS = re.compile(r"\(\s*\)|\[\s*\]|（\s*）|【\s*】")
NOTE_MARK = re.compile(r"\(\s*\d+\s*\)|\[\s*\d+[a-z]?\s*\]|（\s*\d+\s*）|【\s*\d+\s*】")


def clean_shared(line):
    text = normalize_spaces(line)
    rules = ["whitespace"] if text != line else []
    without_empty = normalize_spaces(EMPTY_BRACKETS.sub(" ", text))
    if without_empty != text:
        rules.append("empty_brackets")
    text = without_empty
    if "[MASK]" not in text:  # Custom punctuation replacements never touch MASK.
        replaced = text
        for old, new in PUNCTUATION_REPLACEMENTS.items():
            replaced = replaced.replace(old, new)
        if replaced != text:
            rules.append("punctuation_config")
        text = replaced
    return text, rules


def common_flags(text):
    visible = text.replace("[MASK]", "")
    flags = []
    if NOTE_MARK.search(visible):
        flags.append("possible_note_marker")
    if any(visible.count(a) != visible.count(b) for a, b in
           [("(", ")"), ("[", "]"), ("（", "）"), ("【", "】")]):
        flags.append("unbalanced_brackets")
    if re.fullmatch(r"\d+", visible.strip()):
        flags.append("standalone_number")
    if any(any(c.isalpha() for c in token) and any(c.isdigit() for c in token)
           for _, _, token in word_spans(visible)):
        flags.append("letters_attached_to_digits")
    if re.search(r"[_#@=<>\\|{}~^$]", visible) or any(
            unicodedata.category(c) in {"Cc", "Cf"} or c == "\ufffd" for c in visible):
        flags.append("unexpected_symbol")
    if any(unicodedata.category(c).startswith("M") and (i == 0 or text[i-1].isspace()) for i,c in enumerate(text)):
        flags.append("detached_diacritic")
    return flags

PERCENT_NOTE_MARK = re.compile(
    r"\([ \t]*(?:\d+[ \t]*)?[%％][ \t]*\)|"
    r"（[ \t]*(?:\d+[ \t]*)?[%％][ \t]*）|"
    r"\[[ \t]*(?:\d+[ \t]*)?[%％][ \t]*\]|"
    r"\d+(?:[.,]\d+)?[ \t]*[%％]|s[%％]|[%％]"
)

def strip_percent_notes(text):
    """Bỏ cụm số–%, kể cả s% đã xác minh là số chú thích OCR sai; giữ số khác."""
    def clean_piece(match):
        line = match.group()
        if not PERCENT_NOTE_MARK.search(line): return line
        def remove(marker):
            left = line[marker.start()-1:marker.start()] if marker.start() else ""
            right = line[marker.end():marker.end()+1]
            return " " if left.isalpha() and right.isalpha() else ""
        result = PERCENT_NOTE_MARK.sub(remove, line)
        result = re.sub(r"[ \t]{2,}", " ", result)
        result = re.sub(r"[ \t]+(?=[,.;:!?])", "", result)
        return result.strip(" \t")
    return re.sub(r"[^\r\n\f]+", clean_piece, text)


def filter_characters(text, mode="preserve"):
    """Xem hoặc áp quy tắc đã chọn. Giữ khoảng trắng, [MASK] và dấu tổ hợp đi với chữ."""
    if mode not in CHARACTER_MODES:
        raise ValueError(f"Quy tắc ký tự không hợp lệ: {mode}")
    if mode == "preserve":
        return text
    chunks = re.split(r"(\[MASK\])", normalize_latin(text))
    for index in range(0, len(chunks), 2):
        chars = []
        follows_letter = False
        for char in chunks[index]:
            name = unicodedata.name(char, "")
            han = name.startswith(("CJK UNIFIED IDEOGRAPH-", "CJK COMPATIBILITY IDEOGRAPH-")) or char == "〇"
            accepted = (char.isalpha() if mode == "letters" else
                        char.isalpha() and "LATIN" in name if mode == "latin" else han)
            mark = unicodedata.category(char).startswith("M")
            if accepted or char in " \t\r\n\f" or (mark and follows_letter):
                chars.append(char)
            elif mode != "han":
                chars.append(" ")
            follows_letter = accepted or (mark and follows_letter)
        chunks[index] = "".join(chars)
    return re.sub(" +", " ", "".join(chunks))


# 3.2 Làm sạch bản Hán
def clean_han(line):
    """Giữ nguyên mã chữ Hán, kể cả chữ hiếm và chữ vùng dùng riêng."""
    text, rules = clean_shared(line)
    flags = common_flags(text) + clean_review_flags(text, "han")
    if any(c.isalpha() and "LATIN" in unicodedata.name(c, "")
           for c in text.replace("[MASK]", "")):
        flags.append("latin_in_han")
    if re.search(r"[%％○]", text):
        flags.append("han_symbol_check")
    return text, rules, flags


# 3.3 Làm sạch các bản Việt
VIET_LABELS = {
    "dich_am": {"phiên âm", "dịch âm"},
    "dich_nghia": {"dịch nghĩa"},
    "dich_tho": {"dịch thơ"},
}


def clean_viet(line, kind, *, native_pdf=False):
    nfc = normalize_latin(line)
    normalized = nfc.translate(str.maketrans("Ƣƣ", "Ưư")) if native_pdf else nfc
    without_folios = re.sub(r"\[\d{1,3}[ab]\]", "", normalized) if native_pdf else normalized
    text, rules = clean_shared(without_folios)
    if without_folios != normalized:
        rules.insert(0, "vietnamese_pdf_folio")
    if normalized != nfc:
        rules.insert(0, "vietnamese_pdf_glyph")
    if nfc != line:
        rules.insert(0, "vietnamese_nfc")
    if text.casefold().rstrip(":").rstrip() in VIET_LABELS.get(kind, set()):
        return "", rules + ["standalone_version_label"], []
    flags = common_flags(text) + clean_review_flags(text, kind)
    if re.search(r"[%％]", text) and not REMOVE_PERCENT_NOTE_MARKERS:
        flags.append("percent_check")
    if re.fullmatch(r"chú thích\s*:?", text, re.IGNORECASE):
        flags.append("possible_note_section")
    return text, rules, flags


# 3.4 Tạo dòng duyệt và gắn vị trí nguồn
def build_records(sources, vocabulary):
    records = []
    for source in sources:
        pages = source["text"].replace("\r\n", "\n").replace("\r", "\n").split("\f")
        kind = source["kind"]
        native_pdf = source["stage"] == "01_nguon" and kind in NATIVE_VIET_FIXES
        normalized = [[clean_han(line) if kind == "han" else clean_viet(line, kind, native_pdf=native_pdf)
                       for line in page.split("\n")] for page in pages]
        counts = Counter(text for page in normalized for text, _, _ in page if text)
        for page_no, page in enumerate(normalized, 1):
            lines = pages[page_no - 1].split("\n")
            page_maps = source.get("review_pages", [])
            location = page_maps[page_no - 1] if page_no <= len(page_maps) else {}
            last = max((i for i, (text, _, _) in enumerate(page, 1) if text), default=0)
            for line_no, (text, rules, flags) in enumerate(page, 1):
                filtered = filter_characters(text, CHARACTER_FILTERS.get(kind, "preserve")).strip()
                if filtered != text:
                    rules = [*rules, "configured_character_filter"]
                    text = filtered
                flags = list(flags)
                flags.extend(location.get("ocr_flags", {}).get(line_no, []))
                if text and counts[text] > 1:
                    flags.append("repeated_line")
                if text and text in KNOWN_NON_CONTENT_LINES.get((source["code"], kind), set()):
                    flags.append("configured_non_content_line")
                if page_no < len(pages) and line_no == last:
                    flags.append("page_boundary_check")
                oov = set()
                if kind == "dich_am" and vocabulary:
                    oov = {token.casefold() for _, _, token in word_spans(text.replace("[MASK]", " "))
                           if all(unicodedata.category(c)[0] in "LM" for c in token)
                           and token.casefold() not in vocabulary}
                row_id = sha256(json.dumps([source["relative_path"], source["source_sha256"],
                                           page_no, line_no], ensure_ascii=False).encode())[:24]
                records.append(dict(row_id=row_id, relative_path=source["relative_path"],
                    source_sha256=source["source_sha256"], code=source["code"], kind=kind,
                    work=source["work"], page=page_no, line=line_no, raw=lines[line_no - 1], clean=text,
                    pdf_page=location.get("pdf_page") or "", source_image=location.get("source_image", ""),
                    polygon=location.get("polygons", {}).get(line_no),
                    automatic_rules=";".join(rules), reasons=";".join(flags),
                    suggested=suffix_digit_suggestion(text) if kind != "han" else text,
                    context_before=lines[line_no - 2] if line_no > 1 else "",
                    context_after=lines[line_no] if line_no < len(lines) else "",
                    oov_tokens=" | ".join(sorted(oov))))
    suspected = repeated_regions(records)
    for row in records:
        if row["row_id"] in suspected:
            row["reasons"] = ";".join(filter(None, (row["reasons"], "overlapping_ocr_duplicate")))
    return records


def csv_bytes(rows, fields):
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8-sig")


def write_once(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() == data:
            return
        raise FileExistsError(f"Đã có file khác nội dung, không ghi đè: {path}")
    with path.open("xb") as stream:
        stream.write(data)


def preview_sources(*, export_review=False):
    sources = read_sources(INPUT_PATH)
    if INPUT_PATH.is_dir():
        attach_review_pages(sources, INPUT_PATH)
    # 4.1 Tạo hoặc đọc vị trí bảng duyệt
    vocabulary = load_pronunciation_vocabulary(DICT_PATH)
    records = build_records(sources, vocabulary)
    review_rows = [dict(row, polygon=json.dumps(row["polygon"]) if row["polygon"] else "",
                        action="", replacement="", note="") for row in records]
    print("Số dòng:", len(records), "| Dòng gắn cờ trước khi áp dụng CSV:", sum(bool(r["reasons"]) for r in records))
    for row in records[:20]:
        print(f'{row["page"]}:{row["line"]}', repr(row["clean"]),
              "=> gợi ý:", repr(row["suggested"]), "|", row["reasons"])
    print("Tiếng dịch âm ngoài từ điển (chỉ gắn cờ):",
          sorted({t for r in records for t in r["oov_tokens"].split(" | ") if t})[:50])


    if export_review and records:
            checked_output_path(REVIEW_CSV.relative_to(OUTPUT_ROOT))
            if REVIEW_CSV.exists():
                print("Giữ nguyên bảng duyệt đã có:", REVIEW_CSV)
            else:
                write_once(REVIEW_CSV, csv_bytes(review_rows, list(review_rows[0])))
                print("Đã tạo:", REVIEW_CSV)
    return sources, records


# 4.2 Đọc quyết định từ CSV
def review_csv_rows(path, records):
    if not Path(path).is_file():
        raise FileNotFoundError(f"Chưa có bảng duyệt: {path}. Chạy cell preview_review trước.")
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    expected = {r["row_id"]: r for r in records}
    if len(rows) != len(expected) or {r.get("row_id") for r in rows} != set(expected):
        raise ValueError("Bảng duyệt thiếu/trùng/thừa dòng hoặc nguồn thay đổi.")
    for row in rows:
        original = expected[row["row_id"]]
        for key in ("source_sha256", "relative_path", "clean", "page", "line"):
            if str(row.get(key, "")) != str(original[key]):
                raise ValueError(f"Bảng duyệt không khớp nguồn/cấu hình: {row['row_id']} / {key}")
    return rows


def validate_review_action(action, replacement, allowed):
    if action not in allowed:
        raise ValueError(f"Action không hợp lệ: {action}")
    forbidden = "\r\f\t" if action == "split_lines" else "\r\n\f\t"
    if any(c in replacement for c in forbidden):
        raise ValueError("replacement có ký tự điều khiển/ngắt trang không hợp lệ.")
    if action == "split_lines" and ("\n" not in replacement or any(not line.strip() for line in replacement.split("\n"))):
        raise ValueError("split_lines cần ít nhất hai dòng không rỗng, có bằng chứng nguồn trong note.")
    if action == "replace" and not replacement.strip():
        raise ValueError("Dùng delete thay cho replacement rỗng.")


def read_decisions(path, records):
    decisions = {}
    for row in review_csv_rows(path, records):
        action = row.get("action", "").strip().casefold()
        replacement = row.get("replacement", "")
        validate_review_action(action, replacement, {"", "keep", "replace", "delete", "join_next", "split_lines"})
        if action == "split_lines" and not row.get("note", "").strip():
            raise ValueError("split_lines cần ghi vị trí và lý do đối chiếu nguồn.")
        decisions[row["row_id"]] = dict(action=action, replacement=replacement, note=row.get("note", ""))
    return decisions


def apply_decisions(records, decisions):
    output, audit = [], []
    for record in records:
        decision = decisions.get(record["row_id"], {})
        action = decision.get("action", "")
        text = decision.get("replacement", "") if action in {"replace", "split_lines"} else record["clean"]
        if REMOVE_PERCENT_NOTE_MARKERS and record["kind"] != "han":
            before_percent = text
            text = strip_percent_notes(text)
            if text != before_percent:
                audit.append(dict(row_id=record["row_id"],source=record["relative_path"],
                    source_sha256=record["source_sha256"],page=record["page"],line=record["line"],
                    pdf_page=record.get("pdf_page"),before=before_percent,after=text,
                    action="remove_percent_note",note="Bỏ dấu chú thích phần trăm theo cấu hình tác phẩm."))
        deleted = action == "delete"
        output.append(dict(record, text=text, deleted=deleted, join_next=action == "join_next"))
        trace = dict(row_id=record["row_id"], source=record["relative_path"],
                     source_sha256=record["source_sha256"], page=record["page"],
                     pdf_page=record.get("pdf_page"), line=record["line"])
        if record["raw"] != record["clean"]:
            audit.append(dict(trace, before=record["raw"], after=record["clean"],
                action="automatic", rules=record["automatic_rules"]))
        if action:
            audit.append(dict(trace, before=record["clean"], after=None if deleted else text,
                action=action, note=decision.get("note", "")))
    return output, audit


def assemble_works(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[(row["code"], row["kind"], row["work"])].append(row)
    result = {}
    for key, group in groups.items():
        chunks = []
        pending = False
        previous_location = None
        has_text_on_part = False
        for row in group:
            row["clean_start"] = row["clean_end"] = None
            location = (row["relative_path"], row["page"])
            if location != previous_location:
                if previous_location is not None and not pending:
                    chunks.append("\f")
                has_text_on_part = False
                previous_location = location
            if row["deleted"] or not row["text"]:
                continue
            if pending:
                chunks.append("" if key[1] == "han" else " ")
            elif has_text_on_part:
                chunks.append("\n")
            row["clean_start"] = sum(len(chunk) for chunk in chunks)
            chunks.append(row["text"])
            row["clean_end"] = row["clean_start"] + len(row["text"])
            pending = row["join_next"]
            has_text_on_part = True
        if pending:
            raise ValueError(f"join_next ở cuối tác phẩm không có dòng tiếp: {key}")
        result[key] = "".join(chunks)
    return result


def flagged_pages(records, kind):
    groups = defaultdict(list)
    for row in records:
        if row["reasons"] and row["kind"] == kind:
            groups[(row["code"], row["pdf_page"])].append(row)
    return groups


def image_data_uri(image, limit):
    import base64
    image.thumbnail(limit)
    stream = io.BytesIO()
    image.convert("RGB").save(stream, format="PNG")
    return "data:image/png;base64," + base64.b64encode(stream.getvalue()).decode("ascii")


def pdf_page_image(code, page, kind):
    from contextlib import closing
    import pypdfium2 as pdfium

    path = PDF_SOURCES.get((code, kind))
    if path is None:
        raise ValueError("Khai báo PDF_SOURCES[(mã sách, bản văn)] để xem PDF.")
    with pdfium.PdfDocument(path) as document:
        if not 1 <= page <= len(document):
            raise ValueError(f"Trang PDF nằm ngoài phạm vi: {page}")
        with closing(document[page - 1]) as pdf_page:
            with closing(pdf_page.render(scale=2)) as bitmap:
                return bitmap.to_pil().copy()


def review_image(row):
    from PIL import Image, ImageDraw

    if not row["source_image"]:
        return None
    with Image.open(SOURCE_IMAGES_ROOT / row["source_image"]) as original:
        polygon = row["polygon"]
        if not polygon:
            return image_data_uri(original.copy(), (650, 680))
        points = [tuple(point) for point in polygon]
        xs, ys = zip(*points)
        pad_x = max(12, int((max(xs) - min(xs)) * 0.25))
        pad_y = max(12, int((max(ys) - min(ys)) * 0.25))
        left, top = max(0, int(min(xs)) - pad_x), max(0, int(min(ys)) - pad_y)
        right = min(original.width, int(max(xs)) + pad_x)
        bottom = min(original.height, int(max(ys)) + pad_y)
        if right <= left or bottom <= top:
            return image_data_uri(original.copy(), (650, 680))
        region = original.crop((left, top, right, bottom)).convert("RGB")
        border = [(x - left, y - top) for x, y in points]
        ImageDraw.Draw(region).line(border + [border[0]], fill="#b52424", width=3)
        return image_data_uri(region, (650, 680))


def show_review_page(records, code, page, kind, full_pdf=False):
    from html import escape
    from IPython.display import HTML, display

    page_rows = flagged_pages(records, kind).get((code, page), [])
    if not page_rows:
        print("Trang này không có cảnh báo trong phạm vi đã chọn.")
        return
    if full_pdf or any(not row["source_image"] for row in page_rows):
        try:
            image = image_data_uri(pdf_page_image(code, page, kind), (1700, 2000))
            display(HTML(f'<img src="{image}" alt="Trang PDF nguon" style="max-width:100%">'))
        except ImportError:
            print("Muốn hiện cả trang PDF, cài pypdfium2 trong kernel đang chạy.")
        except (OSError, ValueError, IndexError, RuntimeError) as exc:
            print(f"Không mở được trang PDF tương ứng: {exc}")

    saved = {}
    if REVIEW_CSV.is_file():
        saved = {row["row_id"]: row for row in review_csv_rows(REVIEW_CSV, records)}
    table = ['<table><tr><th>Ảnh nguồn</th><th>TXT và quyết định</th></tr>']
    for row in page_rows:
        image = review_image(row)
        preview = f'<img src="{image}" alt="Vùng chữ">' if image else "Xem cả trang PDF"
        state = saved.get(row["row_id"], {})
        detail = "\n".join([
            f'{row["kind"]} · {row["work"]} · dòng {row["line"]}',
            row["row_id"], row["reasons"], "",
            f'Trước    {row["context_before"]}',
            f'OCR      {row["raw"]}',
            f'Sau      {row["context_after"]}',
            f'Tự sửa   {row["clean"]}',
            f'Quyết định {state.get("action", "")} {state.get("replacement", "")}',
            f'Ghi chú  {state.get("note", "")}',
        ])
        table.append(f'<tr><td>{preview}</td><td style="text-align:left">'
                     f'<pre style="white-space:pre-wrap">{escape(detail)}</pre></td></tr>')
    display(HTML("".join(table) + "</table>"))


def preview_cleaning(records, *, apply_review=False):
    # 5.1 Xem trước khi xuất
    decisions = read_decisions(REVIEW_CSV, records) if apply_review else {}
    unresolved = [r for r in records if r["reasons"] and not decisions.get(r["row_id"], {}).get("action")]
    cleaned_rows, change_log = apply_decisions(records, decisions)
    cleaned_works = assemble_works(cleaned_rows)
    print("Chưa duyệt:", len(unresolved), "| Thay đổi có log:", len(change_log))
    for key, text in list(cleaned_works.items())[:2]:
        print("\nTÁC PHẨM:", key)
        print(text[:2000])

    # Giữ riêng các chỗ LLM đã xem nhưng chưa đủ bằng chứng sửa chữ.
    source_review_pending = [dict(row_id=r["row_id"], work=r["work"],
        source=r["relative_path"], source_image=r.get("source_image", ""),
        pdf_page=r.get("pdf_page"), line=r["line"], text=r["clean"],
        note=decisions.get(r["row_id"], {}).get("note", ""))
        for r in records if "NEEDS_REVIEW" in decisions.get(r["row_id"], {}).get("note", "")
        or (r["reasons"] and not decisions.get(r["row_id"], {}).get("action"))]
    print("Còn cần đối chiếu nguồn:", len(source_review_pending))
    return cleaned_works, cleaned_rows, change_log, unresolved, source_review_pending, decisions


# 5.2 Xuất TXT và nhật ký
def safe_component(name):
    if name in {"", ".", ".."} or any(c in name for c in '/\\:*?"<>|\r\n\t'):
        raise ValueError(f"Tên đầu ra không an toàn: {name!r}")
    return name


TEXT_FOLDERS = {
    "han": Path("han"),
    "dich_am": Path("viet") / "dich_am",
    "dich_nghia": Path("viet") / "dich_nghia",
    "dich_tho": Path("viet") / "dich_tho",
}


def clean_version_folder(code, kind):
    if not re.fullmatch(MA_SACH_PATTERN, code):
        raise ValueError(f"Mã sách không hợp lệ: {code}")
    return Path(f"{TOPIC_CODE}_{code}") / "03_text_sach" / TEXT_FOLDERS[kind]


def make_export_files(works, rows, audit, sources, unresolved, source_review_pending):
    files, manifest = {}, []
    book_texts = defaultdict(list)
    for (code, kind, stem), text in sorted(works.items(), key=lambda kv: natural_key("/".join(kv[0]))):
        stem = safe_component(stem)
        relative = clean_version_folder(code, kind) / (stem + ".txt")
        files[relative] = text.encode("utf-8")
        if INPUT_GRANULARITY == "merged":
            book_texts[(code, kind)].append((stem, text))
        source_rows = [r for r in rows if (r["code"], r["kind"], r["work"]) == (code, kind, stem)]
        manifest.append(dict(code=code, kind=kind, work=stem, file=relative.as_posix(),
            sha256=sha256(files[relative]), source_rows=[
                dict(row_id=r["row_id"], source=r["relative_path"], source_sha256=r["source_sha256"],
                     page=r["page"], line=r["line"], pdf_page=r.get("pdf_page"),
                     source_image=r.get("source_image", ""), polygon=r.get("polygon"),
                     clean_start=r["clean_start"], clean_end=r["clean_end"],
                     deleted=r["deleted"], join_next=r["join_next"])
                for r in source_rows]))
    for (code, kind), parts in book_texts.items():
        filename = "han.txt" if kind == "han" else f"viet_{kind}.txt"
        files[clean_version_folder(code, kind) / filename] = "\f".join(text for _, text in parts).encode("utf-8")
    for item in manifest:
        index = INPUT_PATH / f"{TOPIC_CODE}_{item['code']}" / "05_quan_ly" / "pdf_text_sources.json"
        if not index.is_file():
            continue
        native = {entry["file"]: entry for entry in json.loads(index.read_text(encoding="utf-8"))["sources"]}
        for row in item["source_rows"]:
            source = native.get(row["source"])
            if source is None:
                continue
            original = next((r for r in source["rows"] if r["raw_line"] == row["line"]), None)
            if original is not None:
                row.update(original_source=source["original_source"], original_source_sha256=source["original_sha256"],
                           original_line=original["original_line"], original_start=original["original_start"],
                           original_end=original["original_end"])
    text_outputs = [dict(file=path.as_posix(), sha256=sha256(data)) for path, data in files.items()]
    management = Path("05_quan_ly") / RUN_NAME
    encode_json = lambda data: (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    files[management / "can_xem_nguon.json"] = encode_json(source_review_pending)
    files[management / "work_manifest.json"] = encode_json(manifest)
    files[management / "changes.jsonl"] = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in audit).encode("utf-8")
    files[management / "summary.json"] = encode_json(dict(
        stage="clean_draft_pending_source_review" if source_review_pending or unresolved else "clean_reviewed_not_alignment_or_quota_certification",
        work_title=WORK_TITLE,
        source_review_complete=not source_review_pending and not unresolved, pending_source_rows=len(source_review_pending),
        source_files=len(sources), works=len(works), changed_or_reviewed_lines=len(audit),
        input_granularity=INPUT_GRANULARITY, unresolved_lines=len(unresolved),
        punctuation_replacements=PUNCTUATION_REPLACEMENTS, text_outputs=text_outputs,
        sources=[dict(path=s["relative_path"], sha256=s["source_sha256"]) for s in sources]))
    return files


def export_cleaning(sources, records, preview, *, apply_review=False, require_review=True):
    cleaned_works, cleaned_rows, change_log, unresolved, source_review_pending, decisions = preview
    if require_review and unresolved:
        raise ValueError(f"Còn {len(unresolved)} dòng cần duyệt. Chưa xuất text sạch.")
    if INPUT_PATH.is_dir():
        for source in sources:
            path = INPUT_PATH / source["relative_path"]
            if sha256(path.read_bytes()) != source["source_sha256"]:
                raise ValueError(f"TXT nguồn đã thay đổi: {path}. Đọc và duyệt lại.")
    else:
        with ZipFile(INPUT_PATH) as archive:
            for source in sources:
                name = source["relative_path"]
                if sha256(archive.read(name)) != source["source_sha256"]:
                    raise ValueError(f"TXT nguồn trong ZIP đã thay đổi: {name}. Đọc và duyệt lại.")
    if apply_review and read_decisions(REVIEW_CSV, records) != decisions:
        raise ValueError("CSV đã thay đổi sau khi xem trước. Chạy lại apply_preview.")
    files = make_export_files(cleaned_works, cleaned_rows, change_log, sources, unresolved, source_review_pending)
    # Kiểm tra tất cả đích trước khi ghi để tránh xuất nửa bộ vì xung đột sẵn có.
    for relative, data in files.items():
        target = checked_output_path(relative)
        if target.exists() and target.read_bytes() != data:
            raise FileExistsError(f"File đích đã khác nội dung: {target}. Kiểm tra file hiện có.")
    for relative, data in files.items():
        write_once(checked_output_path(relative), data)
    print("Đã lưu TXT sạch vào 03_text_sach của từng sách dưới:", OUTPUT_ROOT)
    print("Nhật ký:", REVIEW_CSV.parent)


def reset_clean_outputs(*, delete_outputs=False):
    management = Path("05_quan_ly") / RUN_NAME
    summary_path = checked_output_path(management / "summary.json")

    if not summary_path.is_file():
        print("Lượt này chưa có danh sách file đã xuất:", summary_path)
    else:
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        allowed = {clean_version_folder(code, kind)
                   for code in SELECTED_CODES for kind in TEXT_FOLDERS}
        targets = []
        for item in summary["text_outputs"]:
            relative = Path(item["file"])
            if relative.parent not in allowed or relative.suffix.lower() != ".txt":
                raise ValueError(f"Không thuộc các thư mục TXT sạch đã chọn: {relative}")
            path = checked_output_path(relative)
            if path.exists():
                if not path.is_file() or sha256(path.read_bytes()) != item["sha256"]:
                    raise ValueError(f"File đã thay đổi sau khi xuất: {path}")
                targets.append(path)

        for name in ("can_xem_nguon.json", "work_manifest.json", "changes.jsonl", "summary.json"):
            path = checked_output_path(management / name)
            if path.is_file():
                targets.append(path)
        for path in targets:
            print(path)
        if delete_outputs:
            for path in targets:
                path.unlink()
            print(f"Đã xóa {len(targets)} file đã xuất.")
        else:
            print(f"Xem trước {len(targets)} file. Đổi delete_outputs=True để xóa.")
