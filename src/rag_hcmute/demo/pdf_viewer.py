"""Mở trang PDF nguồn dưới dạng ảnh PNG tạm ngoài repo để kiểm chứng trích dẫn trực tiếp.

Dùng PyMuPDF render trang được trích dẫn ra thư mục ngoài repo rồi mở bằng trình xem ảnh mặc định
của Windows, tránh đưa nội dung gốc vào Git.
"""
from __future__ import annotations

import os
from pathlib import Path

import pymupdf

from rag_hcmute.console_app import PROJECT_ROOT
from rag_hcmute.demo.health import DEFAULT_RAW_PDF_DIR

DEFAULT_TMP_PAGES_DIR = Path(r"D:\RAG\private_eval\demo_tmp_pages")


def _ensure_outside_repo(path: Path, repo_root: Path = PROJECT_ROOT) -> None:
    resolved = path.resolve()
    root = repo_root.resolve()
    if resolved == root or root in resolved.parents:
        raise ValueError(f"Thư mục ảnh tạm phải nằm ngoài repo Git: {resolved}")


def resolve_pdf_path(document_id: str, raw_dir: Path = DEFAULT_RAW_PDF_DIR) -> Path:
    """Tìm tệp PDF gốc tương ứng với document_id trong data/raw."""
    candidate = raw_dir / f"{document_id}.pdf"
    if not candidate.is_file():
        raise FileNotFoundError(
            f"Không tìm thấy tệp PDF nguồn '{candidate.name}' trong {raw_dir}."
        )
    return candidate


def render_pdf_page(
    document_id: str,
    pdf_page: int,
    *,
    raw_dir: Path = DEFAULT_RAW_PDF_DIR,
    output_dir: Path = DEFAULT_TMP_PAGES_DIR,
    dpi: int = 150,
    repo_root: Path = PROJECT_ROOT,
) -> Path:
    """Render một trang PDF (đánh số từ 1) ra ảnh PNG tạm ngoài repo."""
    if pdf_page < 1:
        raise ValueError("Số trang PDF phải >= 1.")
    _ensure_outside_repo(output_dir, repo_root=repo_root)
    pdf_path = resolve_pdf_path(document_id, raw_dir=raw_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / f"{document_id}_p{pdf_page:03d}.png"
    with pymupdf.open(pdf_path) as doc:
        if pdf_page > doc.page_count:
            raise ValueError(
                f"Trang {pdf_page} vượt quá tổng số trang ({doc.page_count}) của {pdf_path.name}."
            )
        page = doc.load_page(pdf_page - 1)
        pixmap = page.get_pixmap(dpi=dpi, alpha=False)
        pixmap.save(out_path)
    return out_path


def open_pdf_page(
    document_id: str,
    pdf_page: int,
    *,
    raw_dir: Path = DEFAULT_RAW_PDF_DIR,
    output_dir: Path = DEFAULT_TMP_PAGES_DIR,
    dpi: int = 150,
) -> Path:
    """Render trang PDF và mở bằng trình xem mặc định của hệ điều hành."""
    png_path = render_pdf_page(
        document_id,
        pdf_page,
        raw_dir=raw_dir,
        output_dir=output_dir,
        dpi=dpi,
    )
    if hasattr(os, "startfile"):
        os.startfile(str(png_path))  # type: ignore[attr-defined]
    return png_path
