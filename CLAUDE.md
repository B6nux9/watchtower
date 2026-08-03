# 项目约定
- 完整需求见 SPEC.md,任何实现问题以它为准;SPEC 有歧义时先问我,不要自行决定
- 严格遵守 SPEC 第 1 节的非目标清单,不要添加清单外的功能、依赖或抽象
- Python 3.11+,uv 管理依赖;依赖仅限 httpx + pydantic
- 每完成一个改动,运行 `uv run pytest` 确认全绿后再继续
- 按 SPEC 第 10 节里程碑推进,未经我确认不要跨里程碑
- 不要写 data/ 目录下的真实文件进 git

# 已定架构决策(不要推翻,除非先问我)
- 规范化在 filter 层,diff 为裸相等:`compute_diff` 只做 `==`,不做任何规范化。SPEC 4.3「值比较先规范化」与 4.4「normalize 是 filter」冲突,已收敛到此方案(diff 无配置依赖,验收第 6 条自动满足)。读到 4.3 原文时不要"好心"把规范化加回 diff。
- 快照文件名用紧凑 UTC 格式 `%Y%m%dT%H%M%S%fZ`(非 ISO8601,因 Windows 文件名禁冒号);原子写入用 `os.replace` 而非 `os.rename`。
- 所有 datetime 一律 tz-aware UTC,模型层校验拒绝 naive;adapter 统一用 `datetime.now(timezone.utc)`。
- 过滤后 `stats` 重算为幸存计数:`apply_filters` 输出的 added/removed/modified = 过滤后幸存条数(不是原始 diff 计数),`filtered` = 被丢总数,另加按规则名分桶 `filtered:{type}: n`(仅在该规则丢过东西时出现)。报告头部数字必须与下方逐条列表一致;原始计数可由幸存 + filtered 还原,不单独保留。M5 仪表盘看的是"每条规则各杀了多少",即这些分桶。
- first_run 跳过整条 filter 链:`apply_filters` 见 `stats["first_run"]` 即原样返回。理由是 filter 语义为"哪些变更值得报",首次运行只有基线、无变更可过滤;`only_kinds` 排除 added 会把基线清零就是语义错位的证据。这是语义正确,非特例补丁。
- `normalize_whitespace` 只判等价不改值:拿到 modified Change 时规范化 old/new 后比较,相等则丢进 filtered;绝不改写 Change 里的值,更不碰快照(快照永存原始值)。这是方案 A 的推论(diff 如实报、filter 判等价);"normalize"这名字容易诱导写成改值,不要。
- config 用 TOML + stdlib `tomllib`,不引 PyYAML:SPEC §5 原写 `config.yaml` 只是惯例示意,§2 依赖清单(stdlib + httpx + pydantic)是硬约束,冲突时约束赢。SPEC 已同步改为 `config.toml`。TOML 的 `[[sources]]` / `[[sources.filters]]` 数组表足够承接这个配置形状;`from = "..."` 在 TOML 是合法裸键,filter 的 `validation_alias="from"` 原样工作。
- CLI 退出码只在 `cli.main()` 一处映射:核心层(config/adapter/diff/filter/report)只抛类型化异常,纯函数从不 `sys.exit`。0=正常(含无变更);1=配置错误(`config.load_config` 把 pydantic `ValidationError` 与 `build_filters` 的 `ValueError` 统一收口成 `ConfigError`);2=抓取失败(adapter `fetch` 抛 `FetchError`,不写快照)。报告本体走 stdout,INFO 日志走 stderr(`uv run watchtower run 2>/dev/null` 只应见报告)。
- 报告时间戳一律标 `UTC` 后缀、只标注不换算:`report._format_ts` 直接 `strftime("%Y-%m-%d %H:%M UTC")`,datetime 进 render 时已是 tz-aware UTC(模型层保证),render 层不做任何时区运算。双机 + cron 追加进同一 log,不标时区会变日志谜语。