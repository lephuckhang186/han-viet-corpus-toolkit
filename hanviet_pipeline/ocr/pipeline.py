"""OCR Paddle/VietOCR dùng chung cho notebook xử lý và notebook thử mẫu."""


from pathlib import Path
import importlib.util
import os
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import time
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version, distributions

from copy import deepcopy
from hanviet_pipeline.core.config import MA_BAI_PATTERN, MA_SACH_PATTERN, doc_ten_tac_pham, ten_tac_pham


def detect_runtime():
    if Path("/kaggle/working").is_dir() or os.environ.get("KAGGLE_KERNEL_RUN_TYPE"):
        return "kaggle"
    try:
        if importlib.util.find_spec("google.colab") is not None:
            return "colab"
    except (ImportError, ValueError):
        pass
    return "local"


DEFAULT_SETTINGS = {
    "DRIVE_AUTH_MODE": "oauth",  # Kaggle: "oauth" hoặc "service_account".
    "DRIVE_SECRET_NAME": "GOOGLE_DRIVE_CREDENTIALS",  # Tên Kaggle Secret, không phải giá trị bí mật.
    "DEVICE": "gpu:0",  # Đổi thành "cpu" nếu không có GPU.
    "INFERENCE_ENGINE": "transformers",  # PP-OCRv6 qua PyTorch có sẵn.
    "TRANSFORMERS_VERSION": "5.23.0",
    "PADDLEOCR_VERSION": "3.7.0",
    "PADDLEX_VERSION": "3.7.2",
    "DETECTION_MODEL": "PP-OCRv6_medium_det",
    "RECOGNITION_MODEL": "PP-OCRv6_medium_rec",  # Chỉ nhánh Hán.
    "HAN_REC_BATCH_SIZE": 1,  # Giữ kết quả batch 1 đã kiểm tra.
    "VIETOCR_VERSION": "0.3.13",
    "VIETOCR_MODEL": "vgg_transformer",  # Hoặc "vgg_seq2seq".
    "VIETOCR_CONFIG_REVISION": "fe8c3a7fc714aec57ab81cec844eb3adf0c1636c",
    "VIETOCR_WEIGHTS": "",  # Rỗng: checkpoint chính thức; hoặc đường dẫn .pth.
    "VIETOCR_MAX_WIDTH": 512,  # Chiều rộng tối đa, cao 32; giữ tỉ lệ dòng ngắn.
    "VIETOCR_MAX_LENGTH": 256,  # Giới hạn giải mã; dòng quá dài được đánh dấu.
    "VIET_READING_ORDER": "top_to_bottom",  # Một cột: trên→dưới; "model": giữ thứ tự detector.
    "VIET_CROP_PADDING": 2,  # Nới vùng dòng theo pixel ảnh nguồn.
    "VIET_REVIEW_CONFIDENCE": 0.80,  # Ngưỡng riêng, không so trực tiếp với Paddle.
    "DETECTION_BOX_THRESHOLD": 0.60,
    "DETECTION_UNCLIP_RATIO": 1.50,
    "REC_SCORE_THRESHOLD": 0.0,
    "REVIEW_CONFIDENCE": 0.80,
    "DETECTION_MAX_SIDE": 2048,
    "SAVE_JSON": True,
    "HAN_IMAGE_OVERRIDES": {},
    "HAN_ROW_SETTINGS": dict(max_side=2048, ink_threshold=160, min_ink_fraction=0.02,
        bridge_gap=2, min_height_fraction=0.008, padding_fraction=0.25, min_padding_fraction=0.02),
    "COLUMN_CENTER_RATIO": 0.45,
    "PREPROCESS_PARAMS": dict(red_hue_width=18, red_min_saturation=50,
        red_min_r_minus_g=20, red_protect_max_below=100, background_max_side=768,
        background_filter_size=31, background_blur=5.0, black_point=65, white_point=195,
        tone_gamma=1.15, binary_threshold=None),
}


def configure(jobs, *, input_root, output_root, run_name, input_mode="local", options=None,
              selected_jobs=None, only_works=None, max_images_per_job=None):
    """Configure a single OCR run for this notebook kernel."""
    global RUNTIME, INPUT_MODE, LOCAL_INPUT_ROOT, LOCAL_CACHE, OUTPUT_ROOT, RUN_NAME, RUN_ROOT
    global JOBS, SELECTED_JOBS, HAN_LAYOUTS, ONLY_WORKS, MAX_IMAGES_PER_JOB, drive_service
    global ocr, han_row_recognizer, viet_detector, viet_recognizer, viet_model_identity, runtime_versions
    defaults = deepcopy(DEFAULT_SETTINGS)
    options = options or {}
    if options.keys() - defaults.keys():
        raise ValueError(f"Tùy chọn OCR chưa biết: {sorted(options.keys() - defaults.keys())}")
    defaults.update(deepcopy(options))
    runtime = detect_runtime()
    if "DEVICE" not in options and runtime == "local":
        defaults["DEVICE"] = "cpu"
    if input_mode not in {"local", "drive_api"} or not re.fullmatch(r"[A-Za-z0-9_-]+", run_name):
        raise ValueError("INPUT_MODE hoặc tên lượt OCR không hợp lệ.")
    if max_images_per_job is not None and max_images_per_job < 1:
        raise ValueError("Giới hạn ảnh phải lớn hơn 0.")
    if (defaults["VIETOCR_MODEL"] not in {"vgg_transformer", "vgg_seq2seq"}
            or defaults["VIET_READING_ORDER"] not in {"top_to_bottom", "model"}
            or defaults["VIETOCR_MAX_WIDTH"] < 32 or defaults["VIETOCR_MAX_LENGTH"] < 1
            or defaults["VIET_CROP_PADDING"] < 0 or defaults["HAN_REC_BATCH_SIZE"] < 1
            or not 0 < defaults["COLUMN_CENTER_RATIO"] < 1 or not defaults["SAVE_JSON"]):
        raise ValueError("Thông số OCR không hợp lệ. Cần giữ JSON để truy vết.")
    jobs = deepcopy(jobs)
    keys = list(jobs if selected_jobs is None else selected_jobs)
    if len(set(keys)) != len(keys) or set(keys) - jobs.keys():
        raise ValueError("Danh sách nguồn OCR có tên trùng hoặc chưa khai báo.")
    for key, job in jobs.items():
        if (not re.fullmatch(MA_SACH_PATTERN, key) or not re.fullmatch(MA_SACH_PATTERN, job["code"])
                or job["kind"] not in {"han", "dich_am", "dich_nghia", "dich_tho"}
                or job["mode"] not in {"ocr", "text"}):
            raise ValueError(f"Nguồn OCR không hợp lệ: {key}")
        if job.get("preprocess") not in {None, "gray_scale", "binary"}:
            raise ValueError(f"Tiền xử lý không hợp lệ: {key}")
        if job["kind"] == "han" and job["mode"] == "ocr":
            if job.get("layout", "vertical_rtl") not in {"vertical_rtl", "horizontal_ltr"}:
                raise ValueError(f"Chiều đọc Hán không hợp lệ: {key}")
        elif job.get("preprocess"):
            raise ValueError("Tiền xử lý màu chỉ áp dụng cho ảnh Hán.")
        if job.get("work") and not re.fullmatch(MA_BAI_PATTERN, job["work"]):
            raise ValueError(f"Mã bài nguồn không hợp lệ: {key}")
        if key in keys and input_mode == "drive_api" and not job.get("folder_id"):
            raise ValueError(f"Thiếu folder_id của nguồn: {key}")
    globals().update(defaults)
    RUNTIME, INPUT_MODE = runtime, input_mode
    LOCAL_INPUT_ROOT, OUTPUT_ROOT = Path(input_root), Path(output_root)
    RUN_NAME, RUN_ROOT = run_name, OUTPUT_ROOT / run_name
    LOCAL_CACHE = OUTPUT_ROOT / ".cache"
    JOBS, SELECTED_JOBS = jobs, keys
    HAN_LAYOUTS = {key: job.get("layout", "vertical_rtl") for key, job in jobs.items()}
    ONLY_WORKS, MAX_IMAGES_PER_JOB = only_works or {}, max_images_per_job
    drive_service = ocr = han_row_recognizer = viet_detector = viet_recognizer = None
    viet_model_identity, runtime_versions = {}, {}
    return RUN_ROOT


DRIVE_READ_SCOPE = "https://www.googleapis.com/auth/drive.readonly"

def installed_version(package):
    try:
        return version(package)
    except PackageNotFoundError:
        return None


def is_gpu_stack_package(name):
    name = re.sub(r"[-_.]+", "-", name).lower()
    return (name in {"torch", "torchvision", "torchaudio", "triton"}
            or name.startswith(("nvidia-", "cuda-", "paddlepaddle")))


def gpu_stack_versions():
    return {d.metadata["Name"]: d.version for d in distributions()
            if d.metadata.get("Name") and is_gpu_stack_package(d.metadata["Name"])}


