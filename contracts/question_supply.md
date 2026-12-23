# M50 题目补给：复习轮次与按轮次取题（A1 部分）

> 修订（2026-11-13）：§1 假定完成（`assumed` 的 correct / partial）计一轮；§4a `missing_level_gaps` 加必填参数 `completions` / `resets`，
> 缺口同时看"该项已用过的题"，满容量时给出要先停用的题（`retire_first`）并返回 `GapReport`；细则 `review/rounds/2026-11-13-M50-补题口径统一与假定完成计轮-细则.md` §1–§2、§5a。
> 修订（2026-11-10，M50-A2）：新增 §4a 补题缺口 `missing_level_gaps` / `LevelGap`（词汇批次项跳过由它实现）；§4"不在 A1 内"相应缩减；补题生成步骤本身属 M47（`contracts/daily_run.md`"补题步骤"）。
> 来源：用户 2026-11-10 决议；细则 `review/rounds/2026-11-10-M50-M51-题目分档与每周复习日-细则.md`（第 4 版，评审 PASS）§0–§2。
> 本规格只写 A1 已实现的部分：轮次定义、`item_round`、等级映射、开关。后续包（A2 补题生成、C 整合练习、维护期）在此基础上追加。
> 关联：M31 `contracts/question_bank.md`（§3 难度与容量、§5a 按轮次取题）、M10 `contracts/review_progress.md`、
> M27 `contracts/freeze.md`（resume 重置读取端口）、M8 `contracts/config.md` §2.3a（开关）。

## 1. 复习轮次

轮次是**从历史推出的纯函数**，不存盘，也不依赖 `schedule.repetitions`（FSRS 下答错照样 +1）：

`round = 1 + 自"最近一次重置"之后，有效完成的天数`（**有效完成** = `check != "none"`，**含** `assumed`；用户 2026-11-13：假定完成算一轮）

逐日处理（按日期升序，同一天内对同一个 `review_id` 的所有记录合并判断）；某日对该复习项：

| 当天出现 | 效果 |
|---|---|
| **重置**：该项被 resume 记录标为 `reset_for_relearning`，或任一完成记录 `outcome == "incorrect"`（含 `check == "assumed"` 的 `assumed incorrect`） | 计数清零；**这一天不再另算一轮**（同一天先答错、再答对，只算重置） |
| 否则有有效完成（`check != "none"`，**含 `assumed` 的 `correct` / `partial`**） | 计数 +1（同一天只 +1；`partial` 也算，与 M10 一致：部分答对仍推进） |
| 只有 `check == "none"` 的完成 | 既不计数也不重置 |

返回计数 + 1。完成事件的"天"取 `CompletionEvent.day`；resume 重置的"天"取 resume 记录的日期。

### 对外接口

| 接口 | 所在 | 作用 |
|---|---|---|
| `review_round(review_id, completions, resets) -> int` | `ky.question_supply` | 按上表从完成事件与重置算轮次 |
| `item_round(item, completions, resets) -> int` | `ky.question_supply` | 队列项的轮次：`item.schedule.repetitions == 0` 时恒为 1，否则同 `review_round` |

- `completions` 是 `ky.schedule.completion.CompletionEvent` 的可迭代对象；`resets` 是 `ky.freeze.ResumeReset` 的可迭代对象
  （来源 `FreezeEventStore.resume_resets()`，`contracts/freeze.md`）。两者的顺序不影响结果，各只被读取一次。
- 参数先校验再运算：`review_id` 不是非空字符串、`completions` / `resets` 不是可迭代对象（字符串不算）或元素类型不对、
  `item` 不是 `ReviewItem` → `ContractError`，路径 `review_id` / `completions` / `completions[<序号>]` / `resets[<序号>]` / `item`。
- **已知限制与兜底**：resume 先写队列、后写审计记录（`contracts/freeze.md`），审计写失败后重跑补写的是空计划，重置信息会丢；
  所以 `item_round` 对 `repetitions == 0` 的项（刚被重置的项）一律给第 1 轮，不看历史。
- 词汇复习项（`vocabulary_batch`）A1 不特殊处理，细则 §2.2 规定的"跳过"由 A2 在 §4a 的缺口计算里实现。

## 2. 轮次到等级

| 接口 | 作用 |
|---|---|
| `LEVELS = ("basic", "intermediate", "advanced")` | L1 / L2 / L3，就是 M31 的 `difficulty` 取值（来源 `ky.question_bank.DIFFICULTIES`） |
| `target_difficulty(round_number) -> str \| None` | 1 → `basic`，2 → `intermediate`，3 → `advanced`，**≥ 4 → `None`**（表示走"单点真题后改编题"规则） |

`round_number` 不是 `>= 1` 的整数（含布尔、浮点、字符串）→ `ContractError`，路径 `round_number`。

## 3. 开关与取题

开关是 `settings.exam_config` 的 `question_levels.enabled`（`contracts/config.md` §2.3a），缺省关闭。
关闭时 `ky review-questions` 与 M33 今日视图的输出、配置回写字节都与 A1 之前逐字节一致。
开启后的取题规则见 `contracts/question_bank.md` §5a；`ky/today/questions.py` 在加载阶段对本次选中的复习项各算一次 `item_round`，
放进 `check_sources["rounds"]` 传给取题函数，记录多一个整数字段 `round`。
`textbook_only` 科目经 M24 没有真题候选，第 4 轮起直接取改编题，不出真题轮。

不改：M30 掌握档位与"已巩固"判定；已存盘的题文件、完成事件、复习队列的任何字节。

## 4. 不在 A1 内

补题生成与 `planner-input --level`（A2，已实现，见 §4a 与 `contracts/question_bank.md` §4.1）；`weekly_review` 配置与复习日、整合练习与 `state.integrated_exercises`（C / B）；
维护期；M15 投影升版；M27 逾期口径；M45 的任何改动。

