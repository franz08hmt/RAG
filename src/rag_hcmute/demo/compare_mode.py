"""Mục 3 — So sánh phương pháp truy xuất trên cùng một câu hỏi.

Mặc định hiển thị 3 cột đặt cạnh nhau (BM25 / Dense BGE-M3 / RRF); hỗ trợ phím bật thêm
2 cột rerank (Dense+rerank / Hybrid+rerank) nạp lazy từ snapshot local đã duyệt và giải phóng
VRAM ngay sau khi chấm điểm.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from rag_hcmute.console_app import (
    APPROVED_RERANKER_REVISION,
    RERANKER_CANDIDATE_DEPTH,
    _chunks_by_id,
)
from rag_hcmute.demo.corpus_view import short_chunk_id
from rag_hcmute.demo.health import DEFAULT_RERANKER_PATH
from rag_hcmute.demo.qa_mode import _safe_move_to_cuda
from rag_hcmute.demo.question_bank import SampleQuestion
from rag_hcmute.retrieval.common import RetrievalHit
from rag_hcmute.retrieval.reranked import RerankedRetriever


@dataclass(frozen=True)
class MethodColumn:
    label: str
    hits: tuple[RetrievalHit, ...]
    latency_ms: float


class LazyRerankerHolder:
    """Giữ reranker local được nạp lazy chỉ khi người dùng bật 2 cột rerank ở Mục 3."""

    def __init__(self, reranker_path: Path = DEFAULT_RERANKER_PATH) -> None:
        self.reranker_path = reranker_path
        self._reranker: Any | None = None

    def is_available_on_disk(self) -> bool:
        path = self.reranker_path.resolve()
        return (
            path.is_dir()
            and path.name == APPROVED_RERANKER_REVISION
            and (path / "model.safetensors").is_file()
        )

    def get_or_load(self, console: Console) -> Any:
        if self._reranker is not None:
            return self._reranker
        if not self.is_available_on_disk():
            raise FileNotFoundError(
                f"Không tìm thấy snapshot reranker đã duyệt ({APPROVED_RERANKER_REVISION}) tại {self.reranker_path}."
            )
        from rag_hcmute.evaluation.reranker import LocalCrossEncoderReranker  # noqa: PLC0415

        with console.status("[cyan]Đang nạp BGE-Reranker-v2-m3 cục bộ (lần đầu)...[/cyan]"):
            self._reranker = LocalCrossEncoderReranker(
                self.reranker_path.resolve(),
                max_length=512,
                batch_size=4,
            )
        return self._reranker

    def release_vram(self) -> None:
        """Chuyển reranker sang CPU và dọn cache CUDA trước khi dùng Ollama."""
        if self._reranker is None:
            return
        model = getattr(self._reranker, "model", None)
        if model is None:
            return
        try:
            import torch  # noqa: PLC0415

            model.to("cpu")
            if torch.cuda.is_available():
                torch.cuda.synchronize()
                torch.cuda.empty_cache()
        except Exception:
            pass


def run_comparison(
    retriever: Any,
    query: str,
    *,
    console: Console,
    top_k: int = 5,
    include_rerank: bool = False,
    reranker_holder: LazyRerankerHolder | None = None,
) -> list[MethodColumn]:
    """Chạy truy xuất trên 3 phương pháp chuẩn (và +2 nhánh rerank nếu bật)."""
    _safe_move_to_cuda(retriever, console)
    lex_res = retriever.lexical_retriever.query(query, top_k=top_k)
    den_res = retriever.dense_retriever.query(query, top_k=top_k)
    rrf_res = retriever.query(query, top_k=top_k)

    columns = [
        MethodColumn("BM25Okapi", tuple(lex_res.hits), float(lex_res.latency_ms)),
        MethodColumn("Dense BGE-M3", tuple(den_res.hits), float(den_res.latency_ms)),
        MethodColumn("RRF (BM25+Dense)", tuple(rrf_res.hits), float(rrf_res.latency_ms)),
    ]

    if not include_rerank:
        return columns

    holder = reranker_holder or LazyRerankerHolder()
    try:
        reranker = holder.get_or_load(console)
        chunks = list(_chunks_by_id(retriever).values())
        dense_rr = RerankedRetriever(
            retriever.dense_retriever,
            reranker,
            chunks,
            candidate_depth=RERANKER_CANDIDATE_DEPTH,
        )
        hybrid_rr = RerankedRetriever(
            retriever,
            reranker,
            chunks,
            candidate_depth=RERANKER_CANDIDATE_DEPTH,
        )
        d_rr_res = dense_rr.query(query, top_k=top_k)
        h_rr_res = hybrid_rr.query(query, top_k=top_k)
        columns.append(
            MethodColumn("Dense+rerank", tuple(d_rr_res.hits), float(d_rr_res.latency_ms))
        )
        columns.append(
            MethodColumn("Hybrid+rerank", tuple(h_rr_res.hits), float(h_rr_res.latency_ms))
        )
    except (FileNotFoundError, RuntimeError, ValueError, OSError) as exc:
        console.print(
            f"[yellow]Không bật được 2 cột rerank ({exc}); giữ nguyên bảng so sánh 3 cột.[/yellow]"
        )
    finally:
        holder.release_vram()

    return columns


def render_comparison_table(
    columns: list[MethodColumn],
    chunks_map: dict[str, Any],
    *,
    top_k: int = 5,
    sample: SampleQuestion | None = None,
) -> Table:
    """Dựng bảng Rich đặt cạnh nhau Top-k các phương pháp, đánh dấu trùng lặp và nguồn tham chiếu."""
    chunk_freq = Counter(hit.chunk_id for col in columns for hit in col.hits)
    ref_loc = sample.reference_location if sample is not None else None

    table = Table(title=f"So sánh Top-{top_k} giữa các phương pháp truy xuất", show_lines=True, expand=False)
    table.add_column("#", justify="right", width=3, style="bold cyan")
    col_max = 28 if len(columns) <= 3 else 18
    for col in columns:
        table.add_column(f"{col.label}\n({col.latency_ms:.1f} ms)", max_width=col_max, overflow="ellipsis")

    for rank_idx in range(top_k):
        row_cells = [str(rank_idx + 1)]
        for col in columns:
            if rank_idx >= len(col.hits):
                row_cells.append("-")
                continue
            hit = col.hits[rank_idx]
            pg = (
                f"tr.{hit.pdf_page_start}"
                if hit.pdf_page_start == hit.pdf_page_end
                else f"tr.{hit.pdf_page_start}–{hit.pdf_page_end}"
            )
            short_id = short_chunk_id(hit.chunk_id)
            sec = hit.section_path or "-"
            chunk_obj = chunks_map.get(hit.chunk_id)
            is_ref = bool(ref_loc and chunk_obj is not None and ref_loc.matches_chunk(chunk_obj))
            overlap = chunk_freq[hit.chunk_id]

            tags: list[str] = []
            if is_ref:
                tags.append("[bold green]✓ nguồn tham chiếu[/bold green]")
            if overlap >= 2:
                tags.append(f"[cyan]trùng {overlap}/{len(columns)}[/cyan]")
            tag_line = (" | ".join(tags) + "\n") if tags else ""
            id_styled = f"[bold green]{short_id}[/bold green]" if is_ref else f"[bold]{short_id}[/bold]"
            cell = f"{id_styled}\n{sec} ({pg})\nđiểm={hit.score:.4f}"
            if tag_line:
                cell = f"{tag_line}{cell}"
            row_cells.append(cell)
        table.add_row(*row_cells)
    return table


def run_compare_mode(
    retriever: Any,
    query: str,
    *,
    console: Console,
    top_k: int = 5,
    include_rerank: bool = False,
    no_pause: bool = False,
    sample: SampleQuestion | None = None,
    reranker_holder: LazyRerankerHolder | None = None,
) -> list[MethodColumn]:
    """Hiển thị bảng so sánh 3 cột và cho phép bật thêm 2 cột rerank theo yêu cầu."""
    holder = reranker_holder or LazyRerankerHolder()
    chunks_map = _chunks_by_id(retriever)

    console.print(Panel(f"[bold]{query}[/bold]", title="Mục 3 — So sánh phương pháp truy xuất", border_style="blue", expand=True))
    if sample is not None:
        console.print(
            f"[dim]Câu mẫu [{sample.id}] ({sample.group_label}) | "
            f"Nguồn tham chiếu: {sample.location_summary} | "
            "Nhãn tham chiếu nháp, không phải chấm của người.[/dim]"
        )

    columns = run_comparison(
        retriever,
        query,
        console=console,
        top_k=top_k,
        include_rerank=include_rerank,
        reranker_holder=holder,
    )
    console.print(render_comparison_table(columns, chunks_map, top_k=top_k, sample=sample))

    if not include_rerank and not no_pause and holder.is_available_on_disk():
        try:
            cmd = console.input(
                "[dim]Nhấn [bold]r[/bold] để bật thêm 2 cột rerank (Dense+rerank, Hybrid+rerank — nạp lazy), "
                "hoặc nhấn Enter để quay lại:[/dim] "
            ).strip().lower()
        except (EOFError, KeyboardInterrupt):
            return columns
        if cmd == "r":
            columns = run_comparison(
                retriever,
                query,
                console=console,
                top_k=top_k,
                include_rerank=True,
                reranker_holder=holder,
            )
            console.print(render_comparison_table(columns, chunks_map, top_k=top_k, sample=sample))
    return columns
