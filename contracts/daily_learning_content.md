# M36 每日学习内容端口

用户 2026-10-12 确认：从 Study Workspace 抽通用核心，再接入每日知识点、详细内容和网页。
实现 `ky/daily_learning_content/`；通用核心 SW-LC01 位于其 `core/`；模块登记见
`reference.module_catalog`。本模块不调用模型，不将内容投放当作学习完成。

## 公开端口

- `latest_content_date(workspace, not_after) -> date | None`：只读正式内容目录的文件日期，
  返回不晚于上界的最近正式日；无注册或无文件为None。排除未来和暂存/预览，
  不读正文、不创建目录；非法文件名报错。调用方随后必须走正式内容端口读取及校验选中日。
  用于M16在新任务保存前继续显示最近课程，避免午夜先切到空白日。

- `daily_input_data(workspace, day) -> dict`：只读准备预算、阶段剩余投放量、知识目录、
  登记教学资料、学习记录和生成约束；资料缺失/无确认阶段/没有新学预算进入 `blockers`。
- `build_daily_input(workspace, day) -> dict`：将输入保存为
  `staging/daily_learning_content/input--<input_id>.json`，返回输入与路径。
- `read_daily_submission(workspace, input_id) -> tuple[dict, list[dict], Path] | None`：只读同一
  `input_id` 的原暂存输入和提案，返回 `(context, tasks, proposal_path)`；缺任一文件返回 `None`，
  非法标识或损坏的文件报 `ContractError`。不比较当前输入、不写文件；续做仍调用 `submit_daily_content`，
  由它核对正式内容是否完全相同。
- `submit_daily_content(workspace, proposal) -> dict`：校验暂存提案、输入新鲜度、任务与资料，
  将内容只写一次保存为 `state.daily_learning_content/YYYY-MM-DD.json`。
- `load_daily_content(workspace, day) -> dict | None`：读取已保存内容；未登记或不存在返回空。
- `load_learning_view(workspace, day) -> dict`：在 M33 `load_today` 的映射上附加学习上下文与
  正式内容（2026-12-02 从 M33 移入）。保留 M33 的 `view_hash`，仍只标识日期与复习题目。
  - 登记 M34 或 M35 时附加 `learning_context`，形状与 M19 相同。M35 的
    `diagnostics.active_stage_plan` 提供命中日期的已确认阶段内容、数量单位、估计分钟与复核日；
    数量是阶段目标，不另转为每日硬任务。若登记 M37、自述阶段覆盖目标日期且没有更优先的 M35
    阶段，则加 `active_learning_stage` 和 `initial_stage`，两者为同一份自述起点安排，
    不表示测评或已掌握。无有效 M37 阶段时不加这两个阶段键。
  - 登记 `state.daily_learning_content` 时附加 `daily_content`，内容是当天已保存的完整教学任务，
    没有记录时为 `null`。读取不创建目录、不生成内容、不代表完成；实际知识点名称与资料标题由
    保存记录携带，页面不得把内部 ID 当显示名称。
- `proposal_tasks(tasks: list[dict]) -> list[dict]`：从正式任务还原提案，去掉展示字段；普通板块
  只留 `id` 和 `payload`，重学保留原板块完整定义（P2-3）。
- `load_content_history(workspace, before) -> list`：读取指定日期前的投放记录。
- `lesson_titles(workspace, before) -> list[dict] | None`：未登记正式内容目录时返回 `None`；
  否则为 `before` 之前的每个正式课任务返回一行：
  `{"date": "YYYY-MM-DD", "title": 课题, "knowledge_point_ids": [知识点 ID, ...], "goals": 学习目标}`。
  按日期、再按当天任务顺序排列。排除 `before` 当天：当天发布不等于已经学过。
  `goals` 取 M57 `task_blocks(task)` 返回的第一个 `title` 为“学习目标”的条目的
  `payload["markdown"]`；没有该条目（例如只有词卡、没有正文）时为 `None`。
  用板块格式（M57）的科目，板块库里学习目标板块的 `title` 须为“学习目标”，`goals` 才取得到。
