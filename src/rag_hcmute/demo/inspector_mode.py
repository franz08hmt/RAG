"""Mục 4 — Xem Document và Chunk (ChunkProvenance, điều hướng prev/next, cảnh báo Điều N).

Hiển thị đầy đủ metadata truy xuất nguồn gốc của 3 văn bản G0 và từng chunk (đã che PII),
không sửa dữ liệu gốc mà chỉ hiển thị cảnh báo khi phát hiện mẫu dẫn chiếu 'Điều N của Quy chế này'.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from rag_hcmute.console_app import _chunks_by_id
from rag_hcmute.demo.corpus_view import (
    DEFAULT_MANIFEST_PATH,
    DEFAULT_PAGES_DIR,
    build_provenance_index,
    detect_dieu_metadata_warning,
    load_g0_documents,
)
from rag_hcmute.demo.health import DEFAULT_RAW_PDF_DIR
from rag_hcmute.demo.pdf_viewer import open_pdf_page
from rag_hcmute.ingestion.chunk import Chunk
from rag_hcmute.ingestion.document import ChunkProvenance, Document
from rag_hcmute.privacy import mask_contacts
from rag_hcmute.retrieval.common import RetrievalHit


def render_documents_table(documents: list[Document], chunks: list[Chunk]) -> Table:
    """Dựng bảng Rich liệt kê 3 tài liệu gốc G0 (số trang, số chunk, SHA-256 rút gọn)."""
    counts = Counter(c.document_id for c in chunks)
    table = Table(title="Danh sách tài liệu trong snapshot G0", expand=False)
    table.add_column("Document ID", style="bold cyan", max_width=23, overflow="ellipsis")
    table.add_column("Tiêu đề", max_width=32, overflow="ellipsis")
    table.add_column("Số hiệu", max_width=15, overflow="ellipsis")
    table.add_column("Trang", justify="right", width=5)
    table.add_column("Chunk", justify="right", width=5)
    table.add_column("SHA-256", width=13)
    for doc in documents:
        table.add_row(
            doc.document_id,
            doc.title,
            doc.number or "-",
            str(doc.page_count),
            str(counts.get(doc.document_id, 0)),
            doc.sha256[:12] + "…",
        )
    return table


def render_chunk_detail(
    console: Console,
    chunk: Chunk,
    provenance: ChunkProvenance | None,
) -> None:
    """Hiển thị toàn bộ trường ChunkProvenance, cảnh báo Điều N (nếu có) và nội dung đã che PII."""
    table = Table(title=f"Chi tiết Chunk: {chunk.chunk_id}", show_header=False, expand=False)
    table.add_column("Trường", style="bold", max_width=24, overflow="ellipsis")
    table.add_column("Giá trị", max_width=66, overflow="ellipsis")
    table.add_row("chunk_id", chunk.chunk_id)
    table.add_row("document_id", f"{chunk.document_id} ({chunk.document_title})")
    table.add_row("section_path", chunk.section_path or "(không có metadata điều/mục)")
    table.add_row("pdf_page_start / end", f"{chunk.pdf_page_start} – {chunk.pdf_page_end}")
    table.add_row(
        "printed_page_start / end",
        f"{chunk.printed_page_start} – {chunk.printed_page_end}"
        if chunk.printed_page_start is not None
        else "(không xác định)",
    )
    table.add_row("chunk_method", chunk.chunk_method)
    if provenance is not None:
        table.add_row("char_start / char_end", f"{provenance.char_start} – {provenance.char_end}")
        table.add_row("coordinate_system", provenance.coordinate_system)
        table.add_row("previous_chunk_id", provenance.previous_chunk_id or "(đầu tài liệu)")
        table.add_row("next_chunk_id", provenance.next_chunk_id or "(cuối tài liệu)")
        tok_str = " | ".join(f"{name}={count}" for name, count in provenance.token_counts.items())
        table.add_row("token_counts", tok_str)
    else:
        table.add_row("token_count (whitespace)", str(chunk.token_count))
    console.print(table)

    warning = detect_dieu_metadata_warning(chunk)
    if warning:
        console.print(Panel(f"[bold yellow]⚠ {warning}[/bold yellow]", border_style="yellow", expand=True))

    console.print(
        Panel(
            mask_contacts(chunk.text),
            title="Nội dung đoạn văn (đã che PII)",
            border_style="cyan",
            expand=True,
        )
    )


def inspect_chunk_once(
    retriever: Any,
    chunk_id: str,
    *,
    console: Console,
    manifest_path: Path = DEFAULT_MANIFEST_PATH,
    pages_dir: Path = DEFAULT_PAGES_DIR,
) -> bool:
    """Tra cứu không tương tác một chunk_id; trả False nếu không tồn tại (không crash)."""
    chunks_map = _chunks_by_id(retriever)
    all_chunks = list(chunks_map.values())
    docs = load_g0_documents(manifest_path=manifest_path, pages_dir=pages_dir)
    console.print(render_documents_table(docs, all_chunks))

    chunk = chunks_map.get(chunk_id.strip())
    if chunk is None:
        console.print(f"[red]Không tìm thấy chunk_id '{chunk_id}' trong snapshot G0.[/red]")
        return False
    prov_index = build_provenance_index(docs, all_chunks, include_qwen_tokenizer=True)
    render_chunk_detail(console, chunk, prov_index.get(chunk.chunk_id))
    return True


def run_inspector_mode(
    retriever: Any,
    *,
    console: Console,
    last_hits: tuple[RetrievalHit, ...] = (),
    raw_pdf_dir: Path = DEFAULT_RAW_PDF_DIR,
    manifest_path: Path = DEFAULT_MANIFEST_PATH,
    pages_dir: Path = DEFAULT_PAGES_DIR,
) -> None:
    """Chế độ tương tác Mục 4: liệt kê 3 tài liệu, tra chunk_id, đi tới prev/next và mở PDF."""
    chunks_map = _chunks_by_id(retriever)
    all_chunks = list(chunks_map.values())
    docs = load_g0_documents(manifest_path=manifest_path, pages_dir=pages_dir)
    prov_index = build_provenance_index(docs, all_chunks, include_qwen_tokenizer=True)

    console.print(render_documents_table(docs, all_chunks))
    if last_hits:
        recent = Table(title="Kết quả truy xuất gần nhất (nhập số 1..N để chọn nhanh)", expand=True)
        recent.add_column("#", justify="right", width=3, style="bold cyan")
        recent.add_column("Chunk ID", width=28)
        recent.add_column("Chương / Điều")
        recent.add_column("Trang PDF", justify="center", width=10)
        for idx, hit in enumerate(last_hits, start=1):
            pg = f"{hit.pdf_page_start}" if hit.pdf_page_start == hit.pdf_page_end else f"{hit.pdf_page_start}–{hit.pdf_page_end}"
            recent.add_row(str(idx), hit.chunk_id, hit.section_path or "-", pg)
        console.print(recent)

    current_id: str | None = None
    while True:
        if current_id is None:
            prompt_msg = (
                "[bold cyan]Nhập chunk_id (vd. HCMUTE_QCDT_1727_2021__c0006), "
                "số từ kết quả gần nhất, hoặc 0 để quay lại>[/bold cyan] "
            )
        else:
            prompt_msg = (
                "[bold cyan]Lệnh: [p] trước | [n] sau | [o] mở PDF | nhập chunk_id khác | [0] quay lại>[/bold cyan] "
            )
        try:
            raw = console.input(prompt_msg).strip()
        except (EOFError, KeyboardInterrupt):
            return
        if not raw:
            continue
        if raw.lower() in {"0", ":b", ":back", "back"}:
            return

        if current_id is not None and raw.lower() == "p":
            prev_id = prov_index[current_id].previous_chunk_id if current_id in prov_index else None
            if not prev_id:
                console.print("[yellow]Đây là chunk đầu tiên của tài liệu.[/yellow]")
                continue
            current_id = prev_id
        elif current_id is not None and raw.lower() == "n":
            next_id = prov_index[current_id].next_chunk_id if current_id in prov_index else None
            if not next_id:
                console.print("[yellow]Đây là chunk cuối cùng của tài liệu.[/yellow]")
                continue
            current_id = next_id
        elif current_id is not None and raw.lower() == "o":
            chunk_obj = chunks_map[current_id]
            try:
                png = open_pdf_page(chunk_obj.document_id, chunk_obj.pdf_page_start, raw_dir=raw_pdf_dir)
                console.print(f"[green]Đã mở trang PDF {chunk_obj.pdf_page_start} ({png}).[/green]")
            except (FileNotFoundError, ValueError, OSError) as exc:
                console.print(f"[red]Không mở được trang PDF: {exc}[/red]")
            continue
        elif raw.isdigit() and last_hits and 1 <= int(raw) <= len(last_hits):
            current_id = last_hits[int(raw) - 1].chunk_id
        elif raw in chunks_map:
            current_id = raw
        else:
            console.print(f"[red]Không tìm thấy chunk_id '{raw}' trong snapshot G0.[/red]")
            continue

        render_chunk_detail(console, chunks_map[current_id], prov_index.get(current_id))
