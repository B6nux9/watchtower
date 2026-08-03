# Spec: Watchtower — 变更检测引擎 (Diff Engine) MVP

> 目的:监控外部数据源,检测记录级变更(新增/删除/字段变化),过滤噪音后输出人类可读的变更报告。
> 这是垂直信息告警产品的核心模块。本 spec 只覆盖 MVP,刻意排除一切非核心功能。

---

## 1. 目标与非目标

### 目标(MVP 必须做到)
1. 从至少 1 个公开数据源拉取记录列表
2. 将本次拉取结果与上一次快照对比,产出结构化 diff
3. 按规则过滤噪音变更
4. 将 diff 渲染为人类可读的文本报告,输出到终端和本地文件
5. 可通过命令行手动触发,也可被 cron/scheduler 调用(进程本身无常驻)
6. 换数据源只需新增一个 adapter + 一份配置,核心零改动

### 非目标(明确不做,Claude Code 不要主动加)
- ❌ Web UI / API server
- ❌ 数据库(用本地 JSON 文件)
- ❌ 用户系统、多租户
- ❌ 邮件/IM 推送(留接口,不实现)
- ❌ LLM 调用(留接口,不实现)
- ❌ 历史查询、全文检索
- ❌ 并发抓取、重试队列等工程优化

---

## 2. 架构

```
┌──────────┐   ┌──────────┐   ┌────────┐   ┌────────┐   ┌──────────┐
│ Adapter  │ → │ Snapshot │ → │  Diff  │ → │ Filter │ → │ Reporter │
│ (per源)  │   │  Store   │   │ Engine │   │        │   │          │
└──────────┘   └──────────┘   └────────┘   └────────┘   └──────────┘
     ↑                                          ↑
  source config                            filter rules
```

- 语言:Python 3.11+,用 uv 管理依赖
- 依赖控制:标准库 + `httpx` + `pydantic`。不引入其他第三方库,除非 adapter 确有需要
- 单向数据流,五个模块之间只通过下面定义的数据结构通信

---

## 3. 数据模型(pydantic)

```python
class Record(BaseModel):
    """adapter 输出的统一记录格式"""
    key: str                      # 唯一标识,由 adapter 从原始数据提取
    fields: dict[str, Any]        # 被监控的字段(仅 watch_fields 中声明的)
    raw: dict[str, Any] | None    # 原始数据,调试用,不参与 diff
    fetched_at: datetime

class Snapshot(BaseModel):
    source_id: str
    taken_at: datetime
    records: dict[str, dict[str, Any]]   # key -> fields

class Change(BaseModel):
    kind: Literal["added", "removed", "modified"]
    key: str
    # modified 时填充:
    field: str | None = None
    old_value: Any | None = None
    new_value: Any | None = None

class DiffResult(BaseModel):
    source_id: str
    old_taken_at: datetime | None    # None = 首次运行
    new_taken_at: datetime
    changes: list[Change]
    stats: dict[str, int]            # {"added": n, "removed": n, "modified": n, "filtered": n}
```

---

## 4. 模块规格

### 4.1 Adapter

```python
class BaseAdapter(ABC):
    source_id: str

    @abstractmethod
    def fetch(self) -> list[Record]: ...
```

职责:调 API、翻页(如需要)、把原始数据映射为 `Record`。**adapter 是唯一知道源细节的地方。**

MVP 实现一个具体 adapter,三选一(实现时确认 API 现状,以官方文档为准):

| 源 | 端点 | key | 建议 watch_fields |
|---|---|---|---|
| ClinicalTrials.gov v2 | `/api/v2/studies` | NCT ID | overallStatus, phase, enrollmentCount, completionDate |
| Federal Register | `/api/v1/documents.json` | document_number | 新增为主,可 watch publication_date, type |
| SEC EDGAR | `data.sec.gov/submissions/CIK{...}.json` | accessionNumber | form, filingDate(注意:必须带 User-Agent header) |

约束:
- fetch 范围由配置限定(如:某个 condition 的试验 / 某几个 CIK),MVP 单次拉取上限 500 条
- 请求失败:重试 1 次,仍失败则抛异常终止本轮,**不写入快照**(防止半份数据污染 diff)
- 遵守源的 rate limit,请求间 sleep 可配置

### 4.2 Snapshot Store

```python
class SnapshotStore:
    def load_latest(self, source_id: str) -> Snapshot | None: ...
    def save(self, snapshot: Snapshot) -> None: ...
```

- 存储:`data/snapshots/{source_id}/{ISO8601 timestamp}.json`
- 保留全部历史快照(MVP 不做清理)
- `load_latest` 按文件名排序取最新
- 写入必须原子:先写 `.tmp` 再 rename

### 4.3 Diff Engine

```python
def compute_diff(old: Snapshot | None, new: Snapshot) -> DiffResult: ...
```