- `lesson_titles_from_history(history) -> list[dict]`：在 `load_content_history` 的返回值上做同样的投影，
  不再读取文件。调用方已有本次截止日的历史时可复用同一份记录；是否登记由调用方区分。

登记 `state.daily_learning_content` 为可选目录，本地配置放 `data/personal/`。
只读端口不创建目录；写入端口未登记时报 `ContractError`。参数先校验，文件错误转契约错误。

## 输入

已登记M42 `state.stage_outlines` 时，正式输入增加 `stage_outline`：与当前教学阶段键匹配的
当天原定范围、当前范围与日修订原因。新课日期无匹配大纲时进入blockers；已有正式内容的
读取/修订不追溯阻断。大纲修订改变输入快照，旧提案拒绝。见 `contracts/stage_outline.md`。

工作区登记了 M37 阶段延续记录（`contracts/initial_stage.md`「阶段延续记录」）时，context 增加：
`blocker_codes`——字符串列表，与 `blockers` 一一对应，让调用方不靠消息文字判断情况；已定义的编码
只有 `stage_outline_day_missing`（当前教学阶段尚无当天大纲），其余 blocker 一律为 `other`；
`stage_continuation`——仅当当前阶段键本身是某条延续记录的被延续阶段时出现，值为
`{root_key, absorbs}`，`absorbs` 是该记录登记的被吸收阶段与对齐表。延续记录在构建输入快照时只读一次，
重学校验用的就是快照里的这一份。没有登记延续记录的工作区，输入包不含这两个键，字节与旧实现一致。

已登记 M41 时，context 增加 `vocabulary_reviews`：按当日正式复习预算抽取的词卡、候选、
权重和已学来源；见 `contracts/vocabulary_review.md`。未登记时不新增字段。

`schema_version: 1, kind: daily_learning_input, input_id, date, context`。
context 包含 `budget`（每科可用新学分钟）、`subject_features`（M0 当前科目特征快照）、
`stage_key`、`stage_items`、
`knowledge_points`（ID、名称、科目、当日可评估范围、所属层级）、`materials`、
`learning_context`、`previous_contents` 和 `blockers`。`stage_source_kind` 仅在 M37 正式阶段时为
`self_report`；M35 沿用既有来源字段。
P2-2：有阶段键 K 且非试学预览时，按下列顺序决定 `context.lesson_layouts`（科目到有序完整定义）：

| 顺序 | 条件 | 选单 |
|---|---|---|
| ① | K 已有快照 | 用已存 `subjects`，不写 |
| ② | 板块库或阶段快照目录未登记 | 无 |
| ③ | 全部历史（含当天）已有 K 的课程 | 无；旧阶段不中途补建 |
| ④ | 日期最晚且带阶段键的历史课，与 K 同计划但修订号不同 | 继承其快照的 `subjects`；前身没有快照则无 |
| ⑤ | 其余（新计划、新 phase 或首次出课） | 从现行库解析 |

无选单省略整键。`daily_input_data`（含 dry-run）只返回上下文，不写快照；两个生产输入构建端口在
写输入包前冻结 ④、⑤ 取得的选单。提交时重算上下文，已有快照走 ①；填充用输入包内的定义。
`previous_contents` 的新旧格式词卡同样以 `vocabulary_cards` 摘要给出，不包含正文或完整板块。
卡片摘要只摘词卡（`vocabulary_v1`），概念卡不写入 `vocabulary_cards`。

阶段项保留 `activity, quantity, unit, knowledge_point_ids`，新增 `remaining_quantity`。
remaining 指尚未投放的数量，绝不表示已学或已掌握。相同阶段键的历史已投放量扣减，
按该阶段全部已保存日期累计，不能把全阶段数量每日重复安排。`previous_contents` 只列目标日前记录；
阶段修订后键变化，旧投放记录作为上下文保留。缺知识树、无每日可评估知识点、无教学资料或无确认阶段
均以可读原因进入 `blockers`。
正式内容的阶段来源统一由 M37 `active_learning_stage` 适配；M35 阶段优先，M37 自述阶段仅在无有效
M35 阶段时生效。自述阶段内容项允许附来源引用，由 M36 教学来源定位校验端口验证。

