"""Cleaning review flags and optional spelling suggestions."""

from pathlib import Path
import re
import unicodedata


def clean_review_flags(text, kind):
    """Return review hints without changing the source text."""
    text = text.replace("[MASK]", "")
    flags = []
    if kind == "han" and any(
        "HIRAGANA" in unicodedata.name(char, "") or "KATAKANA" in unicodedata.name(char, "")
        for char in text
    ):
        flags.append("kana_in_han")
    if re.search(r"[―‖○□〔〕〓※｜]", text):
        flags.append("source_symbol_check")
    if "\ufffd" in text or any(unicodedata.category(char) == "Cf" for char in text):
        flags.append("encoding_check")
    if re.search(r"""[（(]\s*(?:[?？]+|[-sSI'"“”]+|[.?'"“”]\d{1,3}|\d{1,3}[?'"])\s*[)）]""", text):
        flags.append("possible_ocr_note_marker")
    if re.search(r"\[\s*\d+\s*/\s*(?:PA|DN|DT)\s*/\s*\d+\s*\]", text):
        flags.append("printed_section_marker")
    if re.search(r'["“”]{2,}|[，、]{2,}|\.{4,}', text):
        flags.append("repeated_punctuation_check")
    if kind != "han" and re.search(r'(?<!\S)\?(?=[^\W\d_])|(?<=[?"”])\d{2,4}(?!\d)', text):
        flags.append("quote_or_note_ocr_check")
    return flags


def repeated_regions(rows):
    """Flag adjacent duplicates in one source page when OCR boxes overlap."""
    repeated = set()
    for left, right in zip(rows, rows[1:]):
        if (
            left["relative_path"] == right["relative_path"]
            and left["page"] == right["page"]
            and left["clean"]
            and left["clean"] == right["clean"]
            and left.get("polygon")
            and right.get("polygon")
            and box_iou(left["polygon"], right["polygon"]) >= 0.7
        ):
            repeated.add(right["row_id"])
    return repeated


def vietnamese_spelling_suggestions(rows, model_dir, limit=20):
    """Use an explicit local spelling model for suggestions only."""
    model_dir = Path(model_dir).resolve()
    if not (model_dir / "config.json").is_file():
        raise FileNotFoundError(f"Thiếu checkpoint sửa chính tả cục bộ: {model_dir}")
    suspects = [row for row in rows if row["kind"] != "han" and row["reasons"]
                and row["clean"] and "[MASK]" not in row["clean"]][:limit]
    if not suspects:
        return []
    from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(model_dir, local_files_only=True)
    model = AutoModelForSeq2SeqLM.from_pretrained(model_dir, local_files_only=True)
    encoded = tokenizer([row["clean"] for row in suspects], padding=True, return_tensors="pt")
    guesses = tokenizer.batch_decode(model.generate(**encoded, max_new_tokens=256), skip_special_tokens=True)
    return [{
        "row_id": row["row_id"], "source_image": row["source_image"], "pdf_page": row["pdf_page"],
        "polygon": row["polygon"], "before": row["clean"], "suggestion": guess,
    } for row, guess in zip(suspects, guesses, strict=True) if row["clean"] != guess]


def box_iou(first, second):
    def bounds(poly):
        x, y = zip(*poly)
        return min(x), min(y), max(x), max(y)

    a, b, c, d = bounds(first)
    e, f, g, h = bounds(second)
    overlap = max(0, min(c, g) - max(a, e)) * max(0, min(d, h) - max(b, f))
    union = (c - a) * (d - b) + (g - e) * (h - f) - overlap
    return overlap / union if union else 0
