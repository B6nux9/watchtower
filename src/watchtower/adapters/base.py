"""Adapter 抽象基类 + 抓取异常(SPEC 第 4.1 节)。

M3 只落接口与异常类型,让 CLI 骨架能引用;真实 adapter 在 M4 接入。
adapter 是唯一知道源细节的地方,其余四个模块对它零依赖。
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..models import Record


class FetchError(Exception):
    """抓取失败(重试仍失败/解析异常);CLI 据此返回退出码 2,且不写快照。"""


class BaseAdapter(ABC):
    source_id: str

    @abstractmethod
    def fetch(self) -> list[Record]:
        """调 API、翻页、把原始数据映射为 Record。失败抛 FetchError。"""
        raise NotImplementedError
