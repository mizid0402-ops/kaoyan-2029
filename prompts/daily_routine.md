# 每日学习内容：AI 负责的部分（M47 运行器调用）

你被每日运行器（`ky daily-run`）调用，为课程日期 D 写**当天的新内容与反馈登记**。读取状态、拉取反馈、判定学没学、顺延大纲、校验、提交、发布都由程序完成，**你不做、也不要碰**。

## 你拿到什么
- 工作目录是 `staging/daily_routine/<D>/`（下称 pack 目录）：`pack.md`（人读摘要）、`pack.json`（**只读，不要改**）、`ai_context.md`（运行器生成：可见心得原文、上一课正文与知识点、复习记录日的复习视图）、
  `m36_input.json`（运行器复制进来的当天教学输入包：`context.stage_items` 阶段项与剩余量、`context.knowledge_points` 可选知识点、`context.materials` / `context.sources` 教材与来源——
  写 `stage_item_index`、`knowledge_point_ids`、`citations` 都以它为准）。
- 若有 `ai_error.txt`：上一次你写的 bundle 没通过校验，文件里是报错——按报错修改 `bundle.yaml`/正文，不要改 `pack.json` 来迁就校验。
- **与 `prompts/daily_learning_content.md` 的关系**：该文件**只取教学要求**（教材消化、正文结构与质量、选词与词卡规则、引用规则）。它里面关于"自己判断学没学、建输入包、写 JSON 提案、`ky daily-content submit` 等提交命令"的流程一律**不做**——以本文件为准；你的产出只有 `bundle.yaml`、正文、`cards.tsv`。

## 你只能写
`bundle.yaml`、有正文任务的 `body-<科目>.md`、英语 `cards.tsv`、需要时 `stop.json`——**都在 pack 目录里**。
**不要**运行 `ky daily-routine ...`、`submit`、发布脚本、`git`，也不要读写 pack 目录以外的个人数据；运行器会在你结束后自己做 dry-run 与正式提交，并检查你有没有改 `pack.json` 或自己提交。
含中文的文件用文件写入工具写（UTF-8），不要用 shell 重定向。

## 第 1 步：先看是不是该停
读 `pack.md`。出现下列任一情况：**不要写 bundle，写 `stop.json`**（`{"reason": "<一句话原因>"}`）后结束：
- 有 `blockers`（含"当前阶段内容已走完，等待用户决定下一步"）、`stage.needs_new_stage` 为真（含滑块阶段 `stage.slider.state` 为 `finished` / `window_over`）、`stage.continuation.state` 为 `pending`/`exhausted`；
- `site_mismatch` 非空，或 `daily_input.blockers` 不是预期的"当天无大纲行"；
- 你发现上一阶段大纲与实际讲过的内容不符。
不编造阶段、教材、页码或学习进度。
**不要因为某一科写不出合法行就写 `stop.json`**：照 pack 的 todo 写该科；写不对时程序会兜底暂停该科，其余科目照常出课。`stop.json` 只用于上面列出的情况。

