"""filters 的单元测试(里程碑 2)。

覆盖 SPEC 第 8 节 filter 相关场景:规范化后无变更 + 每种 filter,外加
链层的三条已定架构决策 —— 过滤后 stats 重算为幸存计数 + 分桶、first_run
跳过整条链、normalize 只判等价不改值(不改写 Change、不碰快照)。

不依赖 fixtures:直接构造 Change/DiffResult,断言顺序无关。
"""

from datetime import datetime, timezone

import pytest

from watchtower.filters import (
    IgnoreTransitionsFilter,
    apply_filters,
    build_filters,
)
from watchtower.models import Change, DiffResult

DT = datetime(2026, 8, 1, 21, 30, tzinfo=timezone.utc)


def make_result(changes: list[Change], *, first_run: bool = False) -> DiffResult:
    """按 compute_diff 的产物形状构造 DiffResult(stats 为过滤前计数)。"""
    stats = {
        "added": sum(1 for c in changes if c.kind == "added"),
        "removed": sum(1 for c in changes if c.kind == "removed"),
        "modified": sum(1 for c in changes if c.kind == "modified"),
        "filtered": 0,
    }
    if first_run:
        stats["first_run"] = 1
    return DiffResult(
        source_id="clinicaltrials",
        old_taken_at=None if first_run else DT,
        new_taken_at=DT,
        changes=changes,
        stats=stats,
    )


def modified(key: str, field: str, old, new) -> Change:
    return Change(kind="modified", key=key, field=field, old_value=old, new_value=new)


# ── normalize_whitespace ───────────────────────────────────────────────

def test_normalize_whitespace_drops_whitespace_only_change():
    """'PHASE2' vs 'PHASE2 ' 规范化后等价 → 丢弃,计入 filtered 与分桶。"""
    changes = [modified("NCT001", "phase", "PHASE2", "PHASE2 ")]
    result = make_result(changes)

    out = apply_filters(result, build_filters([{"type": "normalize_whitespace"}]))

    assert out.changes == []
    assert out.stats["modified"] == 0
    assert out.stats["filtered"] == 1
    assert out.stats["filtered:normalize_whitespace"] == 1


def test_normalize_whitespace_collapses_internal_runs():
    """内部连续空白压成单个空格后等价也丢弃。"""
    changes = [modified("NCT001", "title", "a  b\tc", "a b c")]
    result = make_result(changes)

    out = apply_filters(result, build_filters([{"type": "normalize_whitespace"}]))

    assert out.changes == []
    assert out.stats["filtered"] == 1


def test_normalize_whitespace_keeps_genuine_text_change():
    """规范化后仍不等 → 保留,且不改写值(证明只判等价不改值)。"""
    changes = [modified("NCT001", "status", "RECRUITING", "TERMINATED")]
    result = make_result(changes)

    out = apply_filters(result, build_filters([{"type": "normalize_whitespace"}]))

    assert len(out.changes) == 1
    kept = out.changes[0]
    assert kept.old_value == "RECRUITING"
    assert kept.new_value == "TERMINATED"
    assert out.stats == {"added": 0, "removed": 0, "modified": 1, "filtered": 0}


def test_normalize_whitespace_does_not_mutate_original_change():
    """带前后空白但两侧确有实质差异:保留,且原 Change 的值一字不改。"""
    changes = [modified("NCT001", "title", " old name ", "new  name")]
    result = make_result(changes)

    out = apply_filters(result, build_filters([{"type": "normalize_whitespace"}]))

    assert len(out.changes) == 1
    assert out.changes[0].old_value == " old name "  # 原样,未被规范化改写
    assert out.changes[0].new_value == "new  name"


def test_normalize_whitespace_ignores_non_str_values():
    """非 str 值不受影响:120 vs 500 原样保留(diff 已保证 old != new)。"""
    changes = [modified("NCT002", "enrollmentCount", 120, 500)]
    result = make_result(changes)

    out = apply_filters(result, build_filters([{"type": "normalize_whitespace"}]))

    assert len(out.changes) == 1


