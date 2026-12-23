# goal_daily 逆向每日编排

## 1. 定位与边界

规范模块 ID 为 `goal_daily`，属于每日学习域的逆向核心子域。
实现位于 `ky/goal_daily/`，测试块为 `goal-core`。

`build_day_plan` 与 `day_plan_to_mapping` 均为纯计算，不读取文件、系统时钟，
不修改输入对象。CLI 装配层通过 M0 工作区和 M85 `load_subject_tree` 读取知识树，
通过 M81、M82、M83、M85 的公开端口读取并校验图、证据、元数据与台阶。

## 2. 公开记录

以下记录都是 frozen dataclass，序列字段均为 tuple。

```python
ChannelItem(item_id: str, source_module: str, estimated_minutes: int)
ChannelBudget(channel: str, allocated_minutes: int,
              selected_ids: tuple[str, ...], deferred_ids: tuple[str, ...])
PlannedTrainingItem(channel: str, requirement_id: str, knowledge_point_id: str,
                    kind: str, estimated_minutes: int, reason: str,
                    practice_spec: PracticeSpec)
DeadlinePacing(deadline: date, mode: str, remaining_total_days: int,
               remaining_plan_days: int, buffer_days: int,
               remaining_requirement_count: int, remaining_requirement_minutes: int,
               recommended_daily_minutes: int, min_daily_minutes: int,
               budget_source: str, pace_status: str, gap_minutes: int)
DayPlan(plan_id: str, subject_id: str, as_of: date,
        graph_id: str, graph_revision: int, ladder_id: str, ladder_revision: int,
        current_stage_id: str, available_minutes: int, total_allocated_minutes: int,
        unused_minutes: int, checked_target_ids: tuple[str, ...],
        excluded_unchecked_targets: tuple[str, ...], channels: tuple[ChannelBudget, ...],
        review_selected: tuple[ChannelItem, ...], card_selected: tuple[ChannelItem, ...],
        training_items: tuple[PlannedTrainingItem, ...],
        deadline_pacing: DeadlinePacing | None = None)
```

## 3. 纯计算端口

```python
build_day_plan(
    graph: RequirementGraph,
    ladder: StageLadder,
    log: StepEvidenceLog,
    current_stage_id: str,
    *,
    as_of: date,
    available_minutes: int | None = None,
    metadata: Mapping[str, RequirementMeta] | None = None,
    remediation_requirement_ids: Sequence[str] = (),
    review_items: Sequence[ChannelItem] = (),
    card_items: Sequence[ChannelItem] = (),
    min_new_minutes: int | None = 15,
    deadline: date | None = None,
    deadline_mode: str = "hard",
    pacing_start: date | None = None,
    buffer_days_override: int | None = None,
) -> DayPlan

day_plan_to_mapping(plan: DayPlan) -> dict[str, object]
```

### 输入校验

- `graph` 必须为 `RequirementGraph`，错误路径为 `graph`。
- 台阶和证据分别交给 `validate_ladder_records(ladder, graph)`、
  `validate_records(log, graph)` 校验，保留来源端口的错误路径。
- `current_stage_id` 必须为非空白字符串并存在于台阶中，错误路径为 `current_stage_id`。
- `as_of` 必须为严格 `date`，拒绝 `datetime`，错误路径为 `as_of`。
- 显式提供的 `available_minutes` 必须为严格整数且至少为 1，拒绝 bool，
  错误路径为 `available_minutes`。仅传入 `deadline` 时允许省略或传 None，自动计算预算。
  两者均未提供时抛路径为 `available_minutes` 的 `ContractError`。
- `deadline` 为 None 或严格 `date`，拒绝 `datetime`，且不得早于 `as_of`，
  错误路径为 `deadline`。
- `deadline_mode` 只能为 `"hard"` 或 `"soft"`，默认 `"hard"`，
  未传 `deadline` 时也校验，错误路径为 `deadline_mode`。
- `pacing_start` 为 None 或严格 `date`，拒绝 `datetime`，且不得晚于 `as_of`，
  错误路径为 `pacing_start`。
- `buffer_days_override` 为 None 或非负严格整数（拒绝 bool），
  错误路径为 `buffer_days_override`。
- `min_new_minutes` 为 None 或严格正整数，拒绝 bool，错误路径为 `min_new_minutes`。
- `metadata` 为 None 或 Mapping。键必须为图中要求 ID，值必须为 `RequirementMeta`。
  数值沿用 M83 的有限非负考频与严格正整数分钟校验。
  错误路径为 `metadata`、`metadata.<key>` 或其数值字段。
