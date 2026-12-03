from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from rich.console import Console

from rag_hcmute.console_app import DEFAULT_CHUNKS_PATH
from rag_hcmute.demo.app import build_parser
from rag_hcmute.demo.compare_mode import (
    LazyRerankerHolder,
    render_comparison_table,
    run_comparison,
)
from rag_hcmute.demo.corpus_view import detect_dieu_metadata_warning
from rag_hcmute.demo.explain_mode import compute_rrf_breakdown, run_explain_mode
from rag_hcmute.demo.inspector_mode import inspect_chunk_once
from rag_hcmute.demo.question_bank import load_sample_questions
from rag_hcmute.retrieval.bm25_index import BM25Retriever
from rag_hcmute.retrieval.common import RetrievalHit, hit_from_chunk, load_chunks
from rag_hcmute.retrieval.hybrid import ReciprocalRankFusionRetriever


class _FakeDenseRetriever:
    """Dense retriever giả lập nhanh, xác định để kiểm tra tính đúng đắn RRF/explain/compare."""

    method_name = "dense_fake"

    def __init__(self, chunks):
        self.chunks = chunks
        self._dim = 1024

    def query(self, query_text: str, top_k: int = 5):
        # Đảo thứ tự nhẹ theo độ dài text để khác thứ hạng BM25 nhưng ổn định tuyệt đối
        ranked = sorted(
            range(len(self.chunks)),
            key=lambda idx: (
                sum(w in self.chunks[idx].text.lower() for w in query_text.lower().split()),
                -idx,
            ),
            reverse=True,
        )[:top_k]
        hits = [
            hit_from_chunk(rank + 1, self.chunks[idx], 0.9 - rank * 0.01)
            for rank, idx in enumerate(ranked)
        ]

        class _Res:
            pass

        res = _Res()
        res.hits = hits
        res.latency_ms = 1.5
        return res


class _FakeHTTPResponse:
    def __init__(self, content: str):
        self._raw = json.dumps({"message": {"content": content}}, ensure_ascii=False).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _build_hybrid_retriever():
    chunks = load_chunks(DEFAULT_CHUNKS_PATH)
    bm25 = BM25Retriever(chunks)
    dense = _FakeDenseRetriever(chunks)
    return ReciprocalRankFusionRetriever(bm25, dense, rank_constant=60, candidate_k=50)


def test_explain_and_compare_top5_match_standard_retriever_and_single_llm_call():
    retriever = _build_hybrid_retriever()
    query = "Thủ tục xin nghỉ học tạm thời được quy định ra sao?"
    expected = retriever.query(query, top_k=5).hits
    expected_ids = [h.chunk_id for h in expected]
    expected_scores = [h.score for h in expected]

    # 1. Compare mode (default 3 columns)
    console_cmp = Console(record=True, width=120)
    cols = run_comparison(retriever, query, console=console_cmp, top_k=5, include_rerank=False)
    assert len(cols) == 3
    rrf_col = cols[2]
    assert [h.chunk_id for h in rrf_col.hits] == expected_ids
    assert [pytest.approx(h.score, abs=1e-12) for h in rrf_col.hits] == expected_scores

    # 2. Explain mode with mocked Ollama (verify called ONCE)
    llm_payload = json.dumps(
        {"abstain": False, "answer": "Nộp đơn trước 2 tuần [S1].", "citation_ids": ["S1"]},
        ensure_ascii=False,
    )
    console_exp = Console(record=True, width=120)
    with patch("rag_hcmute.generation.ollama.urlopen", return_value=_FakeHTTPResponse(llm_payload)) as mock_open:
        trace = run_explain_mode(
            retriever,
            query,
            console=console_exp,
            top_k=5,
            use_llm=True,
            no_pause=True,
        )
    assert mock_open.call_count == 1
    assert [h.chunk_id for h in trace.fused_hits] == expected_ids
    assert [pytest.approx(r.total_rrf, abs=1e-12) for r in trace.rrf_rows] == expected_scores
    assert trace.llm_trace is not None
    assert trace.llm_trace.json_valid is True
    assert trace.llm_trace.schema_valid is True
    assert trace.llm_trace.citations_valid is True


