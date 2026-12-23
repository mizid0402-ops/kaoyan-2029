# M54 滑块阶段

依据：用户决定 U1–U13（2026-11-19）；细则 `review/rounds/2026-11-19-滑块排程-细则.md` 第 3.1 版（用户 2026-11-19 确认）；
阶段意图细则 `review/rounds/2026-12-01-stage-intent-a/A0-细则-阶段意图.md`（用户 2026-12-01 确认）。
本规格由 P1 工作包落地；A2 只增加 v3 读取与校验，v3 尚未接入开阶段、每日流程和收尾报告。

## 职责

- 滑块计划：每个参加科目一串 N 个**不带日期**的块；v1/v2 非卡片科目前 L 块学习、后 R 块复习，v3 按科决定种类序列。
- 按每天可用分钟算 L / R（规则 `base_share`）；规格常量与每份计划自带的 `parameters`。
- 计划的形状校验、只写一次的存储与读取。
- 纯计算：游标 `next_block`、投影计划 `slider_revisions`、基线大纲 `baseline_outline`、积压 `backlog`；给 M36 读块的 `block_of`。

## 不做

- 不读时钟、不读 M33 / M36 / M37 / M42 / M45 / M53：大纲、预算快照、课程信息、M37 内容项都由调用方读好传入。
- 不写大纲、不写 carryover、不写课程；投影只算不写（落盘是 M53 的事）。
- 不判断"学没学"（取证是 M45）、不读心得、不从文字倒推结构（不识别哪些行是综合题，排除清单只认列表）。
- 不检查排除清单与 relay 的对应关系（relay 校验在 M53，细则 §8.4）。

## 公开端口

均在 `ky.slider_stage`。参数先校验；非法值一律带字段路径的 `ContractError`（不是 `TypeError`）。

- `split_learning_review(daily_minutes, parameters) -> (L, R)`：`daily_minutes` 每项含整数 `total_minutes`、`base_minutes`（其余键忽略）；
  `parameters` 见"规格常量"及"v3 计划"；`hard_fit` 不影响 L / R 算法。规则 B：`need = share × Σ base_minutes`
  （`Fraction`，无舍入），从最后一天往前累加 `total_minutes`，
  取最小的 `R ≥ 1` 使累计 ≥ need；无解或 `L = N − R < 1` → `ContractError("stage too short for its review share")`。
- `block_caps(start, daily_minutes, subject_id) -> (caps, substituted)`：该科逐块上限与冻结回退记录；该科全窗零预算 → `ContractError`。
- `check_slider_plan(plan, *, stage_items=None) -> dict`：校验 v1/v2/v3 计划，返回副本。`stage_items` 是 M37 内容项列表，用来检查索引范围与内容项科目（`stage_item_index`、`review_item_indexes` 都 < `len(stage_items)`；块指向的内容项 `subject_id` 必须等于本科目，字段照 `contracts/initial_stage.md` 的内容项形状）；`None`（读取已存计划时）只检查它们是非负整数。M37 不改、不给内容项标种类：哪些内容项是复习内容项由计划自己的 `review_item_indexes` 声明。校验与存取均不依赖当前科目档案。以下是 v1/v2 校验项，v3 的差异见"v3 计划"：
  - 字段精确；`schema_version` = 1 或 2、`kind` = `slider_plan`；`stage_key` 是 `self_report/<32 位小写十六进制>/<rev>/<idx>`。
  - 窗口：`planned_days` 整数 ≥ 2；`planned_end_exclusive = start + planned_days`；`window_end_exclusive = planned_end_exclusive + buffer_days`。
    `succeeds` 为 null 时 `buffer_days` 必须等于 `default_buffer_days(planned_days)`（`ceil(N/2)`）；`succeeds` 非空时
    `window_end_exclusive` 必须等于 `succeeds.window_end_exclusive`（接替阶段沿用原窗口末日），`succeeds.stage_key` 不得等于自身。
  - `parameters` 精确三键且取已知值；`learning_days` / `review_days` 必须等于用计划自带 `parameters` 与 `daily_minutes` 重算的结果。
  - `daily_minutes`：每个规划日一项（日期自 `start` 连续），每项含 `total_minutes`、`base_minutes`、`new_minutes_by_subject`
    （各科整数 ≥ 0，每天科目集合相同）；`subjects` 必须恰是这个科目集合、每科一次。
  - 块数与分钟：每科块数恰为 N；`seq` 从 0 连续；前 L 块 `kind` 为 `learn`、其余 `review`；`scope` 非空；`minutes` 整数 ≥ 1；
    `origin` ∈ `relay | plan` 且 `relay` 块只能在最前面；每科学习块分钟之和 ≤ 前 L 个投影日的新学预算之和、复习块同理对后 R 天
    （含冻结回退值）；每块分钟 ≤ 它的投影日（`start + seq`）预算。
  - `review_item_indexes`：升序、无重复的非负整数；复习块的 `stage_item_index` 都在其中，学习块的都不在其中。
  - `minutes_substituted`（冻结回退）必须恰好等于重算结果；`excluded_relay` 元素精确 `{subject_id, source_date}`、科目已启用、
    按 `(subject_id, source_date)` 升序且无重复，且只有 `succeeds` 非空的计划可以非空。
  - v2 必须有 `card_subjects`，列出本计划的卡片科目 ID（可以为空）；升序、无重复、都在 `subjects` 里。v1 不允许有该字段。
    卡片科目 N 块全部 `learn`，不建也不引用复习项，L 之后的批位不属 relay。
    N 块名义分钟之和不超过 N 个投影日的本科实际新学预算之和，逐块上限仍按原规则（含冻结日替代）。全局 L/R、v1 校验、
    v2 非卡片科目的校验均不变。提案作者从 `slider_prebuild` 抄录 `card_subjects`，M53 开阶段时核对名单与当时的科目档案一致。
