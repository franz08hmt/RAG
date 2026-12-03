"""Đọc dữ liệu G0 (Document, ChunkProvenance), tokenizer Qwen3 local và cảnh báo metadata Điều N.

Dùng chung cho Mục 2 (Giải thích từng giai đoạn) và Mục 4 (Xem Document và Chunk) mà không sửa
bất kỳ dữ liệu gốc hay thuật toán nào của snapshot G0.
"""
from __future__ import annotations

import csv
import functools
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from rag_hcmute.console_app import DEFAULT_CHUNKS_PATH, PROJECT_ROOT
from rag_hcmute.demo.health import DEFAULT_QWEN_TOKENIZER_PATH
from rag_hcmute.ingestion.chunk import Chunk
from rag_hcmute.ingestion.document import ChunkProvenance, Document, chunk_provenance
from rag_hcmute.ingestion.extract import read_pages_jsonl

DEFAULT_MANIFEST_PATH = PROJECT_ROOT / "data/manifests/corpus_manifest.csv"
DEFAULT_PAGES_DIR = PROJECT_ROOT / "data/processed/g0_reproduction/pages"

_CROSS_REF_DIEU = re.compile(r"^\s*Điều\s+(\d+)\s+của\s+Quy\s+chế\s+này\b", re.IGNORECASE)
_SECTION_DIEU = re.compile(r"Điều\s+(\d+)\s*$", re.IGNORECASE)

DIEU_METADATA_WARNING_TEXT = (
    "nhãn Điều có thể sai — lỗi nhận diện đề mục đã phân tích trong báo cáo"
)

_SHORT_DOC_PREFIXES = (
    ("HCMUTE_QCDT_1727_2021__", "QCDT_1727__"),
    ("HCMUTE_SOTAYSV_2024__", "SOTAYSV_24__"),
    ("HCMUTE_FIT_TTTN_2022__", "FIT_TTTN__"),
)


def short_chunk_id(chunk_id: str) -> str:
    """Rút gọn tiền tố tên tài liệu nhưng luôn giữ nguyên phần mã chunk cuối (vd. __c0006)."""
    for prefix, replacement in _SHORT_DOC_PREFIXES:
        if chunk_id.startswith(prefix):
            return replacement + chunk_id[len(prefix):]
    if chunk_id.startswith("HCMUTE_"):
        return chunk_id[len("HCMUTE_"):]
    return chunk_id


@dataclass(frozen=True)
class TokenizerCounter:
    name: str
    is_exact: bool
    count_fn: Callable[[str], int]


def detect_dieu_metadata_warning(chunk: Chunk) -> str | None:
    """Phát hiện mẫu dẫn chiếu 'Điều N của Quy chế này' bị gắn nhầm section_path 'Điều N'.

    Chỉ dùng để hiển thị cảnh báo cho người dùng, tuyệt đối không sửa dữ liệu G0.
    """
    if not chunk.section_path:
        return None
    text_match = _CROSS_REF_DIEU.match(chunk.text)
    if not text_match:
        return None
    sec_match = _SECTION_DIEU.search(chunk.section_path.strip())
    if not sec_match:
        return None
    if text_match.group(1) == sec_match.group(1):
        return (
            f"Cảnh báo ({chunk.chunk_id}, {chunk.section_path}): "
            f"{DIEU_METADATA_WARNING_TEXT}."
        )
    return None


@functools.lru_cache(maxsize=2)
def load_qwen3_token_counter(
    tokenizer_dir: Path = DEFAULT_QWEN_TOKENIZER_PATH,
) -> TokenizerCounter:
    """Nạp tokenizer Qwen3 local (offline) để đếm token chính xác; nếu thiếu thì fallback ước lượng."""
    if tokenizer_dir.is_dir():
        try:
            from transformers import AutoTokenizer  # noqa: PLC0415

            tokenizer = AutoTokenizer.from_pretrained(
                str(tokenizer_dir),
                local_files_only=True,
                use_fast=True,
            )
            return TokenizerCounter(
                name="qwen3_tokenizer_local",
                is_exact=True,
                count_fn=lambda text: len(tokenizer.encode(text, add_special_tokens=False)),
            )
        except Exception:
            pass
    return TokenizerCounter(
        name="whitespace_estimate_x1.35",
        is_exact=False,
        count_fn=lambda text: max(1, int(round(len(text.split()) * 1.35))) if text.strip() else 0,
    )


def load_g0_documents(
    *,
    manifest_path: Path = DEFAULT_MANIFEST_PATH,
    pages_dir: Path = DEFAULT_PAGES_DIR,
) -> list[Document]:
    """Đọc 3 tài liệu gốc của snapshot G0 bằng Document.from_manifest và read_pages_jsonl."""
    documents: list[Document] = []
    with manifest_path.open("r", encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            doc_id = row["document_id"]
            pages_file = pages_dir / f"{doc_id}.jsonl"
            if not pages_file.is_file():
                continue
            pages = read_pages_jsonl(pages_file)
            documents.append(Document.from_manifest(row, pages))
    return documents


def build_provenance_index(
    documents: list[Document],
    chunks: list[Chunk],
    *,
    include_qwen_tokenizer: bool = True,
) -> dict[str, ChunkProvenance]:
    """Xây bản đồ chunk_id -> ChunkProvenance cho toàn bộ corpus G0.

    Dùng chunk_provenance chuẩn khi chunk có token_start/token_end; với snapshot G0 cũ (không lưu
    token_start/end) thì định vị char_start/char_end trực tiếp trên văn bản trang đã chuẩn hóa.
    """
    tokenizers: dict[str, Callable[[str], int]] = {}
    if include_qwen_tokenizer:
        counter = load_qwen3_token_counter()
        tokenizers[counter.name] = counter.count_fn

    chunks_by_doc: dict[str, list[Chunk]] = {}
    for chunk in chunks:
        chunks_by_doc.setdefault(chunk.document_id, []).append(chunk)

    result: dict[str, ChunkProvenance] = {}
    for doc in documents:
        doc_chunks = chunks_by_doc.get(doc.document_id, [])
        if not doc_chunks:
            continue
        has_offsets = all(c.token_start is not None and c.token_end is not None for c in doc_chunks)
        if has_offsets:
            for prov in chunk_provenance(doc, doc_chunks, tokenizers=tokenizers):
                result[prov.chunk_id] = prov
            continue

        joined = " ".join(word for page in doc.pages for word in page.text.split())
        cursor = 0
        for idx, chunk in enumerate(doc_chunks):
            pos = joined.find(chunk.text, cursor)
            if pos == -1:
                pos = joined.find(chunk.text)
            if pos != -1:
                char_start, char_end = pos, pos + len(chunk.text)
                cursor = pos
            else:
                char_start, char_end = -1, -1
            counts = {"whitespace_split_v1": len(chunk.text.split())}
            counts.update({name: fn(chunk.text) for name, fn in tokenizers.items()})
            result[chunk.chunk_id] = ChunkProvenance(
                chunk_id=chunk.chunk_id,
                document_id=chunk.document_id,
                char_start=char_start,
                char_end=char_end,
                pdf_page_start=chunk.pdf_page_start,
                pdf_page_end=chunk.pdf_page_end,
                printed_page_start=chunk.printed_page_start,
                printed_page_end=chunk.printed_page_end,
                section_path=chunk.section_path,
                previous_chunk_id=doc_chunks[idx - 1].chunk_id if idx > 0 else None,
                next_chunk_id=doc_chunks[idx + 1].chunk_id if idx + 1 < len(doc_chunks) else None,
                token_counts=counts,
            )
    return result
