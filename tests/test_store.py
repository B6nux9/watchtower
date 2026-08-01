"""SnapshotStore 的单元测试(里程碑 1,不碰网络)。

用 pytest 的 tmp_path 隔离文件系统副作用。覆盖:空目录 → None、
save/load 往返一致、多份快照取最新、残留 .tmp 不被当成快照捡走、
文件名符合紧凑 UTC 方案(Windows 下无冒号)。

datetime 一律 tz-aware UTC(模型层拒绝 naive),这里另加一条守护测试。
"""

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from watchtower.models import Snapshot
from watchtower.store import SnapshotStore

UTC = timezone.utc


def make_snapshot(taken_at: datetime, records: dict | None = None) -> Snapshot:
    return Snapshot(
        source_id="clinicaltrials",
        taken_at=taken_at,
        records=records or {"NCT001": {"overallStatus": "RECRUITING"}},
    )


def test_load_latest_empty_returns_none(tmp_path):
    store = SnapshotStore(tmp_path)
    assert store.load_latest("clinicaltrials") is None


def test_save_then_load_roundtrip(tmp_path):
    store = SnapshotStore(tmp_path)
    snap = make_snapshot(
        datetime(2026, 8, 1, 21, 30, 0, tzinfo=UTC),
        {"NCT001": {"overallStatus": "RECRUITING", "enrollmentCount": 120}},
    )
    store.save(snap)
    assert store.load_latest("clinicaltrials") == snap


def test_load_latest_picks_newest(tmp_path):
    store = SnapshotStore(tmp_path)
    older = make_snapshot(datetime(2026, 7, 31, 21, 30, 0, tzinfo=UTC), {"NCT001": {"overallStatus": "RECRUITING"}})
    newer = make_snapshot(datetime(2026, 8, 1, 21, 30, 0, tzinfo=UTC), {"NCT001": {"overallStatus": "TERMINATED"}})
    store.save(older)
    store.save(newer)

    loaded = store.load_latest("clinicaltrials")
    assert loaded.taken_at == newer.taken_at
    assert loaded.records["NCT001"]["overallStatus"] == "TERMINATED"


def test_load_latest_ignores_tmp_files(tmp_path):
    store = SnapshotStore(tmp_path)
    snap = make_snapshot(datetime(2026, 8, 1, 21, 30, 0, tzinfo=UTC))
    store.save(snap)

    # 手工塞一个字典序更大的 .tmp,模拟上次写入中断的残留
    source_dir = tmp_path / "snapshots" / "clinicaltrials"
    (source_dir / "99999999T999999000000Z.json.tmp").write_text("{ broken", encoding="utf-8")

    loaded = store.load_latest("clinicaltrials")
    assert loaded.taken_at == snap.taken_at


def test_save_uses_compact_utc_filename(tmp_path):
    store = SnapshotStore(tmp_path)
    store.save(make_snapshot(datetime(2026, 8, 1, 21, 30, 0, tzinfo=UTC)))

    source_dir = tmp_path / "snapshots" / "clinicaltrials"
    files = list(source_dir.glob("*.json"))
    assert len(files) == 1
    name = files[0].name
    assert ":" not in name  # Windows 文件名不允许冒号
    assert name == "20260801T213000000000Z.json"


def test_naive_datetime_rejected_at_model_layer():
    # naive datetime(无时区)必须在构造 Snapshot 时就被拒,守住双机时间线一致性
    with pytest.raises(ValidationError):
        make_snapshot(datetime(2026, 8, 1, 21, 30, 0))