def probe_torch(device):
    if device != "cpu" and not re.fullmatch(r"gpu(?::\d+)?", device):
        raise ValueError("DEVICE phải là cpu, gpu hoặc gpu:0.")
    target = "cuda:" + device.split(":")[-1] if ":" in device else ("cuda:0" if device == "gpu" else "cpu")
    # Tiến trình mới tránh dùng nhầm thư viện GPU đã nạp trong kernel.
    code = """
import json, sys, torch
target = sys.argv[1]
if target.startswith('cuda') and not torch.cuda.is_available():
    raise RuntimeError('GPU chưa khả dụng; bật Settings > Accelerator > GPU.')
x = torch.ones(2, device=target)
assert (x + x).sum().item() == 4
print(json.dumps({'torch': torch.__version__, 'cuda': torch.version.cuda, 'device': target}))
"""
    try:
        result = subprocess.run([sys.executable, "-c", code, target],
                                capture_output=True, text=True, check=False, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("Không kiểm tra được PyTorch. Khởi tạo phiên Kaggle mới, bật GPU/Internet.") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout)[-2500:]
        raise RuntimeError("PyTorch/GPU của phiên chưa dùng được. Nếu đã cài Paddle GPU bằng cell cũ, "
                           "hãy lưu kết quả rồi Stop Session và tạo phiên Kaggle mới; restart kernel chưa khôi phục gói. "
                           "Bật Accelerator > GPU, hoặc chọn DEVICE='cpu' khi chủ động dùng CPU.\n" + detail)
    return json.loads(result.stdout.strip().splitlines()[-1])


def reject_gpu_changes(report):
    changes = [p["metadata"]["name"] for p in report.get("install", [])
               if is_gpu_stack_package(p["metadata"]["name"])]
    if changes:
        raise RuntimeError("Dừng cài đặt vì pip định thay đổi bộ GPU: " + ", ".join(changes))


def validate_drive_credentials(info, mode):
    if not isinstance(info, dict):
        raise ValueError("Kaggle Secret phải chứa nội dung JSON xác thực Google Drive.")
    if mode == "oauth":
        required = {"refresh_token", "client_id", "client_secret", "token_uri"}
        if not all(info.get(field) for field in required):
            raise ValueError("OAuth cần token có refresh_token; dùng authorize_google_drive.py rồi cập nhật Kaggle Secret.")
        if info["token_uri"] not in {"https://oauth2.googleapis.com/token", "https://accounts.google.com/o/oauth2/token"}:
            raise ValueError("Địa chỉ làm mới quyền phải là endpoint OAuth của Google.")
        scopes = info.get("scopes")
        if isinstance(scopes, str):
            scopes = scopes.split()
        if scopes and DRIVE_READ_SCOPE not in scopes:
            raise ValueError("Quyền đã cấp chưa có drive.readonly; đăng nhập lại bằng helper.")
    elif mode == "service_account":
        if info.get("type") != "service_account" or not info.get("client_email") or not info.get("private_key"):
            raise ValueError("Secret chưa phải JSON service account hợp lệ.")
        if info.get("token_uri") != "https://oauth2.googleapis.com/token":
            raise ValueError("Service account phải dùng token endpoint của Google.")
    else:
        raise ValueError("DRIVE_AUTH_MODE phải là oauth hoặc service_account.")
    return info
# Chỉ tạo config và tra registry, không tải trọng số hoặc khởi tạo model.
TRANSFORMERS_COMPATIBILITY_CODE = r"""
import json
import transformers
from transformers import AutoConfig
from transformers.models.auto.modeling_auto import (
    MODEL_FOR_OBJECT_DETECTION_MAPPING_NAMES,
    MODEL_FOR_TEXT_RECOGNITION_MAPPING_NAMES,
)
required = [
    ("pp_ocrv6_medium_det", MODEL_FOR_OBJECT_DETECTION_MAPPING_NAMES),
    ("pp_ocrv6_small_rec", MODEL_FOR_TEXT_RECOGNITION_MAPPING_NAMES),
]
for model_type, mapping in required:
    config = AutoConfig.for_model(model_type)
    if model_type not in mapping:
        raise RuntimeError("Thiếu AutoModel mapping: " + model_type)
print(json.dumps({"transformers": transformers.__version__,
                  "architectures": [model_type for model_type, _ in required]}))
"""


def probe_transformers_models():
    loaded = sys.modules.get("transformers")
    if loaded is not None and loaded.__version__ != version("transformers"):
        raise RuntimeError("Kernel còn giữ Transformers cũ sau khi pip cài bản mới. "
                           "Restart kernel rồi chạy lại các cell từ đầu.")
    result = subprocess.run([sys.executable, "-c", TRANSFORMERS_COMPATIBILITY_CODE],
                            capture_output=True, text=True, check=False, timeout=60)
    if result.returncode != 0:
        raise RuntimeError("Transformers chưa hỗ trợ đủ kiến trúc PP-OCRv6 medium. "
                           f"Cài transformers=={TRANSFORMERS_VERSION}, restart kernel và chạy từ đầu.\n"
                           + (result.stderr or result.stdout)[-2500:])
    return json.loads(result.stdout.strip().splitlines()[-1])


def install_dependencies():
    # Chạy trên phiên Kaggle/Colab mới; giữ nguyên PyTorch và bộ CUDA/NCCL sẵn có.
    if installed_version("paddlepaddle-gpu") or installed_version("paddlepaddle"):
        raise RuntimeError("Phiên đã có PaddlePaddle. Lưu output rồi tạo phiên Kaggle/Colab mới trước khi chạy notebook này. "
                           "Không gỡ thủ công CUDA/NCCL trong phiên đang lỗi.")
    torch_probe = probe_torch(DEVICE)
    print("Runtime:", RUNTIME, "| Engine:", INFERENCE_ENGINE, "| PyTorch:", torch_probe)
    stack_before = gpu_stack_versions()
    install_dir = LOCAL_CACHE / "installation"
    install_dir.mkdir(parents=True, exist_ok=True)
    constraints = install_dir / "gpu-stack-constraints.txt"
    constraints.write_text("".join(f"{name}=={v}\n" for name, v in sorted(stack_before.items())), encoding="utf-8")
    packages = [f"paddleocr=={PADDLEOCR_VERSION}", f"paddlex[ocr-core]=={PADDLEX_VERSION}",
                f"transformers=={TRANSFORMERS_VERSION}", "google-api-python-client", "google-auth", "Pillow", "pandas", "tqdm", "einops>=0.8,<0.9", "gdown>=5.2,<6", "PyYAML>=6", "requests"]
    command = [sys.executable, "-m", "pip", "install", "-c", str(constraints), *packages]
    report_path = install_dir / "pip-plan.json"
    # Xem kế hoạch trước: không cho pip thêm/hạ/nâng các gói GPU.
    subprocess.check_call([*command, "--dry-run", "--report", str(report_path)])
    reject_gpu_changes(json.loads(report_path.read_text(encoding="utf-8")))
    subprocess.check_call(command)
    # PyPI VietOCR 0.3.13 ghim Pillow 10.2 và các gói augmentation/training cũ.
    # Chỉ cài wheel + phụ thuộc inference đã kiểm tra; không cài lại Torch/torchvision.
    subprocess.check_call([sys.executable, "-m", "pip", "install", "--no-deps",
                           f"vietocr=={VIETOCR_VERSION}"])
    if gpu_stack_versions() != stack_before:
        raise RuntimeError("Bộ GPU đã thay đổi ngoài dự kiến. Dừng và tạo phiên mới trước khi OCR.")
    probe_torch(DEVICE)
    print("Kiểm tra kiến trúc:", probe_transformers_models())
    # Kiểm tra import bằng tiến trình mới, chưa tải trọng số model.
    subprocess.check_call([sys.executable, "-c",
        "from paddleocr import PaddleOCR; "
        "from transformers import AutoImageProcessor, AutoModelForObjectDetection, AutoModelForTextRecognition; "
        "from vietocr.tool.translate import build_model, process_input, translate; "
        "print('Import Paddle/Transformers/VietOCR OK; chua tai model.')"])
    print("Đã cài SDK. Không cài Paddle GPU, không đổi Torch/CUDA/NCCL.")


def connect():
    global drive_service, MediaIoBaseDownload
    drive_service = None
    if RUNTIME == "colab":
        from google.colab import drive
        drive.mount("/content/drive")
    elif RUNTIME == "kaggle" and str(OUTPUT_ROOT).startswith("/content/drive"):
        raise ValueError("Kaggle không mount Drive như Colab. Đổi OUTPUT_ROOT sang /kaggle/working/han_viet_ocr.")

    if INPUT_MODE == "drive_api":
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaIoBaseDownload
        if RUNTIME == "colab":
            from google.colab import auth
            import google.auth
            auth.authenticate_user()
            credentials, _ = google.auth.default(scopes=[DRIVE_READ_SCOPE])
        elif RUNTIME == "kaggle":
            from kaggle_secrets import UserSecretsClient
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
            from google.oauth2 import service_account
            try:
                secret_value = UserSecretsClient().get_secret(DRIVE_SECRET_NAME)
            except Exception:
                raise RuntimeError(f"Thêm Kaggle Secret {DRIVE_SECRET_NAME} rồi bật quyền dùng cho notebook; xem phần 4 của notebook.") from None
            try:
                credential_info = json.loads(secret_value)
            except (TypeError, json.JSONDecodeError):
                raise ValueError("Kaggle Secret phải là nội dung JSON xác thực, không phải tên file hoặc đường dẫn.") from None
            finally:
                del secret_value
            validate_drive_credentials(credential_info, DRIVE_AUTH_MODE)
            try:
                if DRIVE_AUTH_MODE == "oauth":
                    credentials = Credentials.from_authorized_user_info(credential_info, scopes=[DRIVE_READ_SCOPE])
                else:
                    credentials = service_account.Credentials.from_service_account_info(
                        credential_info, scopes=[DRIVE_READ_SCOPE])
                credentials.refresh(Request())
            except Exception:
                raise RuntimeError("Không xác thực được Drive. Kiểm tra Secret/quyền đã cấp; nếu OAuth hết hạn hoặc bị thu hồi, đăng nhập lại bằng helper.") from None
            finally:
                del credential_info
        else:
            raise RuntimeError("Chọn INPUT_MODE='local' khi chạy local; hoặc mở notebook bằng Kaggle/Colab.")
        drive_service = build("drive", "v3", credentials=credentials, cache_discovery=False)
        print("Đã kết nối Drive bằng API đọc nguồn.")

    RUN_ROOT.mkdir(parents=True, exist_ok=True)
    LOCAL_CACHE.mkdir(parents=True, exist_ok=True)
    print("Kết quả:", RUN_ROOT)
    if RUNTIME == "kaggle":
        print("Dùng Save Version hoặc tải ZIP để giữ kết quả trước khi kết thúc phiên Kaggle.")
    return drive_service


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp"}
FOLDER_MIME = "application/vnd.google-apps.folder"

