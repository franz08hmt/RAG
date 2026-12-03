# Hướng dẫn Demo Vấn đáp — Tìm hiểu Retrieval Augmented Generation (RAG)

Tài liệu phục vụ buổi vấn đáp ngày 08/12/2026 trên ứng dụng console offline (`python -m rag_hcmute.demo`), giữ nguyên cấu hình đã báo cáo: snapshot **G0** (156 chunk từ 3 văn bản học vụ HCMUTE), **BM25 + BGE-M3**, **RRF k=60** (50 ứng viên/nhánh, không reranker mặc định), **Qwen3:4B + JSON Schema hai nhánh (`scope_schema`)**, `num_ctx = 8.192`, `keep_alive = 0`.

---

## (a) Checklist trước buổi vấn đáp

1. **Nguồn điện & hiệu năng**: cắm sạc laptop, chuyển Windows Power Mode sang *Best Performance*, đóng các ứng dụng nặng GPU (trình duyệt nhiều tab, game, phần mềm dựng phim).
2. **Mở Ollama cục bộ**: chạy `ollama list` trên PowerShell và kiểm tra có sẵn `qwen3:4b`.
3. **Mở Windows Terminal**: phóng to cửa sổ đạt **≥ 120 cột** (cỡ chữ 14–16 để thầy ngồi cạnh đọc rõ bảng).
4. **Kiểm tra sức khỏe hệ thống** (không tốn thời gian nạp model):
   ```powershell
   Set-Location D:\RAG\rag-hcmute-dot2
   $py = 'C:\Users\Dell\anaconda3\envs\rag-hcmute\python.exe'
   & $py -m rag_hcmute.demo --mode health
   ```
   Đảm bảo 8/8 hạng mục đều `✓` (Python 3.11 `rag-hcmute`, RTX 3060 + VRAM trống, 156 chunk G0, BGE-M3 local, cache `.npz`, Ollama + `qwen3:4b`, 3/3 PDF `data/raw`, `rich`).
5. **Khởi động trước & warm-up**: mở sẵn ứng dụng (`& $py -m rag_hcmute.demo`) trước khi trình bày 1–2 phút để nạp BGE-M3 + chạy warm-up (~34 giây trên RTX 3060) và vào thẳng menu chính sạch sẽ.

---

## (b) Lệnh chạy chính thức & Lệnh kiểm thử (pytest)

### Chạy ứng dụng tương tác (menu chính 0–5)
```powershell
Set-Location D:\RAG\rag-hcmute-dot2
& 'C:\Users\Dell\anaconda3\envs\rag-hcmute\python.exe' -m rag_hcmute.demo
```

### Các lệnh chạy nhanh không tương tác (dùng khi cần nhảy thẳng vào một câu/mục)
```powershell
$py = 'C:\Users\Dell\anaconda3\envs\rag-hcmute\python.exe'

# Mục 1: Hỏi đáp một câu (nhận mã câu mẫu D01..D05 hoặc câu gõ tự do)
& $py -m rag_hcmute.demo --mode qa --question D01 --no-pause --no-clear

# Mục 2: Giải thích từng giai đoạn B1→B8 (dừng chờ Enter từng bước; thêm --no-pause để chạy liền)
& $py -m rag_hcmute.demo --mode explain --question D02 --no-clear

# Mục 3: So sánh 3 phương pháp truy xuất (thêm --with-rerank để bật thêm 2 cột rerank lazy)
& $py -m rag_hcmute.demo --mode compare --question D02 --no-pause --no-clear

# Mục 4: Tra cứu trực tiếp một chunk theo chunk_id (vd. chunk Bảng 1 có cảnh báo Điều 15)
& $py -m rag_hcmute.demo --mode inspect --chunk-id HCMUTE_QCDT_1727_2021__c0006

# Chế độ chỉ truy xuất (khi không dùng Ollama)
& $py -m rag_hcmute.demo --no-llm
```

### Chạy toàn bộ bộ kiểm thử (pytest) không bị lỗi quyền `.pytest_cache`
```powershell
Set-Location D:\RAG\rag-hcmute-dot2
& 'C:\Users\Dell\anaconda3\envs\rag-hcmute\python.exe' -m pytest -q `
  --basetemp=D:\RAG\pytest-scratch\run `
  -o cache_dir=D:\RAG\pytest-scratch\cache
```

---

## (c) Kịch bản demo gợi ý (7–10 phút theo thứ tự menu)

