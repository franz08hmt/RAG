# Bản đồ mã nguồn — Tìm hiểu Retrieval Augmented Generation (RAG)

Bảng tra cứu nhanh tệp mã nguồn theo từng giai đoạn của pipeline RAG để mở và chỉ trực tiếp khi giảng viên hỏi trong buổi vấn đáp.

## 1. Pipeline lõi (Ingestion → Retrieval → Generation)

| Tệp nguồn | Giai đoạn RAG | Lớp / Hàm chính | Nội dung cần chỉ khi thầy hỏi |
|---|---|---|---|
| `src/rag_hcmute/ingestion/extract.py` | Đọc PDF & OCR | `PageText`, `extract_pdf_pages`, `read_pages_jsonl` | Trích xuất từng trang PDF bằng PyMuPDF, nhận diện trang scan, fallback OCR local khi bật. |
| `src/rag_hcmute/ingestion/document.py` | Mô hình Document & Provenance | `Document.from_manifest`, `ChunkProvenance`, `chunk_provenance` | Lưu mã băm SHA-256, số trang, phương pháp trích xuất và ánh xạ `char_start/end`, `prev/next`, `token_counts`. |
| `src/rag_hcmute/ingestion/sectioning.py` | Nhận diện đề mục | `find_section_markers`, `is_document_structured` | Nhận diện `Chương` / `Điều`; giải thích nguyên nhân lỗi dẫn chiếu `"Điều 15 của Quy chế này"` trong G0. |
| `src/rag_hcmute/ingestion/chunk.py` | Chunking | `Chunk`, `chunk_document`, `_sliding_windows` | Chính sách chia theo `Điều` + cửa sổ `500/80` đơn vị khoảng trắng (`DEFAULT_CHUNK_TOKENS=500`, `DEFAULT_OVERLAP_TOKENS=80`). |
| `src/rag_hcmute/retrieval/common.py` | Chuẩn hóa kết quả truy xuất | `RetrievalHit`, `load_chunks`, `make_preview` | Cấu trúc 1 kết quả truy xuất chung cho cả BM25, Dense, RRF và Reranker. |
| `src/rag_hcmute/retrieval/bm25_index.py` | Truy xuất từ khóa (BM25) | `bm25_tokenize`, `BM25Retriever.query` | Tách từ `\w+` chữ thường và chấm điểm `BM25Okapi` (TF-IDF). |
| `src/rag_hcmute/retrieval/dense_index.py` | Truy xuất ngữ nghĩa (Dense) | `embedding_cache_key`, `DenseRetriever.__init__`, `DenseRetriever.query` | Nạp `BAAI/bge-m3` offline, vector 1024 chiều chuẩn hóa L2, FAISS `IndexFlatIP`, cache `.npz` kiểm toàn vẹn SHA-256. |
| `src/rag_hcmute/retrieval/hybrid.py` | Hợp nhất thứ hạng (RRF) | `ReciprocalRankFusionRetriever.query` | Công thức `1 / (k + rank)` với `k=60`, lấy `candidate_k=50` ứng viên mỗi nhánh. |
| `src/rag_hcmute/retrieval/reranked.py` | Reranker đối chứng | `RerankedRetriever.query` | Chấm lại Top-20 bằng cross-encoder `BGE-Reranker-v2-m3` (tắt mặc định, chỉ dùng khi bật so sánh ở Mục 3). |
| `src/rag_hcmute/generation/ollama.py` | Prompt, JSON Schema & Sinh LLM | `GroundingSource`, `sources_from_hits`, `build_grounded_request`, `generate_grounded_answer_with_trace`, `generate_grounded_answer` | Đóng gói `[S1]..[S5]` trong `<source_text>`, ràng buộc JSON Schema 2 nhánh `oneOf` (`scope_schema`), gọi Ollama loopback (`keep_alive=0`, `num_ctx=8192`), kiểm tra JSON/schema/citation ID. |
| `src/rag_hcmute/console_app.py` | Console gốc & quản lý VRAM | `create_retriever`, `_move_retrieval_models`, `_run_one` | Khởi tạo retriever offline (`HF_HUB_OFFLINE=1`), chuyển BGE-M3 GPU↔CPU để chia sẻ RTX 3060 6 GB với Ollama. |
| `src/rag_hcmute/privacy.py` | Bảo vệ dữ liệu cá nhân (PII) | `mask_contacts`, `contains_contacts` | Che email và số điện thoại Việt Nam trước khi in lên màn hình console. |

---

## 2. Ứng dụng Demo Vấn đáp (`src/rag_hcmute/demo/`)

