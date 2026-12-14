"""Domain objects."""
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

_RELATIVE_RE = re.compile(r"^\+(\d+)([dhw])$")


@dataclass
class Task:
    id: str
    title: str
    notes: str = ""
    due: datetime | None = None
    done: bool = False
    tags: list = field(default_factory=list)
    updated_at: float = 0.0

    def to_dict(self) -> dict:
        return {"id": self.id, "title": self.title, "notes": self.notes,
                "due": self.due.isoformat() if self.due else None,
                "done": self.done, "tags": list(self.tags), "updated_at": self.updated_at}


def parse_due(text: str, now: datetime) -> datetime | None:
    """把用户输入的截止时间转成 datetime：支持 2024-05-01、2024-05-01 18:00，
    以及 +3d / +12h / +1w 这种相对写法；空字符串表示没有截止时间。"""
    text = (text or "").strip()
    if not text:
        return None
    m = _RELATIVE_RE.match(text)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        delta = {"d": timedelta(days=n), "h": timedelta(hours=n), "w": timedelta(weeks=n)}[unit]
        return now + delta
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ValueError(f"unrecognised due date: {text!r}")