def test_explain_handles_invalid_json_from_llm_without_crashing():
    retriever = _build_hybrid_retriever()
    console = Console(record=True, width=120)
    with patch("rag_hcmute.generation.ollama.urlopen", return_value=_FakeHTTPResponse("NOT VALID JSON {")):
        trace = run_explain_mode(
            retriever,
            "Thủ tục xin nghỉ học tạm thời được quy định ra sao?",
            console=console,
            top_k=5,
            use_llm=True,
            no_pause=True,
        )
    assert trace.llm_trace is not None
    assert trace.llm_trace.json_valid is False
    assert trace.llm_trace.result.status == "invalid_model_json"


def test_compute_rrf_breakdown_detects_score_mismatch():
    hit_a = RetrievalHit(1, "c1", "d1", "Doc", 1, 1, "Điều 1", 0.9999, "preview")
    with pytest.raises(AssertionError):
        compute_rrf_breakdown([hit_a], [], [hit_a], rank_constant=60)


def test_dieu_metadata_warning_triggers_on_bang1_and_not_on_real_dieu17():
    chunks = {c.chunk_id: c for c in load_chunks(DEFAULT_CHUNKS_PATH)}
    warn_c0006 = detect_dieu_metadata_warning(chunks["HCMUTE_QCDT_1727_2021__c0006"])
    assert warn_c0006 is not None
    assert "nhãn Điều có thể sai" in warn_c0006

    warn_c0038 = detect_dieu_metadata_warning(chunks["HCMUTE_QCDT_1727_2021__c0038"])
    assert warn_c0038 is None


def test_inspector_handles_existing_and_missing_chunk_id():
    retriever = _build_hybrid_retriever()
    console = Console(record=True, width=120)
    ok = inspect_chunk_once(retriever, "HCMUTE_QCDT_1727_2021__c0006", console=console)
    assert ok is True
    text = console.export_text()
    assert "char_start / char_end" in text
    assert "nhãn Điều có thể sai" in text

    missing = inspect_chunk_once(retriever, "KHONG_TON_TAI__c9999", console=console)
    assert missing is False


def test_compare_mode_keeps_3_columns_when_reranker_unavailable(tmp_path: Path):
    retriever = _build_hybrid_retriever()
    holder = LazyRerankerHolder(tmp_path / "missing_reranker")
    assert holder.is_available_on_disk() is False

    console = Console(record=True, width=120)
    cols = run_comparison(
        retriever,
        "Thủ tục xin nghỉ học tạm thời được quy định ra sao?",
        console=console,
        top_k=5,
        include_rerank=True,
        reranker_holder=holder,
    )
    assert len(cols) == 3
    assert "giữ nguyên bảng so sánh 3 cột" in console.export_text()

    samples = {s.id: s for s in load_sample_questions()}
    table = render_comparison_table(cols, {c.chunk_id: c for c in retriever.lexical_retriever.chunks}, sample=samples["D01"])
    console.print(table)
    assert "So sánh Top-5" in console.export_text()


def test_cli_parser_supports_non_interactive_explain_compare_and_inspect():
    parser = build_parser()
    args_exp = parser.parse_args(["--mode", "explain", "--question", "D02", "--no-pause", "--no-llm"])
    assert args_exp.mode == "explain"
    assert args_exp.question == "D02"
    assert args_exp.no_pause is True
    assert args_exp.no_llm is True

    args_ins = parser.parse_args(["--mode", "inspect", "--chunk-id", "HCMUTE_QCDT_1727_2021__c0006"])
    assert args_ins.mode == "inspect"
    assert args_ins.chunk_id == "HCMUTE_QCDT_1727_2021__c0006"
