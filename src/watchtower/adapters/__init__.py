"""Adapter 注册表(SPEC 第 5 节:配置里 adapter 字段是名字,此处映射到类)。

具体 adapter 用 @register_adapter("名字") 挂进来,并在本文件末尾 import
一次触发注册(装饰器不被 import 就不会执行)。配置引用了未注册的 adapter
名 → 属于配置错误(退出码 1),故抛 ConfigError。
"""

from __future__ import annotations

from ..config import ConfigError, SourceConfig
from .base import BaseAdapter, FetchError

_ADAPTERS: dict[str, type[BaseAdapter]] = {}


def register_adapter(name: str):
    def deco(cls: type[BaseAdapter]) -> type[BaseAdapter]:
        _ADAPTERS[name] = cls
        return cls

    return deco


def get_adapter(name: str, source: SourceConfig) -> BaseAdapter:
    cls = _ADAPTERS.get(name)
    if cls is None:
        raise ConfigError(
            f"未注册的 adapter: {name!r}(已注册:{sorted(_ADAPTERS)})"
        )
    return cls(source)


# 末尾 import:此时 register_adapter 已定义,子模块回引本包不会撞循环导入。
from . import clinicaltrials as _clinicaltrials  # noqa: E402,F401

__all__ = ["BaseAdapter", "FetchError", "register_adapter", "get_adapter"]
