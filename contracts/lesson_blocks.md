# M57 课程板块

用户 2026-11-30 决定：任务保存结构化板块（D1）；P1 只交能力，不切换每日出课（D2）；
历史按实际内容读取（D3）；用板块格式生成新课时，严格按当阶段科目选单（D4）。

## 1. 板块库与科目选单

M0 `reference.lesson_block_library` 登记可选 YAML 文件。最小示例：

```yaml
schema_version: 1
default_layout: [observe]
card_types:
  word_card: {format: vocabulary_v1}
blocks:
  observe:
    title: 自选观察
    kind: markdown
    writing_instructions: 先给出问题，再提供解析。
    checks:
      - contains_text: 先独立作答
      - has_heading: {level: 3, text: 答案与解析}
    display: {default_open: true}
  words:
    title: 词卡
    kind: cards
    card_type: word_card
    writing_instructions: 按词表顺序写词卡。
```

- 板块 ID 匹配 `^[a-z][a-z0-9_]*$`。`title`、`writing_instructions` 是必填非空文本。
  `kind` 只允许 `markdown` 或 `cards`。`cards` 必须引用 `card_types` 已声明的 `card_type`，
  并且不得有 `checks`。每个 `card_types` 定义只有 `format`，支持 M58 的 `vocabulary_v1` 和
  `concept_v1`；
  不提供卡型时可用 `card_types: {}`。
- `display` 可选，只接受布尔值 `default_open`，缺省 `false`。
- Markdown 的 `checks` 可选，缺省 `[]`；每项恰有一个算子。`contains_text` 的非空文本按字面匹配。
  `has_heading` 只接受 `{level, text}`：级别是 2–6 的整数，文字是非空文本；要求指定级别和标题
  文字的 `#` 式 Markdown 标题，且到下一同级或更高级标题前有非空正文。反引号或波浪号围栏可带缩进或列表标记，
  围栏里的行不算标题；关闭围栏须与开启围栏字符相同、长度不短于开启围栏，且没有信息串。
- 每科 `lesson_blocks` 是完整有序选单；缺省才用 `default_layout`。选单非空、无重复且只能引用存在的
  板块，最多一个卡片板块。用 `vocabulary_v1` 的科目须有 M0 `features: [vocabulary]`（可另有其他特性）。
  `concept_v1` 不要求科目特性；两种卡源均由 M0 按科目登记。
  板块库不写死任何预设标题或必选板块。未知字段、无效格式或引用报带字段路径的 `ContractError`。

## 2. 阶段快照

在 M0 写入目录 `state.stage_lesson_layouts` 中保存 UTF-8 JSON：
`{schema_version: 1, stage_key, subjects: {科目: [完整定义, …]}}`。完整定义保留库字段以及 `id`；
显式填 `checks`（卡片为 `[]`）和 `display.default_open`；卡片解析出 `card_format`。不引用库路径。

文件名为 `layout--<把阶段键中的 / 换成 !>.json`。M37 自述阶段键形如
`self_report/<plan_id>/<revision>/<phase_index>`，M35 诊断阶段键形如
`<session_id>/<revision>/<phase_index>/<start>`；四段使用小写字母、数字、`_` 或 `-`。
读取会核对文件中的原样键。未登记目录或没有该阶段文件返回 `None`；文件存在但无效则报契约错误。
写入用同目录临时文件，重读校验后 `os.link` 发布，不替换目标。同阶段同值重试返回已存内容，
不同值报契约错误。冻结和读回都不读现行库或重新解析科目选单。

## 3. 任务存档和统一读视图

任务的 `lesson_blocks` 为 `{schema_version: 1, entries: [...]}`，非空、ID 不重复、最多一个卡片板块。
文字条目的精确字段是 `id, title, kind, checks, display, payload`，`payload` 只有 `markdown`：
非空、不能是去掉两端空白后的 `待确认`、不含 `{{`，并满足该条目存下的 `checks`。
卡片条目精确为 `id, title, kind, card_type, card_format, display, payload`，`payload` 只有 `cards`，
由 M58 `validate_cards` 按 `card_format` 校验。顶层词表的存在性和顺序由 M36 校验。

