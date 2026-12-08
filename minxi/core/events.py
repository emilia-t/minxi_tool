"""轻量事件总线：内核向界面/终端回报进度与结果。

内核只 emit，不关心谁在听。GUI 订阅后刷新表格，CLI 订阅后打印。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

Listener = Callable[["Event"], None]

LEVELS = ("info", "ok", "warn", "error")


@dataclass
class Event:
    topic: str
    message: str = ""
    level: str = "info"
    data: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.level not in LEVELS:
            self.level = "info"


class EventBus:
    def __init__(self) -> None:
        self._listeners: dict[str, list[Listener]] = {}

    def on(self, topic: str, fn: Listener) -> Callable[[], None]:
        """订阅。topic 支持 '*' 通配。返回取消订阅的函数。"""
        self._listeners.setdefault(topic, []).append(fn)

        def unsubscribe() -> None:
            bucket = self._listeners.get(topic, [])
            if fn in bucket:
                bucket.remove(fn)

        return unsubscribe

    def emit(self, topic: str, message: str = "", level: str = "info", **data: Any) -> None:
        event = Event(topic=topic, message=message, level=level, data=data)
        for fn in (*self._listeners.get(topic, ()), *self._listeners.get("*", ())):
            fn(event)

    def log(self, message: str, level: str = "info") -> None:
        self.emit("log", message, level)

    def progress(self, done: int, total: int, message: str = "") -> None:
        self.emit("progress", message, done=done, total=total)