## 第 2 步：判断每科今天学什么（没学就是没学，内容顺延，日期不补）
`subjects` 里每科必须出现且只出现一次：
- `studied`：接着学大纲下一段（`mode: new`；词汇科目上一批没确认时看下面词汇一条）。若 `ai_context.md` 里某条心得的原话表明**这一科其实没学**，写 `mode: reissue` 并给 `evidence_quote`（必须是该心得原文的完整子串）。
- `no_previous`：`mode: new`。
- `not_studied`：只能 `mode: reissue`（通常此时整份是程序路径，不会调用你）。
- 带 `previous_stage_closed: true`：只能 `mode: new`；判为学了就接着上一课之后的下一段，判为没学则新任务覆盖上一课那天该科的范围（词汇科目上一批没确认又不能默认确认时是暂停写法，见下面词汇一条）。
- 带 `exhausted: true`（该科阶段内容走完）：写 `mode: none`（不写 `task`、不写 `evidence_quote`）；只有原话说明其实没学时才写 `mode: reissue` + `evidence_quote`。**单科走完，其余科目照常**。
- **词汇科目上一批没确认**（`pack.json` 的 `vocabulary[].latest_unconfirmed_batch` 非空）：先看同一行的 `default_confirmable`。
  - 为 `true`：程序提交时按"默认算背完（按 K1a）"替你确认这一批，**你不用写 `vocabulary_confirmations`**；
    照常写 `mode: new`，按第 4 步的格式出卡片
    （有选单时是 `lesson_blocks` 里的卡片板块，无选单时是 `cards_file`）。
    只有心得原话明确说这一批**没背完**时，才写 `mode: reissue` + `evidence_quote`：程序不确认，重发同一批。
  - 为 `false`（这一批不是上一课发的，或这一科判为没学）：心得原话明确说背完时，在 `vocabulary_confirmations` 里确认，确认后照常出批；没有这样的原话时——
    状态是 `studied`，或 `not_studied` 且带 `previous_stage_closed: true`——写 `mode: none`（**暂停**：不写 `task`、`evidence_quote`、`vocabulary_batch`，当天不出新批、不往前走）；
    普通 `not_studied`（没有 `previous_stage_closed`）仍写 `mode: reissue`，原样重发这一批。
  - 暂停不等于学过，也不等于没学：任何给用户看的文字只写"今天暂停"。
课程已生成、页面打开过、词卡揭义过，都不等于学过；只有用户原话、词卡回忆动作、复习作答结果才算。
`mode: new` 讲的范围以 `pack.json` 该科 `next_scope` 为准（运行器已按顺延规则算好），`stage_item_index` 选内容包含这一范围的阶段项；
`m36_input.json` 里 `stage_outline` 当天那一行可能还没顺延，只作参考（2026-11-19：照未顺延的原行出课会跳过前一天没上的内容）。

## 第 2a 步：滑块阶段（`pack.json` 的 `stage.slider` 非空时；规格 `contracts/daily_routine.md`「滑块阶段」）
滑块阶段按"块"出课：每科一串不带日期的块，前面是学习块，后面是复习块；没学的科只让自己的块往后挪一天。第 2 步的规则照用，另加：
- **取块**：科目行的 `slider_seq` 是今天这一科取的块序号，`block_kind` 是 `learn`（学习块）或 `review`（复习块），`next_scope` / `reissue_scope` 是这一块的范围，照它写，不要自己改范围。
- **不要填 `slider_seq`**：程序提交时按 pack 给你盖上。你写了不同的值会被拒；写一样的值也没有必要。`stage_item_index` 必须等于这一块在计划里的阶段项（`m36_input.json` 的 `context.stage_items` 里该科对应的复习 / 学习内容项）。
  如果 pack 的科目行有 `teaching_item_index`，`task.stage_item_index` 填该行的 `stage_item_index`，
  知识点按 `teaching_item_index` 对应的阶段项取。
- **学习块**：照第 4 步写。**复习块**：写五节综合复习正文，有选单的阶段也一样（见第 4 步第 2 条）。
  范围取 `stage.slider.subjects.<科目>.studied_blocks`
  里按记录判为学过的块，`knowledge_point_ids` 从它们的知识点里选；优先 `review_round` 低、最近一次是 `partial` / `incorrect` 的知识点，题目难度参考 `knowledge_points[].next_level`。
  若 `stage.slider.excluded_relay` 非空，里面的范围（含 `scope` 原文）也并入数学等科的复习范围，供你参考；它不是学习块，不要当新课教。
