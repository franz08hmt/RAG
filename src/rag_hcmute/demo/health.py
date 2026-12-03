"""Kiểm tra sức khỏe môi trường, dữ liệu G0, model local và Ollama trước khi vào menu.

Giúp phát hiện sớm lỗi cấu hình và báo cách khắc phục cụ thể bằng tiếng Việt; nếu thiếu Ollama,
ứng dụng vẫn tiếp tục ở chế độ chỉ truy xuất.
"""
from __future__ import annotations

import importlib.metadata
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from rich.table import Table

from rag_hcmute.console_app import DEFAULT_CHUNKS_PATH, PROJECT_ROOT
from rag_hcmute.generation.ollama import DEFAULT_BASE_URL, DEFAULT_MODEL, _validate_local_endpoint
from rag_hcmute.retrieval.common import load_chunks

DEFAULT_BGE_M3_PATH = Path(
    r"D:\RAG\models\huggingface\hub\models--BAAI--bge-m3\snapshots"
    r"\5617a9f61b028005a4858fdac845db406aefb181"
)
DEFAULT_RERANKER_PATH = Path(
    r"D:\RAG\models\huggingface\hub\models--BAAI--bge-reranker-v2-m3\snapshots"
    r"\953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e"
)
DEFAULT_QWEN_TOKENIZER_PATH = Path(
    r"D:\RAG\models\huggingface\hub\models--Qwen--Qwen3-4B\snapshots"
    r"\1cfa9a7208912126459214e8b04321603b3df60c"
)
DEFAULT_DENSE_CACHE_DIR = PROJECT_ROOT / "artifacts/indexes/dense_console"
DEFAULT_RAW_PDF_DIR = PROJECT_ROOT / "data/raw"
EXPECTED_PDF_FILES = (
    "HCMUTE_QCDT_1727_2021.pdf",
    "HCMUTE_FIT_TTTN_2022.pdf",
    "HCMUTE_SOTAYSV_2024.pdf",
)


def _shorten_path(path_str: str, keep_parts: int = 3) -> str:
    """Rút gọn đường dẫn dài thành dạng ...\\a\\b\\c để không vỡ bảng terminal."""
    parts = Path(path_str).parts
    if len(parts) <= keep_parts + 1:
        return path_str
    tail = "\\".join(parts[-keep_parts:])
    # Rút gọn hash dài ở cuối (vd. snapshot HuggingFace 40 ký tự) còn 8 ký tự
    if len(parts[-1]) >= 24 and all(ch in "0123456789abcdef" for ch in parts[-1].lower()):
        tail = "\\".join([*parts[-keep_parts:-1], parts[-1][:8]])
    return f"...\\{tail}"


@dataclass(frozen=True)
class CheckItem:
    name: str
    ok: bool
    detail: str
    remediation: str = ""
    blocking: bool = False


@dataclass(frozen=True)
class HealthReport:
    items: tuple[CheckItem, ...]
    ollama_available: bool
    cuda_available: bool
    chunk_count: int
    pdf_available_count: int
    git_short_sha: str

    @property
    def has_blocking_error(self) -> bool:
        return any(not item.ok and item.blocking for item in self.items)


def get_git_short_sha(repo_root: Path = PROJECT_ROOT) -> str:
    """Đọc mã commit git ngắn hiện tại để hiển thị trên header."""
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if completed.returncode == 0 and completed.stdout.strip():
            return completed.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def check_ollama_service(
    base_url: str = DEFAULT_BASE_URL,
    model_name: str = DEFAULT_MODEL,
    timeout_seconds: float = 2.5,
) -> tuple[bool, str, str]:
    """Kiểm tra Ollama loopback đang chạy và đã có model đích."""
    try:
        chat_endpoint = _validate_local_endpoint(base_url)
        tags_url = chat_endpoint.rsplit("/api/chat", 1)[0] + "/api/tags"
    except ValueError as exc:
        return False, str(exc), "Đặt --ollama-url về địa chỉ cục bộ http://127.0.0.1:11434."

    try:
        opener = build_opener(ProxyHandler({}))
        with opener.open(tags_url, timeout=timeout_seconds) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError):
        return (
            False,
            f"Không kết nối được {base_url}",
            "Mở Ollama rồi chạy lại (hiện sẽ vào chế độ chỉ truy xuất).",
        )

    models = [str(entry.get("name", "")) for entry in payload.get("models", []) if isinstance(entry, dict)]
    has_model = any(name == model_name or name.startswith(f"{model_name}:") for name in models)
    if not has_model:
        return (
            False,
            f"Ollama đang chạy nhưng thiếu model '{model_name}'",
            f"Chạy lệnh 'ollama pull {model_name}' khi có mạng rồi thử lại.",
        )
    return True, f"Đang chạy, có sẵn {model_name}", ""


