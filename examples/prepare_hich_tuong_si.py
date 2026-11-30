"""Mẫu chung để kiểm tra riêng và tránh đếm cặp hai lần."""
from hanviet_pipeline.core.config import MA_TAC_PHAM, TEN_NGUON
from hanviet_pipeline.core.models import Book, Source
from hanviet_pipeline.interface.cli import run

BOOK = Book(
    code=MA_TAC_PHAM["hich"], title="Hịch tướng sĩ — mẫu chung",
    sources=(Source("chung", TEN_NGUON["hich"], ((4, 6), (11, 26))),),
    first_work="hich_tuong_si", work_range=None,
    note="Mẫu chung dùng để kiểm tra; cặp chỉ được thống kê một lần. "
         "Dịch nghĩa PDF 4–6; Hán và dịch âm xen kẽ PDF 11–20; diễn thơ PDF 21–26. "
         "Không lấy tiếng Anh PDF 27–30. Chú thích riêng PDF 7–10 để đối chiếu.",
)

if __name__ == "__main__":
    run(BOOK)