1. **Phút 0–1 — Mục 5 (Kiểm tra hệ thống / cấu hình)**:
   - Chỉ header cố định: tên đề tài, 156 chunk G0, commit git, cấu hình `BM25 + BGE-M3, RRF k=60 (50/nhánh, không reranker) | Qwen3:4B + scope_schema, ctx 8.192`.
   - Nêu rõ toàn bộ chạy offline 100% trên máy cục bộ, không gọi cloud API.
2. **Phút 1–3 — Mục 1 (Hỏi đáp)**:
   - Chạy **D01** (*Thủ tục xin nghỉ học tạm thời*): chỉ bảng Top-5 hiện trước câu trả lời, `[S1]` trỏ Điều 17 trang PDF 23–24, bấm `1` để mở trực tiếp ảnh trang PDF gốc đối chiếu.
   - Chạy **D04** (*Thư viện công cộng ở Cần Thơ*): chỉ SĐT trong Sổ tay Sinh viên được che tự động (`[SĐT đã che]`), và hệ thống trả trạng thái màu vàng `TỪ CHỐI (model_abstained)`.
3. **Phút 3–6 — Mục 2 (Giải thích từng giai đoạn B1→B8) — TRỌNG TÂM**:
   - Chạy **D02** (*So sánh Bảng 1 cử nhân chính quy và VLVH*): đi lần lượt B1 (3 Document + SHA-256 + chunking 500/80) → B2 (token hóa + IDF + BM25 #1) → B3 (BGE-M3 1024 chiều L2 + Dense hạng 2) → **B4** (bảng tính RRF tay `1/(60+1) + 1/(60+2) = 0.03252` khớp assert retriever thật, chỉ ngay dòng **cảnh báo vàng lỗi metadata Điều 15**) → B5 (đếm token thật bằng tokenizer Qwen3 local so với ngưỡng 8.192) → B6 (prompt chống injection + JSON Schema hai nhánh `oneOf`) → B7 (JSON thô + 3 kiểm tra cấu trúc ✓) → B8 (câu trả lời + trích dẫn).
4. **Phút 6–8 — Mục 3 (So sánh phương pháp truy xuất)**:
   - Chạy **F13** (*Kỳ hè...* — khác từ vựng nguồn) hoặc **D02**: đặt cạnh nhau 3 cột BM25 / Dense BGE-M3 / RRF, chỉ chunk trùng nhau và chunk khớp nhãn tham chiếu nháp.
   - Nhấn phím `r` nếu thầy hỏi về reranker để nạp lazy 2 cột `Dense+rerank` và `Hybrid+rerank`, đồng thời giải thích vì sao cấu hình chốt tắt reranker mặc định (độ trễ + đánh đổi trên RTX 3060 6 GB đã phân tích trong báo cáo).
5. **Phút 8–10 — Mục 4 (Xem Document và Chunk)**:
   - Chọn `HCMUTE_QCDT_1727_2021__c0006` từ kết quả gần nhất: chỉ đầy đủ `ChunkProvenance` (`char_start/end`, trang PDF/in, `prev/next`, `token_counts` theo whitespace và Qwen3), cảnh báo `Điều 15 của Quy chế này`, bấm `p` để quay về `c0005` (Điều 2 thật sự) và `o` mở trang PDF 3.

---

## (d) Bảng "Thầy hỏi về X → mở mục / bước nào"

| Chủ đề thầy hỏi | Mở mục / bước | Điểm cần nhấn mạnh khi trả lời |
|---|---|---|
| **Document / Chunk** | Mục 4 hoặc Mục 2 (B1) | 3 văn bản có `Document` (SHA-256, số trang, phương pháp trích xuất) và `ChunkProvenance` (`char_start/end`, `prev/next`, `token_counts`). |
| **Xử lý input (PDF / OCR)** | Mục 2 (B1) & Mục 4 | Snapshot G0 dùng PyMuPDF native; tách riêng lớp phát hiện trang scan/OCR (`extract.py`, `page_artifacts.py`) để không trộn dữ liệu. |
| **Chunking** | Mục 2 (B1) & Mục 4 | Cắt theo ranh giới `Điều` (`dieu_bounded_single` / `dieu_bounded_sliding`, cửa sổ 500/80 đơn vị khoảng trắng); tài liệu không có cấu trúc Điều rơi về `sliding_window_fallback`. |
| **Embedding tiếng Việt** | Mục 2 (B3) | `BAAI/bge-m3` chạy local offline, vector 1024 chiều, chuẩn hóa L2 để dùng FAISS `IndexFlatIP` (tích vô hướng = cosine), có cache `.npz` băm theo nội dung model + chunk. |
| **BM25** | Mục 2 (B2) | `BM25Okapi`, tách từ regex `\w+` chữ thường; chỉ trực tiếp danh sách token và điểm IDF từng token trên corpus 156 chunk. |
| **Dense** | Mục 2 (B3) & Mục 3 | Bắt tốt câu diễn đạt khác từ vựng nguồn (ví dụ câu `F13`, `F27`) nhưng có thể xếp hạng lệch khi cần khớp mã/số chính xác. |
| **RRF** | Mục 2 (B4) | Hợp nhất theo thứ hạng `1/(60+r1) + 1/(60+r2)` lấy 50 ứng viên/nhánh; không cộng trực tiếp điểm BM25 và cosine vì khác thang đo; bảng B4 có `assert` khớp điểm retriever thật. |
| **Reranker (vì sao tắt mặc định)** | Mục 3 (nhấn `r`) | `BGE-Reranker-v2-m3` chỉ bật đối chứng lazy ở Mục 3 và giải phóng VRAM ngay sau khi chấm; tắt mặc định ở cấu hình chốt để giữ thời gian phản hồi nhanh và tránh tranh chấp VRAM 6 GB với Ollama. |
| **Prompt & JSON Schema** | Mục 2 (B5 & B6) | Bọc nguồn trong thẻ `<source_text>` chống prompt injection; `scope_schema` dùng `oneOf` 2 nhánh cứng: `abstain=true` bắt buộc `citation_ids=[]`, `abstain=false` bắt buộc `≥1` citation trong tập `{S1..S5}`. |
| **Trích dẫn** | Mục 1 & Mục 2 (B7, B8) | Hệ thống kiểm tra tự động cú pháp JSON, schema và mã `[Sx]` tồn tại trong ngữ cảnh; luôn nhắc rõ *mức hỗ trợ ngữ nghĩa chưa xác nhận* và mở trang PDF gốc kiểm chứng. |
| **Từ chối (`model_abstained`)** | Mục 1 (D04) & Mục 2 (B6, B7) | Điểm RRF không có ngưỡng tự nhiên phân biệt câu ngoài phạm vi, nên quyết định từ chối đặt ở bước sinh với nhánh `abstain=true`; phân biệt rõ `model_abstained` (màu vàng) với lỗi kỹ thuật `invalid_*` (màu đỏ). |
| **Đánh giá & lỗi metadata** | Mục 2 (B4 — D02) & Mục 4 (`c0006`) | Tách đánh giá truy xuất (Hit@5/MRR) với đánh giá câu trả lời (như D03 thiếu điều kiện, D05 gộp khái niệm); chỉ trực tiếp cảnh báo hiển thị lỗi nhận diện `"Điều 15 của Quy chế này"` trên Bảng 1 (không sửa dữ liệu G0). |

---

## (e) Xử lý sự cố nhanh

- **Ollama chưa bật / tắt giữa chừng**: Ứng dụng KHÔNG sập — nếu tắt lúc khởi động sẽ tự vào chế độ `CHỈ TRUY XUẤT`; nếu tắt giữa chừng sẽ báo `LỖI KỸ THUẬT (LLM)` và vẫn giữ bảng Top-5 nguồn. Cách xử lý: mở ứng dụng Ollama, vào Mục 5 để kiểm tra lại trạng thái `✓`.
- **Máy bật proxy/VPN làm lỗi kết nối `127.0.0.1:11434`**: Ứng dụng đã tự thêm `127.0.0.1,localhost,::1` vào `NO_PROXY` và dùng `ProxyHandler({})` khi kiểm tra sức khỏe.
- **Thiếu VRAM GPU (RTX 3060 6 GB)**: Ứng dụng tự chuyển BGE-M3 sang CPU trước khi gọi Ollama (`keep_alive=0`); nếu CUDA OOM khi nhúng, tự động chuyển sang CPU và thông báo trên màn hình.
- **Thiếu file PDF trong `data/raw`**: Chức năng mở trang PDF sẽ báo lỗi rõ ràng, không làm sập phiên demo.
- **Terminal hẹp (< 100 cột)**: Hệ thống tự in cảnh báo khuyên phóng to cửa sổ; tất cả bảng dùng `expand=False` và rút gọn `Chunk ID` để không tràn viền.
- **Muốn dừng ngang một bước / hủy câu đang gõ**: Nhấn `Ctrl+C` — ứng dụng bắt tín hiệu an toàn và quay về Menu chính.
- **Log phiên chạy**: Tự động lưu JSON ngoài repo tại `D:\RAG\private_eval\demo_sessions\<ngày-giờ>` (tuyệt đối không đưa vào Git).
