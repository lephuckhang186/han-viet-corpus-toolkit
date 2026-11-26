"""Review source boundaries before aligning one Hán sentence per row."""

from .alignment_units import HAN_END, sentence_spans


def boundary_prompt(work, fingerprint, sources, units, texts):
    versions = {}
    for kind in ("han", "nghia"):
        members = units[kind]
        start, end = members[0]["start"], members[-1]["end"]
        versions[kind] = {
            "source": sources[kind], "start": start, "end": end,
            "text": texts[kind][start:end],
            "sentences": [
                {"start": a, "end": b, "text": texts[kind][a:b]}
                for a, b in sentence_spans(texts[kind], start, end, kind, split_quotes=True)
            ],
        }
    return {
        "work": work, "fingerprint": fingerprint, "versions": versions,
        "instruction": (
            "Tách mỗi câu Hán thành một đơn vị. Nếu Hán thiếu dấu, đối chiếu từng câu Việt "
            "để tìm điểm cắt Hán theo nghĩa và thứ tự. Dùng nguyên văn, offset tuyệt đối "
            "trong TXT UTF-8 đã giải mã. Trả work, fingerprint và boundaries gồm han, nghia. "
            "Mỗi bản có sha256 và cuts là toàn bộ điểm bắt đầu đơn vị thứ hai trở đi. "
            "Thêm han_notes ánh xạ offset bắt đầu của TỪNG câu Hán sang lý do và "
            "đoạn/câu Việt làm căn cứ. Câu Việt có thể nhiều hơn câu Hán khi bản dịch "
            "diễn giải. Chưa xác định được điểm cắt thì ghi needs_review, để chờ đối chiếu."
        ),
    }


def checked_result(result, prompt, segment):
    if (result.get("work"), result.get("fingerprint")) != (prompt["work"], prompt["fingerprint"]):
        raise ValueError("Kết quả tách câu khác work hoặc fingerprint của prompt.")
    if result.get("needs_review"):
        raise ValueError("Kết quả tách câu còn needs_review. Chốt các điểm cắt trước khi dóng.")
    boundaries = result.get("boundaries")
    if not isinstance(boundaries, dict) or set(boundaries) != {"han", "nghia"}:
        raise ValueError("Kết quả tách câu cần boundaries.han và boundaries.nghia.")
    for kind, version in prompt["versions"].items():
        entry = boundaries[kind]
        if (not isinstance(entry, dict) or set(entry) != {"sha256", "cuts"}
                or entry["sha256"] != version["source"]["sha256"]):
            raise ValueError(f"Ranh giới {kind} không khớp nguồn.")
        # The ordinary segmenter checks the offsets against the selected source.
        segment(kind, entry["cuts"])
    han = segment("han", boundaries["han"]["cuts"])
    notes = result.get("han_notes")
    if (not isinstance(notes, dict) or set(notes) != {str(u["start"]) for u in han}
            or any(not isinstance(note, str) or not note.strip() for note in notes.values())):
        raise ValueError("han_notes cần lý do và căn cứ Việt cho từng offset bắt đầu câu Hán.")
    punctuation = result.get("han_punctuation_notes", {})
    if (not isinstance(punctuation, dict) or punctuation.keys() - notes.keys()
            or any(not isinstance(note, str) or not note.strip() for note in punctuation.values())):
        raise ValueError("han_punctuation_notes cần offset câu Hán có thật và lý do đọc dấu OCR.")
    return boundaries


def sentence_issues(units, links, punctuation_notes=None):
    issues = []
    for unit in units["han"]:
        text = unit["text"]
        if (len(list(sentence_spans(text, 0, len(text), "han", split_quotes=True))) > 1
                and not (punctuation_notes or {}).get(unit["id"])):
            issues.append({"han_ids": [unit["id"]], "reason": "Đơn vị Hán còn nhiều câu."})
    for kind in ("am", "nghia", "tho"):
        for link in links.get(kind, []):
            if len(link["han_ids"]) > 1:
                issues.append({"han_ids": link["han_ids"], "kind": kind,
                               "reason": "Nhóm ghép còn gộp nhiều câu Hán."})
    return issues


def missing_boundaries(units, boundaries):
    if "han" in boundaries:
        return []
    return [unit["id"] for unit in units["han"]
            if not any(mark in unit["text"] for mark in HAN_END)]
