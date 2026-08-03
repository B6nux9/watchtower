"""Reporter(SPEC 第 4.5 节)。

render 是纯函数,只把 DiffResult 拼成 SPEC 4.5 样例那样的文本;投递交给
Notifier。三种形态:常规 / 首次运行(只出摘要)/ 无变更(单行)。

stats 取 M2 apply_filters 重算后的幸存计数,故报告头部数字与下方逐条列表
天然一致。时间戳一律标 UTC 后缀且只标注不换算 —— 进 render 的 datetime
已是 tz-aware UTC(模型层保证),这里直接 strftime,不做任何时区运算。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path

from .models import DiffResult


def _format_ts(dt: datetime) -> str:
    """UTC datetime → '2026-08-01 21:30 UTC'。只标注,不换算。"""
    return dt.strftime("%Y-%m-%d %H:%M UTC")


def render(result: DiffResult) -> str:
    """把一次对比结果渲染为人类可读文本(不含尾换行)。"""
    header = f"━━ [{result.source_id}] {_format_ts(result.new_taken_at)} ━━"

    # 首次运行:只出摘要,不逐条(SPEC 4.3 / 4.5)
    if result.stats.get("first_run"):
        n = result.stats.get("added", len(result.changes))
        return f"{header}\n首次运行,基线 {n} 条"

    # 无变更:单行,附已过滤数(SPEC 4.5)
    if not result.changes:
        filtered = result.stats.get("filtered", 0)
        return f"{header} 无变更 (已过滤 {filtered})"

    lines = [header]
    if result.old_taken_at is not None:
        lines.append(f"对比基线: {_format_ts(result.old_taken_at)}")

    s = result.stats
    lines.append(
        f"新增 {s.get('added', 0)} | 删除 {s.get('removed', 0)} "
        f"| 变更 {s.get('modified', 0)} | 已过滤 {s.get('filtered', 0)}"
    )
    lines.append("")

    # 逐条按 result.changes 顺序输出(顺序由 diff 决定,render 不重排)
    for c in result.changes:
        if c.kind == "added":
            lines.append(f"[新增] {c.key}")
        elif c.kind == "removed":
            lines.append(f"[删除] {c.key}")
        else:  # modified
            lines.append(f"[变更] {c.key} · {c.field}: {c.old_value} → {c.new_value}")

    return "\n".join(lines)


# ── Notifier(SPEC 4.5 预留接口)──────────────────────────────────────────


class BaseNotifier(ABC):
    @abstractmethod
    def send(self, text: str) -> None: ...


class ConsoleNotifier(BaseNotifier):
    """写 stdout;与 stderr 的日志分流,便于 `... 2>/dev/null` 只取报告。"""

    def send(self, text: str) -> None:
        print(text)


class FileNotifier(BaseNotifier):
    """追加写 data/reports/{source_id}.log(日志语义,非原子)。"""

    def __init__(self, base_dir: Path, source_id: str) -> None:
        self._path = Path(base_dir) / "reports" / f"{source_id}.log"

    def send(self, text: str) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as f:
            f.write(text + "\n\n")
