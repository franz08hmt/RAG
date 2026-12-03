"""Mục 2 — Giải thích từng giai đoạn (B1→B8) của pipeline RAG trên cùng một câu hỏi.

Chạy đúng pipeline hybrid RRF + Qwen3:4B như Mục 1 nhưng in dữ liệu trung gian từng bước,
khẳng định bảng tính RRF tay khớp tuyệt đối với retriever thật và chỉ gọi LLM một lần.
"""
from __future__ import annotations

import json
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from rag_hcmute.console_app import (
    FUSION_BRANCH_DEPTH,
    _chunks_by_id,
    _move_retrieval_models,
)
from rag_hcmute.demo.corpus_view import (
    DEFAULT_MANIFEST_PATH,
    DEFAULT_PAGES_DIR,
    detect_dieu_metadata_warning,
    load_g0_documents,
    load_qwen3_token_counter,
    short_chunk_id,
)
from rag_hcmute.demo.health import DEFAULT_RAW_PDF_DIR
from rag_hcmute.demo.qa_mode import (
    DEFAULT_CONTEXT_WINDOW,
    DEFAULT_PROMPT_VARIANT,
    QATurnResult,
    _safe_move_to_cuda,
    log_qa_turn,
    offer_open_pdf_page,
)
from rag_hcmute.demo.question_bank import SampleQuestion
from rag_hcmute.demo.session_log import SessionLogger
from rag_hcmute.generation.ollama import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    GroundedAnswerTrace,
    build_grounded_request,
    generate_grounded_answer_with_trace,
    sources_from_hits,
)
from rag_hcmute.ingestion.chunk import DEFAULT_CHUNK_TOKENS, DEFAULT_OVERLAP_TOKENS
from rag_hcmute.privacy import mask_contacts
from rag_hcmute.retrieval.bm25_index import bm25_tokenize
from rag_hcmute.retrieval.common import RetrievalHit


@dataclass(frozen=True)
class RRFRow:
    final_rank: int
    chunk_id: str
    document_title: str
    section_path: str | None
    pdf_page_start: int
    pdf_page_end: int
    bm25_rank: int | None
    dense_rank: int | None
    bm25_contrib: float
    dense_contrib: float
    total_rrf: float


@dataclass(frozen=True)
class ExplainTraceResult:
    query: str
    bm25_tokens: tuple[str, ...]
    bm25_token_idfs: tuple[tuple[str, float | None], ...]
    bm25_top: tuple[RetrievalHit, ...]
    bm25_ms: float
    dense_top: tuple[RetrievalHit, ...]
    dense_ms: float
    dense_dim: int
    rrf_rows: tuple[RRFRow, ...]
    fused_hits: tuple[RetrievalHit, ...]
    rrf_ms: float
    llm_trace: GroundedAnswerTrace | None
    llm_error: str | None


def compute_rrf_breakdown(
    lexical_hits: list[RetrievalHit],
    dense_hits: list[RetrievalHit],
    fused_hits: list[RetrievalHit],
    *,
    rank_constant: int = 60,
) -> list[RRFRow]:
    """Tính bảng đóng góp RRF cho từng ứng viên Top-k và assert khớp điểm retriever thật."""
    lex_rank = {hit.chunk_id: hit.rank for hit in lexical_hits}
    den_rank = {hit.chunk_id: hit.rank for hit in dense_hits}

    rows: list[RRFRow] = []
    for hit in fused_hits:
        r1 = lex_rank.get(hit.chunk_id)
        r2 = den_rank.get(hit.chunk_id)
        c1 = (1.0 / (rank_constant + r1)) if r1 is not None else 0.0
        c2 = (1.0 / (rank_constant + r2)) if r2 is not None else 0.0
        total = c1 + c2
        assert abs(total - hit.score) < 1e-12, (
            f"Điểm RRF tính tay ({total}) lệch retriever ({hit.score}) ở {hit.chunk_id}"
        )
        rows.append(
            RRFRow(
                final_rank=hit.rank,
                chunk_id=hit.chunk_id,
                document_title=hit.document_title,
                section_path=hit.section_path,
                pdf_page_start=hit.pdf_page_start,
                pdf_page_end=hit.pdf_page_end,
                bm25_rank=r1,
                dense_rank=r2,
                bm25_contrib=c1,
                dense_contrib=c2,
                total_rrf=total,
            )
        )
    return rows


