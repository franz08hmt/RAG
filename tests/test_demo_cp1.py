from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import pytest
from rich.console import Console

from rag_hcmute.console_app import DEFAULT_CHUNKS_PATH, PROJECT_ROOT
from rag_hcmute.demo.app import warn_if_narrow_terminal
from rag_hcmute.demo.health import CheckItem, HealthReport, render_health_table, run_health_checks
from rag_hcmute.demo.pdf_viewer import render_pdf_page
from rag_hcmute.demo.qa_mode import execute_qa_turn, render_qa_result
from rag_hcmute.demo.question_bank import (
    DEFAULT_SAMPLE_QUESTIONS_PATH,
    load_sample_questions,
)
from rag_hcmute.demo.session_log import SessionLogger
from rag_hcmute.privacy import contains_contacts, mask_contacts
from rag_hcmute.retrieval.bm25_index import BM25Retriever
from rag_hcmute.retrieval.common import load_chunks


def test_mask_contacts_masks_emails_and_phones_without_corrupting_regulations():
    raw = (
        "Liên hệ pctsv@hcmute.edu.vn hoặc số 028.3896.8641 / +84 912 345 678 "
        "theo QĐ 1727/QĐ-ĐHSPKT ngày 06/09/2021, Điều 17."
    )
    masked = mask_contacts(raw)
    assert "pctsv@hcmute.edu.vn" not in masked
    assert "028.3896.8641" not in masked
    assert "912 345 678" not in masked
    assert "[email đã che]" in masked
    assert "[SĐT đã che]" in masked
    assert "1727/QĐ-ĐHSPKT" in masked
    assert "06/09/2021" in masked
    assert "Điều 17" in masked
    assert contains_contacts(raw) is True
    assert contains_contacts(masked) is False


def test_sample_questions_schema_coverage_no_pii_and_exists_in_g0():
    raw = json.loads(DEFAULT_SAMPLE_QUESTIONS_PATH.read_text(encoding="utf-8"))
    allowed_keys = {"id", "question", "group", "reference_location", "answerable", "draft_note"}
    for row in raw:
        assert set(row.keys()) == allowed_keys
        assert not contains_contacts(row["question"])
        assert not contains_contacts(row["draft_note"])

    questions = load_sample_questions()
    counts = Counter(q.group for q in questions)
    assert counts["demo_chinh"] >= 5
    assert counts["doc_bang"] >= 2
    assert counts["nhieu_dieu_kien"] >= 2
    assert counts["khac_tu_vung"] >= 2
    assert counts["thieu_can_cu"] >= 3

    chunks = load_chunks(DEFAULT_CHUNKS_PATH)
    for item in questions:
        if item.answerable:
            assert item.reference_location is not None
            matched = [c for c in chunks if item.reference_location.matches_chunk(c)]
            assert matched, f"Không tìm thấy chunk G0 khớp vị trí tham chiếu của {item.id}"
        else:
            assert item.reference_location is None


def test_session_logger_refuses_repo_path_and_writes_outside(tmp_path: Path):
    with pytest.raises(ValueError):
        SessionLogger(PROJECT_ROOT / "artifacts/demo_logs_should_fail")

    logger = SessionLogger(tmp_path / "demo_sessions", session_id="test_session")
    out = logger.record_turn({"mode": "qa", "query": "test", "status": "retrieval_only"})
    assert out.is_file()
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["turn"] == 1
    assert saved["session_id"] == "test_session"
    assert saved["query"] == "test"


def test_pdf_viewer_refuses_repo_output_and_handles_missing_pdf(tmp_path: Path):
    with pytest.raises(ValueError):
        render_pdf_page(
            "HCMUTE_QCDT_1727_2021",
            1,
            raw_dir=tmp_path,
            output_dir=PROJECT_ROOT / "artifacts/tmp_pages_fail",
        )
    with pytest.raises(FileNotFoundError):
        render_pdf_page(
            "NON_EXISTENT_DOC",
            1,
            raw_dir=tmp_path,
            output_dir=tmp_path / "pages",
        )


def test_health_check_marks_missing_ollama_non_blocking(tmp_path: Path):
    report = run_health_checks(
        chunks_path=DEFAULT_CHUNKS_PATH,
        dense_model_path=tmp_path / "missing_model",
        dense_cache_dir=tmp_path / "missing_cache",
        raw_pdf_dir=tmp_path / "missing_pdfs",
        ollama_url="http://127.0.0.1:1",
        skip_ollama_check=False,
    )
    assert report.ollama_available is False
    assert report.has_blocking_error is True  # missing dense model is blocking
    ollama_item = next(item for item in report.items if item.name == "Ollama + LLM")
    assert ollama_item.ok is False
    assert ollama_item.blocking is False


def test_qa_mode_handles_ollama_failure_gracefully_and_matches_retriever():
    chunks = load_chunks(DEFAULT_CHUNKS_PATH)
    retriever = BM25Retriever(chunks)
    query = "Thủ tục xin nghỉ học tạm thời được quy định ra sao?"
    expected_ids = [h.chunk_id for h in retriever.query(query, top_k=5).hits]

    console = Console(record=True, width=100)
    turn_retrieval = execute_qa_turn(retriever, query, console=console, top_k=5, use_llm=False)
    assert turn_retrieval.status == "retrieval_only"
    assert [h.chunk_id for h in turn_retrieval.hits] == expected_ids

    with patch(
        "rag_hcmute.demo.qa_mode.generate_grounded_answer",
        side_effect=RuntimeError("Không kết nối được Ollama cục bộ"),
    ):
        turn_err = execute_qa_turn(retriever, query, console=console, top_k=5, use_llm=True)
    assert turn_err.status == "generation_error"
    assert turn_err.generated is None
    assert [h.chunk_id for h in turn_err.hits] == expected_ids

    render_qa_result(console, turn_err)
    rendered = console.export_text()
    assert "LỖI KỸ THUẬT" in rendered


@pytest.mark.parametrize("width", [100, 140])
def test_layout_at_100_and_140_columns_and_health_remediation_column(width: int):
    ok_report = HealthReport(
        items=(CheckItem("Python env", True, "3.11.16"),),
        ollama_available=True,
        cuda_available=True,
        chunk_count=156,
        pdf_available_count=3,
        git_short_sha="902410b",
    )
    console_ok = Console(record=True, width=width)
    console_ok.print(render_health_table(ok_report))
    text_ok = console_ok.export_text()
    assert "Cách khắc phục" not in text_ok
    for line in text_ok.splitlines():
        assert len(line) <= width

    fail_report = HealthReport(
        items=(CheckItem("Ollama + LLM", False, "Không kết nối", "Mở Ollama rồi chạy lại."),),
        ollama_available=False,
        cuda_available=True,
        chunk_count=156,
        pdf_available_count=3,
        git_short_sha="902410b",
    )
    console_fail = Console(record=True, width=width)
    console_fail.print(render_health_table(fail_report))
    assert "Cách khắc phục" in console_fail.export_text()


def test_narrow_terminal_prints_warning():
    narrow = Console(record=True, width=80)
    assert warn_if_narrow_terminal(narrow) is True
    assert "phóng to" in narrow.export_text()

    wide = Console(record=True, width=100)
    assert warn_if_narrow_terminal(wide) is False
