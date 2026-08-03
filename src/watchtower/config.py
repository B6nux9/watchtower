"""配置装载与校验(SPEC 第 5 节)。

单文件 config.toml,stdlib tomllib 解析(不引 PyYAML;见 CLAUDE.md 决策)。
pydantic 校验,启动时失败立即报错退出。

本模块是"配置错误 → 退出码 1"的边界:load_config 把 tomllib 的解析错、
pydantic 的 ValidationError、build_filters 的 ValueError 统一收口成一种
ConfigError,让 CLI 只需认一个异常类型。"什么算配置错误"的知识留在这里。
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .filters import build_filters


class ConfigError(Exception):
    """配置装载/校验失败的统一异常;CLI 据此返回退出码 1。"""


class SourceConfig(BaseModel):
    """单个数据源配置。filters 存原始 dict,交给 build_filters 校验/构造。"""

    model_config = ConfigDict(extra="forbid")

    id: str
    adapter: str
    enabled: bool = True
    params: dict[str, Any] = Field(default_factory=dict)
    watch_fields: list[str]
    filters: list[dict[str, Any]] = Field(default_factory=list)


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sources: list[SourceConfig]


def load_config(path: str | Path) -> Config:
    """读取并校验配置;任何失败都抛 ConfigError。

    校验分两段:pydantic 校验配置骨架,再对每个源跑 build_filters 预检
    filter 配置(未知 type / 坏字段在装载期即暴露,而非等到跑到该源才炸)。
    """
    p = Path(path)
    try:
        raw = tomllib.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise ConfigError(f"配置文件不存在: {p}") from e
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"配置文件 TOML 解析失败: {e}") from e

    try:
        cfg = Config.model_validate(raw)
        for source in cfg.sources:
            build_filters(source.filters)  # 预检;结果丢弃,用时再构造
    except (ValidationError, ValueError) as e:
        raise ConfigError(str(e)) from e

    return cfg
