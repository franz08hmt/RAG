"""Điểm điều phối chính của ứng dụng console demo vấn đáp RAG HCMUTE.

Khởi động với kiểm tra sức khỏe, nạp retriever một lần (offline-first), warm-up một câu ẩn,
hiển thị header cố định + menu Rich 0–5 và hỗ trợ chạy không tương tác qua tham số dòng lệnh.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from rag_hcmute.console_app import (
    DEFAULT_CHUNKS_PATH,
    FUSION_BRANCH_DEPTH,
    _configure_console_encoding,
    _corpus_chunk_count,
    create_retriever,
)
from rag_hcmute.demo.compare_mode import LazyRerankerHolder, run_compare_mode
from rag_hcmute.demo.explain_mode import run_explain_mode
from rag_hcmute.demo.health import (
    DEFAULT_BGE_M3_PATH,
    DEFAULT_DENSE_CACHE_DIR,
    DEFAULT_RAW_PDF_DIR,
    DEFAULT_RERANKER_PATH,
    HealthReport,
    render_health_table,
    run_health_checks,
)
from rag_hcmute.demo.inspector_mode import inspect_chunk_once, run_inspector_mode
from rag_hcmute.demo.qa_mode import (
    DEFAULT_CONTEXT_WINDOW,
    DEFAULT_PROMPT_VARIANT,
    execute_qa_turn,
    log_qa_turn,
    offer_open_pdf_page,
    render_qa_result,
)
from rag_hcmute.demo.question_bank import (
    DEFAULT_SAMPLE_QUESTIONS_PATH,
    SampleQuestion,
    load_sample_questions,
    prompt_select_question,
)
from rag_hcmute.demo.session_log import DEFAULT_LOG_ROOT, SessionLogger
from rag_hcmute.generation.ollama import DEFAULT_BASE_URL, DEFAULT_MODEL
from rag_hcmute.retrieval.common import RetrievalHit

WARMUP_QUERY = "Học kỳ phụ là gì?"


@dataclass
class DemoConfig:
    chunks_path: Path = DEFAULT_CHUNKS_PATH
    dense_model_path: Path = DEFAULT_BGE_M3_PATH
    dense_cache_dir: Path | None = DEFAULT_DENSE_CACHE_DIR
    raw_pdf_dir: Path = DEFAULT_RAW_PDF_DIR
    sample_questions_path: Path = DEFAULT_SAMPLE_QUESTIONS_PATH
    log_root: Path | None = DEFAULT_LOG_ROOT
    top_k: int = 5
    generator_model: str = DEFAULT_MODEL
    prompt_variant: str = DEFAULT_PROMPT_VARIANT
    context_window: int = DEFAULT_CONTEXT_WINDOW
    ollama_url: str = DEFAULT_BASE_URL
    no_llm: bool = False
    no_pause: bool = False
    no_clear: bool = False
    skip_warmup: bool = False


@dataclass
class DemoSessionState:
    config: DemoConfig
    health: HealthReport
    retriever: Any
    sample_questions: list[SampleQuestion]
    logger: SessionLogger | None
    ollama_enabled: bool
    startup_seconds: float
    reranker_holder: LazyRerankerHolder = field(default_factory=lambda: LazyRerankerHolder(DEFAULT_RERANKER_PATH))
    last_hits: tuple[RetrievalHit, ...] = field(default_factory=tuple)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m rag_hcmute.demo",
        description="Ứng dụng console demo vấn đáp — Tìm hiểu Retrieval Augmented Generation (RAG).",
    )
    parser.add_argument("--chunks", type=Path, default=DEFAULT_CHUNKS_PATH)
    parser.add_argument("--dense-model", type=Path, default=DEFAULT_BGE_M3_PATH)
    parser.add_argument("--dense-cache", type=Path, default=DEFAULT_DENSE_CACHE_DIR)
    parser.add_argument("--no-dense-cache", action="store_true")
    parser.add_argument("--raw-pdf-dir", type=Path, default=DEFAULT_RAW_PDF_DIR)
    parser.add_argument("--questions-file", type=Path, default=DEFAULT_SAMPLE_QUESTIONS_PATH)
    parser.add_argument("--log-dir", type=Path, default=DEFAULT_LOG_ROOT)
    parser.add_argument("--no-log", action="store_true")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--generator-model", default=DEFAULT_MODEL)
    parser.add_argument("--ollama-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--no-llm", action="store_true", help="Chạy ở chế độ chỉ truy xuất (không gọi Ollama).")
    parser.add_argument("--no-pause", action="store_true", help="Không dừng chờ Enter giữa các bước.")
    parser.add_argument("--no-clear", action="store_true", help="Không xóa màn hình sau warm-up.")
    parser.add_argument("--skip-warmup", action="store_true", help="Bỏ qua câu warm-up lúc khởi động.")
    parser.add_argument(
        "--mode",
        choices=("menu", "qa", "explain", "compare", "inspect", "health"),
        default="menu",
        help="Chế độ chạy; mặc định mở menu tương tác.",
    )
    parser.add_argument("--question", help="Chạy một câu hỏi không tương tác rồi thoát (dùng với --mode qa|explain|compare).")
    parser.add_argument("--chunk-id", help="Mã chunk cần tra cứu khi dùng --mode inspect không tương tác.")
    parser.add_argument("--with-rerank", action="store_true", help="Bật thêm 2 cột rerank khi chạy --mode compare.")
    return parser


def _clear_screen() -> None:
    os.system("cls" if os.name == "nt" else "clear")


def render_header(state: DemoSessionState) -> Panel:
    """Dựng header cố định hiển thị đề tài, cấu hình, số chunk, commit git và trạng thái Ollama."""
    ollama_status = (
        f"[green]Sẵn sàng ({state.config.generator_model})[/green]"
        if state.ollama_enabled
        else "[yellow]CHẾ ĐỘ CHỈ TRUY XUẤT (Ollama chưa sẵn sàng / đã tắt)[/yellow]"
    )
    chunk_count = _corpus_chunk_count(state.retriever)
    body = (
        "[bold white]Tìm hiểu Retrieval Augmented Generation (RAG)[/bold white] — Kho học vụ HCMUTE\n"
        f"Cấu hình: BM25 + BGE-M3, RRF k=60 ({FUSION_BRANCH_DEPTH} ứng viên/nhánh, không reranker) | "
        f"Qwen3:4B + {state.config.prompt_variant}, ctx {state.config.context_window:,}\n"
        f"Dữ liệu: [bold]{chunk_count}[/bold] chunk (snapshot G0) | "
        f"Git: [cyan]{state.health.git_short_sha}[/cyan] | Ollama: {ollama_status}"
    )
    return Panel(body, border_style="blue", expand=True)


def render_main_menu() -> Table:
    """Dựng bảng menu chính 0–5 bằng Rich."""
    menu = Table(title="Menu chính", show_header=False, box=None, padding=(0, 2))
    menu.add_column("Chọn", style="bold cyan", width=4)
    menu.add_column("Chức năng")
    menu.add_row("1.", "Hỏi đáp")
    menu.add_row("2.", "Giải thích từng giai đoạn (pipeline trace)")
    menu.add_row("3.", "So sánh phương pháp truy xuất")
    menu.add_row("4.", "Xem Document và Chunk")
    menu.add_row("5.", "Kiểm tra hệ thống / cấu hình")
    menu.add_row("0.", "Thoát")
    return menu


def _render_system_info(console: Console, state: DemoSessionState) -> None:
    """Hiển thị mục 5: bảng sức khỏe hệ thống và tóm tắt cấu hình đang dùng."""
    fresh_health = run_health_checks(
        chunks_path=state.config.chunks_path,
        dense_model_path=state.config.dense_model_path,
        dense_cache_dir=state.config.dense_cache_dir or DEFAULT_DENSE_CACHE_DIR,
        raw_pdf_dir=state.config.raw_pdf_dir,
        ollama_url=state.config.ollama_url,
        generator_model=state.config.generator_model,
        skip_ollama_check=state.config.no_llm,
    )
    state.health = fresh_health
    state.ollama_enabled = fresh_health.ollama_available and not state.config.no_llm
    console.print(render_health_table(fresh_health))

    dense_metrics = getattr(state.retriever, "startup_metrics", {}).get("dense", {})
    cfg_table = Table(title="Cấu hình đang chạy", show_lines=False, expand=False)
    cfg_table.add_column("Tham số", style="bold", max_width=24, overflow="ellipsis")
    cfg_table.add_column("Giá trị", max_width=68, overflow="ellipsis")
    cfg_table.add_row("Snapshot chunks", f"{state.config.chunks_path} ({_corpus_chunk_count(state.retriever)} chunk)")
    cfg_table.add_row("Phương pháp truy xuất", f"Hybrid RRF (BM25 + BGE-M3, k=60, {FUSION_BRANCH_DEPTH}/nhánh, không reranker)")
    cfg_table.add_row("Cache dense", f"hit={dense_metrics.get('cache_hit')} | device={dense_metrics.get('device')}")
    cfg_table.add_row("Mô hình sinh", f"{state.config.generator_model} | prompt={state.config.prompt_variant} | num_ctx={state.config.context_window}")
    cfg_table.add_row("Thời gian khởi động", f"{state.startup_seconds:.2f} giây")
    cfg_table.add_row("Thư mục log phiên", str(state.logger.session_dir) if state.logger else "(tắt ghi log)")
    console.print(cfg_table)


def _load_retriever_with_fallback(config: DemoConfig, console: Console):
    """Nạp retriever hybrid một lần (offline); nếu lỗi VRAM khi nạp GPU thì thử lại trên CPU."""
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    try:
        return create_retriever(
            method="hybrid",
            chunks_path=config.chunks_path.resolve(),
            dense_model=config.dense_model_path,
            dense_cache=config.dense_cache_dir,
            progress=lambda msg: console.print(f"[dim]  {msg}[/dim]"),
        )
    except RuntimeError as exc:
        if "out of memory" in str(exc).lower() or "cuda" in str(exc).lower():
            console.print("[yellow]Thiếu VRAM khi nạp BGE-M3 trên GPU; thử nạp lại trên CPU...[/yellow]")
            os.environ["CUDA_VISIBLE_DEVICES"] = ""
            return create_retriever(
                method="hybrid",
                chunks_path=config.chunks_path.resolve(),
                dense_model=config.dense_model_path,
                dense_cache=config.dense_cache_dir,
                progress=lambda msg: console.print(f"[dim]  {msg}[/dim]"),
            )
        raise


def _run_silent_warmup(retriever: Any, config: DemoConfig, ollama_enabled: bool, console: Console) -> None:
    """Chạy ẩn một lượt hỏi ngắn để làm nóng index và Ollama trước khi vào menu."""
    quiet_console = Console(file=open(os.devnull, "w", encoding="utf-8"), force_terminal=False)
    try:
        execute_qa_turn(
            retriever,
            WARMUP_QUERY,
            console=quiet_console,
            top_k=1,
            use_llm=ollama_enabled,
            generator_model=config.generator_model,
            prompt_variant=config.prompt_variant,
            context_window=config.context_window,
            ollama_url=config.ollama_url,
        )
    except Exception as exc:
        console.print(f"[yellow]Cảnh báo: warm-up gặp sự cố ({exc}); tiếp tục vào menu.[/yellow]")
    finally:
        quiet_console.file.close()


def _handle_qa_interactive(console: Console, state: DemoSessionState) -> None:
    selected = prompt_select_question(console, state.sample_questions)
    if selected is None:
        return
    question, sample = selected
    with console.status("[cyan]Đang truy xuất và sinh câu trả lời...[/cyan]"):
        turn = execute_qa_turn(
            state.retriever,
            question,
            console=console,
            top_k=state.config.top_k,
            use_llm=state.ollama_enabled,
            generator_model=state.config.generator_model,
            prompt_variant=state.config.prompt_variant,
            context_window=state.config.context_window,
            ollama_url=state.config.ollama_url,
        )
    state.last_hits = turn.hits
    render_qa_result(console, turn, sample=sample)
    log_path = log_qa_turn(
        state.logger,
        turn,
        mode="qa",
        generator_model=state.config.generator_model,
        prompt_variant=state.config.prompt_variant,
        context_window=state.config.context_window,
    )
    if log_path is not None:
        console.print(f"[dim]Đã lưu log lượt hỏi: {log_path}[/dim]")
    if not state.config.no_pause:
        offer_open_pdf_page(console, turn.hits, raw_dir=state.config.raw_pdf_dir)


def _match_sample_question(
    question_text: str,
    samples: list[SampleQuestion],
) -> tuple[str, SampleQuestion | None]:
    """Khớp chuỗi đầu vào theo mã câu mẫu (vd. D02) hoặc nội dung câu mẫu nếu trùng."""
    stripped = question_text.strip()
    by_id = {s.id.upper(): s for s in samples}
    if stripped.upper() in by_id:
        sample = by_id[stripped.upper()]
        return sample.question, sample
    for sample in samples:
        if sample.question == stripped:
            return sample.question, sample
    return stripped, None


def _handle_explain_interactive(console: Console, state: DemoSessionState) -> None:
    selected = prompt_select_question(console, state.sample_questions)
    if selected is None:
        return
    question, sample = selected
    trace = run_explain_mode(
        state.retriever,
        question,
        console=console,
        top_k=state.config.top_k,
        use_llm=state.ollama_enabled,
        no_pause=state.config.no_pause,
        sample=sample,
        generator_model=state.config.generator_model,
        prompt_variant=state.config.prompt_variant,
        context_window=state.config.context_window,
        ollama_url=state.config.ollama_url,
        raw_pdf_dir=state.config.raw_pdf_dir,
        logger=state.logger,
    )
    state.last_hits = trace.fused_hits


def _handle_compare_interactive(console: Console, state: DemoSessionState) -> None:
    selected = prompt_select_question(console, state.sample_questions)
    if selected is None:
        return
    question, sample = selected
    columns = run_compare_mode(
        state.retriever,
        question,
        console=console,
        top_k=state.config.top_k,
        include_rerank=False,
        no_pause=state.config.no_pause,
        sample=sample,
        reranker_holder=state.reranker_holder,
    )
    if len(columns) >= 3:
        state.last_hits = columns[2].hits


def _run_interactive_menu(console: Console, state: DemoSessionState) -> int:
    while True:
        console.print()
        console.print(render_header(state))
        console.print(render_main_menu())
        try:
            choice = console.input("[bold cyan]Chọn mục (0–5)>[/bold cyan] ").strip()
        except KeyboardInterrupt:
            console.print("\n[yellow]Đã hủy thao tác; quay lại menu chính.[/yellow]")
            continue
        except EOFError:
            console.print("\nĐã kết thúc ứng dụng demo.")
            return 0

        if choice == "0":
            console.print("Đã thoát ứng dụng demo.")
            return 0
        try:
            if choice == "1":
                _handle_qa_interactive(console, state)
            elif choice == "2":
                _handle_explain_interactive(console, state)
            elif choice == "3":
                _handle_compare_interactive(console, state)
            elif choice == "4":
                run_inspector_mode(
                    state.retriever,
                    console=console,
                    last_hits=state.last_hits,
                    raw_pdf_dir=state.config.raw_pdf_dir,
                )
            elif choice == "5":
                _render_system_info(console, state)
            else:
                console.print("[yellow]Lựa chọn không hợp lệ. Vui lòng nhập số từ 0 đến 5.[/yellow]")
        except KeyboardInterrupt:
            console.print("\n[yellow]Đã dừng thao tác hiện tại; quay lại menu chính.[/yellow]")
            continue


def _ensure_loopback_no_proxy() -> None:
    """Đảm bảo gọi Ollama qua loopback không bị proxy hệ thống chặn."""
    loopback = ["127.0.0.1", "localhost", "::1"]
    for key in ("NO_PROXY", "no_proxy"):
        existing = [item.strip() for item in os.environ.get(key, "").split(",") if item.strip()]
        for host in loopback:
            if host not in existing:
                existing.append(host)
        os.environ[key] = ",".join(existing)


def warn_if_narrow_terminal(console: Console, min_width: int = 100) -> bool:
    """Cảnh báo nếu cửa sổ terminal hẹp hơn ngưỡng tối thiểu để bảng không bị chèn dòng."""
    if console.width < min_width:
        console.print(
            f"[yellow]Cảnh báo: terminal hiện rộng {console.width} cột (< {min_width} cột); "
            "nên phóng to cửa sổ để bảng và khung kết quả hiển thị rõ ràng.[/yellow]"
        )
        return True
    return False


def main(argv: Sequence[str] | None = None) -> int:
    _configure_console_encoding()
    _ensure_loopback_no_proxy()
    print(f"Python executable: {sys.executable}", flush=True)
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.top_k < 1:
        parser.error("--top-k phải lớn hơn 0.")
    if args.question is not None and not args.question.strip():
        parser.error("--question không được để trống.")

    config = DemoConfig(
        chunks_path=args.chunks,
        dense_model_path=args.dense_model,
        dense_cache_dir=None if args.no_dense_cache else args.dense_cache,
        raw_pdf_dir=args.raw_pdf_dir,
        sample_questions_path=args.questions_file,
        log_root=None if args.no_log else args.log_dir,
        top_k=args.top_k,
        generator_model=args.generator_model,
        ollama_url=args.ollama_url,
        no_llm=args.no_llm,
        no_pause=args.no_pause,
        no_clear=args.no_clear,
        skip_warmup=args.skip_warmup,
    )
    term_width = shutil.get_terminal_size((120, 30)).columns
    console = Console(width=term_width)
    warn_if_narrow_terminal(console)

    # 1. Health check
    health = run_health_checks(
        chunks_path=config.chunks_path,
        dense_model_path=config.dense_model_path,
        dense_cache_dir=config.dense_cache_dir or DEFAULT_DENSE_CACHE_DIR,
        raw_pdf_dir=config.raw_pdf_dir,
        ollama_url=config.ollama_url,
        generator_model=config.generator_model,
        skip_ollama_check=config.no_llm,
    )
    console.print(render_health_table(health))
    if args.mode == "health":
        return 0 if not health.has_blocking_error else 2
    if health.has_blocking_error:
        console.print("[red]Không thể khởi động do thiếu thành phần bắt buộc ở bảng trên.[/red]")
        return 2

    ollama_enabled = health.ollama_available and not config.no_llm
    if not ollama_enabled:
        console.print(
            "[yellow]Ollama không sẵn sàng hoặc đã tắt --no-llm: vào menu ở chế độ CHỈ TRUY XUẤT.[/yellow]"
        )

    # 2. Load retriever + warm-up
    started = time.perf_counter()
    console.print("[cyan]Đang nạp kho G0 và mô hình BGE-M3 cục bộ (chỉ nạp 1 lần)...[/cyan]")
    try:
        retriever = _load_retriever_with_fallback(config, console)
    except Exception as exc:
        console.print(f"[red]Không khởi tạo được retriever: {exc}[/red]")
        return 2

    if not config.skip_warmup:
        console.print("[dim]Đang chạy warm-up một câu ngắn (không hiển thị kết quả)...[/dim]")
        _run_silent_warmup(retriever, config, ollama_enabled, console)

    startup_seconds = time.perf_counter() - started
    sample_questions = load_sample_questions(config.sample_questions_path)
    logger = SessionLogger(config.log_root) if config.log_root is not None else None
    state = DemoSessionState(
        config=config,
        health=health,
        retriever=retriever,
        sample_questions=sample_questions,
        logger=logger,
        ollama_enabled=ollama_enabled,
        startup_seconds=startup_seconds,
    )

    if not config.no_clear and args.question is None and args.mode == "menu":
        _clear_screen()

    # 3. Non-interactive mode
    if args.question is not None or args.mode != "menu":
        mode = "qa" if args.mode == "menu" else args.mode
        console.print(render_header(state))
        if mode == "inspect":
            if not args.chunk_id:
                run_inspector_mode(
                    state.retriever,
                    console=console,
                    last_hits=state.last_hits,
                    raw_pdf_dir=config.raw_pdf_dir,
                )
                return 0
            found = inspect_chunk_once(state.retriever, args.chunk_id, console=console)
            return 0 if found else 3

        if not args.question:
            console.print(f"[red]Cần truyền --question khi chạy --mode {mode} không tương tác.[/red]")
            return 2
        resolved_q, matched_sample = _match_sample_question(args.question, state.sample_questions)

        if mode == "qa":
            turn = execute_qa_turn(
                state.retriever,
                resolved_q,
                console=console,
                top_k=config.top_k,
                use_llm=state.ollama_enabled,
                generator_model=config.generator_model,
                prompt_variant=config.prompt_variant,
                context_window=config.context_window,
                ollama_url=config.ollama_url,
            )
            render_qa_result(console, turn, sample=matched_sample)
            log_qa_turn(
                state.logger,
                turn,
                mode="qa",
                generator_model=config.generator_model,
                prompt_variant=config.prompt_variant,
                context_window=config.context_window,
            )
            return 0 if turn.status != "generation_error" else 3

        if mode == "explain":
            trace = run_explain_mode(
                state.retriever,
                resolved_q,
                console=console,
                top_k=config.top_k,
                use_llm=state.ollama_enabled,
                no_pause=config.no_pause,
                sample=matched_sample,
                generator_model=config.generator_model,
                prompt_variant=config.prompt_variant,
                context_window=config.context_window,
                ollama_url=config.ollama_url,
                raw_pdf_dir=config.raw_pdf_dir,
                logger=state.logger,
            )
            return 0 if trace.llm_error is None else 3

        if mode == "compare":
            run_compare_mode(
                state.retriever,
                resolved_q,
                console=console,
                top_k=config.top_k,
                include_rerank=args.with_rerank,
                no_pause=config.no_pause,
                sample=matched_sample,
                reranker_holder=state.reranker_holder,
            )
            return 0
        return 0

    return _run_interactive_menu(console, state)


if __name__ == "__main__":
    raise SystemExit(main())
