"""Turn Bertalign's sentence indices into the review links used by CLC."""

from pathlib import Path
from unittest.mock import patch


DEFAULT_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


def local_model_or_name(model_name=DEFAULT_MODEL):
    """Prefer a complete local snapshot when the selected model is cached."""
    if Path(model_name).exists():
        return model_name
    if model_name != DEFAULT_MODEL:
        return model_name
    snapshots = (Path.home() / ".cache" / "huggingface" / "hub"
                 / "models--sentence-transformers--paraphrase-multilingual-MiniLM-L12-v2"
                 / "snapshots")
    if snapshots.is_dir():
        for path in sorted(snapshots.iterdir()):
            if (path / "model.safetensors").is_file() and (path / "config.json").is_file():
                return str(path)
    return model_name


def links_from_bertalign(han, nghia, alignments, *, single_han=False):
    """Convert zero-based Bertalign groups to the CLC link shape.

    A group containing multiple Hán sentences needs a human boundary decision
    in the one-Hán-sentence-per-row workflow.
    """
    links, needs_review = [], []
    for source_ids, target_ids in alignments:
        source_ids = [int(index) for index in source_ids]
        target_ids = [int(index) for index in target_ids]
        if (any(index < 0 or index >= len(han) for index in source_ids)
                or any(index < 0 or index >= len(nghia) for index in target_ids)):
            raise ValueError("Bertalign trả về vị trí ngoài danh sách đơn vị đầu vào.")
        source = [han[index]["id"] for index in source_ids]
        target = [nghia[index]["id"] for index in target_ids]
        if (not source or not target or (single_han and len(source) != 1)
                or source_ids != list(range(source_ids[0], source_ids[-1] + 1))
                or target_ids != list(range(target_ids[0], target_ids[-1] + 1))):
            needs_review.append({"han_ids": source, "nghia_ids": target,
                                 "reason": "Nhóm Bertalign cần rà ranh giới hoặc vế còn thiếu."})
            continue
        links.append({"han_ids": source, "nghia_ids": target,
                      "note": "Bertalign đề xuất; cần duyệt nghĩa."})
    return links, needs_review


def align_bertalign(han, nghia, *, model_name=DEFAULT_MODEL, single_han=False):
    """Run Bertalign and return links for the existing review/export flow."""
    try:
        from bertalign import Bertalign
        import bertalign.aligner as bertalign_module
    except ImportError as error:
        raise ImportError("Bertalign hoặc phụ thuộc của nó chưa được cài đủ.") from error

    if not han or not nghia:
        return [], []
    source = "\n".join(unit["text"].replace("\n", " ") for unit in han)
    target = "\n".join(unit["text"].replace("\n", " ") for unit in nghia)
    # Inputs are already split and their languages are known. The package still
    # runs auto-detection in this mode, which does not support Vietnamese.
    with patch.object(bertalign_module, "detect_lang", side_effect=("zh", "vi")):
        aligner = Bertalign(source, target, is_split=True,
                            model=local_model_or_name(model_name))
    if (aligner.src_num, aligner.tgt_num) != (len(han), len(nghia)):
        raise ValueError("Bertalign thay đổi số đơn vị đầu vào; chưa dùng đề xuất này.")

    return links_from_bertalign(han, nghia, aligner.align_sents(), single_han=single_han)