def safe_name(name):
    if not name or name in {".", ".."} or any(c in name for c in "/\\\x00"):
        raise ValueError(f"Tên file/thư mục không hợp lệ: {name!r}")
    return name

def natural_key(value):
    return tuple((1, int(x)) if x.isdigit() else (0, x.casefold())
                 for x in re.split(r"(\d+)", str(value)))

def list_drive_children(service, folder_id):
    token = None
    while True:
        response = service.files().list(
            q=f"'{folder_id}' in parents and trashed = false",
            fields="nextPageToken,files(id,name,mimeType,size,md5Checksum,modifiedTime)",
            pageSize=1000, pageToken=token, orderBy="name",
            supportsAllDrives=True, includeItemsFromAllDrives=True,
        ).execute(num_retries=3)
        yield from response.get("files", [])
        token = response.get("nextPageToken")
        if not token:
            break

def walk_drive(service, folder_id):
    stack, visited = [(folder_id, Path())], set()
    while stack:
        current, relative = stack.pop()
        if current in visited:
            continue
        visited.add(current)
        for file in list_drive_children(service, current):
            child = relative / safe_name(file["name"])
            if file["mimeType"] == FOLDER_MIME:
                stack.append((file["id"], child))
            else:
                yield {**file, "relative_path": child.as_posix(), "parent_id": current}

def walk_local(folder):
    folder = folder.resolve()
    if not folder.is_dir():
        raise FileNotFoundError(f"Không thấy thư mục: {folder}")
    for path in folder.rglob("*"):
        if path.is_file():
            if not path.resolve().is_relative_to(folder):
                raise ValueError(f"File trỏ ra ngoài thư mục nguồn: {path}")
            yield {"id": str(path.resolve()), "name": path.name,
                   "relative_path": path.relative_to(folder).as_posix(),
                   "local_path": str(path.resolve()), "size": path.stat().st_size}


def within_scope(file, job):
    relative = Path(file["relative_path"])
    if any(part in {"nguon_trang", "ban_goc"} for part in relative.parts):
        return None, "bản nguồn lưu riêng theo trang"
    extensions = IMAGE_EXTENSIONS if job["mode"] == "ocr" else {".txt"}
    if relative.suffix.lower() not in extensions or relative.name.endswith((".input.png", "_trich_xuat_tho.txt")):
        return None, "định dạng khác"
    candidates = [relative.stem, *reversed(relative.parts[:-1])]
    parsed = next((info for name in candidates if (info := doc_ten_tac_pham(name, job["code"]))), None)
    if parsed:
        _, work, kind, version = parsed
        if kind != job["kind"]:
            return None, "khác bản văn"
        work = re.sub(r"_tv\d{2}(?=_|$)", "", work, flags=re.IGNORECASE)
    else:
        work, version = job.get("work"), job.get("version", 1)
        if work is None:
            return None, "chưa xác định mã bài; khai báo work hoặc đặt tên thư mục bài"
    if job.get("work") and work != job["work"]:
        return None, "khác bài đã chọn"
    if job.get("work_range"):
        low, high = job["work_range"]
        match = re.fullmatch(r"bai(\d+)", work)
        if not match or not low <= int(match[1]) <= high:
            return None, "ngoài khoảng bài"
    only = ONLY_WORKS.get(job["code"], ())
    if only and work not in only:
        return None, "không nằm trong ONLY_WORKS"
    page_match = re.search(r"pdfp(\d+)", relative.stem)
    page = int(page_match[1]) if page_match else None
    if job.get("page_range"):
        low, high = job["page_range"]
        if page is None or not low <= page <= high:
            return None, "ngoài khoảng trang hoặc chưa rõ số trang"
    if page in job.get("exclude_pages", ()):
        return None, "trang bị loại theo cấu hình"
    stem = ten_tac_pham(job["code"], work, job["kind"], version)
    return {"work_stem": stem, "work": work, "page": page}, None


def deduplicate_files(files):
    unique = {}
    for file in files:
        key = file["relative_path"]
        if key in unique:
            old = unique[key]
            same_bytes = (old.get("md5Checksum") and old["md5Checksum"] == file.get("md5Checksum"))
            if old["id"] == file["id"] or same_bytes:
                old.setdefault("duplicate_ids", []).append(file["id"])
                continue
            raise ValueError(f"Hai file khác nội dung cùng đường dẫn {key}: {old['id']} và {file['id']}. Chọn thư mục cụ thể hơn.")
        unique[key] = dict(file)
    return sorted(unique.values(), key=lambda x: natural_key(x["relative_path"]))


def inventory():
    from IPython.display import display
    import pandas as pd

    all_items, excluded_files = [], []
    for key in SELECTED_JOBS:
        job = JOBS[key]
        if INPUT_MODE == "drive_api":
            raw_files = walk_drive(drive_service, job["folder_id"])
        else:
            local_folder = Path(job.get("local_folder", "."))
            raw_files = walk_local(local_folder if local_folder.is_absolute() else LOCAL_INPUT_ROOT / local_folder)
        files = deduplicate_files(raw_files)
        accepted = []
        for file in files:
            scope, reason = within_scope(file, job)
            if reason:
                excluded_files.append({"job": key, "file": file["relative_path"], "reason": reason})
            else:
                accepted.append({**file, **scope, "job": key, "mode": job["mode"]})
        if not accepted:
            raise ValueError(f"{key}: không có file hợp lệ. Kiểm tra folder_id, work, work_range và page_range.")
        all_items.extend(accepted)

    # Tên ảnh không được gây đụng file đầu ra của hai nguồn khác nhau.
    seen_outputs = {}
    for item in all_items:
        job = JOBS[item["job"]]
        output_key = (job["code"], job["kind"], item["mode"], item["work_stem"], Path(item["name"]).stem if item["mode"] == "ocr" else "")
        if output_key in seen_outputs:
            raise ValueError(f"Đụng tên đầu ra: {item['relative_path']} và {seen_outputs[output_key]}. Chọn lại thư mục hoặc phiên bản.")
        seen_outputs[output_key] = item["relative_path"]

    selected_items, job_counts = [], Counter()
    for item in all_items:
        if item["mode"] == "ocr":
            if MAX_IMAGES_PER_JOB is not None and job_counts[item["job"]] >= MAX_IMAGES_PER_JOB:
                continue
            job_counts[item["job"]] += 1
        selected_items.append(item)

    display(pd.DataFrame([
        {"nguon": key, "che_do": JOBS[key]["mode"],
         "tong_file_hop_le": sum(i["job"] == key for i in all_items),
         "file_se_chay": sum(i["job"] == key for i in selected_items),
         "so_tac_pham_co_file": len({i["work_stem"] for i in all_items if i["job"] == key})}
        for key in SELECTED_JOBS
    ]))
    print("Tổng file hợp lệ:", len(all_items), "| file sẽ chạy:", len(selected_items))
    display(pd.DataFrame([{k: i.get(k) for k in ["job", "relative_path", "work", "page"]}
                          for i in selected_items[:12]]))
    return all_items, selected_items, excluded_files


def bytes_hash(data, algorithm="sha256"):
    return hashlib.new(algorithm, data).hexdigest()

def file_hash(path, algorithm="sha256"):
    digest = hashlib.new(algorithm)
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".part")
    try:
        temp.write_bytes(data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)

def input_path(item):
    if "local_path" in item:
        return Path(item["local_path"])
    path = LOCAL_CACHE / item["job"] / safe_name(item["id"]) / safe_name(item["name"])
    if path.is_file() and item.get("md5Checksum") and file_hash(path, "md5") == item["md5Checksum"]:
        return path
    # Có thể tải lại cache chưa có checksum; không dùng cache cũ mà không kiểm chứng.
    request = drive_service.files().get_media(fileId=item["id"], supportsAllDrives=True)
    buffer = io.BytesIO()
    downloader = MediaIoBaseDownload(buffer, request, chunksize=8 * 1024 * 1024)
    done = False
    while not done:
        _, done = downloader.next_chunk(num_retries=3)
    data = buffer.getvalue()
    if item.get("md5Checksum") and bytes_hash(data, "md5") != item["md5Checksum"]:
        raise OSError(f"Checksum không khớp: {item['relative_path']}")
    if item.get("size") is not None and len(data) != int(item["size"]):
        raise OSError(f"Dung lượng không khớp: {item['relative_path']}")
    atomic_write(path, data)
    return path

