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