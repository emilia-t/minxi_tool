"""撤销日志：每次写盘留一条可回放的记录。"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from .config import app_dir


@dataclass
class Journal:
    id: str
    created: str
    root: str
    items: list[dict[str, str]] = field(default_factory=list)
    state: str = "pending"
    mode: str = "move"  # move=已把原文件搬走；copy=只写了副本，原件还在

    @property
    def label(self) -> str:
        return f"{self.id} · {len(self.items)} 项 · {self.state}"


def journal_dir() -> Path:
    return app_dir() / "journal"


def new_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def write_journal(journal: Journal) -> Path:
    directory = journal_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{journal.id}.json"
    path.write_text(
        json.dumps(asdict(journal), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return path


def list_journals(limit: int = 20) -> list[Journal]:
    directory = journal_dir()
    if not directory.is_dir():
        return []
    journals: list[Journal] = []
    for path in sorted(directory.glob("*.json"), reverse=True)[:limit]:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            journals.append(Journal(**raw))
        except (OSError, ValueError, TypeError):
            continue
    return journals


def load_last() -> Journal | None:
    journals = list_journals(limit=1)
    return journals[0] if journals else None


def latest_usable() -> Journal | None:
    """最近一条还能撤销的记录。

    临时目录被清理后，日志里的目标文件已经不存在，这种记录不能拿来撤销，
    否则用户会得到一个「源文件不存在」的莫名报错。
    """
    for item in list_journals(limit=50):
        if item.state != "committed":
            continue
        if any(Path(entry["to"]).exists() for entry in item.items):
            return item
    return None
