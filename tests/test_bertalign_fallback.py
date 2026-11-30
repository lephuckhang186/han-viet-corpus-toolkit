import shutil
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from hanviet_pipeline.alignment import service as dong_hang
from hanviet_pipeline.alignment.bertalign import links_from_bertalign


PROJECT = Path(__file__).resolve().parents[1]


class BertalignFallbackTest(unittest.TestCase):
    def setUp(self):
        scratch = PROJECT / ".test-tmp"
        scratch.mkdir(exist_ok=True)
        self.root = scratch / f"bertalign-{uuid.uuid4().hex}"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)
        book_root = dong_hang.clean_book_root(PROJECT, "THU", None, output_root=self.root)
        for folder, kind, content in (
            ("han", "han", "山高。\n水深。"),
            ("viet/dich_nghia", "dich_nghia", "Núi cao.\nNước sâu."),
        ):
            source = book_root / "03_text_sach" / folder / f"THU_bai0001_{kind}_v01.txt"
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(content, encoding="utf-8")

    def test_bertalign_indices_become_review_links(self):
        han = [{"id": "h1"}, {"id": "h2"}, {"id": "h3"}]
        nghia = [{"id": "n1"}, {"id": "n2"}, {"id": "n3"}]
        links, review = links_from_bertalign(
            han, nghia, [([0], [0, 1]), ([1, 2], [2])], single_han=True)
        self.assertEqual(links[0]["han_ids"], ["h1"])
        self.assertEqual(links[0]["nghia_ids"], ["n1", "n2"])
        self.assertEqual(review[0]["han_ids"], ["h2", "h3"])
        self.assertEqual(review[0]["nghia_ids"], ["n3"])
        general, _ = links_from_bertalign(han, nghia, [([1, 2], [2])])
        self.assertEqual(general[0]["han_ids"], ["h2", "h3"])
        with self.assertRaisesRegex(ValueError, "ngoài danh sách"):
            links_from_bertalign(han, nghia, [([3], [0])])

    def test_clc_504_uses_bertalign_in_same_review_template(self):
        def proposal(han, nghia, *, model_name, single_han):
            return ([{"han_ids": [han[0]["id"]], "nghia_ids": [nghia[0]["id"]]}],
                    [{"han_ids": [han[1]["id"]], "nghia_ids": [nghia[1]["id"]]}])

        with (patch.object(dong_hang, "propose_meaning", side_effect=OSError("CLC trả HTTP 504.")),
              patch.object(dong_hang, "align_bertalign", side_effect=proposal) as fallback):
            draft = dong_hang.run_alignment(
                PROJECT, "THU", "bai0001", output_root=self.root,
                genre="prose", allow_clc=True, allow_bertalign=True)

        self.assertTrue(fallback.called)
        self.assertEqual(draft["meaning_backend"], "Bertalign")
        self.assertEqual(draft["links"]["nghia"], draft["meaning_candidates"]["Bertalign"])
        self.assertIn("504", draft["status"]["CLC"])
        self.assertIn("cần duyệt", draft["status"]["nghia"].casefold())
        review = dong_hang.read_json(Path(draft["audit"]) / "review_template.json")
        self.assertFalse(review["approved"])
        self.assertEqual(review["links"]["nghia"], draft["links"]["nghia"])
        self.assertIn(draft["units"]["han"][1]["id"], review["skipped"])

    def test_clc_success_does_not_run_fallback(self):
        def clc(han, nghia, *_args, **_kwargs):
            return ([{"han_ids": [han[0]["id"]], "nghia_ids": [nghia[0]["id"]]}], None)

        with (patch.object(dong_hang, "propose_meaning", side_effect=clc),
              patch.object(dong_hang, "align_bertalign") as fallback):
            draft = dong_hang.run_alignment(
                PROJECT, "THU", "bai0001", output_root=self.root,
                genre="prose", allow_clc=True, allow_bertalign=True)
        fallback.assert_not_called()
        self.assertEqual(draft["meaning_backend"], "CLC")


if __name__ == "__main__":
    unittest.main()
