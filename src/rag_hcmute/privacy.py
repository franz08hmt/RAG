"""Tiện ích che thông tin liên hệ cá nhân (email, số điện thoại) trên đầu ra màn hình.

Dùng chung cho ứng dụng demo vấn đáp và kịch bản quay video để tránh rò rỉ PII từ Sổ tay sinh viên.
"""
from __future__ import annotations

import re

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"(?<!\d)(?:\+?84|0)(?:[\s.\-]?\d){8,10}(?!\d)")


def mask_contacts(text: str) -> str:
    """Che email và số điện thoại Việt Nam trong chuỗi trước khi hiển thị."""
    return _PHONE.sub("[SĐT đã che]", _EMAIL.sub("[email đã che]", text))


def contains_contacts(text: str) -> bool:
    """Kiểm tra nhanh chuỗi có chứa mẫu email hoặc số điện thoại hay không."""
    return bool(_EMAIL.search(text) or _PHONE.search(text))