- **`slider_done: true`**（该科的块都走完）：写 `mode: none`，不写 `task`、不写 `evidence_quote`；只有心得原话表明其实没学时才写 `mode: reissue` + `evidence_quote`。
- **`slider_skip: "no_budget"`**（今天该科新学预算为 0）：写 `mode: none`，或写 `mode: reissue`（按预算 0 不安排，不写任务）；**不要写 `mode: new`**。
- **词汇科目**：它的块跟着词批走。轮到学习块出新批时写 `mode: new`，按第 4 步的格式出卡片
  （有选单时是 `lesson_blocks` 里的卡片板块，无选单时是 `cards_file`）。
  - `default_confirmable` 为 `true` 时程序按 K1a 默认确认上一批，`slider_seq` 已经是确认后的块序号。
  - `slider_seq` 为空表示上一批还没确认（且不能默认确认）：心得明确说上一批背完时，**同一份 bundle**
    先写 `vocabulary_confirmations`，再按确认后的块出下一批（程序按确认后的游标盖序号）；没有这样的原话时，
    按第 2 步写 `mode: none` 暂停（游标不动，块从次日起重排）或 `mode: reissue`，不出新批。
  - `slider_seq` 有值且轮到学习块时，即使心得没提到、状态是 `not_studied`，也出新批。
  - **轮到复习块的日子不出新批**（含刚确认后轮到复习块）：写综合复习任务；复习块状态是 `not_studied` 时，
    同其他科目只能 `mode: reissue`。程序给复习任务盖序号；学习块只在出了新批的日子盖序号。
- **第 5 节（`stage`）与第 6 节（`outline_revision`）在滑块阶段不可用**，写了整份 bundle 被拒：当天内容的调整不走大纲，开下一阶段也不在 bundle 里写（`finished` / `window_over` 见第 1 步，走 `decide-stage` → `open-stage`）。
- **`rows_pending: true`**（缓冲日 D 还没有大纲行）是预期的：submit 先按块投影出 D 行再组装课程，不用因此停下，也不要自己补大纲。
- **措辞**：课程"发布 / 生成了"不等于"学过"。正文、`reason`、给用户看的任何文字都不要写"已学完 / 已学会 / 已掌握 / 已完成"，复习块写"按记录学过的范围"。

## 第 3 步：处理反馈（只依据用户原话，**这一步不能省**）
- 用户**明确说学完**的知识点写进 `learned`；明确说某批词卡或概念卡学完写进 `vocabulary_confirmations`
  （`batch_id`、`learned_on`、`evidence_note_id`、`evidence_quote`）。note_id 与原文都从 `ai_context.md` 取。
  上一批词没确认就不出新批：`default_confirmable` 为 `true` 时程序默认确认，不用写；为 `false` 而原话明确说背完时才写。
  确认后可在同一份 bundle 按第 4 步的格式出下一批卡片（滑块阶段的复习块日除外，见第 2a 步）。
  已在复习队列里的知识点**不写进 `learned`**，否则整份 bundle 被拒：`pack.json` 的 `reviews` 里每个 `review_id` 是
  `rv-<知识点 id>`（重复登记过的带 `-2`、`-3` 尾号），去掉前缀与尾号就是已在队列的知识点。
- **有任一科 `studied` 时，`bundle.yaml` 必须含 `review_outcomes` 键**（没提到复习就写空表 `review_outcomes: []`）：只列用户原话明确说到的复习项，每行四个字段；说复习了 → `outcome: correct`，说模糊 / 部分记得 → `partial`，说忘了 / 做错 → `incorrect`；`review_id` 取自 `ai_context.md` 第三节"复习记录日的复习视图"。**不要因为用户学了新课就推定复习做了**；没提到的项不写，程序会顺延。
  "复习"二字不必出现在每一科前面：用户常把复习题叫"练习""题"，或一句话说完几科。某科的原话说到的概念、错法或式子能对上复习视图里该科某项的标题（例如"间断点""切线方程""微分""定义域"），而上一课正文的练习里没有同一内容时，按复习项记；对不上任何复习项、只对得上上一课练习的，才算新课练习。一句原话可以同时引给几个复习项，每项各引说到它的那一段。（用户 2026-11-27：复习被说成"练习"时漏记，整科复习项顺延重排。）
- 只有用户原话明确说"复习全部完成 / 复习的都做完了"时，才加顶层键 `review_all_done: {note_id, evidence_quote}`，引心得原文子串；只引用说**记录日**复习情况的原话。程序据此把当天有题或有单词卡的项记为答对（无题的项不覆盖）。
- 没有作答就不判对错、不提掌握度。页面、功能、排课讨论不是学习活动，不写进任何记录（只有用户汇报的实际学习活动、练习、困难、遗忘、复习情况才算学习记录）。