规则:
- `old is None`(首次运行):所有记录标记 added,但 `stats` 中单独标注 `first_run: 1`,Reporter 据此只输出摘要("首次运行,基线 N 条"),不逐条列出
- key 在 new 不在 old → `added`
- key 在 old 不在 new → `removed`
- key 都在、某 field 值不等 → 每个变化的 field 产出一条 `modified` Change
- 值比较:先做规范化再比(见 4.4 噪音处理),规范化后相等则不算变更

### 4.4 Filter

配置驱动的规则链,按序应用于 `list[Change]`:

```toml
[[filters]]
type = "normalize_whitespace"        # 规范化后等价即丢弃(filter 层判等价,不改值)

[[filters]]
type = "ignore_fields"               # 完全忽略某些字段的变化
fields = ["lastUpdatePostDate"]

[[filters]]
type = "ignore_transitions"          # 忽略特定值迁移
field = "overallStatus"
from = "RECRUITING"
to = "ACTIVE_NOT_RECRUITING"

[[filters]]
type = "only_kinds"                  # 只保留某些变更类型
kinds = ["added", "modified"]
```

- 被过滤的变更计入 `stats["filtered"]`,不进报告
- MVP 实现以上 4 种 filter type,设计上允许后续注册新类型

### 4.5 Reporter

```python
def render(result: DiffResult) -> str: ...
```

输出格式(终端 + 追加写入 `data/reports/{source_id}.log`):

```
━━ [clinicaltrials] 2026-08-01 21:30 ━━
对比基线: 2026-07-31 21:30
新增 2 | 删除 0 | 变更 3 | 已过滤 5

[新增] NCT06xxxxxx
[变更] NCT05xxxxxx · overallStatus: RECRUITING → TERMINATED
[变更] NCT05yyyyyy · enrollmentCount: 120 → 340
```

- 无变更时输出单行:`━━ [source] time ━━ 无变更 (已过滤 n)`
- 预留接口:`class BaseNotifier(ABC): def send(self, text: str)`,MVP 只实现 `ConsoleNotifier` 和 `FileNotifier`

---

## 5. 配置

单文件 `config.toml`(用 stdlib `tomllib` 解析,不引 PyYAML):

```toml
[[sources]]
id = "clinicaltrials"
adapter = "clinicaltrials_v2"
enabled = true
watch_fields = ["overallStatus", "phase", "enrollmentCount", "completionDate"]

[sources.params]                 # adapter 自定义参数
query = "..."
max_records = 500

[[sources.filters]]
type = "ignore_fields"
fields = ["lastUpdatePostDate"]
```

- 用 pydantic 校验配置,启动时校验失败立即报错退出

## 6. CLI

```
uv run watchtower run [--source ID] [--dry-run]   # 抓取+diff+报告;--dry-run 不写快照
uv run watchtower diff --source ID --old FILE --new FILE   # 对比任意两份快照(调试用)
uv run watchtower validate                        # 只校验配置
```

- 退出码:0 = 正常(含无变更);1 = 配置错误;2 = 抓取失败
- 日志:stdlib logging,INFO 到 stderr,报告本体到 stdout(便于管道)

## 7. 项目结构

```
watchtower/
├── config.toml
├── pyproject.toml
├── src/watchtower/
│   ├── models.py          # 第 3 节数据模型
│   ├── adapters/
│   │   ├── base.py
│   │   └── clinicaltrials.py   # (或所选的其他源)
│   ├── store.py
│   ├── diff.py
│   ├── filters.py
│   ├── report.py
│   └── cli.py
├── data/                  # gitignore
│   ├── snapshots/
│   └── reports/
└── tests/
    ├── test_diff.py
    ├── test_filters.py
    └── fixtures/          # 手工构造的快照 JSON
```

## 8. 测试要求

- `diff.py` 和 `filters.py` 必须有单元测试,用 fixtures 覆盖:首次运行 / 纯新增 / 纯删除 / 单字段变更 / 多字段变更 / 规范化后无变更 / 每种 filter
- adapter 不要求测试(依赖外部 API),但 `fetch` 的字段映射逻辑抽成纯函数并测试
- 全部测试 `uv run pytest` 通过

## 9. 验收标准

1. `watchtower run` 首次运行:建立基线,报告输出"首次运行,基线 N 条"
2. 第二次运行(源无变化):输出"无变更"
3. 手工篡改最新快照文件中某记录的一个 watch_field,再 `run`:报告准确列出该变更
4. 配置一条 `ignore_fields` 规则命中该字段,再测:变更被过滤,`filtered` 计数 +1
5. 断网状态 `run`:进程报错退出(码 2),快照目录无新文件
6. 新增第二个 adapter 时,`diff.py` / `filters.py` / `report.py` / `store.py` 零改动(代码评审确认)

## 10. 里程碑(建议给 Claude Code 的分步顺序)

1. models + store + diff + 单元测试(不碰网络)
2. filters + 单元测试
3. reporter + CLI 骨架,用 fixtures 端到端跑通
4. 真实 adapter 接入,跑通验收 1-5
5. (之后人工做)连续挂机一周,观察噪音,迭代 filter 规则