## 4a. 补题缺口（M50-A2，2026-11-10）

| 接口 | 所在 | 作用 |
|---|---|---|
| `missing_level_gaps(items, questions, *, completions, resets) -> GapReport` | `ky.question_supply` | 找出缺题的知识点（缺等级，或该项已把可给的题用光） |
| `GapReport(gaps, blocked)` | `ky.question_supply` | 冻结数据类；`gaps: tuple[LevelGap, ...]`；`blocked: tuple[(knowledge_point_id, level), ...]`，按知识点、等级排序 |
| `LevelGap(knowledge_point_id, review_id, due_date, levels, retire_first)` | `ky.question_supply` | 冻结数据类；`levels` 是缺的等级，按 `basic → intermediate → advanced` 排列；`retire_first` 是补这些等级之前要先停用的题号（可为空元组） |

- **候选项**：`item.state in ("queued", "scheduled")` 且 `item.granularity != "vocabulary_batch"`（词汇走 M41 逐词，不出 L1–L3，细则 §2.2）。
- **缺哪些等级**（逐个候选项算；用户 2026-11-13：缺口与页面取题同口径）。`own` = 该知识点**自己**的未停用题（没有 `retired`），**不看祖先**
  （稀疏题库会因祖先回退而过早认为不缺题）；`round = item_round(item, completions, resets)`；`used` = 该项完成记录里 `question_ref`
  经 M31 公开 `question_id_from_ref` 解出的题号（不论 outcome、不论是否跨过重置，与 §5a 取题的"已用"同一推法）：
  1. **完整性**：`LEVELS` 中 `own` 没有任何题的等级。
  2. **可用性**：`round <= 3` 时目标等级 `t = target_difficulty(round)`，`own` 中等级 `t` 的题**全部**在 `used` 里（含该等级没有题）→ 缺 `t`；
     `round >= 4` 时 `own` 中**任何等级**都没有不在 `used` 里的题 → 缺 `advanced`。
- **满容量自动腾位**（用户 2026-11-13：自动停用最早用过的题）：对缺口里的每个等级，若再提交一道该级新题会违反 M31 §3 容量
  （该级未停用 ≥ 3，或该点未停用总数 ≥ 9），则从该级的未停用题里，挑出**该点所有活跃候选项（`queued` / `scheduled`、非词汇批次，不论缺不缺）都用过**的题，按"缺这一级的项最后一次引用日期的最大值"
  升序（同日按题号升序，题号末两位是序号）取最少几道，使停用后容量满足；它们按等级顺序进 `retire_first`。挑不够 → 该级记入 `blocked`，不进 `levels`。
  **不停用任何别的项没用过的题**（用户 2026-11-13 裁定）；挑不够时该级进 `blocked`，需手工停用。 新容量下"总数超限来自别的等级"走不到（每级 ≤ 3 ⇒ 总数 ≤ 9）；`blocked` 出现在旧题库超过现行上限，或同点另一项还没用过这级的题时。
- **合并与排序**：同一知识点的多个候选项缺的等级取并集；`review_id` / `due_date` 取**确有缺口的候选项中** `due_date` 最早、再 `review_id` 升序的那个；
  结果按 `due_date`、`review_id` 升序。补一道新题对该点所有项都是"未用"，所以一个知识点一条缺口足够。
- **与页面一致（不变量）**：启用 `question_levels` 时，`review-questions` 里状态以"缺改编题"开头的非词汇记录，其知识点要么在 `gaps`，要么在 `blocked`。
  反向不要求（缺口按全部候选项算，页面只算当天选中项；`round <= 3` 时取题可回退到更低等级，补题仍补目标等级）。
- **不判断是否可学**：跟踪节点等不可学的知识点会出现在结果里，建输入包时被 M31 拒绝，由 M47 补题步骤按"该点本日失败"处理。
- **参数先校验再运算**：`items` / `questions` / `completions` / `resets` 必须是可迭代对象（字符串、字节串、映射不算）；元素不是 `ReviewItem`（`items[<序号>]`）、
  不是带字符串 `id`、字符串 `knowledge_point_id` 和已知 `difficulty` 的映射（`questions[<序号>]`）、不是 `CompletionEvent`（`completions[<序号>]`）、
  不是 `ResumeReset`（`resets[<序号>]`）→ `ContractError`。`questions` 用 `load_question_bank` 的返回结构（带 `retired` 标记）。
  `completions` / `resets` 必填，不留缺省。
- **已知限制**：① 第 2–3 轮补题比取题严（取题可回退低一级），可能与页面真缺题的项争每天 `question_gen_max_calls` 次额度，本包不分优先级；
  ② 第 4 轮起真题来源（M24，由 M33 加载）不计入，有未用真题时多补一道改编题属可接受的浪费；
  ③ 每个知识点题号序号上限 99，停用题也占序号；自动腾位后约每复习一次耗一个序号，用满后该点 `input_invalid`，需手工处理。

## 5. 契约测试

`tests/contract/test_question_supply.py`（轮次、`item_round`、等级映射、补题缺口）；`tests/contract/test_today_port.py` 的 `RoundQuestionTests`
（按轮次取题、关闭路径与固定提交 `3ec1b7b` 的对照）；`tests/contract/test_config_port.py`、`test_question_bank_port.py`、
`test_day_plan_store_port.py` 各自覆盖开关、取题新参数与容量、重置读取端口。

```text
py -3.12 -m unittest tests.contract.test_config_port tests.contract.test_question_bank_port
  tests.contract.test_freeze_port tests.contract.test_day_plan_store_port
  tests.contract.test_question_supply tests.contract.test_today_port
```
