"""CLI 端到端测试(里程碑 3),用 fixtures 跑通 diff/validate 全链。

重点验:
- diff 端到端(config → compute_diff → filter → render → stdout)
- 退出码 0/1 在 main 一处映射(2=抓取失败需 M4 adapter,此处不覆盖)
- stdout/stderr 分流:报告本体只进 stdout,日志进 stderr
"""

from pathlib import Path

from watchtower import cli

FIXTURES = Path(__file__).parent / "fixtures"

_BASE_CONFIG = """
[[sources]]
id = "clinicaltrials"
adapter = "clinicaltrials_v2"
enabled = true
watch_fields = ["overallStatus", "phase"]
"""


def write_config(tmp_path: Path, extra: str = "") -> Path:
    p = tmp_path / "config.toml"
    p.write_text(_BASE_CONFIG + extra, encoding="utf-8")
    return p


# ── diff 端到端 ────────────────────────────────────────────────────────

def test_diff_end_to_end_reports_the_change(tmp_path, capsys):
    cfg = write_config(tmp_path)
    rc = cli.main(
        [
            "diff",
            "--config", str(cfg),
            "--source", "clinicaltrials",
            "--old", str(FIXTURES / "snap_base.json"),
            "--new", str(FIXTURES / "snap_modified_single.json"),
        ]
    )
    out, err = capsys.readouterr()

    assert rc == 0
    assert "[变更] NCT001 · overallStatus: RECRUITING → TERMINATED" in out
    assert "UTC" in out


def test_diff_stdout_stderr_are_separated(tmp_path, capsys):
    """报告本体只走 stdout;stderr 里不应出现报告(SPEC 6 分流)。"""
    cfg = write_config(tmp_path)
    cli.main(
        [
            "diff",
            "--config", str(cfg),
            "--source", "clinicaltrials",
            "--old", str(FIXTURES / "snap_base.json"),
            "--new", str(FIXTURES / "snap_modified_single.json"),
        ]
    )
    out, err = capsys.readouterr()

    assert "━━" in out
    assert "━━" not in err  # 报告不漏进 stderr(`2>/dev/null` 后应只剩报告)


def test_diff_filters_from_config_are_applied(tmp_path, capsys):
    """配 ignore_fields 命中 overallStatus 后,该变更被过滤,报告转为无变更。"""
    cfg = write_config(
        tmp_path,
        '\n[[sources.filters]]\ntype = "ignore_fields"\nfields = ["overallStatus"]\n',
    )
    rc = cli.main(
        [
            "diff",
            "--config", str(cfg),
            "--source", "clinicaltrials",
            "--old", str(FIXTURES / "snap_base.json"),
            "--new", str(FIXTURES / "snap_modified_single.json"),
        ]
    )
    out, _ = capsys.readouterr()

    assert rc == 0
    assert "无变更 (已过滤 1)" in out


def test_diff_unknown_source_exits_1(tmp_path, capsys):
    cfg = write_config(tmp_path)
    rc = cli.main(
        [
            "diff",
            "--config", str(cfg),
            "--source", "nope",
            "--old", str(FIXTURES / "snap_base.json"),
            "--new", str(FIXTURES / "snap_modified_single.json"),
        ]
    )
    assert rc == 1
    assert "配置错误" in capsys.readouterr().err


# ── validate ───────────────────────────────────────────────────────────

def test_validate_ok_exits_0(tmp_path, capsys):
    cfg = write_config(
        tmp_path,
        '\n[[sources.filters]]\ntype = "ignore_fields"\nfields = ["x"]\n',
    )
    rc = cli.main(["validate", "--config", str(cfg)])
    assert rc == 0
    assert "配置 OK" in capsys.readouterr().err  # 走 INFO 日志(stderr)


def test_validate_unknown_filter_type_exits_1(tmp_path, capsys):
    cfg = write_config(tmp_path, '\n[[sources.filters]]\ntype = "no_such_filter"\n')
    rc = cli.main(["validate", "--config", str(cfg)])
    assert rc == 1
    assert "配置错误" in capsys.readouterr().err


def test_validate_bad_filter_config_exits_1(tmp_path, capsys):
    """extra=forbid:拼错的 filter 配置键在装载期即报错(退出码 1)。"""
    cfg = write_config(
        tmp_path,
        '\n[[sources.filters]]\ntype = "ignore_fields"\nfield = ["x"]\n',  # 应为 fields
    )
    rc = cli.main(["validate", "--config", str(cfg)])
    assert rc == 1


def test_validate_missing_config_exits_1(tmp_path, capsys):
    rc = cli.main(["validate", "--config", str(tmp_path / "nope.toml")])
    assert rc == 1
    assert "配置错误" in capsys.readouterr().err


# ── run:构造 adapter 阶段的配置错误(退出码 1),两例都在网络 I/O 之前 ───

def test_run_unregistered_adapter_exits_1(tmp_path, capsys):
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        _BASE_CONFIG.replace("clinicaltrials_v2", "no_such_adapter"), encoding="utf-8"
    )
    rc = cli.main(["run", "--config", str(cfg), "--source", "clinicaltrials"])
    assert rc == 1
    assert "配置错误" in capsys.readouterr().err


def test_run_bad_adapter_params_exits_1(tmp_path, capsys):
    """adapter 参数在 __init__ 校验,坏参数在发出任何请求之前就退 1。

    (已知局限:validate 子命令看不到这一层 —— config 不认识 adapter,
    反向依赖会成环,故只有 run 会报。见 CLAUDE.md「已知局限」。)
    """
    cfg = write_config(
        tmp_path, '\n[sources.params]\nmax_records = 9999\n'  # 上限 500
    )
    rc = cli.main(["run", "--config", str(cfg), "--source", "clinicaltrials"])
    assert rc == 1
    assert "配置错误" in capsys.readouterr().err
