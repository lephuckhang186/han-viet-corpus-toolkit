"""Compare alignment approaches against user-supplied, reviewed excerpts."""

import argparse
from collections import Counter
from pathlib import Path
import sys

from hanviet_pipeline.alignment import backends
from . import quality
from hanviet_pipeline.alignment import service as alignment


def baseline(folders):
    """Summarize the active approved reviews, counting distinct exported rows."""
    books = {}
    for code, paths in sorted(folders.items()):
        counts = Counter()
        skipped = Counter()
        for path in sorted(set(paths)):
            review = alignment.read_json(path)
            if review.get("approved") is not True:
                continue
            draft = alignment.read_json(path.with_name("draft.json"))
            alignment.verify_identity(review, draft["work"], draft["fingerprint"])
            counts["approved"] += 1
            audit = quality.review_coverage(draft["units"], review["links"])
            counts["rows"] += audit["rows"]
            counts["coalesced_rows"] += len(audit["coalesced_rows"])
            for kind, column in audit["columns"].items():
                if column["available"]:
                    skipped[f"{kind}_han"] += len(column["unlinked_han"])
                    skipped[f"{kind}_viet"] += len(column["unlinked_viet"])
        books[code] = {**counts, "unlinked_per_column": dict(skipped)}
    return books


def cleaned_window(edited, draft, members, texts):
    """Apply source-checked edits to trial texts while retaining the original span keys."""
    result = {}
    applied = []
    for kind, units in members.items():
        result[kind] = []
        for unit in units:
            start, end = unit["start"], unit["end"]
            text = texts[kind][start:end]
            changes = [edit for edit in edited if edit["source"] == draft["sources"][kind]
                       and edit["start"] < end and start < edit["end"]]
            right = end
            for edit in sorted(changes, key=lambda item: item["start"], reverse=True):
                a, b = edit["start"], edit["end"]
                if not start <= a < b <= right or texts[kind][a:b] != edit["before"]:
                    raise ValueError(f'Chỉnh sửa thử chồng biên hoặc sai nguồn: {edit["unit"]}')
                text = text[:a-start] + edit["after"] + text[b-start:]
                right = a
                applied.append(edit["unit"])
            result[kind].append({**unit, "text": alignment.clean_spacing(text)})
    return result, applied


def run(project, output, *, samples, bert=True, clean_edits=None, tooling=None):
    project = Path(project).resolve()
    output = Path(output)
    if output.exists():
        raise FileExistsError(f"Chọn tệp báo cáo mới: {output}")
    if not samples:
        raise ValueError("Khai báo draft và phạm vi mãu càn so sánh.")
    tooling = Path(tooling) if tooling else project / "san_pham" / "05_quan_ly" / "alignment_tools"
    folders = {}
    for sample in samples:
        folders.setdefault(sample["code"], []).append((project / sample["draft"]).with_name("review.json"))
    encoder = None
    model_status = "disabled"
    if bert:
        try:
            encoder = backends.load_embedding_model(tooling / "models", offline=True)
            # The installed adapter uses this existing standalone checkout.
            if str(tooling / "bertalign") not in sys.path:
                sys.path.insert(0, str(tooling / "bertalign"))
            model_status = "available"
        except (ImportError, ValueError, OSError, RuntimeError) as error:
            model_status = str(error)
    result = {
        "baseline": baseline(folders), "bertalign": model_status,
        "sent_clc_request": False, "samples": {},
    }
    edited = alignment.read_json(Path(clean_edits))["edits"] if clean_edits else []
    for selection in samples:
        code, name, settings = selection["code"], selection["name"], selection["excerpts"]
        draft_path = project / selection["draft"]
        folder = draft_path.parent
        draft = alignment.read_json(draft_path)
        review = alignment.read_json(folder / "review.json")
        alignment.verify_identity(review, draft["work"], draft["fingerprint"])
        old = draft["units"]
        texts = {kind: quality.read_checked_text(project, draft["sources"][kind]) for kind in settings}
        excerpts = {kind: quality.reviewed_excerpt(texts[kind], old[kind], **options)
                    for kind, options in settings.items()}
        han, viet = (excerpts[kind] for kind in ("han", "nghia"))
        reference_links = [
            {"han_ids": [h["id"]], "nghia_ids": [v["id"]]}
            for h, v in zip(han, viet, strict=True)
        ]
        reference = quality.link_spans(excerpts, reference_links, "nghia")
        scope = (han[0]["start"], han[-1]["end"], viet[0]["start"], viet[-1]["end"])
        current = quality.link_spans(old, review["links"]["nghia"], "nghia")
        cache = quality.cached_clc(folder / "clc_response.json", old)
        if cache["state"] == "matching":
            spans = quality.link_spans(old, cache["links"], "nghia")
            cache["comparison"] = quality.score_spans(spans, reference, scope)
        sample = {
            "work": draft["work"], "fingerprint": draft["fingerprint"], "units": excerpts,
            "approved": False, "reviewed_boundary_links": reference_links,
            "current_review_comparison": quality.score_spans(current, reference, scope),
            "clc": cache, "coverage": quality.review_coverage(old, review["links"]),
        }
        if encoder is not None:
            draft_window = {kind: quality.draft_excerpt(
                texts[kind], old[kind], members[0]["start"], members[-1]["end"]
            ) for kind, members in excerpts.items()}
            variants = {"bertalign_draft": draft_window, "bertalign_reviewed": excerpts}
            fixes = [edit for edit in edited if edit["work"] == draft["work"]]
            for edit in fixes:
                alignment.verify_identity(edit, draft["work"], draft["fingerprint"])
            if fixes:
                cleaned, applied = cleaned_window(fixes, draft, excerpts, texts)
                if applied:
                    variants["bertalign_cleaned"] = cleaned
                    sample["cleaned_excerpt_edits"] = applied
            for variant, members in variants.items():
                try:
                    h, v = (members[kind] for kind in ("han", "nghia"))
                    links = backends.align_bert(h, v, encoder)
                    alignment.validate_links(links, h, v, "nghia")
                    spans = quality.link_spans(members, links, "nghia")
                    sample[variant] = {
                        "units": members, "links": links,
                        "comparison": quality.score_spans(spans, reference, scope),
                    }
                except (ImportError, ValueError, OSError, RuntimeError) as error:
                    sample[variant] = {"error": str(error)}
        result["samples"][f"{code}/{name}"] = sample
        print(f'{code}/{name} · {len(reference_links)} ranh giới cặp đối chiếu', flush=True)
    alignment.write_protected({output: alignment.json_bytes(result)})
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="Đường dẫn JSON báo cáo thử mới.")
    parser.add_argument("--samples", type=Path, required=True, help="JSON sample list.")
    parser.add_argument("--tooling", type=Path)
    parser.add_argument("--no-bert", action="store_true")
    parser.add_argument("--clean-edits", type=Path, help="JSON đề xuất sửa TXT dùng riêng để thử.")
    args = parser.parse_args()
    run(Path.cwd(), args.output, samples=alignment.read_json(args.samples),
        bert=not args.no_bert, clean_edits=args.clean_edits, tooling=args.tooling)
