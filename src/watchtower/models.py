"""数据模型(SPEC 第 3 节)。

五个模块之间只通过这些结构通信,单向数据流。M1 只定义,不产出 Record
(那是 adapter 的活,M4)。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel


class Record(BaseModel):
    """adapter 输出的统一记录格式。"""

    key: str
    fields: dict[str, Any]
    raw: dict[str, Any] | None = None
    fetched_at: datetime


class Snapshot(BaseModel):
    """某源某时刻的全量快照:key -> 被监控字段。"""

    source_id: str
    taken_at: datetime
    records: dict[str, dict[str, Any]]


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