- 补枝 ID 必须为非文本 Sequence，每项是图中非空白要求 ID 且无重复。
  错误路径为 `remediation_requirement_ids` 或 `remediation_requirement_ids[i]`。
- 复习和卡片输入分别为非文本 Sequence，每项是 `ChannelItem`。
  `item_id`、`source_module` 必须非空白，通道内 `item_id` 唯一，分钟为严格正整数。
  错误路径为 `review_items` / `card_items` 或对应的 `[i].<field>`。
- 所有校验失败抛 `ky.models.ContractError`，携带字段路径。

### 截止日控速

未传 `deadline` 时 `DayPlan.deadline_pacing` 为 None。传入时生成 frozen
`DeadlinePacing`，按包含 `as_of` 与 `deadline` 两端的窗口计算
`W = (deadline - as_of).days + 1`，记录到 `remaining_total_days`。

- `hard` 无覆盖且未传 `pacing_start` 时使用 `plan = max(1, (2*W)//3)`、`buffer = W - plan`。
- `soft` 无覆盖且未传 `pacing_start` 时使用 `plan = W`、`buffer = (W+1)//2`，缓冲天数作为窗口外的弹性余量。
- 传入 `pacing_start`（`<= as_of`）时启用固定初始缓冲池与跳过天数实扣（用户 2026-12-18 决议 D1=A）：
  按起始窗口 `W0 = (deadline - pacing_start).days + 1` 计算初始缓冲池，`skipped = max(0, (as_of - pacing_start).days - len(active_days))`
  （`active_days` 为 `log.attempts` 中落在 `[pacing_start, as_of)` 的去重日期数），
  `hard` 令 `buffer = min(max(0, init_buf - skipped), W - 1)`、`plan = W - buffer`；
  `soft` 令 `buffer = max(0, init_buf - skipped)`、`plan = W`。
- 传入 `buffer_days_override`（非负整数）时直接覆盖缓冲天数（`hard` 夹紧到 `W - 1` 以保证 `plan >= 1`）。
- `remaining_plan_days` 和 `buffer_days` 分别保存上述 `plan` 和 `buffer`。

剩余要求集合由当前台阶已核实目标经 M81 `trace` 的全部解法 `to_learn`，
与显式 `remediation_requirement_ids` 合并、去重。按截至 `as_of` 的证据排除
`verified`，其余计入 `remaining_requirement_count`。每项用时取元数据的
`estimated_minutes`，缺省为 15。仅 `unknown` 状态在 `min_new_minutes` 非 None 时
取 `max(estimated_minutes, min_new_minutes)`，合计为 `remaining_requirement_minutes`。
该统计对合并集合内的未测试补枝同样应用保底，实际四通道分配仍沿用下文规则。

设剩余要求总分钟为 `R`，复习与卡片全部候选分钟之和为 `H`，
`align5(0) = 0`，正整数分钟使用 `align5(n) = ((n+4)//5)*5` 向上对齐。
先对要求工作量作向上取整与 5 分钟对齐，再加通道用时。

```python
recommended_daily_minutes = align5((R + plan - 1) // plan) + H
min_daily_minutes = align5((R + W - 1) // W) + H
```

省略 `available_minutes` 时，`budget_source` 为 `"deadline_auto"`，
实际预算为 `max(1, recommended_daily_minutes)`，全部要求过关且无其他通道用时时兜底 1 分钟。
显式传入预算时 `budget_source` 为 `"explicit"`，保留该预算。
`pace_status` 根据实际预算依次判定。

- 预算大于或等于 `recommended_daily_minutes` 时为 `"on_track"`。
- 预算小于建议值且大于或等于 `min_daily_minutes` 时为 `"tight"`。
- 预算小于 `min_daily_minutes` 时为 `"over_budget"`。

`gap_minutes = available_minutes - recommended_daily_minutes`，负数表示缺口，
正数表示盈余。控速结果随计划返回，四通道继续使用实际预算编排。

### 编排规则（用户 V2=A）

1. 按当前台阶的 `required_steps`、`representative_questions` 顺序提取目标，去重保序。
   `verification == "checked"` 的目标进入 `checked_target_ids`，其余进入
   `excluded_unchecked_targets`，源图保持原值。
2. `review` 按输入顺序逐项装入预算，放不下的 ID 进入本通道 `deferred_ids`，
   后续较短项仍可入选。