- `save_slider_plan(workspace, plan, *, stage_items) -> dict`：先 `check_slider_plan(plan, stage_items=…)`（`stage_items` 必须给），
  再只写一次；返回存下的计划。同内容重试返回已存计划，同阶段键的不同内容拒绝，不替换已存文件。
- `load_slider_plan(workspace, stage_key) -> dict | None`：未登记 `state.slider_plans`、或没有该键的文件 → `None`；文件在但读不了、
  不通过无 `stage_items` 的 `check_slider_plan`、或内部 `stage_key` 与文件名不符 → `ContractError`（"找不到"与"找到但无效"分开）。
- `plan_card_subjects(plan, profiles) -> Collection[str]`：传入已校验的计划。v2/v3 返回计划中的 `card_subjects`，
  不看档案；v1 仍取档案中 `study_mode: cards` 的科目。用户 2026-11-30 起可随时切换「只背卡片」选项，
  但 v2/v3 冻结开阶段时的卡片科目分类；切换选项从下一个阶段起生效。
- `effective_block(plan, subject_id, seq, *, cards) -> Mapping`（用户 2026-11-30）：原始块不改。
  只有 v1 卡片科目的空闲 `review` 位视为 `learn`：`scope` 与新增的 `teaching_item_index` 取该科最后一个学习块，
  `stage_item_index` 仍为原块的账务项；其余位置返回原块，v2/v3 一律返回原块。历史无卡复习仍用原口径展示。
- `subject_block_kinds(plan, subject_id) -> list[str]`：传入已校验计划，返回参加科目第 0…N−1 块应有的种类。
  v1/v2 按原计划序列（v2 卡片科目都是 `learn`），不做 v1 卡片借块；v3 按下表。
- `relay_window(plan, subject_id) -> int`：传入已校验计划，返回参加科目的接力窗口 `W_s`；v1/v2 都为 L（也含卡片科目），
  v3 按下表。两个按科端口都对未参加的科目报 `ContractError`（路径 `subject_id`）。
- `stage_blocks_finished(done, cards) -> bool`：窗口内共用判据，`done` 是科目到走完与否的映射；非卡片科目非空且全走完才为真。
- `next_block(plan, subject_id, *, status, previous_stage_key, previous_seq, cards=False, previous_issued_batch=None) -> int`：`status` ∈ `studied | not_studied | no_previous`
  （M45 三态）。`previous_stage_key` 不等于本计划阶段键（含 `None`）→ 0；等于时 `studied` → `previous_seq + 1`、`not_studied` →
  `previous_seq`；`no_previous` 与本阶段课程并存、`previous_seq` 越界 → `ContractError`。`previous_seq` 可以是整数，或 P(s) 当天该科
  各非补缺任务的序号列表（无序号的任务写 `None`）：没有任何序号、或有两个不同序号 → `ContractError`（数据不一致，不猜）。
  返回值 ≥ 该科块数表示该科走完。已发过且明确不带批次的 v1 卡片复习位直接越过，不重新占为新批位。
- `slider_revisions(plan, outline, day, cursors, *, skipped=(), card_subjects=()) -> list`：只算不写。`outline` 是 M42 合并视图（`load_stage_outlines`
  的一项），`cursors` 是 `{科目: next_block}`（只含参与投影的科目），`skipped` 是当天不取块的科目（`mode: none`、`slider_skip`、走完），
  它的块从 D+1 起铺且从 D 行移除。目标日 `D+i` 该科范围取 `seq = k + i − 延后` 的有效块，没块则移除；未投影科目沿用目标行原值；
  行内科目次序：沿用目标行原次序，新进入的科目按大纲内首次出现的次序插入。只投影到"至少一科有块"的最后一天、且不越过
  `window_end_exclusive`。D 行会变空时不写 D 行；D 之后已有行会变空 → `ContractError`。返回 `[{date, subjects: [{subject_id, scope}]}]`，
  含与现值相同的行（跳过相同行是写入层的事）。