def output_paths(item):
    job = JOBS[item["job"]]
    side = Path("han") if job["kind"] == "han" else Path("viet") / job["kind"]
    if item["mode"] == "text":
        base = RUN_ROOT / job["code"] / "01_nguon" / side
        txt = base / (item["work_stem"] + ".txt")
    else:
        base = RUN_ROOT / job["code"] / "02_ocr_tho" / side / item["work_stem"]
        txt = base / (Path(item["name"]).stem + ".txt")
    result = {"txt": txt, "meta": txt.with_suffix(".meta.json")}
    if item["mode"] == "ocr":
        result["json"] = txt.with_suffix(".json")
        if job.get("preprocess"):
            result["image"] = txt.with_name(txt.stem + ".input.png")
    for path in result.values():
        if not path.resolve().is_relative_to(RUN_ROOT.resolve()):
            raise ValueError(f"Đường dẫn đầu ra nằm ngoài RUN_ROOT: {path}")
        if "local_path" in item and path.resolve() == Path(item["local_path"]).resolve():
            raise ValueError("Đường dẫn đầu ra trùng nguồn; đổi OUTPUT_ROOT.")
    return result


def record_inventory(all_items, selected_items, excluded_files):
    report_dir = RUN_ROOT / "05_quan_ly"
    report_dir.mkdir(parents=True, exist_ok=True)
    atomic_write(report_dir / "inventory.json", json_bytes({"items": all_items, "selected": selected_items}))
    atomic_write(report_dir / "excluded_files.json", json_bytes(excluded_files))
    return report_dir


def cached_model_asset(url, filename):
    import requests

    directory = LOCAL_CACHE / "models" / "vietocr" / bytes_hash(url.encode())[:12]
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / filename
    receipt = target.with_suffix(target.suffix + ".sha256")
    if target.is_file() and receipt.is_file():
        if file_hash(target) != receipt.read_text(encoding="ascii").strip():
            raise OSError(f"Cache model đã thay đổi: {target}. Chọn LOCAL_CACHE mới.")
        return target
    part = target.with_suffix(target.suffix + ".part")
    with requests.get(url, stream=True, timeout=(15, 120)) as response:
        response.raise_for_status()
        received = 0
        with part.open("wb") as output:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    output.write(chunk)
                    received += len(chunk)
        expected = response.headers.get("Content-Length")
        if expected and not response.headers.get("Content-Encoding") and received != int(expected):
            raise OSError(f"Tải model chưa đủ byte: {url}")
    if not received:
        raise OSError(f"File model/config rỗng: {url}")
    os.replace(part, target)
    receipt.write_text(file_hash(target), encoding="ascii")
    return target


def load_vietocr_model():
    import torch
    import yaml
    from vietocr.tool.translate import build_model, process_input, translate

    profiles = {"vgg_transformer": "vgg-transformer.yml", "vgg_seq2seq": "vgg-seq2seq.yml"}
    base_url = f"https://raw.githubusercontent.com/pbcquoc/vietocr/{VIETOCR_CONFIG_REVISION}/config/"
    configs = []
    for filename in ("base.yml", profiles[VIETOCR_MODEL]):
        config_file = cached_model_asset(base_url + filename, filename)
        data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Config VietOCR không phải YAML dạng dictionary.")
        configs.append(data)
    config = {**configs[0], **configs[1]}
    config["cnn"]["pretrained"] = False  # Đã dùng checkpoint OCR, không tải ImageNet.
    config["device"] = "cuda:" + DEVICE.split(":")[-1] if ":" in DEVICE else ("cuda:0" if DEVICE == "gpu" else "cpu")
    config["dataset"]["image_max_width"] = VIETOCR_MAX_WIDTH
    config["predictor"]["beamsearch"] = False
    if VIETOCR_WEIGHTS:
        weights = Path(VIETOCR_WEIGHTS).expanduser()
        if not weights.is_file():
            raise FileNotFoundError(f"Không có checkpoint VietOCR: {weights}")
    else:
        url = config["weights"]
        if not url.startswith("https://"):
            raise ValueError("Checkpoint mặc định phải dùng HTTPS.")
        weights = cached_model_asset(url, VIETOCR_MODEL + ".pth")

    # Adapter nhỏ dùng chính build_model/translate của VietOCR 0.3.13.
    # Chỉ nạp state_dict, không dùng weights_only=False hay sửa torch.load toàn cục.
    class VietLineReader:
        def __init__(self):
            self.model, self.vocab = build_model(config)
            state = torch.load(str(weights), map_location="cpu", weights_only=True)
            self.model.load_state_dict(state)
            self.model.eval()
            self.config = config

        def prepare_input(self, image, max_width=None):
            width = VIETOCR_MAX_WIDTH if max_width is None else max_width
            if not isinstance(width, int) or width < 32:
                raise ValueError("max_width phải là số nguyên >= 32.")
            # Đây là cùng hàm preprocessing dùng cho OCR hàng loạt.
            return process_input(image, config["dataset"]["image_height"],
                                 config["dataset"]["image_min_width"], width)

        def predict_prepared(self, batch, max_length=None, return_trace=False):
            limit = VIETOCR_MAX_LENGTH if max_length is None else max_length
            if not isinstance(limit, int) or limit <= 0:
                raise ValueError("max_length phải là số nguyên dương.")
            # Nhận đúng tensor đã xem ở diagnostic, không preprocessing lần hai.
            model_input = batch.to(config["device"])
            tokens, probabilities = translate(model_input, self.model, max_seq_length=limit)
            ids = [int(token) for token in tokens[0].tolist()]
            text = self.vocab.decode(ids)
            probability = float(probabilities[0])
            if not return_trace:
                return text, probability
            eos = int(self.vocab.eos)
            trace = {"input_shape": list(batch.shape), "input_dtype": str(batch.dtype),
                     "token_ids": ids, "generated_tokens": max(0, len(ids) - 1),
                     "eos_index": ids.index(eos) if eos in ids else None,
                     "stop_reason": "eos" if eos in ids else "length_limit",
                     "decode_limit": limit}
            return text, probability, trace

        def predict(self, image, return_prob=True):
            text, probability = self.predict_prepared(self.prepare_input(image))
            return (text, probability) if return_prob else text

    identity = {"weights_sha256": file_hash(weights),
                "config_sha256": bytes_hash(json_bytes(config)),
                "config_revision": VIETOCR_CONFIG_REVISION}
    return VietLineReader(), identity


def han_policy(item):
    """Trả cấu hình đúng nguồn/ảnh để cả inference và fingerprint dùng chung."""
    if item["job"] not in HAN_LAYOUTS:
        raise ValueError("Chưa khai báo HAN_LAYOUTS cho nguồn Hán: " + item["job"])
    key = item["job"] + "/" + item["relative_path"]
    override = HAN_IMAGE_OVERRIDES.get(key, {})
    if set(override) - {"layout", "row_settings", "row_boxes", "order_indices"}:
        raise ValueError("Khóa ngoại lệ Hán không hợp lệ: " + key)
    layout = override.get("layout", HAN_LAYOUTS[item["job"]])
    if layout not in {"vertical_rtl", "horizontal_ltr"}:
        raise ValueError("Chiều đọc Hán không hợp lệ: " + str(layout))
    result = {"layout": layout,
              "reading_order": "top_to_bottom" if layout == "horizontal_ltr" else "vertical_rtl",
              "order_indices": override.get("order_indices")}
    if JOBS[item["job"]].get("group_columns", False) and layout == "vertical_rtl":
        result.update(reading_order="vertical_columns_rtl", column_center_ratio=COLUMN_CENTER_RATIO)
    if layout == "horizontal_ltr":
        settings = {**HAN_ROW_SETTINGS, **override.get("row_settings", {})}
        if set(settings) != set(HAN_ROW_SETTINGS):
            raise ValueError("Tham số tách hàng không hợp lệ: " + key)
        result.update(row_settings=settings, row_boxes=override.get("row_boxes"))
    elif "row_boxes" in override or "row_settings" in override:
        raise ValueError("row_boxes/row_settings chỉ dùng cho hàng ngang.")
    return result


def checked_order(indices, count):
    indices = list(indices)
    if any(type(i) is not int for i in indices) or sorted(indices) != list(range(count)):
        raise ValueError("Thứ tự phải chứa đủ mỗi ID vùng đúng một lần; không bỏ/xóa vùng.")
    return indices


def han_geometry_review(data, policy):
    """Chỉ cảnh báo hình học; không bỏ vùng, sửa chữ hoặc chứng nhận bố cục."""
    import statistics
    polygons = data.get("rec_polys", [])
    bounds = [(min(p[0] for p in points), min(p[1] for p in points),
               max(p[0] for p in points), max(p[1] for p in points)) for points in polygons]
    heights = [max(1, b[3]-b[1]) for b in bounds]
    areas = [max(1, b[2]-b[0])*height for b, height in zip(bounds, heights)]
    median_h = statistics.median(heights) if heights else 0
    median_a = statistics.median(areas) if areas else 0
    small = [i for i, (height, area) in enumerate(zip(heights, areas))
             if height < 0.35*median_h or area < 0.15*median_a]
    separated = []
    if policy["layout"] == "vertical_rtl":
        for i, a in enumerate(bounds):
            for j in range(i+1, len(bounds)):
                b = bounds[j]
                overlap = max(0, min(a[2], b[2])-max(a[0], b[0]))
                narrow = max(1, min(a[2]-a[0], b[2]-b[0]))
                gap = max(b[1]-a[3], a[1]-b[3])
                if overlap/narrow > 0.4 and gap > 0.7*narrow:
                    separated.append([i, j])
    flags = list(data.get("row_detection", {}).get("flags", []))
    if small: flags.append("small_or_short_regions")
    if separated: flags.append("separated_regions_in_column")
    return {"flags": flags, "small_region_indices": small, "separated_region_pairs": separated}