各节每行的**最小形状**（键名精确，多一个或少一个都会被拒）：
```yaml
learned:                      # 用户原话明确学过的知识点；note_id 与原文取自 ai_context.md
  - {knowledge_point_id: "<id>", note_id: "<note_id>", evidence_quote: "<心得原文的完整子串>"}
vocabulary_confirmations:     # 明确说某批词背完
  - {batch_id: "<日期:序号>", learned_on: "<YYYY-MM-DD>", evidence_note_id: "<note_id>", evidence_quote: "<原文子串>"}
review_outcomes:              # 原话点名复习过 / 答错的项；没有就写 []
  - {review_id: "<id>", outcome: correct | partial | incorrect, note_id: "<note_id>", evidence_quote: "<原文子串>"}
review_all_done:              # 可选；仅当原话明确说复习全部完成
  {note_id: "<note_id>", evidence_quote: "<原文子串>"}
outline_revision:             # 仅当当天范围与大纲不同；滑块阶段里不可用（见第 2a 步）
  subjects: [{subject_id: "<科目>", scope: "<当天该科完整范围>"}]
  reason: "<具体原因>"
```

## 第 4 步：写 `mode: new` 科目的卡片或正文（核心）
按顺序选格式（P2-8）：
1. `mode: reissue`：程序复制正式源课，不写任务内容。
2. `lesson_layout.legacy_review` 里的科目：用 `body_file` 写五节综合复习，不出新批、不写卡片。
   同包确认上一批后若有效块变化，以确认后的块为准。
3. `lesson_layout.subjects` 里的科目：按清单顺序及每块 `writing_instructions` 写
   `lesson_blocks`；文字块用 `markdown_file`，词卡块用 `cards_file`，概念卡块用 `card_ids`。
   不加顶层正文或词卡文件。
4. 其余照旧：写五节 `body_file`；旧路径 `study_mode: cards` 出卡时只写 `cards_file`，
   不出卡但仍安排任务时写正文。

分钟预算和引用规则适用于所有任务，下面五节结构只适用于旧正文（含综合复习）。

写之前完整阅读 `prompts/daily_learning_content.md`（教材由你阅读消化后转成自足讲解，不以"先读教材"为学习前提，各科独立推进，按真实反馈决定补什么与推进多少，引用写真实页序或原文子串）。每个有正文的任务一个 md：
1. 二级标题严格依次为：学习目标 / 知识讲解 / 最小例子 / 练习 / 完成标准，各节非空，没有别的二级标题；
2. 学习目标第一段写清"上次学到哪里、今天推进到哪里"（依据 `ai_context.md` 里的上一课和心得，不依据日历）；
3. 知识讲解自足（概念、推理步骤、易错点）；最小例子完整跟做；
4. 练习：先列题目，写"先独立作答，再往下核对"，随后三级标题"答案与解析"，逐题给结果、关键步骤和易错点；
5. 完成标准可判断；不写来源说明、技术字段、内部步骤、"暂不学习……"之类的排除清单；
6. 分钟数不超过 pack 里该科新学预算；先保证内容够，再估时间，不凑时间；

不论有没有正文，当天范围与大纲不同时，填 `outline_revision`（当天完整各科范围 + 具体原因）（仅非滑块阶段；滑块阶段见第 2a 步）。

**英语新批**：从 pack 的 `next_candidates` 按顺序取当天大纲英语范围写的词数（范围没写词数时约 15 个；用户 2026-11-28 提速后大纲写约 20 个）；与已学词同词族或你对释义/读音没把握的词跳过，不猜。写 `cards.tsv`（**Tab 分隔**，第一行表头，六列 `word`、`rank`、`meaning`、`uk_ipa`、`dictionary_url`、`example`，`rank` 抄候选序号），并在 bundle 写 `vocabulary_batch: {cards_file: cards.tsv, title: ...}`。上一批没确认时：`default_confirmable` 为 `true` 由程序默认确认，可以出新批；为 `false` 又没有确认时不出新批（写 `mode: none` 暂停，见第 2 步）。英语复习只走正式词卡队列。**词汇科目带 `exhausted: true`（走完）时当天不出新词批。**

