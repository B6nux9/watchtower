"""数据模型(SPEC 第 3 节)。

五个模块之间只通过这些结构通信,单向数据流。M1 只定义,不产出 Record
(那是 adapter 的活,M4)。

约定:所有 datetime 一律 tz-aware UTC。naive datetime 在模型层直接拒绝
—— 双机(Windows 本地时区 + macOS)下,若混入 naive 本地时间,快照文件名
的时间线会互相穿插,load_latest 取到的"最新"就不可靠。adapter 统一用
datetime.now(timezone.utc)。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, field_validator


def _require_aware(value: datetime) -> datetime:
    """拒绝 naive datetime;tz-aware(任意时区)放行,由 store 统一转 UTC。"""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime 必须 tz-aware(UTC);naive datetime 被拒绝")
    return value


class Record(BaseModel):
    """adapter 输出的统一记录格式。"""

    key: str
    fields: dict[str, Any]
    raw: dict[str, Any] | None = None
    fetched_at: datetime

    _fetched_at_aware = field_validator("fetched_at")(_require_aware)


class Snapshot(BaseModel):
    """某源某时刻的全量快照:key -> 被监控字段。"""

    source_id: str
    taken_at: datetime
    records: dict[str, dict[str, Any]]

    _taken_at_aware = field_validator("taken_at")(_require_aware)


class Change(BaseModel):
    """单条变更;added/removed 时后三个字段留空。"""

    kind: Literal["added", "removed", "modified"]
    key: str
    field: str | None = None
    old_value: Any | None = None
    new_value: Any | None = None


class DiffResult(BaseModel):
    """一次对比的完整结果。"""

    source_id: str
    old_taken_at: datetime | None
    new_taken_at: datetime
    changes: list[Change]
    stats: dict[str, int]
