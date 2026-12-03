"""Ghi log JSON từng lượt hỏi của phiên demo ra thư mục ngoài repo.

Tách biệt hoàn toàn khỏi Git để lưu cấu hình, chunk_id, điểm, trạng thái, thời gian và câu trả lời
phục vụ đối chiếu sau buổi demo mà không làm rò rỉ dữ liệu nguồn vào kho mã.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from rag_hcmute.console_app import PROJECT_ROOT

DEFAULT_LOG_ROOT = Path(r"D:\RAG\private_eval\demo_sessions")


def _ensure_outside_repo(path: Path, repo_root: Path = PROJECT_ROOT) -> None:
    resolved = path.resolve()
    root = repo_root.resolve()
    if resolved == root or root in resolved.parents:
        raise ValueError(f"Thư mục log phiên demo phải nằm ngoài repo Git: {resolved}")


class SessionLogger:
    """Quản lý thư mục log theo dấu thời gian cho một phiên chạy demo."""

    def __init__(
        self,
        log_root: Path = DEFAULT_LOG_ROOT,
        *,
        session_id: str | None = None,
        repo_root: Path = PROJECT_ROOT,
    ) -> None:
        _ensure_outside_repo(log_root, repo_root=repo_root)
        self.session_id = session_id or datetime.now().strftime("%Y%m%d_%H%M%S")
        self.session_dir = log_root / self.session_id
        self._turn_index = 0

    def record_turn(self, payload: dict[str, Any]) -> Path:
        """Lưu một lượt hỏi ra tệp turn_NNN.json và trả về đường dẫn tệp."""
        self.session_dir.mkdir(parents=True, exist_ok=True)
        self._turn_index += 1
        out_path = self.session_dir / f"turn_{self._turn_index:03d}.json"
        record = {
            "session_id": self.session_id,
            "turn": self._turn_index,
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            **payload,
        }
        out_path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
        return out_path
