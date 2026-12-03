from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from rich.console import Console

from rag_hcmute.console_app import DEFAULT_CHUNKS_PATH
from rag_hcmute.demo.compare_mode import render_comparison_table, run_comparison
from rag_hcmute.demo.corpus_view import load_g0_documents, short_chunk_id
from rag_hcmute.demo.explain_mode import run_explain_mode
from rag_hcmute.demo.health import CheckItem, HealthReport, render_health_table
from rag_hcmute.demo.inspector_mode import render_documents_table
from rag_hcmute.demo.qa_mode import render_top_hits_table
from rag_hcmute.demo.question_bank import load_sample_questions, render_question_bank_table
from rag_hcmute.retrieval.bm25_index import BM25Retriever
from rag_hcmute.retrieval.common import hit_from_chunk, load_chunks
from rag_hcmute.retrieval.hybrid import ReciprocalRankFusionRetriever


class _QuickDense:
    method_name = "dense_quick"

    def __init__(self, chunks):
        self.chunks = chunks
        self._dim = 1024

    def query(self, query_text: str, top_k: int = 5):
        ranked = sorted(
            range(len(self.chunks)),
            key=lambda idx: (
                sum(w in self.chunks[idx].text.lower() for w in query_text.lower().split()),
                -idx,
            ),
            reverse=True,
        )[:top_k]
        hits = [
            hit_from_chunk(rank + 1, self.chunks[idx], 0.85 - rank * 0.01)
            for rank, idx in enumerate(ranked)
        ]

        class _Res:
            pass

        r = _Res()
        r.hits = hits
        r.latency_ms = 2.0
        return r


class _FakeResp:
    def __init__(self, content: str):
        self._raw = json.dumps({"message": {"content": content}}, ensure_ascii=False).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _assert_no_line_overflow(text: str, width: int, label: str) -> None:
    for idx, line in enumerate(text.splitlines(), start=1):
        assert len(line) <= width, (
            f"[{label}] dòng {idx} dài {len(line)} > {width} cột: {line!r}"
        )


def test_short_chunk_id_keeps_chunk_suffix():
    assert short_chunk_id("HCMUTE_QCDT_1727_2021__c0006") == "QCDT_1727__c0006"
    assert short_chunk_id("HCMUTE_SOTAYSV_2024__c0012") == "SOTAYSV_24__c0012"
    assert short_chunk_id("HCMUTE_FIT_TTTN_2022__c0000") == "FIT_TTTN__c0000"


@pytest.mark.parametrize("width", [100, 140])
def test_all_tables_fit_strictly_within_100_and_140_columns(width: int):
    chunks = load_chunks(DEFAULT_CHUNKS_PATH)
    chunks_map = {c.chunk_id: c for c in chunks}
    retriever = ReciprocalRankFusionRetriever(BM25Retriever(chunks), _QuickDense(chunks), rank_constant=60, candidate_k=50)
    samples = load_sample_questions()
    d02 = next(s for s in samples if s.id == "D02")

    # 1. Health table (all OK & with failure)
    for has_fail in (False, True):
        items = [
            CheckItem("Python env", True, r"3.11.16 (...\rag-hcmute\python.exe)"),
            CheckItem("Model BGE-M3 local", True, r"...\models--BAAI--bge-m3\snapshots\5617a9f6"),
        ]
        if has_fail:
            items.append(CheckItem("Ollama + LLM", False, "Không kết nối", "Mở Ollama rồi chạy lại."))
        report = HealthReport(tuple(items), not has_fail, True, len(chunks), 3, "8f49f1f")
        c = Console(record=True, width=width)
        c.print(render_health_table(report))
        _assert_no_line_overflow(c.export_text(), width, f"health(fail={has_fail})")

    # 2. Question bank table
    c_qb = Console(record=True, width=width)
    c_qb.print(render_question_bank_table(samples))
    _assert_no_line_overflow(c_qb.export_text(), width, "question_bank")

    # 3. Top-5 hits table
    hits = tuple(retriever.query(d02.question, top_k=5).hits)
    c_top = Console(record=True, width=width)
    c_top.print(render_top_hits_table(hits))
    _assert_no_line_overflow(c_top.export_text(), width, "top5_hits")

    # 4. Comparison table (3 columns)
    c_cmp = Console(record=True, width=width)
    cols = run_comparison(retriever, d02.question, console=c_cmp, top_k=5, include_rerank=False)
    c_cmp.print(render_comparison_table(cols, chunks_map, top_k=5, sample=d02))
    _assert_no_line_overflow(c_cmp.export_text(), width, "compare_3col")

    # 5. Documents table
    c_doc = Console(record=True, width=width)
    c_doc.print(render_documents_table(load_g0_documents(), chunks))
    _assert_no_line_overflow(c_doc.export_text(), width, "documents")

    # 6. Full explain mode (B1-B8)
    c_exp = Console(record=True, width=width)
    fake_json = json.dumps({"abstain": False, "answer": "Cử nhân 4 năm [S1].", "citation_ids": ["S1"]}, ensure_ascii=False)
    with patch("rag_hcmute.generation.ollama.urlopen", return_value=_FakeResp(fake_json)):
        trace = run_explain_mode(retriever, d02.question, console=c_exp, top_k=5, use_llm=True, no_pause=True, sample=d02)
    text_exp = c_exp.export_text()
    _assert_no_line_overflow(text_exp, width, "explain_b1_b8")
    assert len(trace.rrf_rows) == 5
    for row in trace.rrf_rows:
        assert short_chunk_id(row.chunk_id) in text_exp
    assert "Dense xếp chunk nguồn tham chiếu" in text_exp
