"""Kiểm tra tính bất biến của payload gửi Ollama trước và sau khi tách helper trong ollama.py."""
from __future__ import annotations

import hashlib
import json
from unittest.mock import patch

import pytest

from rag_hcmute.generation.ollama import (
    DEFAULT_MODEL,
    PROMPT_VARIANTS,
    GroundingSource,
    generate_grounded_answer,
)

SAMPLE_SOURCES = [
    GroundingSource(
        source_id="S1",
        chunk_id="HCMUTE_QCDT_1727_2021__c0038",
        document_id="HCMUTE_QCDT_1727_2021",
        document_title="Quy chế đào tạo trình độ đại học",
        pdf_page_start=23,
        pdf_page_end=24,
        section_path="Chương IV > Điều 17",
        text="Điều 17. Nghỉ học tạm thời, thôi học. Sinh viên phải nộp đơn chậm nhất 2 tuần trước khi kết thúc học kỳ.",
    ),
    GroundingSource(
        source_id="S2",
        chunk_id="HCMUTE_QCDT_1727_2021__c0005",
        document_id="HCMUTE_QCDT_1727_2021",
        document_title="Quy chế đào tạo trình độ đại học",
        pdf_page_start=3,
        pdf_page_end=3,
        section_path="Chương I > Điều 15",
        text="Điều 15 của Quy chế này quy định Bảng 1 thời gian thiết kế cử nhân chính quy 4 năm, 120 tín chỉ.",
    ),
]

SAMPLE_QUESTIONS = [
    "Thủ tục xin nghỉ học tạm thời được quy định ra sao?",
    "Thư viện công cộng ở Cần Thơ mở cửa sáng Chủ nhật lúc mấy giờ?",
]


class _FakeHTTPResponse:
    def __init__(self, body: dict):
        self._raw = json.dumps(body, ensure_ascii=False).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _capture_payload(question: str, prompt_variant: str) -> dict:
    captured: list[dict] = []

    def fake_urlopen(request, timeout=None):
        captured.append(json.loads(request.data.decode("utf-8")))
        fake_content = json.dumps(
            {"abstain": True, "answer": "Chưa đủ căn cứ.", "citation_ids": []},
            ensure_ascii=False,
        )
        if prompt_variant == "evidence_first":
            fake_content = json.dumps(
                {"abstain": True, "requirements": [], "claims": []},
                ensure_ascii=False,
            )
        return _FakeHTTPResponse({"message": {"content": fake_content}})

    with patch("rag_hcmute.generation.ollama.urlopen", side_effect=fake_urlopen):
        generate_grounded_answer(
            question,
            SAMPLE_SOURCES,
            model=DEFAULT_MODEL,
            keep_alive=0,
            prompt_variant=prompt_variant,
            context_window=8192,
            max_output_tokens=512,
        )
    assert len(captured) == 1
    return captured[0]


# SHA-256 của bản JSON chuẩn hóa (sort_keys=True) chụp TRƯỚC khi sửa ollama.py.
# Bất kỳ thay đổi nào làm lệch dù 1 ký tự trong messages/format/options sẽ làm test fail ngay.
EXPECTED_PAYLOAD_DIGESTS: dict[tuple[str, str], str] = {
    ("Thủ tục xin nghỉ học tạm thời được quy định ra sao?", "standard"): "009b02be04c3e663557608a7b754028d03d6131b44c4efd047cd675fcdf99914",
    ("Thủ tục xin nghỉ học tạm thời được quy định ra sao?", "scope_check"): "1f687e1e2a0dc8db2471d643e56f40b3e21b838bb8655c4ae84164fc72437a7f",
    ("Thủ tục xin nghỉ học tạm thời được quy định ra sao?", "schema"): "b5e1bc91feefe4aedcbafaabf98ebfc0abd0f5f0102e5b387a84354b5341b784",
    ("Thủ tục xin nghỉ học tạm thời được quy định ra sao?", "scope_schema"): "8e2c35ea7c26653eeab7210b52a39a00316f1e7d5f3fb6f25aa904df3fa65995",
    ("Thủ tục xin nghỉ học tạm thời được quy định ra sao?", "evidence_first"): "8d70a72a7334ec1a043e9385df2e9c5f4b289222a9059c56a932b019bc3fff56",
    ("Thư viện công cộng ở Cần Thơ mở cửa sáng Chủ nhật lúc mấy giờ?", "standard"): "aa42fb5610de30d873857ec47666848ca71e201649992ed646ba31a7b2a7fdf6",
    ("Thư viện công cộng ở Cần Thơ mở cửa sáng Chủ nhật lúc mấy giờ?", "scope_check"): "31de4eafe26a5591d2fc510b9c6cea07f44baffa9d290aee4fbe48533805dbf8",
    ("Thư viện công cộng ở Cần Thơ mở cửa sáng Chủ nhật lúc mấy giờ?", "schema"): "ccd471fa7f432189b337e74aa64847de980187fa2db599c47a6235b13fe715f4",
    ("Thư viện công cộng ở Cần Thơ mở cửa sáng Chủ nhật lúc mấy giờ?", "scope_schema"): "54b86ecbbad0ff8506616dd801c3f1f26f94b8537f225bc857c46bab330289ca",
    ("Thư viện công cộng ở Cần Thơ mở cửa sáng Chủ nhật lúc mấy giờ?", "evidence_first"): "3e904d915067c778eb8c5414c5377dcd1bdb36a9f05b474a7dee4ca1c1e439de",
}


@pytest.mark.parametrize("question", SAMPLE_QUESTIONS)
@pytest.mark.parametrize("prompt_variant", PROMPT_VARIANTS)
def test_ollama_payload_structure_and_exact_options(question: str, prompt_variant: str):
    payload = _capture_payload(question, prompt_variant)
    assert payload["model"] == "qwen3:4b"
    assert payload["stream"] is False
    assert payload["think"] is False
    assert payload["keep_alive"] == 0
    assert payload["options"] == {"temperature": 0, "num_predict": 512, "num_ctx": 8192}
    assert [m["role"] for m in payload["messages"]] == ["system", "user"]
    assert question in payload["messages"][1]["content"]
    assert "[S1]" in payload["messages"][1]["content"]
    assert "[S2]" in payload["messages"][1]["content"]

    if prompt_variant == "scope_schema":
        assert "oneOf" in payload["format"]
        assert len(payload["format"]["oneOf"]) == 2
        abstain_branch, answer_branch = payload["format"]["oneOf"]
        assert abstain_branch["properties"]["abstain"]["const"] is True
        assert abstain_branch["properties"]["citation_ids"]["maxItems"] == 0
        assert answer_branch["properties"]["abstain"]["const"] is False
        assert answer_branch["properties"]["citation_ids"]["minItems"] == 1
        assert answer_branch["properties"]["citation_ids"]["items"]["enum"] == ["S1", "S2"]

    if EXPECTED_PAYLOAD_DIGESTS:
        canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        digest = hashlib.sha256(canonical).hexdigest()
        assert digest == EXPECTED_PAYLOAD_DIGESTS[(question, prompt_variant)]