def _pause_step(console: Console, *, no_pause: bool, continuous: bool) -> bool:
    """Dừng chờ Enter giữa các bước; trả True nếu người dùng chọn chạy liền (c)."""
    if no_pause or continuous:
        return continuous
    try:
        raw = console.input(
            "[dim]Nhấn Enter để sang bước tiếp theo (gõ 'c' để chạy liền các bước còn lại)...[/dim] "
        ).strip().lower()
        return raw == "c"
    except EOFError:
        return True


def _step_header(console: Console, title: str, explanation: str) -> None:
    console.print(Panel(f"[bold cyan]{title}[/bold cyan]\n[dim]{explanation}[/dim]", border_style="cyan", expand=True))


def run_explain_mode(
    retriever: Any,
    query: str,
    *,
    console: Console,
    top_k: int = 5,
    use_llm: bool = True,
    no_pause: bool = False,
    sample: SampleQuestion | None = None,
    generator_model: str = DEFAULT_MODEL,
    prompt_variant: str = DEFAULT_PROMPT_VARIANT,
    context_window: int = DEFAULT_CONTEXT_WINDOW,
    ollama_url: str = DEFAULT_BASE_URL,
    raw_pdf_dir: Path = DEFAULT_RAW_PDF_DIR,
    manifest_path: Path = DEFAULT_MANIFEST_PATH,
    pages_dir: Path = DEFAULT_PAGES_DIR,
    logger: SessionLogger | None = None,
) -> ExplainTraceResult:
    """Chạy đầy đủ B1→B8 cho một câu hỏi, dùng lại đúng Top-k của B4 cho B5→B8."""
    continuous = False
    chunks_map = _chunks_by_id(retriever)
    all_chunks = list(chunks_map.values())
    rank_constant = getattr(retriever, "rank_constant", 60)
    branch_k = max(top_k, getattr(retriever, "candidate_k", FUSION_BRANCH_DEPTH))

    console.print(Panel(f"[bold]{query}[/bold]", title="Mục 2 — Giải thích từng giai đoạn (B1→B8)", border_style="blue", expand=True))
    if sample is not None:
        console.print(
            f"[dim]Câu mẫu [{sample.id}] ({sample.group_label}) | "
            f"Nguồn tham chiếu: {sample.location_summary} | {sample.draft_note}[/dim]"
        )

    # ================= B1. DỮ LIỆU =================
    _step_header(
        console,
        "B1. Dữ liệu — Document và cách tạo Chunk G0",
        "Đọc 3 văn bản học vụ gốc thành các đối tượng Document có mã băm SHA-256, "
        f"sau đó chia thành chunk theo cấu trúc Điều với cửa sổ {DEFAULT_CHUNK_TOKENS}/{DEFAULT_OVERLAP_TOKENS} đơn vị khoảng trắng.",
    )
    docs = load_g0_documents(manifest_path=manifest_path, pages_dir=pages_dir)
    chunks_per_doc = Counter(c.document_id for c in all_chunks)
    methods_count = Counter(c.chunk_method for c in all_chunks)
    doc_table = Table(title=f"Kho văn bản G0 ({len(all_chunks)} chunk)", expand=False)
    doc_table.add_column("Document ID", style="bold", max_width=23, overflow="ellipsis")
    doc_table.add_column("Tiêu đề / Số hiệu", max_width=32, overflow="ellipsis")
    doc_table.add_column("Trang", justify="right", width=5)
    doc_table.add_column("Chunk", justify="right", width=5)
    doc_table.add_column("Trích xuất", width=10)
    doc_table.add_column("SHA-256", width=13)
    for doc in docs:
        title_num = f"{doc.title} ({doc.number})" if doc.number else doc.title
        doc_table.add_row(
            doc.document_id,
            title_num,
            str(doc.page_count),
            str(chunks_per_doc.get(doc.document_id, 0)),
            doc.extraction_method,
            doc.sha256[:12] + "…",
        )
    console.print(doc_table)
    method_summary = ", ".join(f"{k}: {v}" for k, v in sorted(methods_count.items()))
    console.print(f"[dim]Phân bố phương pháp chunk G0: {method_summary}[/dim]")
    continuous = _pause_step(console, no_pause=no_pause, continuous=continuous)

    # ================= B2. BM25 =================
    _step_header(
        console,
        "B2. Truy xuất từ khóa — BM25Okapi",
        "Tách câu hỏi thành token chữ thường và chấm điểm theo tần suất xuất hiện (TF) và độ hiếm trên toàn kho (IDF) để tìm khớp từ khóa chính xác.",
    )
    lexical_retriever = retriever.lexical_retriever
    query_tokens = bm25_tokenize(query)
    idf_map = getattr(lexical_retriever._bm25, "idf", {})
    token_idfs = [(tok, idf_map.get(tok)) for tok in dict.fromkeys(query_tokens)]
    lex_branch = lexical_retriever.query(query, top_k=branch_k)
    bm25_top = lex_branch.hits[:top_k]

    idf_parts = [
        f"{tok} ({val:.2f})" if val is not None else f"{tok} (OOV)"
        for tok, val in token_idfs
    ]
    console.print(f"[bold]Token hóa ({len(query_tokens)} token):[/bold] {', '.join(query_tokens)}")
    console.print(f"[bold]IDF từng token duy nhất:[/bold] {', '.join(idf_parts)}")

    bm25_table = Table(title=f"Top-{top_k} BM25Okapi ({lex_branch.latency_ms:.2f} ms)", expand=False)
    bm25_table.add_column("#", justify="right", width=3, style="bold cyan")
    bm25_table.add_column("Chunk ID", max_width=22, overflow="ellipsis")
    bm25_table.add_column("Chương / Điều", max_width=26, overflow="ellipsis")
    bm25_table.add_column("Trang", justify="center", width=7)
    bm25_table.add_column("Điểm BM25", justify="right", width=10)
    for hit in bm25_top:
        pg = f"{hit.pdf_page_start}" if hit.pdf_page_start == hit.pdf_page_end else f"{hit.pdf_page_start}–{hit.pdf_page_end}"
        bm25_table.add_row(str(hit.rank), short_chunk_id(hit.chunk_id), hit.section_path or "-", pg, f"{hit.score:.4f}")
    console.print(bm25_table)
    continuous = _pause_step(console, no_pause=no_pause, continuous=continuous)

    # ================= B3. DENSE =================
    _step_header(
        console,
        "B3. Truy xuất ngữ nghĩa — Dense BGE-M3 + FAISS",
        "Nhúng câu hỏi thành vector 1024 chiều chuẩn hóa L2 để tính tương đồng cosine qua tích vô hướng (FAISS IndexFlatIP), giúp bắt được câu diễn đạt khác từ vựng nguồn.",
    )
    if use_llm:
        _safe_move_to_cuda(retriever, console)
    dense_retriever = retriever.dense_retriever
    dense_branch = dense_retriever.query(query, top_k=branch_k)
    dense_top = dense_branch.hits[:top_k]
    dense_dim = getattr(dense_retriever, "_dim", 1024)
    dense_device = getattr(getattr(dense_retriever, "_model", None), "device", "unknown")
    console.print(
        f"[bold]Model:[/bold] BAAI/bge-m3 (local) | [bold]Số chiều:[/bold] {dense_dim} | "
        f"[bold]Chuẩn hóa:[/bold] L2 (cosine = inner product) | [bold]Thiết bị:[/bold] {dense_device} | "
        f"[bold]Thời gian nhúng + tìm:[/bold] {dense_branch.latency_ms:.2f} ms"
    )
    dense_table = Table(
        title=f"Top-{top_k} kết quả Dense BGE-M3 (xếp theo cosine giảm dần)",
        expand=False,
    )
    dense_table.add_column("#", justify="right", width=3, style="bold cyan")
    dense_table.add_column("Chunk ID", max_width=22, overflow="ellipsis")
    dense_table.add_column("Chương / Điều", max_width=26, overflow="ellipsis")
    dense_table.add_column("Trang", justify="center", width=7)
    dense_table.add_column("Cosine", justify="right", width=10)
    for hit in dense_top:
        pg = f"{hit.pdf_page_start}" if hit.pdf_page_start == hit.pdf_page_end else f"{hit.pdf_page_start}–{hit.pdf_page_end}"
        dense_table.add_row(str(hit.rank), short_chunk_id(hit.chunk_id), hit.section_path or "-", pg, f"{hit.score:.4f}")
    console.print(dense_table)
    if sample is not None and sample.reference_location is not None:
        for hit in dense_top:
            chunk_obj = chunks_map.get(hit.chunk_id)
            if chunk_obj is not None and sample.reference_location.matches_chunk(chunk_obj):
                console.print(
                    f"[green]Dense xếp chunk nguồn tham chiếu ({short_chunk_id(hit.chunk_id)}) "
                    f"hạng {hit.rank} (cosine {hit.score:.4f}).[/green]"
                )
                break
    continuous = _pause_step(console, no_pause=no_pause, continuous=continuous)

    # ================= B4. RRF =================
    _step_header(
        console,
        f"B4. Hợp nhất thứ hạng — Reciprocal Rank Fusion (k={rank_constant}, {branch_k}/nhánh)",
        "RRF gộp hạng của BM25 và Dense bằng công thức 1/(k+r1) + 1/(k+r2) mà không trộn trực tiếp hai thang điểm khác bản chất; ứng viên ngoài Top-50 của nhánh nào có đóng góp 0.",
    )
    fused_result = retriever.query(query, top_k=top_k)
    rrf_rows = compute_rrf_breakdown(
        lex_branch.hits,
        dense_branch.hits,
        fused_result.hits,
        rank_constant=rank_constant,
    )
    rrf_table = Table(title=f"Bảng tính RRF Top-{top_k} (đã assert khớp retriever thật ✓)", expand=False)
    rrf_table.add_column("#", justify="right", width=2, style="bold cyan")
    rrf_table.add_column("Chunk ID", max_width=19, overflow="ellipsis")
    rrf_table.add_column("Điều / Trang", max_width=22, overflow="ellipsis")
    rrf_table.add_column("BM25", justify="center", width=5)
    rrf_table.add_column("Dense", justify="center", width=5)
    rrf_table.add_column("1/(60+r1)", justify="right", width=9)
    rrf_table.add_column("1/(60+r2)", justify="right", width=9)
    rrf_table.add_column("Tổng RRF", justify="right", width=9, style="bold green")

    warnings_found: list[str] = []
    for row in rrf_rows:
        pg = f"tr.{row.pdf_page_start}" if row.pdf_page_start == row.pdf_page_end else f"tr.{row.pdf_page_start}–{row.pdf_page_end}"
        sec_pg = f"{row.section_path or '-'} ({pg})"
        rrf_table.add_row(
            str(row.final_rank),
            short_chunk_id(row.chunk_id),
            sec_pg,
            f"#{row.bm25_rank}" if row.bm25_rank is not None else "-",
            f"#{row.dense_rank}" if row.dense_rank is not None else "-",
            f"{row.bm25_contrib:.5f}",
            f"{row.dense_contrib:.5f}",
            f"{row.total_rrf:.5f}",
        )
        chunk_obj = chunks_map.get(row.chunk_id)
        if chunk_obj is not None:
            warn = detect_dieu_metadata_warning(chunk_obj)
            if warn:
                warnings_found.append(warn)
    console.print(rrf_table)
    for warn in warnings_found:
        console.print(f"[bold yellow]⚠ {warn}[/bold yellow]")
    continuous = _pause_step(console, no_pause=no_pause, continuous=continuous)

    # ================= B5. ĐÓNG GÓI NGỮ CẢNH =================
    _step_header(
        console,
        "B5. Đóng gói ngữ cảnh — Nhãn S1..S5 và ngân sách token",
        "Gán nhãn [S1]..[S5] cho từng đoạn nguồn từ B4 và đo tổng số token để kiểm soát ngân sách trước giới hạn context 8.192 của Qwen3:4B.",
    )
    sources = sources_from_hits(fused_result.hits, chunks_map)
    counter = load_qwen3_token_counter()
    pkg_table = Table(
        title=f"Ngữ cảnh đóng gói ({'tokenizer Qwen3 local' if counter.is_exact else 'ước lượng từ khoảng trắng'})",
        expand=False,
    )
    pkg_table.add_column("Nhãn", style="bold cyan", width=4)
    pkg_table.add_column("Chunk ID", max_width=20, overflow="ellipsis")
    pkg_table.add_column("Vị trí nguồn", max_width=52, overflow="ellipsis")
    pkg_table.add_column("Token", justify="right", width=7)
    total_src_tokens = 0
    for src in sources:
        tok_count = counter.count_fn(src.text)
        total_src_tokens += tok_count
        pkg_table.add_row(src.source_id, short_chunk_id(src.chunk_id), src.location_label, str(tok_count))
    console.print(pkg_table)

    req_bundle = build_grounded_request(
        query,
        sources,
        model=generator_model,
        context_window=context_window,
        keep_alive=0,
        prompt_variant=prompt_variant,
    )
    prompt_total_tokens = counter.count_fn(req_bundle.system_prompt) + counter.count_fn(req_bundle.user_prompt)
    pct = (prompt_total_tokens / context_window) * 100
    tok_note = "chính xác theo tokenizer Qwen3 local" if counter.is_exact else "ước lượng (không có tokenizer local)"
    console.print(
        f"[bold]Tổng token nguồn:[/bold] {total_src_tokens} | "
        f"[bold]Tổng prompt (system+user):[/bold] {prompt_total_tokens} / {context_window:,} ({pct:.1f}%) ({tok_note})"
    )
    continuous = _pause_step(console, no_pause=no_pause, continuous=continuous)

    # ================= B6. PROMPT & JSON SCHEMA =================
    _step_header(
        console,
        f"B6. Prompt và JSON Schema hai nhánh ({prompt_variant})",
        "Prompt ràng buộc model chỉ bám <source_text>, chống prompt injection và buộc chọn đúng một trong hai nhánh: từ chối (citation_ids=[]) hoặc trả lời (≥1 citation hợp lệ).",
    )
    console.print(Panel(escape(req_bundle.system_prompt), title="System Prompt", border_style="dim", expand=True))
    short_user = mask_contacts(req_bundle.user_prompt[:450] + ("…" if len(req_bundle.user_prompt) > 450 else ""))
    console.print(Panel(escape(short_user), title="User Prompt (rút gọn, đã che PII)", border_style="dim", expand=True))
    schema_pretty = json.dumps(req_bundle.output_format, indent=2, ensure_ascii=False)
    console.print(Panel(escape(schema_pretty), title="JSON Schema hai nhánh (oneOf)", border_style="magenta", expand=True))
    if not no_pause and not continuous:
        try:
            view_full = console.input("[dim]Gõ 'f' để xem đầy đủ User Prompt (đã che PII), hoặc Enter để tiếp tục...[/dim] ").strip().lower()
            if view_full == "f":
                console.print(Panel(escape(mask_contacts(req_bundle.user_prompt)), title="User Prompt đầy đủ (đã che PII)", border_style="dim", expand=True))
                continuous = _pause_step(console, no_pause=no_pause, continuous=continuous)
            elif view_full == "c":
                continuous = True
        except EOFError:
            continuous = True

    # ================= B7. ĐẦU RA LLM & KIỂM TRA =================
    _step_header(
        console,
        f"B7. Đầu ra thô của LLM ({generator_model}) và kiểm tra cấu trúc",
        "Chuyển BGE-M3 sang CPU để giải phóng VRAM cho Ollama (keep_alive=0), nhận JSON thô rồi kiểm tra tính hợp lệ của JSON, schema và mã trích dẫn.",
    )
    llm_trace: GroundedAnswerTrace | None = None
    llm_error: str | None = None
    if not use_llm:
        console.print("[cyan]Đang ở chế độ chỉ truy xuất (--no-llm hoặc thiếu Ollama); bỏ qua gọi LLM.[/cyan]")
    else:
        _move_retrieval_models(retriever, "cpu")
        try:
            with console.status(f"[cyan]Đang gọi {generator_model} cục bộ (1 lần duy nhất)...[/cyan]"):
                llm_trace = generate_grounded_answer_with_trace(
                    query,
                    sources,
                    model=generator_model,
                    base_url=ollama_url,
                    keep_alive=0,
                    prompt_variant=prompt_variant,
                    context_window=context_window,
                )
        except (RuntimeError, ValueError) as exc:
            llm_error = str(exc)
            console.print(f"[red]Lỗi kỹ thuật khi gọi Ollama: {llm_error}[/red]")

    if llm_trace is not None:
        console.print(
            Panel(
                escape(mask_contacts(llm_trace.raw_content)) or "(rỗng)",
                title=f"JSON thô từ {generator_model} ({llm_trace.result.latency_ms:.0f} ms)",
                border_style="yellow",
                expand=True,
            )
        )
        check_table = Table(title="Kết quả kiểm tra cấu trúc đầu ra", expand=False)
        check_table.add_column("Kiểm tra", style="bold", max_width=30, overflow="ellipsis")
        check_table.add_column("Kết quả", justify="center", max_width=36, overflow="ellipsis")
        check_table.add_row("JSON hợp lệ", "[green]✓[/green]" if llm_trace.json_valid else "[red]✗[/red]")
        check_table.add_row("Đúng JSON Schema", "[green]✓[/green]" if llm_trace.schema_valid else "[red]✗[/red]")
        check_table.add_row("Citation ID hợp lệ", "[green]✓[/green]" if llm_trace.citations_valid else "[red]✗[/red]")
        check_table.add_row("Trạng thái cuối", llm_trace.result.status)
        console.print(check_table)
    continuous = _pause_step(console, no_pause=no_pause, continuous=continuous)

    # ================= B8. KẾT QUẢ CUỐI =================
    _step_header(
        console,
        "B8. Kết quả cuối và kiểm chứng nguồn",
        "Hiển thị câu trả lời, danh sách trích dẫn kèm trang PDF để người dùng mở tài liệu gốc đối chiếu trực tiếp.",
    )
    if llm_trace is not None:
        res = llm_trace.result
        border = "green"
        if res.status.startswith(("invalid_", "inconsistent_")):
            border = "red"
        elif res.abstained:
            border = "yellow"
        console.print(Panel(mask_contacts(res.answer), title=f"Câu trả lời ({res.model})", border_style=border, expand=True))
        if res.citations:
            console.print("[bold]Trích dẫn:[/bold]")
            for s in res.citations:
                console.print(f"  [bold cyan][{s.source_id}][/bold cyan] {s.location_label}")
        console.print(
            "[dim]Lưu ý: cú pháp và phạm vi citation đã được kiểm tra; mức độ hỗ trợ ngữ nghĩa chưa được xác nhận. "
            "Hãy kiểm chứng trực tiếp bằng trang PDF nguồn.[/dim]"
        )
    elif llm_error:
        console.print(f"[red]Không có câu trả lời do lỗi LLM ({llm_error}).[/red]")
    else:
        console.print("[cyan]Chế độ chỉ truy xuất: đối chiếu trực tiếp Top-5 ở B4 với trang PDF nguồn.[/cyan]")

    # Log phiên
    turn_for_log = QATurnResult(
        query=query,
        hits=tuple(fused_result.hits),
        retrieval_ms=float(fused_result.latency_ms),
        generated=llm_trace.result if llm_trace is not None else None,
        error_message=llm_error,
        status=llm_trace.result.status if llm_trace is not None else ("generation_error" if llm_error else "retrieval_only"),
    )
    log_qa_turn(
        logger,
        turn_for_log,
        mode="explain",
        generator_model=generator_model,
        prompt_variant=prompt_variant,
        context_window=context_window,
    )

    if not no_pause:
        offer_open_pdf_page(console, tuple(fused_result.hits), raw_dir=raw_pdf_dir)

    return ExplainTraceResult(
        query=query,
        bm25_tokens=tuple(query_tokens),
        bm25_token_idfs=tuple(token_idfs),
        bm25_top=tuple(bm25_top),
        bm25_ms=float(lex_branch.latency_ms),
        dense_top=tuple(dense_top),
        dense_ms=float(dense_branch.latency_ms),
        dense_dim=dense_dim,
        rrf_rows=tuple(rrf_rows),
        fused_hits=tuple(fused_result.hits),
        rrf_ms=float(fused_result.latency_ms),
        llm_trace=llm_trace,
        llm_error=llm_error,
    )