- `baseline_outline(plan, title) -> dict`：M42 `save_stage_outline` 输入形状 `{stage_key, title, start, end_exclusive, days}`，
  `end_exclusive = planned_end_exclusive`（缓冲天不预排），每天每科一行，范围取该科 `blocks[i].scope`。
- `backlog(plan, cursors) -> dict`：`cursors` 必须恰覆盖计划科目。返回 `{stage_key, subjects: [{subject_id, next_seq, learn_blocks:
  [{seq, scope, planned_date}], review_blocks_left}]}`；v1/v2 取 `blocks[cursor:L]`；v3 取游标（含）之后全部 `kind == "learn"` 的块。
  复习块只计数；`planned_date = start + seq`，接力是否可用由目标计划的 `relay_window` 决定。
- `block_of(workspace, stage_key, subject_id, seq) -> dict`：已存计划里该科第 `seq` 块（含 `stage_item_index`）；没有计划、科目不在
  计划、`seq` 越界 → `ContractError`。
- 辅助（同包导出）：`default_parameters()`、`default_buffer_days(planned_days)` 与常量。

## 规格常量

不进考试配置（R-M9）。每份计划在 `parameters` 里**记下所用值**，以后改常量不影响已存的计划；校验与重算只用计划记下的值。

| 常量 | 值 | 含义 |
|---|---|---|
| `window_ratio` | 3/2 | 窗口 = 1.5 × 规划天数（U3）；其取整规则是 `buffer_rule` |
| `buffer_rule` | `ceil_half` | 缓冲 = `ceil(N / 2)`（接替阶段例外，沿用原窗口末日） |
| `review_rule` | `base_share` | 规则 B（细则 §3.1） |
| `review_share` | `[8, 30]` | 复习分钟占满额基数的比例 |

`default_parameters()` 返回 `{"buffer_rule": "ceil_half", "review_rule": "base_share", "review_share": [8, 30]}`。
v1/v2 校验保留既有口径：键与规则名固定，`review_share` 接受二元列表或元组，分子、分母为整数且 `1 ≤ 分子 ≤ 分母`。
v3 的占比必须是“v3 计划”一节列出的档位。

## 数据形状

```json
{
  "schema_version": 2,
  "kind": "slider_plan",
  "stage_key": "self_report/0123456789abcdef0123456789abcdef/1/0",
  "start": "2027-01-04",
  "planned_days": 30,
  "planned_end_exclusive": "2027-02-03",
  "buffer_days": 15,
  "window_end_exclusive": "2027-02-18",
  "succeeds": null,
  "learning_days": 21,
  "review_days": 9,
  "parameters": {"buffer_rule": "ceil_half", "review_rule": "base_share", "review_share": [8, 30]},
  "daily_minutes": [
    {"date": "2027-01-04", "total_minutes": 165, "base_minutes": 180,
     "new_minutes_by_subject": {"subject-a": 42, "subject-v": 36}}
  ],
  "minutes_substituted": [],
  "excluded_relay": [],
  "review_item_indexes": [1],
  "card_subjects": ["subject-v"],
  "subjects": [
    {"subject_id": "subject-a",
     "blocks": [
       {"seq": 0, "kind": "learn", "scope": "第2章 2.3 …（接上阶段积压）",
        "stage_item_index": 0, "minutes": 42, "origin": "relay"},
       {"seq": 21, "kind": "review", "scope": "复习：本阶段 2.3—2.8 综合（第 1/9 块）",
        "stage_item_index": 1, "minutes": 31, "origin": "plan"}
     ]},
    {"subject_id": "subject-v",
     "blocks": [
       {"seq": 0, "kind": "learn", "scope": "词汇第 1 批",
        "stage_item_index": 2, "minutes": 36, "origin": "plan"},
       {"seq": 21, "kind": "learn", "scope": "词汇第 22 批",
        "stage_item_index": 2, "minutes": 36, "origin": "plan"}
     ]}
  ]
}
```

（示例省略了其余天与其余块；真实计划 `daily_minutes` 与每科 `blocks` 都恰有 N 项。）

- `minutes_substituted`：冻结回退（细则 §3.3）。某科某天新学预算为 0 时，那天该科的块上限改取该科快照内非零预算的中位数
  （偶数个取较小的中间值），记 `{date, subject_id, from: 0, to}`，按 `(date, subject_id)` 升序；该科快照全为 0 → `ContractError`。