def grouped_vertical_columns(data, center_ratio):
    """Gom cột bằng tâm X cố định của vùng cao; tránh nối dây chuyền giữa cột kề nhau."""
    import statistics
    import math
    texts, polygons = data.get("rec_texts", []), data.get("rec_polys", [])
    if len(polygons) != len(texts):
        raise ValueError("Không đủ tọa độ để nhóm cột.")
    if not 0 < center_ratio < 1:
        raise ValueError("Dung sai nhóm cột phải nằm giữa 0 và 1.")
    if not texts:
        return {"order": [], "groups": [], "ambiguous_indices": [], "tolerance": 0.0}
    bounds = []
    for points in polygons:
        if not points or any(not math.isfinite(float(v)) for point in points for v in point):
            raise ValueError("Tọa độ cột không hợp lệ.")
        x1, x2 = min(p[0] for p in points), max(p[0] for p in points)
        y1, y2 = min(p[1] for p in points), max(p[1] for p in points)
        bounds.append((float(x1), float(y1), float(x2), float(y2)))
    centers = [(b[0]+b[2])/2 for b in bounds]
    widths = [max(1.0, b[2]-b[0]) for b in bounds]
    heights = [max(1.0, b[3]-b[1]) for b in bounds]
    tall = [i for i in range(len(texts)) if heights[i] >= 2*widths[i]]
    typical = statistics.median([widths[i] for i in tall] or widths)
    tolerance = typical * center_ratio
    anchors, groups, ambiguous = [], [], []
    # Vùng cao trước để chữ/số nhỏ không kéo tâm cột và nối nhầm hai cột.
    candidates = sorted(tall, key=lambda i: (-heights[i], -centers[i], i))
    candidates += sorted(set(range(len(texts)))-set(tall), key=lambda i: (-centers[i], bounds[i][1], i))
    for index in candidates:
        near = [(abs(centers[index]-x), group) for group, x in enumerate(anchors)
                if abs(centers[index]-x) <= tolerance]
        if near:
            if len(near) > 1: ambiguous.append(index)
            group = min(near)[1]
            groups[group].append(index)
        else:
            anchors.append(centers[index]); groups.append([index])
    columns = [sorted(groups[g], key=lambda i: (bounds[i][1], -centers[i], i))
               for g in sorted(range(len(groups)), key=lambda g: (-anchors[g], g))]
    return {"order": [i for column in columns for i in column], "groups": columns,
            "ambiguous_indices": ambiguous, "tolerance": tolerance}


def horizontal_han_rows(image, settings, manual_boxes=None):
    """Tìm dải hàng ngang; không sửa/lọc pixel ảnh đưa vào recognition."""
    import math
    import statistics
    from PIL import ImageFilter

    width, height = image.size
    if manual_boxes is not None:
        boxes = []
        for box in manual_boxes:
            if len(box) != 4 or any(type(v) is not int for v in box):
                raise ValueError("row_boxes cần bốn tọa độ pixel nguyên cho mỗi hàng.")
            x1, y1, x2, y2 = box
            if not (0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height):
                raise ValueError("row_boxes nằm ngoài ảnh hoặc có diện tích bằng 0.")
            boxes.append(list(box))
        if not boxes:
            raise ValueError("row_boxes không được rỗng; bỏ khóa này để tự tách hàng.")
        return boxes, {"method": "manual_rows", "source_size": [width, height], "flags": []}
    if (settings["max_side"] < 64 or not 0 < settings["ink_threshold"] < 256
        or not 0 < settings["min_ink_fraction"] < 1 or settings["bridge_gap"] < 0
        or not 0 < settings["min_height_fraction"] < 1 or settings["padding_fraction"] < 0
        or settings["min_padding_fraction"] < 0):
        raise ValueError("Tham số tách hàng ngoài phạm vi hợp lệ.")
    analysis = image.convert("L")
    analysis.thumbnail((settings["max_side"], settings["max_side"]))
    aw, ah = analysis.size
    # Median chỉ loại chấm nhiễu cho việc xác định khoảng trắng giữa hàng.
    mask = analysis.filter(ImageFilter.MedianFilter(3)).point(
        [255 if value < settings["ink_threshold"] else 0 for value in range(256)])
    pixels = mask.tobytes()
    ink = [pixels[y*aw:(y+1)*aw].count(255) for y in range(ah)]
    minimum = max(3, math.ceil(aw * settings["min_ink_fraction"]))
    bands, start, last = [], None, None
    for y, count in enumerate(ink):
        if count < minimum:
            continue
        if start is None:
            start = y
        elif y - last - 1 > settings["bridge_gap"]:
            bands.append((start, last + 1))
            start = y
        last = y
    if start is not None:
        bands.append((start, last + 1))
    minimum_height = max(4, math.ceil(aw * settings["min_height_fraction"]))
    rejected = [list(b) for b in bands if b[1] - b[0] < minimum_height]
    bands = [b for b in bands if b[1] - b[0] >= minimum_height]
    boxes = []
    for i, (top, bottom) in enumerate(bands):
        # Giới hạn tại khoảng trắng giữa hai hàng, có lề giữ nét mảnh/dấu câu.
        upper = (bands[i-1][1] + top)//2 if i else 0
        lower = (bottom + bands[i+1][0])//2 if i+1 < len(bands) else ah
        padding = max(2, math.ceil(aw * settings["min_padding_fraction"]),
                      math.ceil((bottom-top) * settings["padding_fraction"]))
        y1 = max(upper, top-padding)
        y2 = min(lower, bottom+padding)
        boxes.append([0, math.floor(y1 * height/ah), width, math.ceil(y2 * height/ah)])
    flags = []
    if not boxes:
        flags.append("no_horizontal_rows")
    median_height = statistics.median([b[1]-b[0] for b in bands]) if bands else 0
    tall = [i for i, (a, z) in enumerate(bands) if z-a > 1.8 * median_height]
    if tall:
        flags.append("unusual_row_height")
    covered = set()
    for _, y1, _, y2 in boxes:
        covered.update(range(max(0, math.floor(y1*ah/height)), min(ah, math.ceil(y2*ah/height))))
    total_ink = sum(ink)
    outside = sum(value for y, value in enumerate(ink) if y not in covered)
    outside_fraction = outside/total_ink if total_ink else 0.0
    if outside_fraction > 0.02:
        flags.append("ink_outside_rows")
    return boxes, {"method": "horizontal_projection_v1", "source_size": [width, height],
        "analysis_size": [aw, ah], "settings": settings, "bands": [list(b) for b in bands],
        "rejected_short_bands": rejected, "unusual_row_indices": tall,
        "outside_ink_fraction": outside_fraction, "flags": flags}


def predict_horizontal_han(path, policy):
    import math
    import tempfile
    from PIL import Image

    if han_row_recognizer is None:
        raise RuntimeError("Chưa nạp recognition Hán hàng ngang. Chạy lại mục 8.")
    with Image.open(path) as original:
        image = original.convert("RGB")
    boxes, detection = horizontal_han_rows(image, policy["row_settings"], policy["row_boxes"])
    texts, scores, polygons, details, originals = [], [], [], [], []
    LOCAL_CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="han_rows_", dir=LOCAL_CACHE) as scratch:
        for index, box in enumerate(boxes):
            crop = image.crop(box)
            filename = Path(scratch) / f"row_{index:04d}.png"
            crop.save(filename, format="PNG", compress_level=0)
            predictions = list(han_row_recognizer.predict(input=str(filename), batch_size=HAN_REC_BATCH_SIZE))
            if len(predictions) != 1:
                raise ValueError("Một hàng Hán phải có đúng một kết quả recognition.")
            raw = predictions[0].json
            raw = json.loads(raw) if isinstance(raw, str) else raw
            result = raw.get("res", raw)
            text = result["rec_text"]
            if not isinstance(text, str):
                raise TypeError("rec_text phải là chuỗi.")
            score = result.get("rec_score")
            score = float(score) if score is not None and math.isfinite(float(score)) else None
            x1, y1, x2, y2 = box
            polygon = [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]
            flags = ["unusual_row_height"] if index in detection.get("unusual_row_indices", []) else []
            if not text.strip(): flags.append("empty_line")
            if score is None: flags.append("unknown_confidence")
            texts.append(text); scores.append(score); polygons.append(polygon); originals.append(raw)
            details.append({"detection_index": index, "crop_box": box, "crop_size": list(crop.size),
                "crop_rgb_sha256": bytes_hash(crop.tobytes()), "flags": flags})
    return {"res": {"input_path": str(path), "pipeline": "paddle_han_horizontal_rows",
        "coordinate_space": "source_image_pixels", "rec_texts": texts, "rec_scores": scores,
        "rec_polys": polygons, "line_details": details, "row_detection": detection,
        "recognizer_results": originals}}


