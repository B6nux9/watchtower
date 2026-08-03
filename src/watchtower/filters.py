"""Filter(SPEC 第 4.4 节)。

配置驱动的规则链,按序应用于 DiffResult.changes,把噪音变更丢弃。对
diff/store/adapter 零依赖(验收第 6 条)。

方案 A 前提下 filter 层的语义是「判等价、决定哪些变更值得报」,不是
「改值」:`normalize_whitespace` 对 modified 的 old/new 规范化后比较,相等
即丢弃,但绝不改写 Change 里的值,更不碰快照 —— 快照永存原始值。

过滤后 stats 重算为幸存计数:added/removed/modified = 过滤后幸存条数,
filtered = 被丢总数,另加按规则名分桶 `filtered:{type}`(仅在该规则丢过
东西时出现),供 M5 仪表盘看"每条规则各杀了多少"。首次运行只有基线、无
变更可过滤,`apply_filters` 见 first_run 标志即原样返回。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .models import Change, DiffResult

# ── Filter 契约 ────────────────────────────────────────────────────────
#
# 统一签名 list[Change] -> list[Change](而非 per-Change 谓词):三个"丢弃
# 型"规则本可用谓词,但 normalize_whitespace 是"规范化后再决定丢弃",谓词
# 表达不了这个收敛,列表级签名能覆盖全部四种。链层用 before-after 计过滤数。
#
# 每个 filter 是 pydantic 模型:配置即字段,坏配置在构造期就抛(SPEC §5
# 要求配置校验失败即退出)。extra="forbid" 让拼错的配置键在启动期报错,
# 而非被静默忽略。


class Filter(BaseModel):
    """所有 filter 的基类;子类用 Literal 覆盖 type 并实现 apply。"""

    model_config = ConfigDict(extra="forbid")

    type: str

    def apply(self, changes: list[Change]) -> list[Change]:
        raise NotImplementedError


class PredicateFilter(Filter):
    """纯"丢弃型"规则的基类:子类只写 keep(),apply 统一按谓词筛。"""

    def keep(self, change: Change) -> bool:
        raise NotImplementedError

    def apply(self, changes: list[Change]) -> list[Change]:
        return [c for c in changes if self.keep(c)]


# ── 注册机制 ────────────────────────────────────────────────────────────
#
# 装饰器 + 字符串注册表:满足 SPEC「设计上允许后续注册新类型」,且不像
# pydantic 判别联合那样是闭集 —— 加新类型只需 @register,不改任何现有定义。

_REGISTRY: dict[str, type[Filter]] = {}


def register(type_name: str):
    def deco(cls: type[Filter]) -> type[Filter]:
        _REGISTRY[type_name] = cls
        return cls

    return deco


def build_filters(specs: list[dict[str, Any]]) -> list[Filter]:
    """把配置里的 filter 列表构造成 Filter 实例;未知 type 或坏配置立即抛。"""
    filters: list[Filter] = []
    for spec in specs:
        if "type" not in spec:
            raise ValueError(f"filter 配置缺少 type 字段:{spec!r}")
        type_name = spec["type"]
        cls = _REGISTRY.get(type_name)
        if cls is None:
            raise ValueError(
                f"未知 filter type: {type_name!r};已注册:{sorted(_REGISTRY)}"
            )
        # model_validate 走 pydantic 校验(含 extra=forbid、字段类型、from 别名)
        filters.append(cls.model_validate(spec))
    return filters


# ── 链流转 ──────────────────────────────────────────────────────────────


def apply_filters(result: DiffResult, filters: list[Filter]) -> DiffResult:
    """按序应用规则链,返回新的 DiffResult(不原地改,保持单向数据流)。

    stats 重算:added/removed/modified = 幸存计数,filtered = 被丢总数,
    另加 `filtered:{type}` 分桶。首次运行直接原样返回(无变更可过滤)。
    """
    if result.stats.get("first_run"):
        return result

    changes = result.changes
    buckets: dict[str, int] = {}
    for f in filters:
        before = len(changes)
        changes = f.apply(changes)
        dropped = before - len(changes)
        if dropped:
            # 同 type 多个实例会累加进同一桶(MVP 可接受;总数仍准确)
            buckets[f.type] = buckets.get(f.type, 0) + dropped

    stats: dict[str, int] = {
        "added": sum(1 for c in changes if c.kind == "added"),
        "removed": sum(1 for c in changes if c.kind == "removed"),
        "modified": sum(1 for c in changes if c.kind == "modified"),
        "filtered": sum(buckets.values()),
    }
    for type_name, n in buckets.items():
        stats[f"filtered:{type_name}"] = n

    return DiffResult(
        source_id=result.source_id,
        old_taken_at=result.old_taken_at,
        new_taken_at=result.new_taken_at,
        changes=changes,
        stats=stats,
    )


# ── 四种 filter type ────────────────────────────────────────────────────


@register("normalize_whitespace")
class NormalizeWhitespaceFilter(Filter):
    """对 modified 的 old/new 做空白规范化(trim + 压缩连续空白)后比较,
    等价则丢弃。只判等价,不改写值;非 str 值原样(视作不等,保留)。
    added/removed 无 old/new,透传。"""

    type: Literal["normalize_whitespace"] = "normalize_whitespace"

    def apply(self, changes: list[Change]) -> list[Change]:
        out: list[Change] = []
        for c in changes:
            if c.kind == "modified" and _normalize(c.old_value) == _normalize(
                c.new_value
            ):
                continue  # 空白等价,丢弃;不改写 c
            out.append(c)
        return out


def _normalize(value: Any) -> Any:
    """str:trim + 把任意连续空白压成单个空格;非 str:原样返回。"""
    if isinstance(value, str):
        return " ".join(value.split())
    return value


@register("ignore_fields")
class IgnoreFieldsFilter(PredicateFilter):
    """完全忽略某些字段的变化(只作用于 modified;added/removed 无 field)。"""

    type: Literal["ignore_fields"] = "ignore_fields"
    fields: list[str]

    def keep(self, change: Change) -> bool:
        return not (change.kind == "modified" and change.field in self.fields)


@register("ignore_transitions")
class IgnoreTransitionsFilter(PredicateFilter):
    """忽略某字段上的特定值迁移 from → to(精确相等匹配)。

    `from` 是 Python 关键字,用 validation_alias 承接(只认入站键 `from`,
    内部字段名 from_value)。用 validation_alias 而非 alias + populate_by_name:
    filter 只做入站校验、从不反序列化,故只需入站别名;配上 extra="forbid",
    配置里写 `from_value` 会被拒,严格度不打折。"""

    type: Literal["ignore_transitions"] = "ignore_transitions"
    field: str
    from_value: str = Field(validation_alias="from")
    to: str

    def keep(self, change: Change) -> bool:
        return not (
            change.kind == "modified"
            and change.field == self.field
            and change.old_value == self.from_value
            and change.new_value == self.to
        )


@register("only_kinds")
class OnlyKindsFilter(PredicateFilter):
    """只保留某些变更类型(作用于全部 kind)。"""

    type: Literal["only_kinds"] = "only_kinds"
    kinds: list[Literal["added", "removed", "modified"]]

    def keep(self, change: Change) -> bool:
        return change.kind in self.kinds
