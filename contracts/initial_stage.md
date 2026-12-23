# M37 自述入门阶段端口

状态：用户 2026-10-12 确认从自述课程起点开始，不强制先做诊断。实现位于
`ky/initial_stage/`；契约测试为 `tests/contract/test_initial_stage.py` 与
`tests/contract/test_stage_continuation.py`（阶段延续记录）。

## 职责

将 M34 的一条真实自述记录转成短期、待明确采用的学习阶段。自述是安排依据，不是诊断结论。

滑块阶段提案（用户 2026-11-30）：按 M53 `slider_prebuild` 写 v2 块清单。卡片科目只排学习批位，不建复习项，
正常词汇内容项的 `quantity` 填引用该项的批位数；M37 不增加内容项种类。带正文科目仍按原 L/R 分段。
本模块不创建 M35 会话、试卷、评分、掌握度、完成事件或 FSRS 记录。存在有效 M35 阶段时，M35
优先；M37 仅在没有覆盖目标日期的 M35 阶段时生效。阶段期限届满不自动表示完成，需依据后续反馈
另行调整。

## 公开接口

```python
build_initial_stage_input(workspace, note_id, *, start, end_exclusive) -> dict
submit_initial_stage(workspace, staged_path, *, confirmed) -> dict
load_initial_stage(workspace, *, as_of) -> dict | None
active_learning_stage(workspace, *, as_of, diagnostic_snapshot=...) -> dict | None
record_stage_continuation(workspace, record) -> dict
stage_continuations(workspace) -> list
stage_lineage(workspace, key) -> dict | None
continuing_stage(workspace, day) -> dict | None
active_learning_stage_if_extended(workspace, *, as_of, stage_key, window_end_exclusive) -> dict | None
```

参数先校验。`note_id` 必须精确匹配 M34 已保存记录；自述文字不用于正则判断或推断测评结论。
日期窗口为半开区间。输入保存到 `staging/initial_stage/input--<input_id>.json`；模型提案由调用方
写到同目录 `proposal--<input_id>.json` 后交给 `submit_initial_stage`。提案只有 `confirmed=True`
才可发布。`diagnostic_snapshot` 是可选的已读取 M35 阶段映射或 `None`；M36 `load_learning_view` 可传入已有快照，
避免同一操作重复读 M35。

## 输入与提案

输入 kind 为 `initial_stage_input`，包含 `input_id`、`plan_id`、M34 原始 note（含真实 `note_id`）、
起止日期和来源快照：有效预算科目、逐日预算、累计预算、可日评估知识点、登记可读取教学资料。
文本资料只给有限摘录，完整文本仅用于当前来源校验，不写进输入包。

提案精确包含 `schema_version: 1, kind: initial_stage_proposal, input_id, plan_id, note_id,
source_kind: self_report, start, end_exclusive, available_minutes, overall_route, phases`。
每个阶段为 `{index, start, end_exclusive, content}`。每个 content 项包含 M35 阶段项的六个字段
`subject_id, knowledge_point_ids, activity, quantity, unit, estimated_minutes`，另加
`citations: [{resource_id, locator}]`。locator 沿用 M36 的 PDF 页码或文本原文摘录格式。
数量是计划投放量；没有 `session_id`、结果版本或掌握度字段。

提交时重读 M34 note、日期窗口内预算、知识点和教学来源快照；来源或输入变化则拒绝旧提案。阶段项目
按科目预算、知识点归属和 M36 教学来源公开校验端口检查。修订文件追加保存为
`state.initial_stage/plan--<plan_id>--r<revision>.json`，活动索引由原子替换写入
`state.initial_stage/active.json`。同一提案重试复用修订并重建活动索引；旧修订不覆盖。

`load_initial_stage` 仅返回覆盖目标日期的已采用 M37 阶段。`active_learning_stage` 先选择覆盖目标日的
M35 阶段，否则选择 M37，返回来源类型、稳定阶段键、计划修订与当前阶段。M36 用同一阶段键绑定每日
正式任务并累计扣减全部历史投放；新修订只表示新安排，历史不被推断为完成或掌握。

## 阶段延续记录

延续让同一个阶段键在原计划窗口之后继续生效，并把另一个阶段已经讲过的课程并入它，阶段键不变：
不发 M37 新修订，不改写旧计划、旧课程和旧记录。键含修订号，换修订会让重学与数量扣减断开，所以不用新修订。

只写一次的记录 `continuation--<plan_id>--<n>.json`，与计划同目录，`n` 从 1 连续：

```json
{ "schema_version": 1, "kind": "stage_continuation",
  "stage_key": "self_report/<plan_id>/<revision>/<phase_index>",
  "window_end_exclusive": "YYYY-MM-DD",
  "absorbs": [ { "stage_key": "self_report/<other>/<rev>/<idx>",
                 "lessons": [ {"date": "YYYY-MM-DD", "task_index": 0,
                               "outline_date": "YYYY-MM-DD", "stage_item_index": 0} ] } ],
  "reason": "…", "recorded_on": "YYYY-MM-DD" }
```

