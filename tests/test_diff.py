"""compute_diff 的单元测试(里程碑 1,不碰网络)。

覆盖 SPEC 第 8 节场景:首次运行 / 纯新增 / 纯删除 / 单字段变更 /
多字段变更 / 规范化后无变更。

方案 A 前提:compute_diff 只做裸 `==` 比较,不做任何规范化。规范化
消除噪音是 M2 filter 层的职责,故本文件里「规范化后无变更」这一场景
断言的是 —— diff 层会如实把纯空白差异报成 modified。
"""

import json
from pathlib import Path

from watchtower.diff import compute_diff
from watchtower.models import Change, DiffResult, Snapshot

FIXTURES = Path(__file__).parent / "fixtures"


def load_snapshot(name: str) -> Snapshot:
    """读取 fixtures/{name}.json 并解析为 Snapshot。"""
    data = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return Snapshot.model_validate(data)


def changes_by_kind(result: DiffResult, kind: str) -> list[Change]:
    return [c for c in result.changes if c.kind == kind]


def find_change(result: DiffResult, key: str, field: str | None = None) -> Change:
    """按 key(可选 field)定位唯一一条 Change,便于顺序无关地断言。"""
    matches = [
        c for c in result.changes if c.key == key and (field is None or c.field == field)
    ]
    assert len(matches) == 1, f"expected exactly one change for {key}/{field}, got {matches}"
    return matches[0]


# ── 首次运行 ───────────────────────────────────────────────────────────

def test_first_run_marks_all_added_with_first_run_flag():
    new = load_snapshot("snap_base")

    result = compute_diff(None, new)

    assert result.source_id == "clinicaltrials"
    assert result.old_taken_at is None
    assert result.new_taken_at == new.taken_at
    # 所有记录标记 added(reporter 据 first_run 决定不逐条列,但 changes 仍填充)
    added = changes_by_kind(result, "added")
    assert {c.key for c in added} == {"NCT001", "NCT002"}
    assert result.stats["added"] == 2
    assert result.stats["removed"] == 0
    assert result.stats["modified"] == 0
    assert result.stats["first_run"] == 1


# ── 纯新增 ─────────────────────────────────────────────────────────────

def test_pure_added():
    old = load_snapshot("snap_base")
    new = load_snapshot("snap_added")

    result = compute_diff(old, new)

    assert "first_run" not in result.stats
    assert result.old_taken_at == old.taken_at
    assert result.new_taken_at == new.taken_at
    added = changes_by_kind(result, "added")
    assert [c.key for c in added] == ["NCT003"]
    assert result.stats == {"added": 1, "removed": 0, "modified": 0, "filtered": 0}


# ── 纯删除 ─────────────────────────────────────────────────────────────

def test_pure_removed():
    old = load_snapshot("snap_base")
    new = load_snapshot("snap_removed")

    result = compute_diff(old, new)

    removed = changes_by_kind(result, "removed")
    assert [c.key for c in removed] == ["NCT002"]
    assert result.stats == {"added": 0, "removed": 1, "modified": 0, "filtered": 0}


# ── 单字段变更 ─────────────────────────────────────────────────────────

def test_single_field_modified():
    old = load_snapshot("snap_base")
    new = load_snapshot("snap_modified_single")

    result = compute_diff(old, new)

    change = find_change(result, "NCT001", "overallStatus")
    assert change.kind == "modified"
    assert change.old_value == "RECRUITING"
    assert change.new_value == "TERMINATED"
    assert result.stats == {"added": 0, "removed": 0, "modified": 1, "filtered": 0}


# ── 多字段变更 ─────────────────────────────────────────────────────────

def test_multi_field_modified_emits_one_change_per_field():
    old = load_snapshot("snap_base")
    new = load_snapshot("snap_modified_multi")

    result = compute_diff(old, new)

    enrollment = find_change(result, "NCT002", "enrollmentCount")
    assert enrollment.old_value == 340
    assert enrollment.new_value == 500

    completion = find_change(result, "NCT002", "completionDate")
    assert completion.old_value == "2027-06-01"
    assert completion.new_value == "2027-09-01"

    # 每个变化的 field 一条 modified,共 2 条,均属 NCT002
    modified = changes_by_kind(result, "modified")
    assert len(modified) == 2
    assert all(c.key == "NCT002" for c in modified)
    assert result.stats == {"added": 0, "removed": 0, "modified": 2, "filtered": 0}


# ── 规范化后无变更(方案 A:diff 层不规范化,如实报出) ─────────────────

def test_whitespace_only_difference_is_reported_by_diff():
    """方案 A:compute_diff 只做裸 == 比较,故 'PHASE2' vs 'PHASE2 ' 被判为 modified。

    最终把它当噪音消除是 M2 normalize_whitespace filter 的职责,不在 diff 层。
    """
    old = load_snapshot("snap_base")
    new = load_snapshot("snap_whitespace")

    result = compute_diff(old, new)

    change = find_change(result, "NCT001", "phase")
    assert change.kind == "modified"
    assert change.old_value == "PHASE2"
    assert change.new_value == "PHASE2 "
    assert result.stats == {"added": 0, "removed": 0, "modified": 1, "filtered": 0}
