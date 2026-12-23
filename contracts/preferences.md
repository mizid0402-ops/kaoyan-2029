# M63 个人偏好与配置体检

## 1. 用途

把学过的判定规则、时区、运行和同步方式、空档期卡片开关与程序分开。M63 属于底座域，
只校验和读取配置，不判定学习活动，不排程、不调用站点脚本，也不发卡。旧系统不读取本端口。

在 M0 注册表（或本地补充文件）用 `settings.preferences` 登记文件路径。
`examples/preferences.yaml` 是中性模板，不是运行时缺省配置。

## 2. 文件格式

UTF-8 YAML，顶层为映射：

```yaml
schema_version: 1
evidence_rule: mentioned_only
timezone: UTC
run:
  mode: manual
  # window: {start: "07:00", end: "23:15"}
sync: local
gap_new_cards: {}
card_batch_size: {}
```

| 键 | 必填 | 取值与规则 |
|---|---|---|
| `schema_version` | 是 | 整数 `1`，非布尔 |
| `evidence_rule` | 是 | `mentioned_only` 或 `studied_unless_denied` |
| `timezone` | 是 | `zoneinfo.ZoneInfo` 能加载的 IANA 时区名 |
| `run.mode` | 是 | `manual`（手动）或 `scheduled`（定时） |
| `run.window` | 仅 `scheduled` 必填 | `manual` 时不允许；映射 `{start, end}` |
| `run.window.start`、`run.window.end` | 有窗口时必填 | `"HH:MM"` 字符串，按 `timezone` 理解 |
| `run.enabled` | 否（缺省 `false`） | 布尔，允许 M79 正式写；手动与定时模式都可配置 |
| `run.steps` | 否（缺省空映射） | 版本化环节 ID → `{enabled: 布尔}`；手动与定时模式都可配置 |
| `sync` | 是 | `local` 或 `site` |
| `gap_new_cards` | 否（缺省空映射） | 注册的卡片科目 ID → 布尔；未写的卡片科目为 `false` |
| `card_batch_size` | 否（缺省空映射） | 注册的卡片科目 ID → 正整数（非布尔）；未写的卡片科目为 `15` |
| `ai_draft` | 否（缺省空映射） | M74 起草偏好；`tasks` 将任务种类映射到 `executor` 和 `local_only` |

- `mentioned_only`：默认没学，原话提到这科学了才算；这是公开模板的值。
- `studied_unless_denied`：有可见心得就算学过，原话表明没学才不算；这是作者现行规则。
  两种规则都只管有课科目，卡片科目不受影响。
- 定时窗口的 `start` 必须早于 `end`，不跨午夜。
- 环节 ID 匹配 `^[a-z][a-z0-9_.-]*\.v[0-9]+$`。M63 不查登记、依赖或能否关闭，交 M78 校验。
- `local`：本机看课，不调站点脚本；`site`：拉取、发布走站点脚本。
- `gap_new_cards` 只决定阶段结束后的空档期里该科是否照常出新词批。用户可随时取消
  （2026-12-02）；改动在 M77 下一次出批判断时生效。
- `ai_draft.tasks.<kind>.executor` 是字符串，缺省 `default`；可填 `manual`、`default`
  或执行档名。`local_only` 是布尔，缺省 `false`。M63 只校验形状，不查执行档是否存在。
  开单时调用方总要显示执行档和 `Executor.processing`（是否外发，软提醒）；`local_only: true`
  时 M74 拒绝选用标为 `remote` 的档（硬拦截，也约束覆盖选项）。见 `contracts/ai_draft.md`。

## 3. 公开端口

| 接口 | 说明 |
|---|---|
| `Preferences` | 不可变偏好数据类，字段见下方 |
| `parse_preferences(raw, workspace, *, source="settings.preferences")` | 纯校验并返回偏好 |
| `load_preferences(workspace)` | 从登记文件加载并返回偏好，不套模板 |
| `ConfigFinding` | 不可变体检项：`field: str`、`problem: str`（中文说明及补法） |
| `check_config(workspace)` | 按顺序返回 `tuple[ConfigFinding, ...]` |

`Preferences` 的字段为 `evidence_rule: str`、`timezone: str`、`run_mode: str`、
`run_window: tuple[time, time] | None`、`sync: str`、`gap_new_cards: Mapping[str, bool]`、
`card_batch_size: Mapping[str, int]`、`ai_draft: Mapping[str, AiDraftChoice]`、
`run_enabled: bool`、`step_switches: Mapping[str, bool]`（只读）。`AiDraftChoice` 含
`executor: str` 和 `local_only: bool`。两份卡片映射只读，每个卡片科目恰有一项。
解析只从 `workspace` 取科目档案，不读文件。

### 3.1 错误路径

- `load_preferences` 先调用 `workspace.require("settings.preferences")`；未登记时原样抛出
  `not registered`。读文件、UTF-8 和 YAML 语法错误的路径为 `settings.preferences`。
- 字段错误用偏好文件里的相对路径（如 `run.window.start`）。`source` 只用于文件级路径，
  不给字段路径加前缀。未知键拒绝，路径指向该键；重复键由严格 YAML 加载在文件级拒绝，
  路径为 `settings.preferences`，消息里带键名和行号（与工作区其他严格 YAML 文件相同）。
- 时区加载失败报 `unknown timezone`（`timezone`）。缺少或不允许的窗口、窗口时序错误
  都指向 `run.window`；单个时间无效指向该时间字段。
- `gap_new_cards.<id>` 未登记报 `unknown subject`，已登记但不是卡片科目报
  `not a cards subject`，开关值不是布尔也在该路径报错。
- `card_batch_size.<id>` 的科目检查与开关相同，非正整数（包括布尔）在该路径报错。

## 4. 体检和 CLI

`check_config` 收齐以下各组，不因某一项缺失而提前退出；同组按注册表的科目顺序：

1. 未登记偏好时，提示复制模板、修改后登记 `settings.preferences`；已登记但加载违约时，
   用契约错误的字段路径和消息生成一项。
2. 每个有课科目在 `reference.knowledge_trees.<id>` 缺登记时，提示补登记知识树。
3. 每个 `full_exam` 的有课科目在 `reference.exam_indexes.<id>` 缺登记时，提示补登记；
   没有完整真题可改 `question_source` 为 `partial_recall` 或 `textbook_only`。

参考数据只检查是否登记，不读取知识树或真题索引；仅偏好文件检查能否加载。

```powershell
py -3.12 -m ky preferences check [--workspace P] [--json]
```

| 退出码 | 输出 |
|---|---|
| `0` | 没有缺项：`配置体检通过` |
| `1` | 有缺项：逐条输出字段与补法 |
| `2` | 工作区注册表定位或加载违约：向标准错误输出契约错误 |

`--json` 将体检结果输出为 `{"findings": [{"field": "…", "problem": "…"}, …]}`，
通过时为 `{"findings": []}`。退出码不变；注册表违约不生成体检结果。