3. `remediation` 按输入顺序处理，使用截至 `as_of` 的证据跳过 `verified` 要求。
   分钟取元数据，缺省为 15。放不下则延期。入选项的练习上下文取第一个追溯覆盖
   该要求的已核实目标，无匹配则为 None。调用 M83 `practice_spec`，
   `kind` 为 `remediation`，`reason` 取该练习规格的理由。
4. 存在已核实目标且剩余预算大于零时，`mainline` 调用一次 M83 `select_batch`，
   传入已核实目标、元数据、剩余预算、截止日和 `min_new_minutes`。过滤已入选的补枝要求后，
   为其余项调用 `practice_spec`，目标取 `unlocked_targets` 首项或 None。
   `kind` 和 `reason` 分别取 M83 的 `kind`、`why_ready`。
   `skipped_over_budget` 去除已入选补枝要求后作为本通道延期项。
   去重后仅扣实际分钟，不追加主线选批。未调用选批时主线入选与延期均为空。
5. `cards` 使用剩余预算，逐项选择与延期的规则同复习。

用户 D4=A 规定主线所有科目的 `kind == "new"` 项默认至少 15 分钟，
生效分钟为 `max(estimated_minutes, min_new_minutes)`，用于排序、预算和计划返回值。
传入 None 使用原估算。`deepen`、`focused`、`retest` 及复习、补枝、卡片使用原估算。
用户 D5=A 允许单日跨任意数量的子领域。

核实门禁约束主线选批目标。显式传入的补枝要求可独立入选，此时练习 `target_id`
可以为 None。

`channels` 固定按 `review`、`remediation`、`mainline`、`cards` 输出四条账目。
`total_allocated_minutes` 等于四通道分配之和，`unused_minutes` 为总预算减已分配。
训练项按补枝、主线顺序输出，同一要求只计时一次。

```python
plan_id = (
    f"{graph.subject_id}:{as_of.isoformat()}:{graph.graph_id}@r{graph.revision}:"
    f"{ladder.ladder_id}@r{ladder.revision}:{current_stage_id}"
)
```

同输入返回相等的计划。映射端口返回独立的 JSON 可序列化字典，
含嵌套练习规格，日期转换为 ISO 字符串，tuple 转 list，None 保留为 JSON null。
`deadline_pacing is None` 时省略 `"deadline_pacing"` 键；有值时输出其全部字段，
其中 `deadline` 转换为 ISO 日期字符串。
映射端口收到非 `DayPlan` 时抛路径为 `plan` 的 `ContractError`。

## 4. 只读 CLI

```text
ky goal-daily plan --subject <科目> --graph <文件> --ladder <文件> --evidence <文件>
                   --current-stage <id> --as-of YYYY-MM-DD [--available-minutes N]
                   [--deadline YYYY-MM-DD] [--deadline-mode {hard,soft}]
                   [--pacing-start YYYY-MM-DD] [--buffer-days N]
                   [--meta <文件>] [--remediate <req_id> ...] [--json] [--workspace <注册表>]
```

`ky/__main__.py` 显式分发至 `ky.goal_daily.cli:goal_daily_main`。
同一来源文件在 CLI 装配中只读取一次。CLI 的复习和卡片输入使用空序列。
`--remediate` 可以重复使用，各次参数按顺序合并。
`--deadline` 使用严格 YYYY-MM-DD，`--deadline-mode` 默认 hard。
`--available-minutes` 可选，省略时须提供 `--deadline`，按纯计算端口自动反推预算。

JSON 模式输出 `day_plan_to_mapping(plan)`。
文本模式输出中文计划 ID、预算账目、排除目标、四通道分配和延期、训练项列表。
有截止日控速时，JSON 含 `deadline_pacing`，文本追加截止日、模式、推进与缓冲天数、
剩余要求条数与分钟、建议与底线时长、进度状态。
成功返回 0。契约错误向 stderr 输出 `path: message`，返回 2。
argparse 用法错误返回 3，帮助返回 0。

## 5. 验收

使用合成数据与临时目录覆盖核实门禁、补枝优先与恢复跳过、四通道账本与延期、
训练去重、确定性与输入不可变、参数校验、截止日窗口与自动预算、进度状态与缺口，
以及文本 / JSON 只读 CLI 和退出码。

```powershell
py -3.12 -m unittest tests.contract.test_goal_daily `
  tests.contract.test_dependency_rules tests.contract.test_select_tests
```