# ── ignore_fields ──────────────────────────────────────────────────────

def test_ignore_fields_drops_listed_field_only():
    changes = [
        modified("NCT001", "lastUpdatePostDate", "2026-07-01", "2026-08-01"),
        modified("NCT001", "overallStatus", "RECRUITING", "TERMINATED"),
    ]
    result = make_result(changes)

    out = apply_filters(
        result,
        build_filters([{"type": "ignore_fields", "fields": ["lastUpdatePostDate"]}]),
    )

    assert [c.field for c in out.changes] == ["overallStatus"]
    assert out.stats["modified"] == 1
    assert out.stats["filtered"] == 1
    assert out.stats["filtered:ignore_fields"] == 1


def test_ignore_fields_leaves_added_and_removed_untouched():
    """added/removed 无 field,永不被 ignore_fields 命中。"""
    changes = [
        Change(kind="added", key="NCT003"),
        Change(kind="removed", key="NCT002"),
        modified("NCT001", "phase", "PHASE1", "PHASE2"),
    ]
    result = make_result(changes)

    out = apply_filters(
        result, build_filters([{"type": "ignore_fields", "fields": ["phase"]}])
    )

    kinds = sorted(c.kind for c in out.changes)
    assert kinds == ["added", "removed"]
    assert out.stats == {
        "added": 1,
        "removed": 1,
        "modified": 0,
        "filtered": 1,
        "filtered:ignore_fields": 1,
    }


# ── ignore_transitions ─────────────────────────────────────────────────

def test_ignore_transitions_drops_exact_match():
    changes = [
        modified("NCT001", "overallStatus", "RECRUITING", "ACTIVE_NOT_RECRUITING"),
    ]
    result = make_result(changes)

    out = apply_filters(
        result,
        build_filters(
            [
                {
                    "type": "ignore_transitions",
                    "field": "overallStatus",
                    "from": "RECRUITING",
                    "to": "ACTIVE_NOT_RECRUITING",
                }
            ]
        ),
    )

    assert out.changes == []
    assert out.stats["filtered:ignore_transitions"] == 1


def test_ignore_transitions_keeps_different_target():
    """同字段但迁移目标不同(→ TERMINATED)→ 保留。"""
    changes = [modified("NCT001", "overallStatus", "RECRUITING", "TERMINATED")]
    result = make_result(changes)

    out = apply_filters(
        result,
        build_filters(
            [
                {
                    "type": "ignore_transitions",
                    "field": "overallStatus",
                    "from": "RECRUITING",
                    "to": "ACTIVE_NOT_RECRUITING",
                }
            ]
        ),
    )

    assert len(out.changes) == 1
    assert out.stats["filtered"] == 0


def test_ignore_transitions_from_alias_populates_field():
    """配置键 'from' 经 alias 落到 from_value,可正常访问。"""
    f = IgnoreTransitionsFilter.model_validate(
        {"type": "ignore_transitions", "field": "s", "from": "A", "to": "B"}
    )
    assert f.from_value == "A"
    assert f.to == "B"


# ── only_kinds ─────────────────────────────────────────────────────────

def test_only_kinds_keeps_listed_kinds():
    changes = [
        Change(kind="added", key="NCT003"),
        Change(kind="removed", key="NCT002"),
        modified("NCT001", "phase", "PHASE1", "PHASE2"),
    ]
    result = make_result(changes)

    out = apply_filters(
        result, build_filters([{"type": "only_kinds", "kinds": ["added", "modified"]}])
    )

    assert sorted(c.kind for c in out.changes) == ["added", "modified"]
    assert out.stats == {
        "added": 1,
        "removed": 0,
        "modified": 1,
        "filtered": 1,
        "filtered:only_kinds": 1,
    }


# ── 链流转:顺序、幸存计数重算、分桶 ───────────────────────────────────