教学来源限台账登记的本地 `textbook/reference_notes/ai_generated`，
未撤回且允许结构化；知识树/考纲不能代替教学资料。文本资料提供有限摘录和路径；
PDF 提供路径与页数，模型按任务实际读取相关页。缺失文件进入缺口，登记文件无效则报错。
提交时对每份文本源只读取一次，完整文本仅在当前校验操作内复用，不写入输入包。

## 提案与任务

顶层键精确为 `schema_version, kind, input_id, date, tasks`；
kind 为 `daily_learning_content_proposal`。
每个任务精确包含：

| 字段 | 含义 |
|---|---|
| `title` | 可读任务标题 |
| `subject_id` | 登记且当前有新学预算的科目 |
| `knowledge_point_ids` | 非空、合法、可日评估的知识点；遵循阶段指定范围 |
| `stage_item_index` | 当前阶段内容项序号 |
| `quantity` | 本任务投放数量，正整数，不超过阶段剩余总量 |
| `minutes` | 正整数，各科任务之和不超过当天各科新学预算 |
| `body` | 可选；若提供，须为非空中文 Markdown，按顺序包含二级章节“学习目标/知识讲解/最小例子/练习/完成标准”，各节非空 |
| `lesson_blocks` | 可选，与 `body` 及顶层 `vocabulary_cards` 互斥；提案给 ID 与载荷，保存记录还含标题、显示设置与核查定义（见 M57） |
| `citations` | 非空来源定位列表，每项含 resource_id 与 locator |

`vocabulary_words` 是词汇型科目任务的可选字段，值为非空、不重复的词条文本列表；只有 M0
登记 `vocabulary` feature 的科目可以提交。其词数由列表长度计算，不改变阶段 `quantity`。
缺少字段表示没有提供词数，不得从任务标题或正文推断。保存、修订与历史上下文保留此字段；旧记录
继续按无此字段的格式读取。

`vocabulary_cards` 是供 M39 学习词卡组件使用的可选字段，元素精确为
`{word, meaning, pronunciation}` 三个非空文本。提交时复用 M39
`validate_vocabulary_cards(cards)`；该字段要求同时提供 `vocabulary_words`，且卡片 `word`
必须与该词表逐项、同序完全一致。它只允许用于 M0 已登记 `vocabulary` feature 的科目。
正式任务至少提供 `body`、`vocabulary_cards`、`lesson_blocks` 之一，否则报
`expected body, cards or lesson_blocks`。旧格式可同时提供正文和词卡；有 `body` 就校验五节，
空串或非字符串不因有卡片而获准。格式判定只看任务字段，不看当前科目 `study_mode`。
词表仍是唯一数量真源，卡片不单独计数；旧格式保存、修订与历史上下文仍保留卡片数据。

新格式提案的 `lesson_blocks` 为 `{schema_version: 1, entries: [{id, payload}, …]}`；条目 ID
和顺序必须与输入中本科的冻结选单完全一致。未冻结或无本科定义时报 `no frozen lesson block layout for this subject`。
保存前用选单补齐定义并按 [M57](lesson_blocks.md) 校验；`vocabulary_v1` 卡片块要求任务顶层有
`vocabulary_words` 且卡片的 `word` 与词表逐项、同序完全一致。非词汇格式卡片块所在任务不得有
顶层 `vocabulary_words`，违规报该字段路径。读回只按任务自身的定义校验。
重学任务沿用存档形状，见下节；P1 保留原格式入口，不切换每日出课。

P4c1-7：课程生产方只经 M45 / M46 用 `{id, card_ids}` 交概念卡板块，由程序组装卡面给 M36；
不在 M36 直写提案里写概念卡。M36 存档和读回仍按 M57/M58 校验实际载荷。

locator 为 `{"type":"quote","quote":"原文完整子串"}`（UTF-8 文本），或
`{"type":"pages","start":1,"end":2}`（PDF 实际页序，闭区间）。
来源须适用于任务科目；文本引用必须在源文件中，PDF 页序必须在实际页数内。
这是可定位性校验，不证明讲解正确，也不证明模型实际阅读了引用页。