def load_models(selected_items):
    global ocr, han_row_recognizer, viet_detector, viet_recognizer, viet_model_identity, runtime_versions
    ocr = han_row_recognizer = viet_detector = viet_recognizer = None
    viet_model_identity = {}
    runtime_versions = {"python": sys.version.split()[0]}
    has_han = any(i["mode"] == "ocr" and JOBS[i["job"]]["kind"] == "han" for i in selected_items)
    has_viet = any(i["mode"] == "ocr" and JOBS[i["job"]]["kind"] != "han" for i in selected_items)
    has_han_columns = any(i["mode"] == "ocr" and JOBS[i["job"]]["kind"] == "han"
        and han_policy(i)["layout"] == "vertical_rtl" for i in selected_items)
    has_han_rows = any(i["mode"] == "ocr" and JOBS[i["job"]]["kind"] == "han"
        and han_policy(i)["layout"] == "horizontal_ltr" for i in selected_items)
    if has_han or has_viet:
        torch_probe = probe_torch(DEVICE)
        print("Kiểm tra kiến trúc:", probe_transformers_models())
        from paddleocr import PaddleOCR, TextDetection

        runtime_versions.update({p: version(p) for p in ["paddleocr", "paddlex", "torch", "torchvision", "transformers", "Pillow"]})
        runtime_versions["cuda"] = torch_probe["cuda"]
    if has_han_columns:
        ocr = PaddleOCR(
            text_detection_model_name=DETECTION_MODEL,
            text_recognition_model_name=RECOGNITION_MODEL,
            text_recognition_batch_size=HAN_REC_BATCH_SIZE,
            engine=INFERENCE_ENGINE, device=DEVICE,
            use_doc_orientation_classify=False, use_doc_unwarping=False, use_textline_orientation=False,
        )
        print("Hán cột dọc: Paddle detection + recognition trên", DEVICE)
    if has_han_rows:
        from paddleocr import TextRecognition
        han_row_recognizer = TextRecognition(model_name=RECOGNITION_MODEL,
            engine=INFERENCE_ENGINE, device=DEVICE)
        print("Hán hàng ngang: tách hàng từ ảnh nguồn →", RECOGNITION_MODEL, "batch", HAN_REC_BATCH_SIZE)
    if has_viet:
        viet_detector = TextDetection(model_name=DETECTION_MODEL, engine=INFERENCE_ENGINE, device=DEVICE)
        viet_recognizer, viet_model_identity = load_vietocr_model()
        runtime_versions.update({p: version(p) for p in ["vietocr", "einops"]})
        print("Việt: Paddle detection + VietOCR", VIETOCR_MODEL, "trên", DEVICE)
    print(runtime_versions)


def line_crop(image, polygon, padding=0):
    """Nắn tứ giác TL/TR/BR/BL thành ảnh dòng; chỉ thao tác trong bộ nhớ."""
    import math
    from PIL import Image

    if len(polygon) != 4 or any(len(p) != 2 for p in polygon):
        raise ValueError("Vùng dòng phải có đúng bốn đỉnh (x, y).")
    points = [(float(x), float(y)) for x, y in polygon]
    if not all(math.isfinite(v) for p in points for v in p):
        raise ValueError("Tọa độ dòng không hữu hạn.")
    # Detector trả đỉnh theo TL, TR, BR, BL.
    tl, tr, br, bl = points
    distance = lambda a, b: math.hypot(a[0] - b[0], a[1] - b[1])
    width, height = max(distance(tl, tr), distance(bl, br)), max(distance(tl, bl), distance(tr, br))
    area = abs(sum(points[i][0] * points[(i+1) % 4][1] - points[(i+1) % 4][0] * points[i][1] for i in range(4))) / 2
    if width < 1 or height < 1 or area < 1 or any(distance(points[i], points[(i+1) % 4]) < 1 for i in range(4)):
        raise ValueError("Vùng dòng rỗng hoặc suy biến; giữ lỗi để rà soát ảnh.")
    ux, uy = (tr[0] - tl[0]) / distance(tl, tr), (tr[1] - tl[1]) / distance(tl, tr)
    vx, vy = (bl[0] - tl[0]) / distance(tl, bl), (bl[1] - tl[1]) / distance(tl, bl)
    padded = [(x + sx * padding * ux + sy * padding * vx,
               y + sx * padding * uy + sy * padding * vy)
              for (x, y), sx, sy in zip(points, [-1, 1, 1, -1], [-1, -1, 1, 1])]
    # Pillow QUAD cần thứ tự TL, BL, BR, TR.
    quad = tuple(v for i in [0, 3, 2, 1] for v in padded[i])
    size = (math.ceil(width + 2 * padding), math.ceil(height + 2 * padding))
    source = image if image.mode == "RGB" else image.convert("RGB")
    crop = source.transform(size, Image.Transform.QUAD, quad,
                                          resample=Image.Resampling.BICUBIC, fillcolor="white")
    return crop, padded


def detect_viet_regions(path):
    if viet_detector is None:
        raise RuntimeError("Chưa nạp detector nhánh Việt ở mục 8.")
    results = list(viet_detector.predict(input=str(path), batch_size=1,
        limit_side_len=DETECTION_MAX_SIDE, limit_type="max",
        box_thresh=DETECTION_BOX_THRESHOLD, unclip_ratio=DETECTION_UNCLIP_RATIO))
    if len(results) != 1:
        raise ValueError("Mỗi ảnh phải có đúng một kết quả detection.")
    raw = results[0].json
    data = raw.get("res", raw)
    if len(data["dt_polys"]) != len(data["dt_scores"]):
        raise ValueError("Số vùng và điểm detection không khớp.")
    return raw, data


def predict_viet_image(path):
    import math
    from PIL import Image

    if viet_recognizer is None:
        raise RuntimeError("Chưa nạp VietOCR ở mục 8.")
    raw_detection, detection = detect_viet_regions(path)
    texts, scores, details = [], [], []
    with Image.open(path) as original:
        image = original.convert("RGB")
    for index, polygon in enumerate(detection["dt_polys"]):
        crop, crop_quad = line_crop(image, polygon, VIET_CROP_PADDING)
        text, score = viet_recognizer.predict(crop, return_prob=True)
        score = float(score) if score is not None and math.isfinite(float(score)) else None
        flags = []
        if crop.width * 32 / crop.height > VIETOCR_MAX_WIDTH:
            flags.append("width_clamped")
        if len(text) >= VIETOCR_MAX_LENGTH:
            flags.append("possible_decode_limit")
        if score is None:
            flags.append("unknown_confidence")
        if not text.strip():
            flags.append("empty_line")
        texts.append(text)
        scores.append(score)
        details.append({"detection_index": index, "crop_quad": crop_quad,
                        "crop_size": list(crop.size), "flags": flags})
    # Mảng giữ nguyên ID detection. Thứ tự TXT được lưu riêng, không sửa dữ liệu gốc.
    return {"res": {"input_path": str(path), "pipeline": "paddle_detection_vietocr",
        "rec_texts": texts, "rec_scores": scores, "rec_polys": detection["dt_polys"],
        "dt_scores": detection["dt_scores"], "line_details": details, "detector_result": raw_detection}}


def display_detection_image(path, polygons, order_indices=None):
    from PIL import Image, ImageDraw
    from IPython.display import Image as NotebookImage, display

    with Image.open(path) as original:
        preview = original.convert("RGB")
    width, height = preview.size
    preview.thumbnail((1100, 1500))
    sx, sy = preview.width / width, preview.height / height
    draw = ImageDraw.Draw(preview)
    labels = ({index: str(rank+1) for rank, index in enumerate(checked_order(order_indices, len(polygons)))}
              if order_indices is not None else {index: str(index) for index in range(len(polygons))})
    for index, polygon in enumerate(polygons):
        points = [(int(x * sx), int(y * sy)) for x, y in polygon]
        draw.line(points + [points[0]], fill="red", width=2)
        draw.text(points[0], labels[index], fill="blue")
    buffer = io.BytesIO()
    preview.save(buffer, format="JPEG", quality=85)
    display(NotebookImage(data=buffer.getvalue(), format="jpeg"))