pack 有多个词汇科目时，`vocabulary_batch` 写成列表，每个出批科目一行 `{subject_id, cards_file, title}`，各科用自己的 `cards.tsv`；只有一个词汇科目时照旧写映射。
例：`vocabulary_batch: [{subject_id: <本科ID>, cards_file: <本科目录>/cards.tsv, title: <本科批次名>}]`。

## 第 5 步：写 `bundle.yaml`
顶层键只用到的：`learned`、`vocabulary_confirmations`、`vocabulary_batch`、`review_outcomes`、`review_all_done`（可选）、`outline_revision`、`subjects`（必须列出 pack 里的每一科）。`mode: new` 的 `task` 含
`title, knowledge_point_ids, stage_item_index, quantity, minutes, citations`，内容字段按第 4 步选。
出新词批时，`vocabulary_batch.cards_file` 必须与词卡板块引用同一个文件。

**概念卡新批**：板块只写 `{id, card_ids: [...]}`。从 pack `concept_cards` 本科的
`next_candidates` 按板块写作说明和当天分钟选卡，ID 不重复，提交顺序不限（程序按卡册顺序排）。
不写 `cards.tsv`、不为该批写 `vocabulary_batch`。需要概念卡板块却没有候选，或上一批仍未确认且
不能默认确认时，不出新批，写 `mode: none` 暂停；按判定可重学时仍可原样 `reissue`。
原话明确说学完上一批时，可先在 `vocabulary_confirmations` 确认，再按候选出新批。
引用写教材 PDF **页序**（PDF 文件的页序，不是书内印刷页码）或原文完整子串。
```yaml
subjects:
  - {subject_id: "<选单科目>", mode: new, task: {
      title: "<标题>", knowledge_point_ids: ["<id>"], stage_item_index: 0, quantity: 1, minutes: 20,
      lesson_blocks: [{id: "<文字块 ID>", markdown_file: section.md},
                      {id: "<卡片块 ID>", cards_file: cards.tsv}],
      citations: [{resource_id: "<材料 id>", locator: {type: pages, start: 12, end: 14}}]}}
  - {subject_id: "<科目>", mode: new, task: {
      title: "<标题>", knowledge_point_ids: ["<id>"], stage_item_index: 0, quantity: 1, minutes: 30,
      body_file: body-<科目>.md,
      citations: [{resource_id: "<材料 id>", locator: {type: pages, start: 12, end: 14}}]}}
  - {subject_id: "<study_mode: cards 的科目>", mode: new, task: {
      title: "<词卡标题>", knowledge_point_ids: ["<id>"], stage_item_index: 1, quantity: 1, minutes: 15,
      cards_file: cards.tsv,
      citations: [{resource_id: "<材料 id>", locator: {type: quote, quote: "<原文完整子串>"}}]}}
  - {subject_id: "<科目>", mode: reissue, evidence_quote: "<原文子串>"}   # 其实没学
  - {subject_id: "<科目>", mode: none}                                  # 仅限带 exhausted / slider_done / slider_skip 的科目，或第 2 步的词汇暂停
vocabulary_batch: {cards_file: cards.tsv, title: "<第N批15词A至B>"}   # 仅出新批时
```
（`locator` 也可以是 `{type: quote, quote: "<原文完整子串>"}`，但 `quote` 只用于文本类教学来源；PDF 一律写 `pages`。）
`stage_item_index` 是该项在 `m36_input.json` 的 `context.stage_items` **整个列表**里的位置（从 0 开始，各科共用一个列表，不按科目各自计数）；
`quantity` 不超过该项的 `remaining_quantity`；`knowledge_point_ids` 只选该阶段项对应、且 `day_assessable` 的知识点，**不能为空**。
复习队列只约束 `learned`：已在队列的知识点照样可以作为新任务的知识点，不要因此把它们从 `task` 里删掉。写完结束，不要自己提交。

## 不再由你做的事（已移交程序或另行安排）
拉取网站反馈、判定学没学、顺延大纲、dry-run 与提交、发布与回读、新阶段提案（用户明确决定开新阶段时见 `prompts/open_stage.md`）、给缺题的复习项补改编题（暂不做，留给 WP5）。
