"""Mục 1 — Hỏi đáp trên kho học vụ HCMUTE với cấu hình RRF + Qwen3:4B đã chốt.

Tái dùng trực tiếp retriever hybrid và generate_grounded_answer từ pipeline chuẩn để bảo đảm
Top-k và câu trả lời khớp hoàn toàn với console_app.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from rag_hcmute.console_app import (
    FUSION_BRANCH_DEPTH,
    _chunks_by_id,
    _move_retrieval_models,
)
from rag_hcmute.demo.health import DEFAULT_RAW_PDF_DIR
from rag_hcmute.demo.pdf_viewer import open_pdf_page
from rag_hcmute.demo.question_bank import SampleQuestion
from rag_hcmute.demo.session_log import SessionLogger
from rag_hcmute.generation.ollama import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    GroundedAnswer,
    generate_grounded_answer,
    sources_from_hits,
)
from rag_hcmute.privacy import mask_contacts
from rag_hcmute.retrieval.common import RetrievalHit

DEFAULT_PROMPT_VARIANT = "scope_schema"
DEFAULT_CONTEXT_WINDOW = 8192


@dataclass(frozen=True)
class QATurnResult:
    query: str
    hits: tuple[RetrievalHit, ...]
    retrieval_ms: float
    generated: GroundedAnswer | None
    error_message: str | None
    status: str
    used_cpu_fallback: bool = False


def _safe_move_to_cuda(retriever: Any, console: Console) -> bool:
    """Đưa model truy xuất lên GPU; nếu thiếu VRAM thì tự chuyển về CPU và báo."""
    try:
        _move_retrieval_models(retriever, "cuda")
        return False
    except RuntimeError as exc:
        if "out of memory" in str(exc).lower() or "cuda" in str(exc).lower():
            _move_retrieval_models(retriever, "cpu")
            console.print(
                "[yellow]Thiếu VRAM GPU cho bước nhúng câu hỏi; đã tự động chuyển sang CPU.[/yellow]"
            )
            return True
        raise


def execute_qa_turn(
    retriever: Any,
    query: str,
    *,
    console: Console,
    top_k: int = 5,
    use_llm: bool = True,
    generator_model: str = DEFAULT_MODEL,
    prompt_variant: str = DEFAULT_PROMPT_VARIANT,
    context_window: int = DEFAULT_CONTEXT_WINDOW,
    ollama_url: str = DEFAULT_BASE_URL,
) -> QATurnResult:
    """Chạy một lượt hỏi đáp (truy xuất RRF + sinh Qwen3 cục bộ nếu bật)."""
    used_cpu_fallback = False
    if use_llm:
        used_cpu_fallback = _safe_move_to_cuda(retriever, console)

    try:
        result = retriever.query(query, top_k=top_k)
    except RuntimeError as exc:
        if "out of memory" in str(exc).lower() or "cuda" in str(exc).lower():
            _move_retrieval_models(retriever, "cpu")
            used_cpu_fallback = True
            console.print(
                "[yellow]Thiếu VRAM khi truy xuất; đã tự chuyển model nhúng sang CPU và chạy lại.[/yellow]"
            )
            result = retriever.query(query, top_k=top_k)
        else:
            raise

    hits = tuple(result.hits)
    if not use_llm:
        return QATurnResult(
            query=query,
            hits=hits,
            retrieval_ms=float(result.latency_ms),
            generated=None,
            error_message=None,
            status="retrieval_only",
            used_cpu_fallback=used_cpu_fallback,
        )

    sources = sources_from_hits(list(hits), _chunks_by_id(retriever))
    _move_retrieval_models(retriever, "cpu")
    try:
        generated = generate_grounded_answer(
            query,
            sources,
            model=generator_model,
            base_url=ollama_url,
            keep_alive=0,
            prompt_variant=prompt_variant,
            context_window=context_window,
        )
    except (RuntimeError, ValueError) as exc:
        return QATurnResult(
            query=query,
            hits=hits,
            retrieval_ms=float(result.latency_ms),
            generated=None,
            error_message=str(exc),
            status="generation_error",
            used_cpu_fallback=used_cpu_fallback,
        )

    return QATurnResult(
        query=query,
        hits=hits,
        retrieval_ms=float(result.latency_ms),
        generated=generated,
        error_message=None,
        status=generated.status,
        used_cpu_fallback=used_cpu_fallback,
    )


def render_top_hits_table(hits: tuple[RetrievalHit, ...], *, title: str = "Top-5 nguồn truy xuất (RRF k=60)") -> Table:
    """Dựng bảng Rich hiển thị Top-k nguồn với trích đoạn ngắn đã che PII."""
    table = Table(title=title, show_lines=True, expand=False)
    table.add_column("#", justify="right", width=3, style="bold cyan")
    table.add_column("Văn bản", max_width=18, overflow="ellipsis")
    table.add_column("Chương / Điều", max_width=18, overflow="ellipsis")
    table.add_column("Trang PDF", justify="center", width=9)
    table.add_column("Điểm RRF", justify="right", width=8)
    table.add_column("Trích đoạn (đã che PII)", max_width=36, overflow="ellipsis")

    for hit in hits:
        page_label = (
            f"{hit.pdf_page_start}"
            if hit.pdf_page_start == hit.pdf_page_end
            else f"{hit.pdf_page_start}–{hit.pdf_page_end}"
        )
        section = hit.section_path or "(chưa có metadata)"
        preview = mask_contacts(" ".join(hit.text_preview.split()))
        table.add_row(
            str(hit.rank),
            hit.document_title,
            section,
            page_label,
            f"{hit.score:.4f}",
            preview,
        )
    return table


def _status_badge(turn: QATurnResult) -> tuple[str, str]:
    """Trả về (nhãn màu Rich, mô tả trạng thái) cho lượt hỏi."""
    if turn.status == "retrieval_only":
        return "[cyan]CHỈ TRUY XUẤT[/cyan]", "Chế độ chỉ truy xuất (không gọi LLM)."
    if turn.status == "generation_error":
        return (
            "[red]LỖI KỸ THUẬT (LLM)[/red]",
            f"Không tạo được câu trả lời: {turn.error_message}. Hệ thống chỉ hiển thị nguồn truy xuất.",
        )
    if turn.status.startswith(("invalid_", "inconsistent_")):
        return (
            f"[red]LỖI KỸ THUẬT ({turn.status})[/red]",
            "Đầu ra model không hợp lệ; đây là lỗi kỹ thuật, không phải từ chối ngữ nghĩa.",
        )
    if turn.generated and turn.generated.abstained:
        return (
            f"[yellow]TỪ CHỐI ({turn.status})[/yellow]",
            "Lượt chạy từ chối trả lời; quyết định từ chối chưa được hiệu chỉnh.",
        )
    return (
        f"[green]ĐÃ TRẢ LỜI ({turn.status})[/green]",
        "Lưu ý: cú pháp và phạm vi citation đã được kiểm tra; mức độ hỗ trợ ngữ nghĩa chưa được xác nhận.",
    )


def render_qa_result(
    console: Console,
    turn: QATurnResult,
    *,
    sample: SampleQuestion | None = None,
) -> None:
    """In đầy đủ bảng Top-5, câu trả lời, trích dẫn, trạng thái và thời gian."""
    console.print(Panel(f"[bold]{turn.query}[/bold]", title="Câu hỏi", border_style="cyan"))
    if sample is not None:
        console.print(
            f"[dim]Câu mẫu [{sample.id}] ({sample.group_label}) | "
            f"Nguồn tham chiếu: {sample.location_summary} | {sample.draft_note}[/dim]"
        )

    if turn.hits:
        console.print(render_top_hits_table(turn.hits))
    else:
        console.print("[yellow]Retriever không trả về ứng viên nào.[/yellow]")

    badge, note = _status_badge(turn)
    if turn.generated is not None:
        answer_text = mask_contacts(turn.generated.answer)
        border = "green"
        if turn.status.startswith(("invalid_", "inconsistent_")):
            border = "red"
        elif turn.generated.abstained:
            border = "yellow"
        console.print(
            Panel(
                answer_text,
                title=f"Câu trả lời ({turn.generated.model})",
                border_style=border,
                expand=True,
            )
        )
        if turn.generated.citations:
            console.print("[bold]Nguồn được trích dẫn:[/bold]")
            for source in turn.generated.citations:
                console.print(f"  [bold cyan][{source.source_id}][/bold cyan] {source.location_label}")
        timing_line = (
            f"Thời gian: truy xuất [bold]{turn.retrieval_ms:.1f} ms[/bold] | "
            f"sinh [bold]{turn.generated.latency_ms:.0f} ms[/bold]"
        )
    else:
        timing_line = f"Thời gian: truy xuất [bold]{turn.retrieval_ms:.1f} ms[/bold]"

    console.print(f"Trạng thái: {badge}")
    console.print(f"[dim]{note}[/dim]")
    console.print(timing_line)


def offer_open_pdf_page(
    console: Console,
    hits: tuple[RetrievalHit, ...],
    *,
    raw_dir: Path = DEFAULT_RAW_PDF_DIR,
) -> None:
    """Cho phép người dùng mở trang PDF của một nguồn vừa truy xuất để kiểm chứng."""
    if not hits:
        return
    try:
        choice = console.input(
            f"[dim]Mở trang PDF nguồn? Nhập số hạng (1–{len(hits)}) để mở ảnh trang đầu, "
            "hoặc nhấn Enter để bỏ qua:[/dim] "
        ).strip()
    except (EOFError, KeyboardInterrupt):
        return
    if not choice:
        return
    if not choice.isdigit() or not (1 <= int(choice) <= len(hits)):
        console.print("[yellow]Lựa chọn không hợp lệ; bỏ qua mở PDF.[/yellow]")
        return
    hit = hits[int(choice) - 1]
    try:
        png_path = open_pdf_page(hit.document_id, hit.pdf_page_start, raw_dir=raw_dir)
        console.print(
            f"[green]Đã mở trang PDF {hit.pdf_page_start} của {hit.document_id} "
            f"(ảnh tạm: {png_path}).[/green]"
        )
    except (FileNotFoundError, ValueError, OSError) as exc:
        console.print(f"[red]Không mở được trang PDF: {exc}[/red]")


def log_qa_turn(
    logger: SessionLogger | None,
    turn: QATurnResult,
    *,
    mode: str = "qa",
    generator_model: str = DEFAULT_MODEL,
    prompt_variant: str = DEFAULT_PROMPT_VARIANT,
    context_window: int = DEFAULT_CONTEXT_WINDOW,
) -> Path | None:
    """Lưu kết quả lượt hỏi ra log JSON ngoài repo; không để lỗi ghi log làm sập app."""
    if logger is None:
        return None
    payload = {
        "mode": mode,
        "config": {
            "method": "hybrid",
            "rrf_k": 60,
            "fusion_branch_depth": FUSION_BRANCH_DEPTH,
            "reranker": None,
            "generator_model": generator_model if turn.generated is not None else None,
            "prompt_variant": prompt_variant,
            "context_window": context_window,
        },
        "query": turn.query,
        "hits": [
            {
                "rank": h.rank,
                "chunk_id": h.chunk_id,
                "document_id": h.document_id,
                "pdf_page_start": h.pdf_page_start,
                "pdf_page_end": h.pdf_page_end,
                "section_path": h.section_path,
                "score": h.score,
            }
            for h in turn.hits
        ],
        "status": turn.status,
        "abstained": turn.generated.abstained if turn.generated is not None else None,
        "citations": (
            [s.source_id for s in turn.generated.citations]
            if turn.generated is not None
            else []
        ),
        "answer": turn.generated.answer if turn.generated is not None else None,
        "error_message": turn.error_message,
        "timings_ms": {
            "retrieval_ms": round(turn.retrieval_ms, 2),
            "generation_ms": round(turn.generated.latency_ms, 2) if turn.generated is not None else None,
        },
        "used_cpu_fallback": turn.used_cpu_fallback,
    }
    try:
        return logger.record_turn(payload)
    except OSError:
        return None