def color_preprocess(image, params):
    """Ảnh dẫn xuất để thử OCR; giữ nguyên kích thước và pixel ảnh nguồn."""
    from PIL import Image, ImageOps, ImageChops, ImageFilter, ImageMath

    expected = {"red_hue_width", "red_min_saturation", "red_min_r_minus_g",
        "red_protect_max_below", "background_max_side", "background_filter_size",
        "background_blur", "black_point", "white_point", "tone_gamma", "binary_threshold"}
    if set(params) != expected:
        raise ValueError("Thiếu/thừa khóa BAC_PREPROCESS_PARAMS: " + str(set(params) ^ expected))
    if (not 0 <= params["red_hue_width"] <= 40
        or not 0 <= params["red_min_saturation"] <= 255
        or not 0 <= params["red_min_r_minus_g"] <= 255
        or not 0 <= params["red_protect_max_below"] <= 255
        or params["background_max_side"] < 32
        or params["background_filter_size"] < 3 or params["background_filter_size"] % 2 != 1
        or params["background_blur"] < 0
        or not 0 <= params["black_point"] < params["white_point"] <= 255
        or params["tone_gamma"] <= 0
        or (params["binary_threshold"] is not None and not 0 <= params["binary_threshold"] <= 255)):
        raise ValueError("Tham số tiền xử lý nằm ngoài phạm vi hợp lệ.")
    rgb = image.convert("RGB")
    hue, saturation, value = rgb.convert("HSV").split()
    red, green, _ = rgb.split()
    hue_mask = hue.point([255 if h <= params["red_hue_width"] or h >= 256-params["red_hue_width"] else 0
                          for h in range(256)])
    saturation_mask = saturation.point([255 if s >= params["red_min_saturation"] else 0 for s in range(256)])
    dominance = ImageChops.subtract(red, green).point([
        255 if d >= params["red_min_r_minus_g"] else 0 for d in range(256)])
    protected = value.point([255 if v >= params["red_protect_max_below"] else 0 for v in range(256)])
    red_mask = ImageChops.multiply(ImageChops.multiply(hue_mask, saturation_mask),
                                   ImageChops.multiply(dominance, protected))
    gray_original = ImageOps.grayscale(rgb)
    # Nền ước lượng bằng cửa sổ rộng hơn nét chữ; không blur ảnh chữ đưa vào OCR.
    background = gray_original.copy()
    background.thumbnail((params["background_max_side"], params["background_max_side"]))
    background = background.filter(ImageFilter.MaxFilter(params["background_filter_size"]))
    background = background.filter(ImageFilter.GaussianBlur(params["background_blur"]))
    background = background.resize(rgb.size, Image.Resampling.BILINEAR)
    no_red = Image.composite(background, gray_original, red_mask)
    # Chia theo từng dải để không giữ nhiều tensor/ảnh float toàn trang trong RAM.
    normalized = Image.new("L", rgb.size)
    for top in range(0, rgb.height, 256):
        box = (0, top, rgb.width, min(top+256, rgb.height))
        foreground = no_red.crop(box).convert("F")
        base = background.crop(box).point([max(1, v) for v in range(256)]).convert("F")
        stripe = ImageMath.lambda_eval(lambda a: a["fg"] * 255 / a["bg"], fg=foreground, bg=base).convert("L")
        normalized.paste(stripe, (0, top))
    black, white = params["black_point"], params["white_point"]
    curve = [round(255 * min(1.0, max(0.0, (v-black)/(white-black))) ** params["tone_gamma"])
             for v in range(256)]
    soft = normalized.point(curve)
    histogram = soft.histogram()
    threshold = params["binary_threshold"]
    if threshold is None:
        # Otsu trên ảnh đã cân nền/tone; chỉ là phương án so sánh, không chọn tự động.
        total = sum(histogram)
        sum_all = sum(i*count for i, count in enumerate(histogram))
        count_low, sum_low, best = 0, 0, -1.0
        threshold = 127
        for i, count in enumerate(histogram):
            count_low += count
            sum_low += i*count
            count_high = total-count_low
            if not count_low or not count_high:
                continue
            difference = sum_low/count_low - (sum_all-sum_low)/count_high
            score = count_low * count_high * difference * difference
            if score > best:
                best, threshold = score, i
    binary = soft.point([0 if v <= threshold else 255 for v in range(256)])
    overlay = Image.composite(Image.new("RGB", rgb.size, (255, 0, 180)), rgb, red_mask)
    mask_count = red_mask.histogram()[255]
    stats = {"algorithm": "bac_su_color_background_tone_v1", "source_size": list(rgb.size),
        "red_mask_pixels": mask_count, "red_mask_fraction": mask_count/(rgb.width*rgb.height),
        "white_fraction_soft": soft.histogram()[255]/(rgb.width*rgb.height),
        "binary_threshold": threshold, "output_mode": "RGB", "params": dict(params)}
    # Tất cả đầu vào OCR có ba kênh RGB, các kênh bằng nhau ở bản xám/nhị phân.
    return {"original": rgb, "red_mask": red_mask, "red_overlay": overlay,
        "gray_only": gray_original.convert("RGB"), "soft_gray": soft.convert("RGB"),
        "binary_otsu": binary.convert("RGB")}, stats


def preprocess_config(item):
    mode = JOBS[item["job"]]["preprocess"]
    if mode not in {"gray_scale", "binary"}:
        raise ValueError("Tiền xử lý chỉ nhận gray_scale hoặc binary.")
    return {"algorithm": "color_background_tone_v1", "mode": mode,
            "params": dict(PREPROCESS_PARAMS)}


def preprocessed_input(source, item):
    """Cache PNG thực đưa vào Paddle; kiểm tra nguồn/cấu hình/hash trước khi dùng lại."""
    from PIL import Image
    config = preprocess_config(item)
    source_sha = file_hash(source)
    identity = {"source_sha256": source_sha, "config": config}
    key = bytes_hash(json_bytes(identity))
    folder = LOCAL_CACHE / "preprocess" / key
    path, meta_path = folder / "input.png", folder / "input.meta.json"
    if meta_path.is_file():
        record = json.loads(meta_path.read_text(encoding="utf-8"))
        if record.get("identity") != identity:
            raise FileExistsError("Cache tiền xử lý có cấu hình không khớp: " + str(meta_path))
        if path.is_file():
            if file_hash(path) != record.get("input_sha256"):
                raise FileExistsError("Ảnh cache tiền xử lý đã sửa ngoài notebook, giữ nguyên: " + str(path))
            if record.get("status") != "done":
                record["status"] = "done"
                atomic_write(meta_path, json_bytes(record))
            return path, record
    elif path.exists():
        raise FileExistsError("Ảnh cache thiếu metadata, giữ nguyên: " + str(path))
    with Image.open(source) as image:
        variants, stats = color_preprocess(image, config["params"])
    variant = "soft_gray" if config["mode"] == "gray_scale" else "binary_otsu"
    chosen = variants[variant]
    buffer = io.BytesIO()
    chosen.save(buffer, format="PNG", compress_level=1)
    png = buffer.getvalue()
    record = {"status": "writing", "identity": identity, "mode": config["mode"],
        "variant": variant, "stats": stats, "input_sha256": bytes_hash(png),
        "pixel_sha256": bytes_hash(chosen.tobytes()), "size": list(chosen.size), "image_mode": chosen.mode}
    atomic_write(meta_path, json_bytes(record))
    atomic_write(path, png)
    record["status"] = "done"
    atomic_write(meta_path, json_bytes(record))
    return path, record


def recognition_config(item, *, apply_preprocess=True):
    if item["mode"] == "text":
        return {"mode": "copy_source_bytes"}
    common = {"engine": INFERENCE_ENGINE, "det_model": DETECTION_MODEL,
              "detection_max_side": DETECTION_MAX_SIDE, "device": DEVICE,
              "orientation": False, "unwarping": False,
              "versions": {k: v for k, v in runtime_versions.items() if k not in {"vietocr", "einops"}}}
    if JOBS[item["job"]]["kind"] == "han":
        policy = han_policy(item)
        horizontal = policy["layout"] == "horizontal_ltr"
        return {**common, "pipeline_revision": "preprocessed_layout_v2" if JOBS[item["job"]].get("preprocess") else "source_layout_v1",
                **({"preprocessing": preprocess_config(item) if apply_preprocess else {"enabled": False}}
                   if JOBS[item["job"]].get("preprocess") else {}), "layout_policy": policy,
                "pipeline": "paddle_han_horizontal_rows" if horizontal else "paddle_han",
                "rec_model": RECOGNITION_MODEL, "rec_batch_size": HAN_REC_BATCH_SIZE,
                "reading_order": policy["reading_order"], "score_threshold": 0.0 if horizontal else REC_SCORE_THRESHOLD,
                "review_confidence": REVIEW_CONFIDENCE}
    return {**common, "versions": runtime_versions, "pipeline": "paddle_detection_vietocr", "rec_model": VIETOCR_MODEL,
            "model_identity": viet_model_identity, "reading_order": VIET_READING_ORDER,
            "crop_padding": VIET_CROP_PADDING, "max_width": VIETOCR_MAX_WIDTH,
            "max_length": VIETOCR_MAX_LENGTH, "review_confidence": VIET_REVIEW_CONFIDENCE,
            "box_threshold": DETECTION_BOX_THRESHOLD, "unclip_ratio": DETECTION_UNCLIP_RATIO}


def expected_identity(item, source_sha):
    return {"source_id": item["id"], "source_sha256": source_sha,
            "config_sha256": bytes_hash(json_bytes(recognition_config(item)))}

def check_saved(paths, identity):
    present = any(p.exists() for p in paths.values())
    if not present:
        return "new", None
    if not paths["meta"].is_file():
        raise FileExistsError(f"Có kết quả không có thông tin truy vết, giữ nguyên: {paths['txt']}")
    meta = json.loads(paths["meta"].read_bytes().decode("utf-8"))
    if meta.get("identity") != identity:
        raise FileExistsError(f"Nguồn/tham số thay đổi: {paths['txt']}. Đổi RUN_NAME để lưu phiên bản mới.")
    for key in paths:
        if key != "meta" and paths[key].exists():
            if file_hash(paths[key]) != meta.get("output_hashes", {}).get(key):
                raise FileExistsError(f"File đã được sửa ngoài notebook, giữ nguyên: {paths[key]}")
    complete = all(p.is_file() for key, p in paths.items() if key != "meta")
    if meta.get("status") == "done" and complete:
        return "done", meta
    if meta.get("status") == "writing":
        return "resume", meta
    raise FileExistsError(f"Kết quả thiếu file hoặc metadata không hợp lệ: {paths['txt']}")

def save_outputs(paths, outputs, metadata):
    metadata = {**metadata, "status": "writing",
                "output_hashes": {key: bytes_hash(data) for key, data in outputs.items()}}
    atomic_write(paths["meta"], json_bytes(metadata))
    for key, data in outputs.items():
        atomic_write(paths[key], data)
    metadata["status"] = "done"
    atomic_write(paths["meta"], json_bytes(metadata))
    return metadata

def text_order(data, mode, column_center_ratio=None):
    indices = list(range(len(data["rec_texts"])))
    if mode == "model" or not indices:
        return indices
    polygons = data.get("rec_polys")
    if polygons is None or len(polygons) != len(indices):
        raise ValueError("Không đủ tọa độ để xếp cột dọc.")
    if mode == "vertical_columns_rtl":
        return grouped_vertical_columns(data, COLUMN_CENTER_RATIO if column_center_ratio is None else column_center_ratio)["order"]
    if mode == "top_to_bottom":
        return sorted(indices, key=lambda i: (min(p[1] for p in polygons[i]), min(p[0] for p in polygons[i])))
    # Gợi ý hình học cho cột dọc: phải → trái, rồi trên → dưới.
    # Không đảm bảo đúng với trang ghép, nhiều khối hoặc dòng bị tách vụn.
    return sorted(indices, key=lambda i: (-sum(p[0] for p in polygons[i])/len(polygons[i]),
                                         min(p[1] for p in polygons[i])))

