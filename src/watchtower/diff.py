"""Diff Engine(SPEC 第 4.3 节)。

方案 A:值比较只做裸 `==`,不做任何规范化。规范化消除噪音是 filter 层
(M2)的职责,diff 层对 filter 零依赖。
"""

from __future__ import annotations

from .models import Change, DiffResult, Snapshot


def compute_diff(old: Snapshot | None, new: Snapshot) -> DiffResult:
    """对比两份快照,产出结构化 diff。

    - old is None(首次运行):所有记录标记 added,stats 额外带 first_run=1
    - key 在 new 不在 old → added
    - key 在 old 不在 new → removed
    - key 都在、某 field 值不等 → 每个变化的 field 一条 modified

    已知边缘情况(MVP 不处理):modified 只遍历 new 的字段,某字段"在旧
    快照有、新快照没有"时不产出任何 Change,静默略过。watch_fields 是固定
    配置,正常不触发;但改了 watch_fields 或 API 停返某字段时会遇到。
    """
    changes: list[Change] = []
    stats = {"added": 0, "removed": 0, "modified": 0, "filtered": 0}

    if old is None:
        for key in new.records:
            changes.append(Change(kind="added", key=key))
        stats["added"] = len(new.records)
        stats["first_run"] = 1
        return DiffResult(
            source_id=new.source_id,
            old_taken_at=None,
            new_taken_at=new.taken_at,
            changes=changes,
            stats=stats,
        )

    old_records = old.records
    new_records = new.records

    for key in new_records:
        if key not in old_records:
            changes.append(Change(kind="added", key=key))
            stats["added"] += 1

    for key in old_records:
        if key not in new_records:
            changes.append(Change(kind="removed", key=key))
            stats["removed"] += 1

    for key in new_records:
        if key not in old_records:
            continue
        old_fields = old_records[key]
        new_fields = new_records[key]
        for field in new_fields:
            if old_fields.get(field) != new_fields[field]:
                changes.append(
                    Change(
                        kind="modified",
                        key=key,
                        field=field,
                        old_value=old_fields.get(field),
                        new_value=new_fields[field],
                    )
                )
                stats["modified"] += 1

    return DiffResult(
        source_id=new.source_id,
        old_taken_at=old.taken_at,
        new_taken_at=new.taken_at,
        changes=changes,
        stats=stats,
    )