新输入建立后，阶段、预算、笔记、资料或先前投放发生可见变化时旧提案拒绝。
重复提交相同输入和任务返回已保存结果；不同内容不得覆盖当日文件。
暂存与正式文件均 UTF-8；只写一次目标用临时文件重读校验后 os.link 发布。
保存记录额外带 `knowledge_point_names` 与引用的 `source_title`，供页面展示可读名称；M37 正式内容另带
`source_kind: self_report`，供 M16 标注自述起点。
内部 ID 仍用于校验和后续接口，不作为网页文案。

## 重学任务（reissue_of）

正式提案任务可带可选字段 `reissue_of`，表示复制某一已保存日期的任务重新投放，用于未掌握的
知识点；普通任务不带此字段。

`reissue_of` 精确包含两个键：`date` 为 `YYYY-MM-DD` 文本，须等于已保存正式内容的日期；
`task_index` 为该记录 `tasks` 中的 0 基序号，非负整数。多键或缺少任一键均报契约错误。

提交时按引用日期读取当前有效的正式内容（已发布修订时读修订后的版本）。被引用任务必须存在；
当前任务与它的 `subject_id`、所属教学阶段 `stage_key` 必须相同；`title`、`subject_id`、
`knowledge_point_ids`、`stage_item_index`、`quantity`、`citations` 必须逐字相等；
`body`、`vocabulary_words`、`vocabulary_cards` 和 `lesson_blocks` 都须存在性与值一致。
新格式重学直接复制源任务的存档板块，不按选单重新填充，也不要求当前阶段有快照。`minutes` 为不超过
原任务 `minutes` 的正整数，可短于原任务；其余正文、引用、知识点范围和预算校验照常执行。

重学任务不计入阶段已投放量：输入包的 `remaining_quantity` 与提交时的剩余量判定都跳过带
`reissue_of` 的任务，因为它复制的是源日期已经计入的数量，重复扣减会挡住后续正常投放。
重学任务仍占用当天的科目新学分钟预算。

**延续源**：源日期内容的 `stage_key` 与当前阶段键不同时，仅当它是输入快照 `stage_continuation`
里登记的被吸收阶段（即 M37 `stage_lineage` 登记为当前阶段的延续）才允许重学，否则仍报“阶段与源不同”。
延续源除 `stage_item_index` 外字段逐字相等；`stage_item_index` 必须等于对齐表里
`(源日期, 源 task_index)` 对应项的 `stage_item_index`，表里没有这一项即契约错误。
科目、知识点范围与预算校验照常按当前阶段的内容项执行。数量扣减规则不变：重学任务不计数，
当前阶段的计划项只按当前阶段键统计。

没有 `reissue_of` 且没有 `supplement_of`（也没有延续记录）时输入包与保存记录的 JSON 字节与旧实现逐字节一致；
只有任务实际带新字段时才出现新键，保存、修订与历史读取都原样保留它。

## 补缺任务（supplement_of）

补缺同样遵守正式任务格式：板块、正文或卡片；旧格式有正文就校验五节。

正式与修订提案任务可带可选字段 `supplement_of`，表示补讲某个已保存任务的缺口（第 320 轮 M46
操作 A）；与 `reissue_of` 互斥，同现即契约错误。补缺任务正文是新写的，不复制源任务。
若以 `lesson_blocks` 提交补缺，使用当前输入中本科的冻结选单，而不是来源任务的定义。

`supplement_of` 精确包含两个键：`date` 为 `YYYY-MM-DD` 文本，不得晚于提案日期；`task_index`
为该记录 `tasks` 中的 0 基序号，非负整数。多键或缺少任一键均报契约错误。

提交时按引用日期读取当前有效的正式内容（已发布修订时读修订后的版本）。被引用任务必须存在、
科目相同；本任务的 `knowledge_point_ids` 必须非空且是源任务知识点的子集；`stage_item_index`
必须指向**当前阶段**同科目的阶段项（只用于归组展示，不要求知识点属于该阶段项——来源任务可以在
已结束的阶段）。标题、正文、引用、知识点可日评估范围与预算校验照常执行。

