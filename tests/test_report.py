"""render 的单元测试(里程碑 3)。

覆盖三种形态(常规/首次/无变更),并钉住两条决策:头部数字取幸存计数、
时间戳带 UTC 后缀且不换算。
"""

from datetime import datetime, timezone

from watchtower.models import Change, DiffResult
from watchtower.report import _format_ts, render

NEW_TS = datetime(2026, 8, 1, 21, 30, tzinfo=timezone.utc)
OLD_TS = datetime(2026, 7, 31, 21, 30, tzinfo=timezone.utc)


def make_result(changes, stats, *, old_ts=OLD_TS) -> DiffResult:
    return DiffResult(
        source_id="clinicaltrials",
        old_taken_at=old_ts,
        new_taken_at=NEW_TS,
        changes=changes,
        stats=stats,
    )


def test_format_ts_marks_utc_without_conversion():
    # 非 UTC 时区传进来也只按其挂载值格式化?不——数据层保证是 UTC;这里
    # 验证的是"标注 UTC 后缀、格式固定",输入本就是 UTC。
    assert _format_ts(NEW_TS) == "2026-08-01 21:30 UTC"


def test_render_normal_matches_spec_layout():
    changes = [
        Change(kind="added", key="NCT003"),
        Change(kind="removed", key="NCT004"),
        Change(
            kind="modified",
            key="NCT001",
            field="overallStatus",
            old_value="RECRUITING",
            new_value="TERMINATED",
        ),
    ]
    stats = {"added": 1, "removed": 1, "modified": 1, "filtered": 5}
    text = render(make_result(changes, stats))

    assert text == (
        "━━ [clinicaltrials] 2026-08-01 21:30 UTC ━━\n"
        "对比基线: 2026-07-31 21:30 UTC\n"
        "新增 1 | 删除 1 | 变更 1 | 已过滤 5\n"
        "\n"
        "[新增] NCT003\n"
        "[删除] NCT004\n"
        "[变更] NCT001 · overallStatus: RECRUITING → TERMINATED"
    )


def test_render_first_run_only_summary():
    changes = [Change(kind="added", key="NCT001"), Change(kind="added", key="NCT002")]
    stats = {"added": 2, "removed": 0, "modified": 0, "filtered": 0, "first_run": 1}
    result = DiffResult(
        source_id="clinicaltrials",
        old_taken_at=None,
        new_taken_at=NEW_TS,
        changes=changes,
        stats=stats,
    )
    text = render(result)

    assert text == "━━ [clinicaltrials] 2026-08-01 21:30 UTC ━━\n首次运行,基线 2 条"


def test_render_no_changes_single_line_with_filtered():
    stats = {"added": 0, "removed": 0, "modified": 0, "filtered": 3}
    text = render(make_result([], stats))

    assert text == "━━ [clinicaltrials] 2026-08-01 21:30 UTC ━━ 无变更 (已过滤 3)"


def test_render_header_and_baseline_both_carry_utc_suffix():
    stats = {"added": 0, "removed": 0, "modified": 1, "filtered": 0}
    changes = [
        Change(kind="modified", key="NCT001", field="phase", old_value="P1", new_value="P2")
    ]
    text = render(make_result(changes, stats))

    assert text.count("UTC") == 2  # header + 对比基线 两处统一
