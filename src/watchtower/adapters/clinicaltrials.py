"""ClinicalTrials.gov v2 adapter(SPEC 第 4.1 节)。

端点 https://clinicaltrials.gov/api/v2/studies。本模块是唯一知道该源细节
的地方:字段路径、翻页协议、错误响应形状全都封在这里,其余四个模块零依赖。

字段映射以 tests/fixtures/ctgov_response.json(2026-08 抓的真实响应)为准,
不凭记忆写 API 结构。几条踩过的坑:

- phase 过滤只能用 `filter.advanced=AREA[Phase](...)`(Essie 表达式)。
  `filter.phase` 参数不存在,live 返回 400 —— 网上教程普遍写错,不要"纠正"。
- 非 200 响应体是纯文本错误信息而非 JSON,必须先查 status_code 再 .json(),
  否则真正的错误提示会被 JSONDecodeError 吃掉。
- 缺失字段常见(如 OBSERVATIONAL 研究没有 phases),一律映射为 None。

映射逻辑抽成模块级纯函数(SPEC 第 8 节:adapter 不要求测试,但字段映射
必须可测),fetch 只剩「建连接 → 翻页 → 调纯函数」。
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..config import ConfigError, SourceConfig
from ..models import Record
from . import register_adapter
from .base import BaseAdapter, FetchError

log = logging.getLogger("watchtower.adapters.clinicaltrials")

BASE_URL = "https://clinicaltrials.gov/api/v2/studies"


class CtgovParams(BaseModel):
    """[sources.params] 里该 adapter 认的键。

    extra="forbid":拼错的参数名在构造期报错,而非被静默忽略(与 filter
    配置同一策略)。status 只收单值 —— 多状态的传法这份 fixture 验证不了,
    需要时走 advanced 的 AREA[OverallStatus]。
    """

    model_config = ConfigDict(extra="forbid")

    condition: str | None = None
    status: str | None = None
    advanced: str | None = None
    max_records: int = Field(default=500, ge=1, le=500)  # SPEC 4.1 单次上限 500
    page_size: int = Field(default=100, ge=1, le=1000)
    sleep_seconds: float = Field(default=0.2, ge=0)  # 页间 sleep,遵守 rate limit
    timeout_seconds: float = Field(default=30, gt=0)


# ── 纯函数:字段映射 ────────────────────────────────────────────────────
#
# SPEC 的 watch_field 名与 API 路径并不同名(phase/phases、
# enrollmentCount/enrollmentInfo.count),映射表就是干这个的。

SUPPORTED_FIELDS = (
    "overallStatus",
    "phase",
    "enrollmentCount",
    "completionDate",
    "lastUpdatePostDate",
)


def _section(data: dict[str, Any], key: str) -> dict[str, Any]:
    """取嵌套 dict;缺失或类型不对都退化成空 dict,让下游 .get 一律安全。"""
    value = data.get(key)
    return value if isinstance(value, dict) else {}


def _map_phases(phases: Any) -> str | None:
    """phases 数组 → 单个字符串:["PHASE1","PHASE2"] → "PHASE1/PHASE2"。

    保持 API 原序不排序:与本项目「diff 如实报、等价判断留给 filter」的
    分层一致;真遇到乱序噪音再加 filter 规则,不在 adapter 里偷偷规范化。
    缺失/空列表 → None;"NA"(源明确说不分期)原样透传 —— 它与 None
    (字段缺失)语义不同,不能合并。
    """
    if not isinstance(phases, list) or not phases:
        return None
    return "/".join(str(p) for p in phases)


def map_study(study: dict[str, Any]) -> dict[str, Any]:
    """一条 study → 全部受支持字段的值。缺失一律 None,绝不抛异常。"""
    protocol = _section(study, "protocolSection")
    status = _section(protocol, "statusModule")
    design = _section(protocol, "designModule")

    return {
        "overallStatus": status.get("overallStatus"),
        "phase": _map_phases(design.get("phases")),
        "enrollmentCount": _section(design, "enrollmentInfo").get("count"),
        "completionDate": _section(status, "completionDateStruct").get("date"),
        "lastUpdatePostDate": _section(status, "lastUpdatePostDateStruct").get("date"),
    }


def study_key(study: dict[str, Any]) -> str | None:
    """NCT ID;取不到返回 None(没有 key 的记录无法参与 diff)。"""
    nct_id = _section(_section(study, "protocolSection"), "identificationModule").get(
        "nctId"
    )
    return nct_id if isinstance(nct_id, str) and nct_id else None


def validate_watch_fields(watch_fields: list[str]) -> None:
    """watch_fields 只能是本 adapter 支持的字段。

    未知字段抛 ConfigError 而非静默映射成 None —— 后者会让拼错的字段名
    变成一列永远无变更的 None,悄无声息地废掉一条监控。
    """
    unknown = [f for f in watch_fields if f not in SUPPORTED_FIELDS]
    if unknown:
        raise ConfigError(
            f"clinicaltrials_v2 不支持的 watch_fields: {unknown};"
            f"支持:{list(SUPPORTED_FIELDS)}"
        )


def map_studies(
    payload: dict[str, Any], watch_fields: list[str], fetched_at: datetime
) -> list[Record]:
    """一页响应 → Record 列表。fields 只含 watch_fields 声明的字段(SPEC §3)。"""
    validate_watch_fields(watch_fields)

    studies = payload.get("studies")
    if not isinstance(studies, list):
        return []

    records: list[Record] = []
    skipped = 0
    for study in studies:
        if not isinstance(study, dict):
            skipped += 1
            continue
        key = study_key(study)
        if key is None:
            skipped += 1
            continue
        values = map_study(study)
        records.append(
            Record(
                key=key,
                fields={f: values[f] for f in watch_fields},
                raw=study,  # 调试用,只在内存;快照只落 fields
                fetched_at=fetched_at,
            )
        )

    if skipped:
        log.warning("跳过 %d 条无 nctId 的记录", skipped)
    return records


# ── 纯函数:请求拼装与翻页 ──────────────────────────────────────────────


def build_params(
    params: CtgovParams, page_token: str | None, remaining: int
) -> dict[str, str]:
    """拼 query string。pageSize 按剩余额度收窄,免得最后一页超量再截断。"""
    out: dict[str, str] = {}
    if params.condition:
        out["query.cond"] = params.condition
    if params.status:
        out["filter.overallStatus"] = params.status
    if params.advanced:
        # 只能是 filter.advanced;filter.phase 不存在(live 400)
        out["filter.advanced"] = params.advanced

    out["pageSize"] = str(max(1, min(params.page_size, remaining)))

    if page_token:
        out["pageToken"] = page_token
    else:
        out["countTotal"] = "true"  # 只第一页要总数,用于截断预警
    return out


def next_page_token(payload: dict[str, Any]) -> str | None:
    """最后一页不带 nextPageToken 键(fixture 即如此),故缺键 == 没有下一页。"""
    token = payload.get("nextPageToken")
    return token if isinstance(token, str) and token else None


# ── Adapter ─────────────────────────────────────────────────────────────


@register_adapter("clinicaltrials_v2")
class ClinicalTrialsV2Adapter(BaseAdapter):
    def __init__(self, source: SourceConfig) -> None:
        self.source_id = source.id
        self._watch_fields = list(source.watch_fields)
        # 两处校验都在网络 I/O 之前:坏配置立刻退 1,不浪费一次抓取
        validate_watch_fields(self._watch_fields)
        try:
            self._params = CtgovParams.model_validate(source.params)
        except ValidationError as e:
            raise ConfigError(f"源 {source.id!r} 的 adapter 参数非法:{e}") from e

    def fetch(self) -> list[Record]:
        """翻页抓取并映射。任何失败抛 FetchError(CLI → 退出码 2,不写快照)。"""
        params = self._params
        fetched_at = datetime.now(timezone.utc)  # 全轮共用一个时间戳
        records: list[Record] = []
        token: str | None = None

        with httpx.Client(timeout=params.timeout_seconds) as client:
            while True:
                remaining = params.max_records - len(records)
                payload = self._request_page(client, token, remaining)

                if token is None:  # 第一页才有 countTotal
                    self._log_total(payload)

                page = map_studies(payload, self._watch_fields, fetched_at)
                records.extend(page)

                next_token = next_page_token(payload)
                if next_token is None or next_token == token:
                    break  # 没有下一页 / 服务端吐了同一个 token(防死循环)
                if not payload.get("studies"):
                    break  # 空页却给了 token,再翻也是空转
                if len(records) >= params.max_records:
                    log.warning(
                        "已达 max_records=%d,源仍有后续页;本轮是截断结果,"
                        "尾部记录会在 diff 里表现为 removed,不可信",
                        params.max_records,
                    )
                    break

                token = next_token
                if params.sleep_seconds:
                    time.sleep(params.sleep_seconds)

        if len(records) > params.max_records:
            records = records[: params.max_records]

        log.info("[%s] 抓取 %d 条", self.source_id, len(records))
        return records

    # ── 内部 ────────────────────────────────────────────────────────────

    def _log_total(self, payload: dict[str, Any]) -> None:
        """totalCount > max_records 时预警:截断会在 diff 里伪装成大批 removed。"""
        total = payload.get("totalCount")
        if not isinstance(total, int):
            return
        log.info("[%s] 源共 %d 条", self.source_id, total)
        if total > self._params.max_records:
            log.warning(
                "源共 %d 条,超过 max_records=%d,只取前 %d 条;"
                "被截断的记录会在 diff 里表现为 removed",
                total,
                self._params.max_records,
                self._params.max_records,
            )

    def _request_page(
        self, client: httpx.Client, token: str | None, remaining: int
    ) -> dict[str, Any]:
        """取一页。重试放在这一层(而非整个 fetch):已成功的页不重发,
        pageToken 的续接语义也不糊。

        重试 1 次:传输错误(断网/超时)、429、5xx。
        立即抛:其他 4xx —— 400 基本是 Essie 语法写错,重试只是把同一个
        语法错误再领一遍;200 但 JSON 解析失败同理。
        """
        params = build_params(self._params, token, remaining)
        last_error = ""

        for attempt in (1, 2):
            try:
                resp = client.get(BASE_URL, params=params)
            except httpx.TransportError as e:  # TimeoutException 也是它的子类
                last_error = f"网络错误: {e!r}"
            else:
                if resp.status_code == 200:
                    try:
                        return resp.json()
                    except ValueError as e:
                        raise FetchError(f"200 响应不是合法 JSON: {e}") from e

                # 非 200 的响应体是纯文本,不能 .json()
                body = resp.text[:200]
                if 400 <= resp.status_code < 500 and resp.status_code != 429:
                    raise FetchError(f"HTTP {resp.status_code}(不重试): {body}")
                last_error = f"HTTP {resp.status_code}: {body}"

            if attempt == 1:
                log.warning("请求失败,重试一次:%s", last_error)
                if self._params.sleep_seconds:
                    time.sleep(self._params.sleep_seconds)

        raise FetchError(f"重试后仍失败:{last_error}")
