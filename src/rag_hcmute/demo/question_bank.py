"""Đọc và hiển thị ngân hàng câu hỏi mẫu cho buổi vấn đáp.

Các câu hỏi được chọn từ bộ câu hỏi đã có trong dự án, chỉ kèm metadata vị trí nguồn tham chiếu
(nhãn nháp) để đối chiếu PDF, không chứa toàn văn nguồn hay thông tin cá nhân.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from rich.console import Console
from rich.table import Table

from rag_hcmute.console_app import PROJECT_ROOT
from rag_hcmute.ingestion.chunk import Chunk

DEFAULT_SAMPLE_QUESTIONS_PATH = PROJECT_ROOT / "data/demo/sample_questions.json"

GROUP_LABELS = {
    "demo_chinh": "5 câu DEMO.md",
    "doc_bang": "Đọc bảng",
    "nhieu_dieu_kien": "Nhiều điều kiện",
    "khac_tu_vung": "Khác từ vựng nguồn",
    "thieu_can_cu": "Thiếu căn cứ / ngoài phạm vi",
}


@dataclass(frozen=True)
class ReferenceLocation:
    document_id: str
    section: str
    pdf_pages: tuple[int, ...]

    @property
    def label(self) -> str:
        if len(self.pdf_pages) == 1:
            page_str = f"tr. {self.pdf_pages[0]}"
        else:
            page_str = f"tr. {self.pdf_pages[0]}–{self.pdf_pages[-1]}"
        return f"{self.document_id} | {self.section} | PDF {page_str}"

    def matches_chunk(self, chunk: Chunk) -> bool:
        """Kiểm tra một chunk có giao với tài liệu và trang PDF tham chiếu hay không."""
        if chunk.document_id != self.document_id:
            return False
        return any(chunk.pdf_page_start <= page <= chunk.pdf_page_end for page in self.pdf_pages)


@dataclass(frozen=True)
class SampleQuestion:
    id: str
    question: str
    group: str
    reference_location: ReferenceLocation | None
    answerable: bool
    draft_note: str

    @property
    def group_label(self) -> str:
        return GROUP_LABELS.get(self.group, self.group)

    @property
    def location_summary(self) -> str:
        if self.reference_location is None:
            return "(không có trong kho — cần từ chối)"
        return self.reference_location.label


def load_sample_questions(path: Path = DEFAULT_SAMPLE_QUESTIONS_PATH) -> list[SampleQuestion]:
    """Đọc danh sách câu hỏi mẫu từ tệp JSON và kiểm tra cấu trúc tối thiểu."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not raw:
        raise ValueError("Ngân hàng câu hỏi mẫu phải là danh sách JSON không rỗng.")
    questions: list[SampleQuestion] = []
    seen_ids: set[str] = set()
    for row in raw:
        qid = str(row["id"]).strip()
        if not qid or qid in seen_ids:
            raise ValueError(f"Mã câu hỏi không hợp lệ hoặc bị trùng: {qid!r}")
        seen_ids.add(qid)
        ref_raw = row.get("reference_location")
        ref: ReferenceLocation | None = None
        if ref_raw is not None:
            pages = tuple(int(p) for p in ref_raw["pdf_pages"])
            if not pages or any(p < 1 for p in pages):
                raise ValueError(f"Trang PDF tham chiếu không hợp lệ ở câu {qid}.")
            ref = ReferenceLocation(
                document_id=str(ref_raw["document_id"]).strip(),
                section=str(ref_raw["section"]).strip(),
                pdf_pages=pages,
            )
        questions.append(
            SampleQuestion(
                id=qid,
                question=str(row["question"]).strip(),
                group=str(row["group"]).strip(),
                reference_location=ref,
                answerable=bool(row["answerable"]),
                draft_note=str(row.get("draft_note", "Nhãn tham chiếu nháp.")).strip(),
            )
        )
    return questions


def render_question_bank_table(questions: list[SampleQuestion]) -> Table:
    """Dựng bảng Rich liệt kê ngân hàng câu hỏi mẫu kèm nhóm và vị trí nguồn (nháp)."""
    table = Table(
        title="Ngân hàng câu hỏi mẫu (nhãn tham chiếu nháp, không phải chấm của người)",
        show_lines=False,
        expand=False,
    )
    table.add_column("#", justify="right", width=3, style="bold cyan")
    table.add_column("Mã", width=6, style="bold")
    table.add_column("Nhóm", max_width=16, overflow="ellipsis")
    table.add_column("Câu hỏi", max_width=40, overflow="ellipsis")
    table.add_column("Nguồn tham chiếu (nháp)", style="dim", max_width=26, overflow="ellipsis")
    for idx, item in enumerate(questions, start=1):
        table.add_row(str(idx), item.id, item.group_label, item.question, item.location_summary)
    return table


def prompt_select_question(
    console: Console,
    questions: list[SampleQuestion],
) -> tuple[str, SampleQuestion | None] | None:
    """Cho người dùng chọn câu từ ngân hàng mẫu hoặc tự gõ câu hỏi; trả None nếu quay về menu."""
    console.print(render_question_bank_table(questions))
    console.print(
        "[dim]Nhập số thứ tự (1–{n}) hoặc mã câu (vd. D01), gõ trực tiếp câu hỏi bất kỳ, "
        "hoặc gõ [bold]0[/bold] / [bold]:b[/bold] để quay lại menu.[/dim]".format(n=len(questions))
    )
    by_id = {q.id.upper(): q for q in questions}
    while True:
        try:
            raw = console.input("[bold cyan]Chọn câu hoặc nhập câu hỏi>[/bold cyan] ").strip()
        except (EOFError, KeyboardInterrupt):
            return None
        if not raw:
            console.print("[yellow]Câu hỏi đang trống. Vui lòng nhập nội dung hoặc gõ 0 để quay lại.[/yellow]")
            continue
        if raw.lower() in {"0", ":b", ":back", "back", ":m", "menu"}:
            return None
        if raw.isdigit():
            idx = int(raw)
            if 1 <= idx <= len(questions):
                chosen = questions[idx - 1]
                return chosen.question, chosen
            console.print(f"[yellow]Số thứ tự không hợp lệ (chọn 1–{len(questions)}).[/yellow]")
            continue
        if raw.upper() in by_id:
            chosen = by_id[raw.upper()]
            return chosen.question, chosen
        return raw, None
