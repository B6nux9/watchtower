"""CLI(SPEC 第 6 节):run / diff / validate。

标准库 argparse,无第三方依赖。退出码只在 main 一处映射:
  0 = 正常(含无变更) | 1 = 配置错误(ConfigError) | 2 = 抓取失败(FetchError)
纯函数/handler 从不 sys.exit,只抛类型化异常或正常 return 0。

流分离(SPEC 6):报告本体走 stdout(ConsoleNotifier),INFO 日志走 stderr
(logging)。`uv run watchtower run 2>/dev/null` 应只见报告。
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

from .adapters import FetchError, get_adapter
from .config import Config, ConfigError, SourceConfig, load_config
from .diff import compute_diff
from .filters import apply_filters, build_filters
from .models import DiffResult, Snapshot
from .report import ConsoleNotifier, FileNotifier, render
from .store import SnapshotStore

log = logging.getLogger("watchtower")

DATA_DIR = Path("data")  # 快照/报告根目录(SPEC 第 7 节)


# ── 子命令 handler(成功 return 0;失败抛 ConfigError / FetchError)────────


def cmd_validate(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    enabled = sum(1 for s in cfg.sources if s.enabled)
    log.info("配置 OK:%d 个源(启用 %d)", len(cfg.sources), enabled)
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    """对比任意两份快照文件(调试用)。只输出到 stdout,不落 reports 日志。"""
    cfg = load_config(args.config)
    source = _find_source(cfg, args.source)

    old = Snapshot.model_validate_json(Path(args.old).read_text(encoding="utf-8"))
    new = Snapshot.model_validate_json(Path(args.new).read_text(encoding="utf-8"))

    result = compute_diff(old, new)
    result = apply_filters(result, build_filters(source.filters))

    ConsoleNotifier().send(render(result))
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    """抓取 + diff + 过滤 + 报告。M4 接入真实 adapter 前,get_adapter 会对
    未注册的 adapter 名抛 ConfigError(退出码 1)。"""
    cfg = load_config(args.config)
    sources = _select_sources(cfg, args.source)
    store = SnapshotStore(DATA_DIR)

    for source in sources:
        adapter = get_adapter(source.adapter, source)
        records = adapter.fetch()  # 失败抛 FetchError → 退出码 2,不写快照
        new = Snapshot(
            source_id=source.id,
            taken_at=datetime.now(timezone.utc),
            records={r.key: r.fields for r in records},
        )
        old = store.load_latest(source.id)
        result = compute_diff(old, new)
        result = apply_filters(result, build_filters(source.filters))

        if not args.dry_run:
            store.save(new)  # 抓取成功后才落盘,半份数据不污染 diff

        _emit(result, source.id)

    return 0


# ── 内部辅助 ─────────────────────────────────────────────────────────────


def _emit(result: DiffResult, source_id: str) -> None:
    """报告双投:stdout(管道)+ reports/{source_id}.log(留档)。"""
    text = render(result)
    ConsoleNotifier().send(text)
    FileNotifier(DATA_DIR, source_id).send(text)


def _find_source(cfg: Config, source_id: str) -> SourceConfig:
    for s in cfg.sources:
        if s.id == source_id:
            return s
    raise ConfigError(f"源不存在: {source_id!r}")


def _select_sources(cfg: Config, source_id: str | None) -> list[SourceConfig]:
    if source_id is None:
        return [s for s in cfg.sources if s.enabled]
    # 显式 --source 覆盖 enabled(点名即跑)
    return [_find_source(cfg, source_id)]


# ── 参数解析 ─────────────────────────────────────────────────────────────


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="watchtower", description="变更检测引擎 MVP")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default="config.toml", help="配置文件路径")

    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", parents=[common], help="抓取+diff+报告")
    p_run.add_argument("--source", help="只跑指定源(省略则跑所有 enabled)")
    p_run.add_argument("--dry-run", action="store_true", help="不写快照")
    p_run.set_defaults(func=cmd_run)

    p_diff = sub.add_parser("diff", parents=[common], help="对比两份快照(调试)")
    p_diff.add_argument("--source", required=True, help="用于取该源的 filter 链")
    p_diff.add_argument("--old", required=True, help="旧快照 JSON 路径")
    p_diff.add_argument("--new", required=True, help="新快照 JSON 路径")
    p_diff.set_defaults(func=cmd_diff)

    p_val = sub.add_parser("validate", parents=[common], help="只校验配置")
    p_val.set_defaults(func=cmd_validate)

    return parser


def _force_utf8_streams() -> None:
    """把 stdout/stderr 重配为 UTF-8。

    报告含 `━━` 与中文,Windows 控制台默认 cp1252,print 会 UnicodeEncodeError。
    reconfigure 在 pytest 的捕获流上不存在,故 getattr 兜底。须在 basicConfig
    之前调用,好让日志 handler 挂到已重配的 stderr。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    _force_utf8_streams()

    # force=True:每次调用都重挂到当前 sys.stderr(利于测试隔离);报告本体不经此
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.INFO,
        format="%(levelname)s %(message)s",
        force=True,
    )

    try:
        return args.func(args)
    except ConfigError as e:
        log.error("配置错误: %s", e)
        return 1
    except FetchError as e:
        log.error("抓取失败: %s", e)
        return 2


if __name__ == "__main__":
    sys.exit(main())