def test_chain_applies_in_order_and_recomputes_survivor_stats():
    changes = [
        Change(kind="added", key="NCT003"),
        Change(kind="removed", key="NCT002"),
        modified("NCT001", "lastUpdatePostDate", "2026-07-01", "2026-08-01"),
        modified("NCT001", "phase", "PHASE2", "PHASE2 "),
        modified("NCT001", "overallStatus", "RECRUITING", "TERMINATED"),
    ]
    result = make_result(changes)

    out = apply_filters(
        result,
        build_filters(
            [
                {"type": "normalize_whitespace"},  # 杀 phase 空白差
                {"type": "ignore_fields", "fields": ["lastUpdatePostDate"]},  # 杀该字段
                {"type": "only_kinds", "kinds": ["added", "modified"]},  # 杀 removed
            ]
        ),
    )

    # 幸存:added(NCT003) + modified(overallStatus)
    assert sorted((c.kind, c.field) for c in out.changes) == [
        ("added", None),
        ("modified", "overallStatus"),
    ]
    # 头部数字 = 幸存计数,与逐条列表一致
    assert out.stats["added"] == 1
    assert out.stats["removed"] == 0
    assert out.stats["modified"] == 1
    # 分桶:每条规则各杀了多少
    assert out.stats["filtered"] == 3
    assert out.stats["filtered:normalize_whitespace"] == 1
    assert out.stats["filtered:ignore_fields"] == 1
    assert out.stats["filtered:only_kinds"] == 1


def test_no_filters_still_recomputes_stats_without_buckets():
    """空规则链:幸存 = 全部,filtered=0,不产生任何分桶键。"""
    changes = [modified("NCT001", "phase", "PHASE1", "PHASE2")]
    result = make_result(changes)

    out = apply_filters(result, [])

    assert out.stats == {"added": 0, "removed": 0, "modified": 1, "filtered": 0}


def test_rule_that_drops_nothing_creates_no_bucket():
    """规则命中 0 条时不产生 filtered:{type} 空桶(仪表盘只显示杀过东西的)。"""
    changes = [modified("NCT001", "overallStatus", "RECRUITING", "TERMINATED")]
    result = make_result(changes)

    out = apply_filters(
        result, build_filters([{"type": "ignore_fields", "fields": ["phase"]}])
    )

    assert out.stats == {"added": 0, "removed": 0, "modified": 1, "filtered": 0}
    assert "filtered:ignore_fields" not in out.stats


# ── first_run 跳过整条链 ───────────────────────────────────────────────

def test_first_run_bypasses_filter_chain():
    """首次运行只有基线;即便配了会清零 added 的 only_kinds,也原样返回。"""
    changes = [Change(kind="added", key="NCT001"), Change(kind="added", key="NCT002")]
    result = make_result(changes, first_run=True)

    out = apply_filters(
        result, build_filters([{"type": "only_kinds", "kinds": ["modified"]}])
    )

    assert out is result  # 原样返回,未构造新对象
    assert len(out.changes) == 2
    assert out.stats["added"] == 2
    assert out.stats["first_run"] == 1
    assert out.stats["filtered"] == 0


# ── build_filters:配置校验 ─────────────────────────────────────────────

def test_build_filters_unknown_type_raises():
    with pytest.raises(ValueError, match="未知 filter type"):
        build_filters([{"type": "no_such_filter"}])


def test_build_filters_missing_type_raises():
    with pytest.raises(ValueError, match="缺少 type"):
        build_filters([{"fields": ["x"]}])


def test_build_filters_rejects_unknown_config_key():
    """extra=forbid:拼错的配置键在启动期报错,而非被静默忽略。"""
    with pytest.raises(Exception):
        build_filters([{"type": "ignore_fields", "field": ["x"]}])  # 应为 fields


def test_build_filters_rejects_wrong_field_type():
    with pytest.raises(Exception):
        build_filters([{"type": "ignore_fields", "fields": "not-a-list"}])