def run_health_checks(
    *,
    chunks_path: Path = DEFAULT_CHUNKS_PATH,
    dense_model_path: Path = DEFAULT_BGE_M3_PATH,
    dense_cache_dir: Path = DEFAULT_DENSE_CACHE_DIR,
    raw_pdf_dir: Path = DEFAULT_RAW_PDF_DIR,
    ollama_url: str = DEFAULT_BASE_URL,
    generator_model: str = DEFAULT_MODEL,
    skip_ollama_check: bool = False,
) -> HealthReport:
    """Chạy toàn bộ kiểm tra đầu vào cho ứng dụng demo vấn đáp."""
    items: list[CheckItem] = []

    # 1. Python env
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    in_rag_env = "rag-hcmute" in sys.executable.lower() and sys.version_info[:2] == (3, 11)
    items.append(
        CheckItem(
            name="Python env",
            ok=in_rag_env,
            detail=f"{py_ver} ({_shorten_path(sys.executable, keep_parts=2)})",
            remediation="" if in_rag_env else "Dùng C:\\Users\\Dell\\anaconda3\\envs\\rag-hcmute\\python.exe.",
            blocking=False,
        )
    )

    # 2. CUDA / GPU + VRAM trống
    cuda_available = False
    try:
        import torch

        cuda_available = bool(torch.cuda.is_available())
        if cuda_available:
            free_bytes, total_bytes = torch.cuda.mem_get_info()
            gpu_name = torch.cuda.get_device_name(0)
            gpu_detail = (
                f"{gpu_name} | VRAM trống {free_bytes / (1024 ** 3):.2f} / "
                f"{total_bytes / (1024 ** 3):.2f} GB"
            )
            items.append(CheckItem("CUDA / GPU", True, gpu_detail))
        else:
            items.append(
                CheckItem(
                    "CUDA / GPU",
                    False,
                    "Không có CUDA; embedding sẽ chạy trên CPU (chậm hơn).",
                    "Kiểm tra driver NVIDIA và bản PyTorch CUDA trong env rag-hcmute.",
                )
            )
    except Exception as exc:
        items.append(
            CheckItem(
                "CUDA / GPU",
                False,
                f"Không kiểm tra được PyTorch/CUDA: {exc}",
                "Kiểm tra gói torch trong env rag-hcmute.",
            )
        )

    # 3. File chunks G0
    chunk_count = 0
    if chunks_path.is_file():
        try:
            chunks = load_chunks(chunks_path)
            chunk_count = len(chunks)
            ok_chunks = chunk_count > 0
            items.append(
                CheckItem(
                    "Chunks G0",
                    ok_chunks,
                    f"{chunk_count} chunk ({chunks_path.name})",
                    "" if ok_chunks else "Tệp chunks rỗng; kiểm tra snapshot G0.",
                    blocking=True,
                )
            )
        except Exception as exc:
            items.append(
                CheckItem(
                    "Chunks G0",
                    False,
                    f"Lỗi đọc {chunks_path}: {exc}",
                    "Kiểm tra định dạng JSONL của snapshot G0.",
                    blocking=True,
                )
            )
    else:
        items.append(
            CheckItem(
                "Chunks G0",
                False,
                f"Không thấy {chunks_path}",
                "Đảm bảo đang chạy từ thư mục D:\\RAG\\rag-hcmute-dot2 và có snapshot G0.",
                blocking=True,
            )
        )

    # 4. Model BGE-M3 local
    bge_ok = dense_model_path.is_dir() and (
        (dense_model_path / "model.safetensors").is_file()
        or (dense_model_path / "pytorch_model.bin").is_file()
    )
    items.append(
        CheckItem(
            "Model BGE-M3 local",
            bge_ok,
            _shorten_path(str(dense_model_path), keep_parts=3)
            if bge_ok
            else f"Không tìm thấy weights tại {_shorten_path(str(dense_model_path), keep_parts=3)}",
            "" if bge_ok else "Kiểm tra đường dẫn --dense-model trỏ tới snapshot BAAI/bge-m3 local.",
            blocking=True,
        )
    )

    # 5. Cache vector
    npz_files = list(dense_cache_dir.glob("*.npz")) if dense_cache_dir.is_dir() else []
    cache_ok = len(npz_files) > 0
    items.append(
        CheckItem(
            "Cache vector dense",
            cache_ok,
            f"Sẵn sàng ({len(npz_files)} tệp .npz tại {dense_cache_dir.name})"
            if cache_ok
            else f"Chưa có cache tại {dense_cache_dir}",
            "" if cache_ok else "Lần chạy đầu sẽ tự tạo cache từ model local (tốn thêm thời gian).",
        )
    )

    # 6. Ollama + qwen3:4b
    if skip_ollama_check:
        ollama_ok = False
        items.append(
            CheckItem(
                "Ollama + LLM",
                False,
                "Đã tắt sinh câu trả lời (--no-llm)",
                "Bỏ cờ --no-llm để bật lại Qwen3:4B.",
            )
        )
    else:
        ollama_ok, ollama_detail, ollama_fix = check_ollama_service(ollama_url, generator_model)
        items.append(CheckItem("Ollama + LLM", ollama_ok, ollama_detail, ollama_fix))

    # 7. PDF nguồn trong data/raw
    found_pdfs = [name for name in EXPECTED_PDF_FILES if (raw_pdf_dir / name).is_file()]
    pdf_ok = len(found_pdfs) == len(EXPECTED_PDF_FILES)
    items.append(
        CheckItem(
            "PDF nguồn (data/raw)",
            pdf_ok,
            f"{len(found_pdfs)}/{len(EXPECTED_PDF_FILES)} tệp PDF",
            "" if pdf_ok else "Thiếu PDF gốc trong data/raw; chức năng mở trang PDF sẽ bị giới hạn.",
        )
    )

    # 8. Thư viện rich
    try:
        rich_ver = importlib.metadata.version("rich")
        items.append(CheckItem("Thư viện rich", True, f"rich {rich_ver}"))
    except importlib.metadata.PackageNotFoundError:
        items.append(
            CheckItem(
                "Thư viện rich",
                False,
                "Chưa cài rich",
                "Cài gói rich trong env rag-hcmute.",
                blocking=True,
            )
        )

    return HealthReport(
        items=tuple(items),
        ollama_available=ollama_ok,
        cuda_available=cuda_available,
        chunk_count=chunk_count,
        pdf_available_count=len(found_pdfs),
        git_short_sha=get_git_short_sha(),
    )


def render_health_table(report: HealthReport) -> Table:
    """Dựng bảng Rich hiển thị trạng thái ✓/✗; chỉ hiện cột khắc phục khi có mục lỗi."""
    has_failure = any(not item.ok for item in report.items)
    table = Table(title="Kiểm tra sức khỏe hệ thống", show_lines=False, expand=False)
    table.add_column("Hạng mục", style="bold", max_width=22, overflow="ellipsis")
    table.add_column("Trạng thái", justify="center", width=10)
    table.add_column("Chi tiết", max_width=44 if has_failure else 62, overflow="ellipsis")
    if has_failure:
        table.add_column("Cách khắc phục", style="yellow", max_width=32, overflow="ellipsis")
    for item in report.items:
        badge = "[green]✓[/green]" if item.ok else "[red]✗[/red]"
        if has_failure:
            table.add_row(item.name, badge, item.detail, item.remediation)
        else:
            table.add_row(item.name, badge, item.detail)
    return table