- `excluded_relay`、`succeeds`：见细则 §8.4、§2.1。M54 只校验形状与排序，不核对 relay。
- 复习块对应 M37 里单独的复习内容项（细则 §2.4），由 `review_item_indexes` 声明是哪几项；其数量与分钟的核对在 M37 / M53 一侧。
- 计划与大纲只按 `stage_key` 关联，计划里没有 `outline_id`（不受 plan → slider → outline 步骤顺序影响）。

## v3 计划

以 v2 为基础，以下规则覆盖相应字段（阶段意图细则 §§2–4.1、6）：

- `schema_version: 3`；`parameters` 精确三键：`buffer_rule` 为 `ceil_half` 或 `hard_fit`，`review_rule` 为 `base_share`，
  `review_share` 为整数列表 `[5, 30]`、`[8, 30]`、`[10, 30]` 或 `[15, 30]`，即使不用于重算 L / R 也必须是其中一档。
- `planned_days`（N）为整数且 ≥ 1；`succeeds` 必须是 `null`，`excluded_relay` 必须是 `[]`。结束日期等式不变。
  `ceil_half` 要求 `buffer_days`（B）为 `ceil(N/2)`；`hard_fit` 要求 `N = floor(2 × (N + B) / 3)`，即能放进当前窗口
  `W = N + B` 且留足 `ceil(N/2)` 缓冲的最大规划日数，零头天也留在缓冲里（例如 W = 4 → N = 2、B = 2）。
- `subjects` 是 `daily_minutes` 科目集合的非空子集，每科一次，至少有一门非卡片科目。`daily_minutes` 仍记录全部预算科目，
  只对参加科目计算 `block_caps` 与 `minutes_substituted`。`card_subjects` 同 v2，是参加科目中冻结的卡片名单，不回退到现行档案。
- 卡片条目精确为 `{subject_id, blocks}`；非卡片条目精确为 `{subject_id, pattern, learn_scope, review_scope, blocks}`。
  `pattern` 为 `{"kind": "learn_then_review"}`、`{"kind": "cycle", "learn": a, "review": b}`（a、b 为整数且 ≥ 1）或
  `{"kind": "review_only"}`。`learn_scope` 的 `source` 为 `tree_next`、`none` 或 `selected`；`review_scope` 为
  `stage_studied` 或 `selected`。`review_only` 必须是 `none` + `selected`；其余模式不得用 `none`。
  范围对象只有 `source`；若为 `selected`，则还须有 `point_ids`（由非空文本组成的非空列表）。M54 只查形状，不查树与点集范围。
- 有非卡片 `learn_then_review` 科目时，`learning_days` / `review_days` 必须等于用 `parameters` 与 `daily_minutes` 重算的整数 L / R。
  否则两者都必须是 `null`，也不调用 `split_learning_review`。

| 科目 | 第 `seq` 块种类 | 接力窗口 `W_s` |
|---|---|---|
| `learn_then_review` | `seq < L` 为 `learn`，其余 `review` | `tree_next` 为 L，`selected` 为 0 |
| `cycle` | `seq mod (a+b) < a` 为 `learn`，其余 `review`；按 N 截断，不补尾 | `tree_next` 为该科学习块数，`selected` 为 0 |
| `review_only` | 全部 `review` | 0 |
| 卡片 | 全部 `learn` | N |

- 每科 N 块，`seq` 从 0 连续，索引与内容项科目规则照旧。复习块一律 `origin: plan`；`origin: relay` 只能是学习块子序列
  的前缀（中间的复习块不截断该前缀），个数不超过 `W_s`。与来源积压内容逐字核对不归本端口。
- 学习、复习各自的名义分钟之和不超过该种块投影日（`start + seq`）的该科上限之和；逐块上限照旧（含冻结回退）。
  卡片科目 N 块名义分钟之和不超过 N 天该科的实际新学预算之和，逐块仍用原上限。

## 存储

- 登记键 `state.slider_plans`（目录，可选；见 `contracts/workspace.md`）。未登记 = 不存在滑块阶段，全部旧行为。
- 文件 `slider--<plan_id>--<revision>--<phase_index>.json`，三段取自阶段键。内容为 UTF-8 JSON（`ensure_ascii=False`，缩进 2，末尾换行）。
- 只写一次：临时文件写入并重读校验后 `os.link(临时, 目标)`（目标已存在即原子失败，已知缺陷第 1 条）；失败于"目标已存在"时读回已存计划，
  内容相同则复用，不同则 `ContractError`，不替换。

## 依赖方向

M54 是叶子：只用 `ky.models`、`ky.workspace`（以及存储层约定），**不导入** M33 / M36 / M37 / M42 / M45 / M46 / M53 或任何业务模块；
由 `tests/contract/test_slider_stage.py` 用 `ast` 守住。被 M53、M45、M36 以后按端口调用。

## 验收

`py -3.12 -m unittest tests.contract.test_slider_stage tests.contract.test_workspace`
