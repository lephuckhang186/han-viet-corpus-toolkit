# Xử lý corpus Hán–Việt

- [Notebook chính](notebooks/han_nom.ipynb) chuẩn bị nguồn, OCR hoặc nhập TXT, làm sạch, tách câu, duyệt dóng hàng và xuất bảng.
- [Notebook demo](notebooks/han_nom_demo.ipynb) thử chiều đọc, kích thước ảnh, detection, crop, OCR, lọc ký tự và tách câu trên vài mẫu.

## Chạy local

Dùng Python 3.11 trở lên. Chạy từ gốc repo.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt notebook pandas xlsxwriter tqdm
.\.venv\Scripts\python.exe -m notebook
```

Mở demo để kiểm tra thông số rồi chuyển giá trị đã chọn sang notebook chính. Trên Kaggle hoặc Colab, đặt `PROJECT_ROOT` tới bản checkout của repo. Nguồn OCR đọc từ thư mục đã gắn hoặc qua Drive API. Khi dùng Drive, cấp quyền đọc cho tài khoản dùng trong kernel. [Helper lấy quyền Drive](notebooks/tao_quyen_drive.py)

## Cấu hình và tên file

Điền `TEN_TAC_PHAM`, `MA_TAC_PHAM`, thư mục đầu vào/ra và các bản văn có sẵn. Từng trường có comment và ví dụ. Có thể chọn một bài/quyển, một bản văn hoặc chạy các bài đã kiểm kê. Với ảnh chưa có tên chuẩn, nhập `work` trong cấu hình nguồn.

```text
san_pham/<MA_DE_TAI>_<MA_TAC_PHAM>/
  01_nguon/han/<MA_TAC_PHAM>_bai0001_han_v01/phan0001_pdfp0001.png
  01_nguon/viet/dich_nghia/<MA_TAC_PHAM>_bai0001_dich_nghia_v01.txt
  02_ocr_tho/
  03_text_sach/han/<MA_TAC_PHAM>_bai0001_han_v01.txt
  03_text_sach/viet/dich_nghia/<MA_TAC_PHAM>_bai0001_dich_nghia_v01.txt
  04_dong_hang/
  04_dong_hang_moi/
  05_quan_ly/
```

Một bài có thể trải qua nhiều trang. Đặt cùng mã bài cho các phần và giữ các bản văn riêng. Lượt OCR ghi vào `san_pham/ocr/<TEN_LUOT_OCR>/`. Chọn ZIP hoặc thư mục đã giải nén trong `NGUON_TXT_SACH`. Để đối chiếu ảnh và polygon, dùng thư mục đã giải nén và đặt `THU_MUC_ANH` tới gốc chứa ảnh nguồn.

Bộ đọc nhận tên file cũ. Tên đầu ra mới theo sơ đồ trên. Với hồ sơ duyệt cũ, `run_alignment(..., member=..., output_root=...)` đọc theo ID và fingerprint đã dùng. Với công cụ cắt, chọn gốc chứa bộ cũ qua `--output-root`. [Quy tắc corpus](CONTEXT.md) · [Phân công gốc](guideline/phancong.md)

## Các bước xử lý

1. **Chuẩn bị nguồn.** Dùng `PDF_CAT` và `VUNG_PDF_ANH` cho PDF scan. Dùng `PDF_NGUON` và `VUNG_PDF_TEXT` cho PDF có lớp chữ. Nhập vùng, mã bài và loại bản văn cho từng phần.
2. **OCR hoặc chép TXT.** Khai báo `NGUON_OCR` rồi chạy kiểm kê. Hán hỗ trợ cột phải sang trái và hàng trái sang phải. Việt dùng Paddle detection và VietOCR. Ô cài SDK cần kernel có PyTorch. TXT được chép nguyên byte. OCR giữ JSON tọa độ, cấu hình, hash và thứ tự đọc. Đặt `SO_ANH_TOI_DA` khi chạy thử và đổi tên lượt khi đổi thông số.
3. **Làm sạch.** Xem trước, tạo CSV và đối chiếu các dòng gắn cờ với ảnh hoặc PDF. Giữ dấu câu phục vụ tách câu theo mặc định. Các quy tắc riêng nằm trong cấu hình tác phẩm. TXT sạch và manifest lưu theo từng bài/bản văn. Khi cần chạy lại sau khi sửa nguồn, chọn đầu ra mới nếu đã có bản TXT khác nội dung.
4. **Tách và dóng.** Điền `CAC_BAI_DONG`. Chạy `tach` để xem đơn vị, `ranh_gioi` nếu dùng mỗi câu Hán một hàng, rồi `nhap` để lập đề xuất. Nhánh Hán–âm dùng Lab. Cài PyYAML và đặt `THU_MUC_CONG_CU_DONG` tới thư mục chứa `SN-QN-alignment/align_texts.py` nếu có dịch âm. Dóng nghĩa ưu tiên CLC/cache; nếu không có kết quả và bật `CHO_BERTALIGN_DU_PHONG`, dùng Bertalign để tạo `links.nghia` trong cùng `draft.json` và `review_template.json`. Cài tùy chọn bằng `.venv\Scripts\python.exe -m pip install -r requirements-bertalign.txt`; model đa ngôn ngữ có thể cần tải lần đầu. Khi bật `sentence_rows`, các nhóm nhiều câu Hán được ghi vào `bertalign_needs_review` để rà thủ công. Phải duyệt `review.json` trước khi xuất. Dóng thơ có prompt theo ID. CLC chỉ gọi khi bật `CHO_GOI_CLC` và có token `CLC_API_KEY`.
5. **Duyệt và xuất.** Dùng `review_template.json` để lập `review.json`, điền liên kết và lý do cho ID bỏ ngỏ. Chạy `kiem_tra`, duyệt, rồi chạy `xuat`. Mỗi bài có TSV, XLSX và `notes.xlsx`. Bảng gộp có bốn cột Hán, Dịch âm, Dịch nghĩa, Dịch thơ, kèm chỉ mục. Báo cáo ghi bản văn thiếu, mẫu riêng và bài chưa xuất. Bảng còn thiếu bài có hậu tố `partial`.

## Kiểm tra

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
.\.venv\Scripts\python.exe cat_ly_tran.py --info
```

Bốn file `cat_*.py` là cấu hình ví dụ. Chạy file không tham số để mở giao diện. Các lệnh `--info`, `--check`, `--prepare` và kế hoạch CSV dùng cùng công cụ cắt.

Giữ PDF nguồn, sản phẩm, thông tin xác thực và công cụ cài cục bộ ngoài commit. Giữ mã, hướng dẫn và test trong repo.
