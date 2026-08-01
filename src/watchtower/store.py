"""Snapshot Store(SPEC 第 4.2 节)。

存 data/snapshots/{source_id}/{ts}.json,保留全部历史(MVP 不清理)。

文件名用紧凑 UTC 时间戳,固定三属性 —— UTC、固定宽度、零填充 —— 使
字符串排序 == 时间排序,load_latest 按文件名排即可靠取最新。加微秒还
顺带避免同一秒内跑两次撞名。taken_at 的完整精度仍存于 JSON 内部,文件
名只是索引,不承担精度职责。Windows 文件名不允许冒号,故不能直接用
ISO8601。
"""

from __future__ import annotations

import os
from datetime import timezone
from pathlib import Path

from .models import Snapshot

_TS_FORMAT = "%Y%m%dT%H%M%S%fZ"  # 例:20260801T213000000000Z


class SnapshotStore:
    def __init__(self, base_dir: Path) -> None:
        """base_dir 为 data/ 根;快照落在 base_dir/snapshots/{source_id}/ 下。"""
        self._base_dir = Path(base_dir)

    def _source_dir(self, source_id: str) -> Path:
        return self._base_dir / "snapshots" / source_id

    def load_latest(self, source_id: str) -> Snapshot | None:
        """取该源最新一份快照;目录不存在或无快照返回 None。"""
        source_dir = self._source_dir(source_id)
        if not source_dir.is_dir():
            return None
        files = sorted(
            p for p in source_dir.iterdir() if p.is_file() and p.suffix == ".json"
        )
        if not files:
            return None
        return Snapshot.model_validate_json(files[-1].read_text(encoding="utf-8"))

    def save(self, snapshot: Snapshot) -> None:
        """原子写入:先写 .tmp 再 os.replace 覆盖到目标名。"""
        source_dir = self._source_dir(snapshot.source_id)
        source_dir.mkdir(parents=True, exist_ok=True)

        taken_at = snapshot.taken_at
        if taken_at.tzinfo is not None:
            taken_at = taken_at.astimezone(timezone.utc)
        target = source_dir / (taken_at.strftime(_TS_FORMAT) + ".json")

        tmp = source_dir / (target.name + ".tmp")
        tmp.write_text(snapshot.model_dump_json(), encoding="utf-8")
        # os.replace 是跨平台原子覆盖;os.rename 在 Windows 上遇目标已存在会抛异常
        os.replace(tmp, target)