补缺任务不计入阶段已投放量：输入包的 `remaining_quantity` 与提交时的剩余量判定都跳过带
`supplement_of` 的任务（与 `reissue_of` 同理），它仍占用当天的科目新学分钟预算。

## 块序号（slider_seq）

依据：滑块排程细则 §2.5（M54 `contracts/slider_stage.md`）。正式与修订提案任务可带可选字段
`slider_seq`，值为非负整数，表示该任务对应所属阶段滑块计划里本科第几块。

用户 2026-11-30：对 v1 卡片科目的有效学习批位，按 M54 的 `teaching_item_index` 校验知识点范围，仍以原计划的
`stage_item_index` 核对序号及扣数量（原项扣一次），不改历史无卡复习任务。v2 学习批位直接使用自身的内容项。

- **只在任务带了这个键时才校验并读 M54**：经 `ky.slider_stage.load_slider_plan(workspace, stage_key)`
  取该阶段键的计划，没有计划即契约错误（"该阶段没有滑块计划却带了 `slider_seq`"）；同一次校验只读
  一次，同一提案的多个任务共用这份计划，不再另调 `block_of`。再按计划的公开形状在本科 `blocks` 里按
  `seq` 找块（找不到即契约错误，路径 `tasks[i].slider_seq`），且任务的 `stage_item_index` 等于该块的
  `stage_item_index`（不符即契约错误，路径 `tasks[i].stage_item_index`）。
- 非自述阶段键（诊断式阶段）带 `slider_seq` 时，M54 `load_slider_plan` 先报阶段键格式错误，仍是契约错误；
  正常流程只有滑块阶段才会盖序号。
- **不带该键的任务一律不读 M54**：诊断阶段、旧阶段、未登记 `state.slider_plans` 的工作区，行为与输出
  不变；没有该键时输入包与保存记录的 JSON 字节与旧实现逐字节一致。
- M36 只判断"有没有计划"，**不判断计划是否已生效**（不导入 M53，否则成环）；是否盖序号由 M45 决定。
- 重学（`reissue_of`）：`slider_seq` 的存在性与值必须与源任务一致，写法同 `vocabulary_words`；
  同一块再上一次。
- 补缺（`supplement_of`）任务不得带 `slider_seq`，带了即契约错误。
- 保存、修订与历史读取原样保留该键。

## 一日试学预览

P1 不改变试学输入与任务格式；试学不读取阶段板块快照。

没有确认的 M35 阶段时，允许单独准备一份一次性试学预览。该入口仍要求当天预算、
可日评估知识点和可读取的登记教学资料；缺项继续作为 blocker。预览不要求
`stage_item_index` 或 `quantity`，也不修改或代替阶段方案。

- `build_daily_preview_input(workspace, day)` 返回 `kind=daily_learning_preview_input`，
  上下文含预算、知识点、资料、学习反馈、blockers 与 `stage_confirmed`；输出至
  `staging/daily_learning_content/preview-input--<input_id>.json`。
- `save_daily_preview(workspace, proposal)` 接受 `kind=daily_learning_preview_proposal`，
  每项任务含 `title, subject_id, knowledge_point_ids, minutes, body, citations`。
  仍校验输入新鲜度、知识点、预算、正文小节和真实引用定位。
- 结果写入可替换的 `staging/daily_learning_content/preview--YYYY-MM-DD.json`，
  `kind=daily_learning_preview`、`status=pending_confirmation`；同时保存知识点名称与资料标题。
  重复生成可替换同日预览，不会写入正式 `state.daily_learning_content`、M33 日视图、
  M35 阶段状态或完成记录。
- `load_daily_preview(workspace, day)` 只读待确认预览；AI 对话负责向用户展示并等待确认。
  本端口不提供确认或转正操作。

短调用示例：

```python
from datetime import date
from ky.daily_learning_content import build_daily_preview_input

preview_input = build_daily_preview_input(workspace, date(2026, 10, 12))
```