`task_blocks` 不修改原任务。新格式直接返回存档条目；旧正文按保存的二级标题拆节，返回 `id: null`、
原节标题、`kind: markdown`、空 `checks` 和节内文字（去两端空白）；只默认展开第一节。
首个二级标题之前若有非空导读，在各节前返回一个默认折叠的 `markdown` 条目，`id` 和 `title` 都为 `null`、
`checks` 为空、`payload.markdown` 为去两端空白后的导读。
旧词卡若存在，追加 `id: null`、`kind: cards`、`card_format: vocabulary_v1` 和卡片载荷，
不假造原记录未存的板块标题或卡型 ID。
`task_cards` 返回新格式卡片载荷，或旧格式顶层 `vocabulary_cards`；没有则返回 `None`。
调用者只读这些视图，不应原地修改返回值；需要格式时从 `task_blocks` 的卡片条目读取。

## 4. Python 端口（`ky.lesson_blocks`）

| 接口 | 契约 |
|---|---|
| `stage_key_parts(key) -> tuple[str, int, int]` | 按 §2 解析计划前缀、修订号和 phase 序号。 |
| `load_lesson_block_library(workspace) -> dict \| None` | 读取并校验登记库；未登记返回 `None`，登记文件缺失或无效报 `ContractError`。 |
| `resolve_lesson_layouts(workspace) -> dict` | 读取一次库并解析所有登记科目的有序完整定义；未登记库报 `ContractError`。 |
| `freeze_stage_lesson_layouts(workspace, stage_key, layouts) -> dict` | 用已解析选单冻结，并返回完整已存快照。 |
| `load_stage_lesson_layouts(workspace, stage_key) -> dict \| None` | 只读指定阶段快照。 |
| `check_saved_blocks(value, path) -> None` | 只按存档定义验证内容；错误路径以 `path` 为前缀。 |
| `fill_blocks(entries, layout, path) -> dict` | `layout` 为一科冻结定义；提案条目仅有 `id, payload`。严格匹配 ID 序列，取冻结定义生成存档形状（不保留写作说明和卡片的空 `checks`）。M36 随后校验存档载荷。 |
| `task_blocks(task) -> list[dict]` | 统一板块读视图，输入为已校验任务。 |
| `task_cards(task) -> list[dict] \| None` | 统一卡片载荷读视图，输入为已校验任务。 |

`stage_key_parts` 的 M37 前缀含 `self_report/`，M35 前缀为 session ID，末段为 ISO 起始日。
修订号为正整数，phase 序号为非负整数；格式错误报 `ContractError`。

## 5. 后续接入

- **P2**：M36 写生产输入包前冻结，旧阶段不补建，同计划修订继承前身格式（见 M36 冻结表）；
  开阶段端口不写。M45 / M46 与提示词按选单交课程，滑块复习块暂留旧正文。本轮不登记真实库，
  不切换正式出课。结构算子不能证明内容正确，内容仍需核查。
- **P3**：网页按板块折叠，配图按板块 ID 锚定，`ai_context` 和词卡学习事件已接存档读视图。
  云端检查、Win顺插件和个人出图脚本由仓库外另改。本轮不登记真实库，不启用新格式；
  P2 与 P3 验收后从一个新阶段启用新格式，再移除 `study_mode`。P1 不接生产方或展示方。
- **P4a 已接格式**：支持概念卡存档、展示、练习和动作记录，不登记真实板块库。
  **P4b 已接按科词库**与多科词批。**P4c-1 已接概念卡出批与确认**，复习分钟留给 P4c-2。
  **P5**：阶段快照增加复习日选单。

契约验收：`py -3.12 -m unittest tests.contract.test_lesson_blocks`。