| Tệp nguồn | Vai trò trong ứng dụng | Lớp / Hàm chính | Ghi chú nhanh |
|---|---|---|---|
| `src/rag_hcmute/demo/__main__.py` | Điểm vào CLI | `main` | Chạy bằng `python -m rag_hcmute.demo`. |
| `src/rag_hcmute/demo/app.py` | Điều phối, Menu & CLI | `DemoConfig`, `render_header`, `render_main_menu`, `warn_if_narrow_terminal`, `_run_interactive_menu`, `main` | Khởi động 1 lần, warm-up ẩn, bắt `Ctrl+C`, hỗ trợ CLI không tương tác (`--mode`, `--question`, `--no-pause`, `--no-llm`). |
| `src/rag_hcmute/demo/health.py` | Kiểm tra sức khỏe (Mục 5) | `run_health_checks`, `check_ollama_service`, `render_health_table` | Kiểm 8 hạng mục ✓/✗, tự bypass proxy cho loopback, ẩn cột khắc phục khi tất cả ✓. |
| `src/rag_hcmute/demo/question_bank.py` + `data/demo/sample_questions.json` | Ngân hàng câu mẫu | `SampleQuestion`, `load_sample_questions`, `prompt_select_question` | 14 câu từ bộ có sẵn (5 nhóm), chỉ lưu metadata vị trí nguồn nháp, không chứa toàn văn hay PII. |
| `src/rag_hcmute/demo/qa_mode.py` | **Mục 1 — Hỏi đáp** | `execute_qa_turn`, `render_top_hits_table`, `render_qa_result`, `offer_open_pdf_page` | Tái dùng đúng pipeline chuẩn, tự fallback CPU khi thiếu VRAM, phân biệt màu trạng thái trả lời / từ chối / lỗi kỹ thuật. |
| `src/rag_hcmute/demo/explain_mode.py` | **Mục 2 — Giải thích B1→B8** | `compute_rrf_breakdown`, `run_explain_mode` | In dữ liệu trung gian B1→B8, `assert` bảng RRF tay khớp retriever thật, gọi LLM đúng 1 lần. |
| `src/rag_hcmute/demo/compare_mode.py` | **Mục 3 — So sánh truy xuất** | `LazyRerankerHolder`, `run_comparison`, `render_comparison_table`, `run_compare_mode` | Mặc định 3 cột (BM25 / Dense / RRF), phím `r` nạp reranker lazy + giải phóng VRAM sau khi chấm. |
| `src/rag_hcmute/demo/inspector_mode.py` | **Mục 4 — Xem Document/Chunk** | `render_documents_table`, `render_chunk_detail`, `inspect_chunk_once`, `run_inspector_mode` | Xem 3 tài liệu G0, đầy đủ `ChunkProvenance`, đi tới `p`/`n`, mở PDF `o`, cảnh báo `Điều N`. |
| `src/rag_hcmute/demo/corpus_view.py` | Tiện ích G0 & cảnh báo Điều N | `detect_dieu_metadata_warning`, `load_qwen3_token_counter`, `load_g0_documents`, `build_provenance_index`, `short_chunk_id` | Cảnh báo hiển thị lỗi `"Điều N của Quy chế này"` (không sửa dữ liệu), đếm token bằng tokenizer Qwen3 local. |
| `src/rag_hcmute/demo/pdf_viewer.py` | Mở trang PDF kiểm chứng | `render_pdf_page`, `open_pdf_page` | Render trang PDF nguồn bằng PyMuPDF ra PNG tạm ngoài repo (`D:\RAG\private_eval\demo_tmp_pages`). |
| `src/rag_hcmute/demo/session_log.py` | Ghi log phiên chạy | `SessionLogger.record_turn` | Lưu JSON từng lượt ra ngoài repo (`D:\RAG\private_eval\demo_sessions\<ngày-giờ>`), chặn ghi vào repo Git. |

---

## 3. Bộ kiểm thử mới cho ứng dụng demo (`tests/`)

| Tệp test | Phạm vi kiểm chứng |
|---|---|
| `tests/test_ollama_payload_parity.py` | Chứng minh SHA-256 payload gửi Ollama (`messages`, `format`, `options`) trùng từng byte trước và sau khi tách helper. |
| `tests/test_demo_cp1.py` | Che PII, hợp lệ ngân hàng câu mẫu (không PII, khớp G0), chặn ghi log/ảnh trong repo, fallback lỗi Ollama, cảnh báo terminal hẹp. |
| `tests/test_demo_cp2.py` | Trùng khớp Top-5 giữa Mục 2/3 với retriever chuẩn, `assert` RRF, 1 lần gọi LLM, JSON lỗi, cảnh báo Điều 15, `chunk_id` không tồn tại, fallback 3 cột rerank. |
| `tests/test_demo_cp3.py` | Mọi bảng Rich không tràn dòng ở 100 và 140 cột, `short_chunk_id`, đủ 5 dòng RRF ở B4, nhãn rõ nghĩa ở B3. |