命令行对应入口为 `ky daily-content preview-input --date D`、
`ky daily-content preview-submit --proposal PATH`、
`ky daily-content preview-show --date D`；均可附 `--workspace REGISTRY`。

## 正式内容修订

正式学习内容需要调整时，不覆盖已经保存的 `YYYY-MM-DD.json` 基版。M36 提供：

- `build_daily_revision_input(workspace, day) -> dict`：读取当前正式日内容、当前预算/阶段/知识点/
  教学资料快照和同阶段其他日期投放，保存
  `staging/daily_learning_content/revision-input--<input_id>.json`。当日现有投放不重复扣减，
  其他日期仍计入阶段数量。输入包为
  `schema_version, kind, input_id, date, base_revision, current_content, context`。
  `context.lesson_layouts` 按被修订日期的生效阶段与上面的冻结表决定。
- `submit_daily_revision(workspace, proposal, *, confirmed=True) -> dict`：仅接受显式确认的
  `kind=daily_learning_revision_proposal`。顶层字段为
  `schema_version, kind, input_id, date, base_revision, tasks`；任务沿用正式提案规则。
  提交时复用一次新鲜来源快照，验证预算、阶段、知识点和真实来源定位。

未修订基版的 `revision` 视为 0。新版本追加到
`state.daily_learning_content/revisions/revision--YYYY-MM-DD--rN.json`，随后原子更新同目录
`active--YYYY-MM-DD.json` 指针。读取端优先读取活动版本；无指针时继续读取原基版。
同一输入与同一任务的重试复用版本；若版本文件已写成但活动指针更新失败，重新提交可恢复激活。
已有后续版本时，旧提案不能重新激活。历史接口按日期读取每一天当前有效版本，修订不表示完成、
掌握或复习状态。

## 展示、边界与最小验收

M33 条件增加正式 `daily_content`；M16 正式内容页显示任务名称、知识点、分钟和正文入口。
正式内容为空时，首页可另读 M36 待确认预览并链接到只读 `/study-preview?date=D`。
预览页明确标为一次性草稿，不表示已完成或正式内容。
`GET /study-content?date=D` 展示已保存的学习内容，不创建记录。Markdown 原始 HTML 转义。
用户 2026-11-30：正式网页按 M16（`contracts/web.md` §10.2）的科目模式与正文有无选择讲义或卡片；
讲义默认仅展开学习目标，其他正文小节和词卡练习可点击展开。M36 不改变正文、引用、预算及学习状态。
「练习」节内必须有三级标题“答案与解析”，逐题给出结果与关键步骤（用户 2026-10-21：
只有题目没有答案时无法自查对错）；它仅供核对，不计为学习者的作答、完成或掌握证据。
缺内容时明确待准备，不能将预算或阶段目标称为详细教学内容。
只背卡片科目没有新词卡而已有接续练习正文时，保留词卡未准备提示并展示已保存正文，
不能把整份接续练习隐藏；有词卡时继续使用原词卡版式。

AI 按 `prompts/daily_learning_content.md` 实际读取材料后生成内容并暂存；
既有阶段确认规则不变，不创建定时器。完成后仍用 M34/M32/复习端口记录。

验收包括 `tests.contract.test_daily_learning_content`、`tests.contract.test_web_daily_content`、
`tests.contract.test_daily_preview`、`tests.contract.test_web_daily_preview`；
M0 新登记键测 `tests.contract.test_workspace` 的受影响项，网页旧行为测受影响单项。
覆盖输入名称/资料，未知知识点、空正文、非法引用、超预算、阶段重复投放、过期提案、
重复提交、正式读回及 HTTP 展示。用户 2026-11-30：覆盖纯卡片的保存与读取、两样都缺的拒绝、
卡片不能免除已提供正文的五节检查，以及重学正文存在性一致。全量未跑。

`teaching_source_snapshot(workspace, subjects)` 与
`validate_teaching_citations(entries, sources, source_texts)` 是 M36 提供的来源快照与定位校验端口；
阶段提案复用同一份实际读取快照，不重复读取教学源文件。
