import csv
import io
import json
import shutil
import unittest
import uuid
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image
from hanviet_pipeline.core.config import MA_DE_TAI

from hanviet_pipeline.alignment import notebook as align
from hanviet_pipeline.cleaning import pipeline as clean
from hanviet_pipeline.alignment import service as dong_hang
from hanviet_pipeline.ocr import pipeline as ocr


PROJECT = Path(__file__).resolve().parents[1]


class HanVietPipelineTest(unittest.TestCase):
    def setUp(self):
        scratch = PROJECT / ".test-tmp"
        scratch.mkdir(exist_ok=True)
        self.root = (scratch / f"han-nom-{uuid.uuid4().hex}").resolve()
        if self.root.parent != scratch.resolve():
            raise RuntimeError("Unexpected test output directory.")
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)
        self.enterContext(redirect_stdout(io.StringIO()))

    def test_txt_to_reviewed_export_without_member_tag(self):
        text_by_kind = {"han": "山高。", "dich_nghia": "Núi cao."}
        jobs = {}
        for kind, source_text in text_by_kind.items():
            folder = self.root / "sources" / kind
            folder.mkdir(parents=True)
            source = folder / f"THU_TV02_bai0001_{kind}_v01.txt"
            source.write_bytes(source_text.encode("utf-8"))
            jobs[kind] = dict(code="THU", kind=kind, mode="text", local_folder=folder)

        run = ocr.configure(jobs, input_root=self.root, output_root=self.root / "ocr", run_name="thu")
        for key, job in jobs.items():
            source, = list(ocr.walk_local(job["local_folder"]))
            scope, reason = ocr.within_scope(source, job)
            self.assertIsNone(reason)
            result = ocr.process_item(dict(source, **scope, job=key, mode="text"))
            self.assertEqual(result["status"], "copied")
            output = Path(result["txt"])
            self.assertEqual(output.name, f"THU_bai0001_{key}_v01.txt")
            self.assertEqual(output.read_text(encoding="utf-8"), text_by_kind[key])

        clean_root = self.root / "products"
        clean.configure(input_path=run, output_root=clean_root, topic=MA_DE_TAI, codes={"THU"},
                        kinds=set(jobs), run_name="sach", dictionary=self.root / "not_needed.csv")
        sources, records = clean.preview_sources(export_review=True)
        preview = clean.preview_cleaning(records)
        clean.export_cleaning(sources, records, preview)

        kwargs = dict(genre="prose", semantic=True, allow_clc=False, output_root=clean_root)
        draft = dong_hang.run_alignment(PROJECT, "THU", "bai0001", **kwargs)
        audit = Path(draft["audit"])
        review = dong_hang.read_json(audit / "review_template.json")
        review["links"]["nghia"] = [dict(han_ids=[draft["units"]["han"][0]["id"]],
                                          nghia_ids=[draft["units"]["nghia"][0]["id"]])]
        review["skipped"] = {}
        path = audit / "review.json"
        path.write_bytes(dong_hang.json_bytes(review))
        self.assertEqual(draft["work"], "THU/bai0001")
        align.approve_review(draft, "Đối chiếu bản nghĩa mẫu.")
        self.assertTrue(dong_hang.read_json(path)["approved"])
        result = dong_hang.run_alignment(PROJECT, "THU", "bai0001", export=True, **kwargs)
        self.assertEqual(result["rows"][0]["cells"], ["山高。", "", "Núi cao.", ""])
        report = align.merge_exports({"results": {"bai0001": result}, "errors": {}}, self.root, "THU")
        self.assertTrue(report["complete"])
        with Path(report["files"][0]).open(encoding="utf-8-sig", newline="") as stream:
            self.assertEqual(list(csv.reader(stream)), [list(dong_hang.HEADERS), result["rows"][0]["cells"]])

    def test_legacy_reader_preserves_work_identity(self):
        root = dong_hang.clean_book_root(PROJECT, "CPO_12", "TV02", output_root=self.root)
        for kind, folder in (("han", "han"), ("dich_nghia", "viet/dich_nghia")):
            path = root / "03_text_sach" / folder / f"CPO_12_TV02_bai0131_{kind}_v01.txt"
            path.parent.mkdir(parents=True)
            path.write_text("Chữ.", encoding="utf-8")
        data = dong_hang.run_alignment(PROJECT, "CPO_12", "bai0131",
            member="TV02", output_root=self.root, genre="prose", segment_only=True)
        self.assertEqual(data["work"], "CPO_12/bai0131/TV02")
        self.assertIn("TV02", Path(data["audit"]).parts)

    def test_image_ocr_keeps_reading_order_and_source_polygon(self):
        source = self.root / "phan0001_pdfp0001.png"
        with Image.new("RGB", (120, 100), "white") as image:
            image.save(source)
        job = dict(code="THU", kind="han", mode="ocr", work="bai0001",
                   layout="vertical_rtl", group_columns=True)
        run = ocr.configure({"anh": job}, input_root=self.root, output_root=self.root / "ocr", run_name="thu")
        file, = list(ocr.walk_local(self.root))
        scope, reason = ocr.within_scope(file, job)
        self.assertIsNone(reason)
        item = dict(file, **scope, job="anh", mode="ocr")
        polygons = [[[20, 10], [35, 10], [35, 60], [20, 60]], [[70, 10], [85, 10], [85, 60], [70, 60]]]
        paddle = Mock()
        paddle.predict.return_value = [SimpleNamespace(json={"res": {
            "rec_polys": polygons, "rec_texts": ["後。", "先。"], "rec_scores": [0.95, 0.95],
        }})]
        with patch.object(ocr, "ocr", paddle):
            result = ocr.process_item(item)
        self.assertEqual(Path(result["txt"]).read_text(encoding="utf-8"), "先。\n後。")
        self.assertEqual(result["reading_map"][0]["index_model"], 1)
        self.assertEqual(ocr.process_item(item)["status"], "skipped")

        clean.configure(input_path=run, output_root=self.root / "clean", topic=MA_DE_TAI,
                        codes={"THU"}, kinds={"han"}, run_name="sach", dictionary=self.root / "missing.csv",
                        source_images_root=self.root)
        _, records = clean.preview_sources()
        self.assertEqual(records[0]["polygon"], polygons[1])
        self.assertEqual(records[0]["source_image"], source.name)

    def test_sample_character_filters_and_sentence_offsets(self):
        text = "山。𠀀！[MASK] 5"
        self.assertEqual(clean.filter_characters(text), text)
        self.assertEqual(clean.filter_characters(text, "han"), "山𠀀[MASK] ")
        self.assertEqual(clean.filter_characters("Tie\u0302\u0301ng!", "latin").strip(), "Tiếng")
        units = dong_hang.segment(text, "han", "sample", "prose", semantic=True)
        self.assertEqual([text[unit["start"]:unit["end"]] for unit in units], ["山。", "𠀀！", "[MASK] 5"])

    def test_notebook_defaults(self):
        for name in ("han_viet_pipeline.ipynb", "han_viet_pipeline_demo.ipynb"):
            notebook = json.loads((PROJECT / "notebooks" / name).read_text(encoding="utf-8"))
            ids = [cell["id"] for cell in notebook["cells"]]
            self.assertEqual(len(ids), len(set(ids)))
            namespace = {}
            for cell in notebook["cells"]:
                if cell["cell_type"] == "code":
                    self.assertEqual(cell["outputs"], [])
                    exec(compile("".join(cell["source"]), cell["id"], "exec"), namespace)


if __name__ == "__main__":
    unittest.main()