- 键格式是 `self_report/<32 位十六进制 plan_id>/<修订号>/<阶段序号>`；文件名中的 `plan_id` 必须等于
  `stage_key` 的 `plan_id`，一个计划只延续一个阶段键。
- `absorbs` 只在 `n = 1` 的记录出现且非空；其中每个被吸收阶段键互不相同、不等于 `stage_key`，
  `lessons` 非空，`(date, task_index)` 不重复。之后的记录只延长窗口，
  `window_end_exclusive` 必须严格大于上一条。`lessons` 是对齐表：`date`/`task_index` 指被吸收阶段的
  一份正式课程任务，`outline_date` 是它在被延续阶段大纲里对应的行，`stage_item_index` 是它在被延续阶段
  内容项里的序号。
- 本模块只校验形状与键格式，不 import M42、不读正式课程；课程是否存在、`outline_date` 是否为大纲行、
  `stage_item_index` 的科目与知识点是否相符，由调用方（M45）校验。唯一例外：被吸收阶段的计划是本模块
  自己的数据，所以写入时读取它的窗口，要求 `outline_date` 不落在被吸收阶段自己的窗口内——否则历史序号
  更大的被吸收阶段会在那一天压过被延续阶段，M42 追加天的窗口检查随之失败。
- `record_stage_continuation(workspace, record)` 先校验参数（非法值为带路径的 `ContractError`），
  再追加记录并返回写入的记录。同一计划已有记录时：窗口已被某条记录覆盖则**不写**，返回最早覆盖它的记录；
  同内容重复提交因此是幂等的；带 `absorbs` 的请求必须与已登记的 `absorbs` 相同，否则报错；
  已有记录后再带 `absorbs` 并延长窗口也报错。第一条记录必须带 `absorbs`。未登记 `state.initial_stage`
  报 `ContractError`。`n` 用 `os.link` 发布，目标已存在即原子失败并报 `ContractError`，不先检查再写。
- `stage_continuations(workspace)` 按 `plan_id`、`n` 顺序返回全部记录，未登记或没有记录返回空列表。
  记录文件损坏、文件名与内容不符、`n` 不连续、窗口不递增、`absorbs` 出现在非首条记录——一律
  `ContractError`（找不到可跳过，找到但无效则拒绝）。
- `stage_lineage(workspace, key)`：`key` 是某条延续记录里被吸收的阶段键时返回
  `{root_key, lessons}`（`lessons` 为该阶段的对齐表）；`key` 是被延续阶段自身时返回
  `{root_key: key, lessons: []}`；否则 `None`。
- `continuing_stage(workspace, day)`：仅当 `active_learning_stage(day)` 为 `None` 时才可能返回；
  返回窗口末日不晚于 `day` 且末日最晚的延续链 `{root_key, window_end_exclusive}`，**条件是该链的计划
  或它吸收的计划是 `active.json` 里最后被采用的**——之后若又采用了别的计划，返回 `None`，
  避免已被取代的阶段复活。
- `active_learning_stage_if_extended(workspace, *, as_of, stage_key, window_end_exclusive)`：**只读**，
  返回 `active_learning_stage(as_of)` 在“`stage_key` 的窗口已延长到 `window_end_exclusive`”这个假设下的
  结果（形状同 `active_learning_stage`）。窗口只会被拉长、不会被缩短：已登记的窗口末日更晚时取登记值。
  历史序号更大的阶段仍压过它。调用方用它在写延续记录之前核对“这些日期延长后是否归该阶段”
  （M45 校验迁移 spec 的追加天）。先校验参数，不写任何文件，不改变 `active_learning_stage` 的输出。

`active_learning_stage` 读取延续后的窗口：候选阶段相位的 `end_exclusive` 取计划值与该阶段键已登记的
最大 `window_end_exclusive` 中较大者，只改相位窗口，不改计划顶层字段；阶段键、历史序号的选择规则不变。
含义是：延续窗口内、原窗口之后的日期（以及原窗口内的日期）由该阶段生效，但历史序号更大的阶段仍压过它。
`load_initial_stage` 与 M37 的输入、提交仍读计划自己的窗口。没有任何延续记录的工作区，
`active_learning_stage` 的输出与引入延续记录之前的实现逐字节一致。

## 工作区与边界

`state.initial_stage` 是可选目录，真实个人路径仅放本地补充注册表。缺登记时只读返回空，写入报
`ContractError`。M36 `load_learning_view` 仅在 M37 自述阶段生效时增加 `learning_context.initial_stage`；
网页标注“自述起点、尚未测评”。
阶段采用本身不代表学习完成，不影响 M30/M32/FSRS。