def predict_image(path, item, *, apply_preprocess=True):
    is_han = JOBS[item["job"]]["kind"] == "han"
    policy = han_policy(item) if is_han else None
    ocr_path, preprocessing = Path(path), None
    if JOBS[item["job"]].get("preprocess") and apply_preprocess:
        ocr_path, preprocessing = preprocessed_input(path, item)
    if is_han and policy["layout"] == "horizontal_ltr":
        raw = predict_horizontal_han(ocr_path, policy)
    elif is_han:
        if ocr is None:
            raise RuntimeError("Chưa nạp PaddleOCR Hán ở mục 8.")
        predictions = list(ocr.predict(input=str(ocr_path), text_rec_score_thresh=REC_SCORE_THRESHOLD,
            text_det_limit_side_len=DETECTION_MAX_SIDE, text_det_limit_type="max"))
        if len(predictions) != 1:
            raise ValueError("Cần một ảnh một kết quả OCR.")
        raw = predictions[0].json
    else:
        raw = predict_viet_image(path)
    if not isinstance(raw, dict):
        raise TypeError("Kết quả OCR phải là dictionary.")
    data = raw.get("res", raw)
    texts, scores = data.get("rec_texts", []), data.get("rec_scores", [])
    if len(texts) != len(scores):
        raise ValueError("Số đoạn chữ và điểm tin cậy không khớp.")
    if is_han and policy["order_indices"] is not None:
        indices = checked_order(policy["order_indices"], len(texts))
    else:
        indices = text_order(data, policy["reading_order"] if is_han else VIET_READING_ORDER,
                             policy.get("column_center_ratio") if is_han else None)
    polygons = data.get("rec_polys", [])
    reading_map = [{"txt_line": rank+1, "index_model": index,
                    "polygon": polygons[index] if len(polygons) == len(texts) else None}
                   for rank, index in enumerate(indices)]
    text = "\n".join(texts[i] for i in indices)
    threshold = REVIEW_CONFIDENCE if is_han else VIET_REVIEW_CONFIDENCE
    geometry_review = han_geometry_review(data, policy) if is_han else {"flags": []}
    if is_han and policy["reading_order"] == "vertical_columns_rtl":
        grouping = grouped_vertical_columns(data, policy["column_center_ratio"])
        geometry_review["column_groups"] = grouping["groups"]
        geometry_review["ambiguous_column_indices"] = grouping["ambiguous_indices"]
        if grouping["ambiguous_indices"]: geometry_review["flags"].append("ambiguous_column_assignment")
    known_scores = [float(s) for s in scores if s is not None]
    return text, raw, {"pipeline": data.get("pipeline", "paddle_han" if is_han else "paddle_detection_vietocr"),
        "coordinate_space": "source_image_pixels", "reading_map": reading_map,
        **({"ocr_input_path": str(ocr_path), "preprocessing": preprocessing} if preprocessing else {}),
        "layout_flags": geometry_review["flags"], "layout_review": geometry_review,
        "text_count": len(texts), "order_indices": indices,
        "mean_confidence": sum(known_scores)/len(known_scores) if known_scores else None,
        "low_confidence_count": sum(s < threshold for s in known_scores),
        "unknown_confidence_count": len(scores) - len(known_scores),
        "line_warning_count": sum(bool(d["flags"]) for d in data.get("line_details", [])),
        "empty_prediction": not bool(text.strip())}


def process_item(item):
    started = time.perf_counter()
    source = input_path(item)
    identity = expected_identity(item, file_hash(source))
    paths = output_paths(item)
    state, metadata = check_saved(paths, identity)
    if state == "done":
        return {"status": "skipped", "txt": str(paths["txt"]), **metadata.get("review", {})}
    if item["mode"] == "text":
        outputs = {"txt": source.read_bytes()}
        review = {"copied_source_text": True, "empty_prediction": False}
    else:
        text, raw, review = predict_image(source, item)
        outputs = {"txt": text.encode("utf-8"), "json": json_bytes(raw)}
        if "image" in paths:
            outputs["image"] = Path(review["ocr_input_path"]).read_bytes()
            review["ocr_input_file"] = paths["image"].name
    metadata = {"identity": identity, "source": item, "config": recognition_config(item),
                "review": review, "saved_at_utc": datetime.now(timezone.utc).isoformat()}
    save_outputs(paths, outputs, metadata)
    return {"status": "copied" if item["mode"] == "text" else "ocr_done",
            "txt": str(paths["txt"]), "seconds": round(time.perf_counter()-started, 3), **review}


def run_batch(selected_items, report_dir):
    import pandas as pd
    from IPython.display import display

    from tqdm.auto import tqdm

    batch_results = []
    log_path = report_dir / "nhat_ky.jsonl"
    for item in tqdm(selected_items, desc="OCR / sao chép TXT"):
        row = {"job": item["job"], "file": item["relative_path"], "source_id": item["id"]}
        try:
            row.update(process_item(item))
        except Exception as exc:
            row.update(status="error", error=f"{type(exc).__name__}: {exc}")
            print("Lỗi:", row["job"], row["file"], row["error"])
        row["time_utc"] = datetime.now(timezone.utc).isoformat()
        with log_path.open("a", encoding="utf-8") as log:
            log.write(json.dumps(row, ensure_ascii=False) + "\n")
            log.flush()
        batch_results.append(row)

    display(pd.DataFrame(batch_results).groupby(["job", "status"]).size().rename("so_file").reset_index())
    return batch_results


def completed_bytes(item):
    paths = output_paths(item)
    if not paths["meta"].is_file():
        return None
    metadata = json.loads(paths["meta"].read_bytes().decode("utf-8"))
    config_sha = bytes_hash(json_bytes(recognition_config(item)))
    identity = metadata.get("identity", {})
    if identity.get("source_id") != item["id"] or identity.get("config_sha256") != config_sha:
        return None
    state, _ = check_saved(paths, identity)
    if state != "done":
        return None
    # Kiểm tra byte nguồn thực tế, kể cả khi đã có cache/kết quả từ lượt trước.
    if file_hash(input_path(item)) != identity.get("source_sha256"):
        return None
    return paths["txt"].read_bytes()

def merge_complete_works(items):
    groups = defaultdict(list)
    for item in items:
        if item["mode"] == "ocr":
            groups[(item["job"], item["work_stem"])].append(item)
    report = []
    for (job_key, stem), parts in groups.items():
        parts = sorted(parts, key=lambda i: natural_key(i["relative_path"]))
        try:
            contents = [completed_bytes(item) for item in parts]
        except (OSError, ValueError) as exc:
            report.append({"job": job_key, "work": stem, "status": "error", "error": str(exc)})
            continue
        if any(content is None for content in contents):
            report.append({"job": job_key, "work": stem, "status": "not_complete", "parts": len(parts)})
            continue
        target = output_paths(parts[0])["txt"].parent / f"{stem}_ocr_tho.txt"
        merged = b"\x0c".join(contents)
        if target.exists() and target.read_bytes() != merged:
            report.append({"job": job_key, "work": stem, "status": "error",
                           "error": f"File ghép đã khác nội dung, giữ nguyên: {target}. Dùng RUN_NAME mới."})
            continue
        atomic_write(target, merged)
        report.append({"job": job_key, "work": stem, "status": "merged", "parts": len(parts),
                       "file": str(target), "sha256": bytes_hash(merged),
                       "source_files": [i["relative_path"] for i in parts]})
    return report


def report(all_items, batch_results, merged_works, report_dir):
    import pandas as pd
    from IPython.display import display

    summary = {
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "selected_jobs": SELECTED_JOBS, "total_inventory": len(all_items),
        "processed_this_pass": len(batch_results), "limit_per_job": MAX_IMAGES_PER_JOB,
        "statuses": dict(Counter(r["status"] for r in batch_results)),
        "empty_predictions": sum(bool(r.get("empty_prediction")) for r in batch_results),
        "needs_review_files": sum(any(r.get(k, 0) > 0 for k in ["low_confidence_count", "unknown_confidence_count", "line_warning_count"]) for r in batch_results),
        "works_merged": sum(r["status"] == "merged" for r in merged_works),
        "not_complete_works": sum(r["status"] != "merged" for r in merged_works),
        "scope": "raw OCR only; not cleaned, aligned or quota-certified",
        "versions": runtime_versions,
    }
    atomic_write(report_dir / "tong_ket.json", json_bytes(summary))
    table = pd.DataFrame(batch_results)
    atomic_write(report_dir / "ket_qua.csv", table.to_csv(index=False).encode("utf-8-sig"))
    display(table)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("Kết quả đã lưu:", RUN_ROOT)
    return summary


def download():
    archive = None
    archive_root = Path("/kaggle/working") if RUNTIME == "kaggle" else Path("/content") if RUNTIME == "colab" else RUN_ROOT.parent
    archive = shutil.make_archive(str(archive_root / RUN_NAME), "zip", root_dir=RUN_ROOT)
    if RUNTIME == "colab":
        from google.colab import files
        files.download(archive)
    else:
        from IPython.display import FileLink, display
        display(FileLink(archive))
        print("ZIP:", archive)
        print("Kaggle: có thể tải file trong Files/Output. Save Version để giữ output của phiên.")
    return archive
