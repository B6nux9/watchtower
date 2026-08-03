"""clinicaltrials_v2 adapter 的字段映射与请求拼装(SPEC 第 8 节)。

fetch() 本身不测(依赖外部 API,SPEC 明确不要求),只测抽出来的纯函数。
全部用例零网络,数据源是 tests/fixtures/ctgov_response.json —— 2026-08 抓的
真实响应(glioblastoma / RECRUITING / PHASE2 OR PHASE3,132 条)。

注意:这份 fixture 里没有任何缺失字段的样本,缺失场景只能深拷贝后手工删
模块来造(见 test_missing_* 三例)。
"""

import copy
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from watchtower.adapters.clinicaltrials import (
    CtgovParams,
    build_params,
    map_studies,
    map_study,
    next_page_token,
    study_key,
    validate_watch_fields,
)
from watchtower.config import ConfigError

FIXTURE = Path(__file__).parent / "fixtures" / "ctgov_response.json"
FETCHED_AT = datetime(2026, 8, 4, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def payload() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def study(payload) -> dict:
    """第一条 study 的深拷贝(module 级 payload 不能被用例改坏)。"""
    return copy.deepcopy(payload["studies"][0])


# ── 字段映射 ────────────────────────────────────────────────────────────


def test_map_study_maps_every_field(study):
    assert map_study(study) == {
        "overallStatus": "RECRUITING",
        "phase": "PHASE2",
        "enrollmentCount": 220,
        "completionDate": "2027-01-01",
        "lastUpdatePostDate": "2026-04-20",
    }
    assert study_key(study) == "NCT05969860"


def test_map_all_132_studies(payload):
    """全量映射不抛异常,key 全非空且唯一。"""
    studies = payload["studies"]
    keys = [study_key(s) for s in studies]

    assert len(studies) == 132
    assert all(k for k in keys)
    assert len(set(keys)) == len(keys)
    for s in studies:
        map_study(s)  # 不抛即通过


def test_phase_distribution(payload):
    """混合期映射的正面证据:phases 数组拼成 "PHASE1/PHASE2" 形态。

    分布断言绑定 2026-08 版 fixture;将来刷新 fixture 需同步更新这里的数字。
    """
    counts: dict[str | None, int] = {}
    for s in payload["studies"]:
        phase = map_study(s)["phase"]
        counts[phase] = counts.get(phase, 0) + 1

    assert counts == {
        "PHASE2": 66,
        "PHASE1/PHASE2": 52,
        "PHASE3": 12,
        "PHASE2/PHASE3": 2,
    }


def test_missing_design_module_maps_to_none(study):
    del study["protocolSection"]["designModule"]
    values = map_study(study)

    assert values["phase"] is None
    assert values["enrollmentCount"] is None
    assert values["overallStatus"] == "RECRUITING"  # 其他字段不受牵连


def test_missing_status_module_maps_to_none(study):
    del study["protocolSection"]["statusModule"]
    values = map_study(study)

    assert values["overallStatus"] is None
    assert values["completionDate"] is None
    assert values["lastUpdatePostDate"] is None


def test_missing_nested_structs_map_to_none(study):
    del study["protocolSection"]["designModule"]["enrollmentInfo"]
    del study["protocolSection"]["statusModule"]["completionDateStruct"]
    values = map_study(study)

    assert values["enrollmentCount"] is None
    assert values["completionDate"] is None


def test_empty_phases_is_none_but_na_is_kept(study):
    """"NA"(源明确说不分期)与 None(字段缺失)语义不同,不合并。"""
    study["protocolSection"]["designModule"]["phases"] = []
    assert map_study(study)["phase"] is None

    study["protocolSection"]["designModule"]["phases"] = ["NA"]
    assert map_study(study)["phase"] == "NA"


def test_study_without_nct_id_is_skipped(payload):
    studies = copy.deepcopy(payload["studies"][:3])
    del studies[1]["protocolSection"]["identificationModule"]["nctId"]

    records = map_studies({"studies": studies}, ["overallStatus"], FETCHED_AT)

    assert len(records) == 2  # 无 key 的那条被跳过,其余照常


# ── map_studies:watch_fields 子集 ──────────────────────────────────────


def test_records_contain_exactly_the_watch_fields(payload):
    watch = ["overallStatus", "phase"]
    records = map_studies(payload, watch, FETCHED_AT)

    assert len(records) == 132
    assert all(list(r.fields) == watch for r in records)
    assert all(r.fetched_at == FETCHED_AT for r in records)
    assert records[0].raw is not None  # raw 留着调试,不进快照


def test_unknown_watch_field_raises_config_error(payload):
    """拼错的字段名必须在配置层炸,不能静默变成一列永远无变更的 None。"""
    with pytest.raises(ConfigError):
        map_studies(payload, ["overallStatus", "enrollment_count"], FETCHED_AT)

    with pytest.raises(ConfigError):
        validate_watch_fields(["phases"])  # API 是 phases,本项目字段名是 phase


def test_empty_payload_yields_no_records():
    assert map_studies({}, ["overallStatus"], FETCHED_AT) == []
    assert map_studies({"studies": []}, ["overallStatus"], FETCHED_AT) == []


# ── 翻页 ────────────────────────────────────────────────────────────────


def test_next_page_token(payload):
    assert next_page_token(payload) is None  # 最后一页不带该键,fixture 即如此
    assert next_page_token({"nextPageToken": "abc"}) == "abc"
    assert next_page_token({"nextPageToken": ""}) is None


# ── 请求拼装 ────────────────────────────────────────────────────────────


def test_build_params_uses_filter_advanced_never_filter_phase():
    params = CtgovParams(
        condition="glioblastoma",
        status="RECRUITING",
        advanced="AREA[Phase](PHASE2 OR PHASE3)",
    )
    out = build_params(params, page_token=None, remaining=200)

    assert out["query.cond"] == "glioblastoma"
    assert out["filter.overallStatus"] == "RECRUITING"
    assert out["filter.advanced"] == "AREA[Phase](PHASE2 OR PHASE3)"
    # filter.phase 参数不存在,live 返回 400 —— 不要"纠正"回去
    assert "filter.phase" not in out


def test_build_params_first_page_vs_later_pages():
    params = CtgovParams(page_size=100)

    first = build_params(params, page_token=None, remaining=200)
    assert first["countTotal"] == "true"
    assert "pageToken" not in first

    later = build_params(params, page_token="tok", remaining=200)
    assert later["pageToken"] == "tok"
    assert "countTotal" not in later


def test_build_params_page_size_narrows_to_remaining():
    params = CtgovParams(page_size=100)

    assert build_params(params, None, remaining=200)["pageSize"] == "100"
    assert build_params(params, None, remaining=30)["pageSize"] == "30"
    assert build_params(params, None, remaining=0)["pageSize"] == "1"


def test_omitted_params_are_not_sent():
    out = build_params(CtgovParams(), page_token=None, remaining=10)
    assert set(out) == {"pageSize", "countTotal"}


def test_bad_params_are_rejected():
    with pytest.raises(ValueError):
        CtgovParams(max_records=501)  # SPEC 4.1 单次上限 500
    with pytest.raises(ValueError):
        CtgovParams(conditon="typo")  # extra="forbid"
