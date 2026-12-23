# goal_delivery 逆向每日交付与按需起草

## 模块与依赖

规范模块 ID 为 `goal_delivery`，属于八 每日学习的逆向核心子域。
包为 `ky/goal_delivery/`，契约测试为 `tests/contract/test_goal_delivery.py`，
登记到 `tests/blocks.yaml` 的 `goal-core` 块。

公开依赖为 M0 `ky.workspace`、`ky.models.ContractError`、M81 `ky.requirement_graph`、
M85 `ky.stage_ladder`、M83 `ky.training_selection`、M64 `ky.unit_landing`、
M74 `ky.ai_draft`、`ky.goal_daily`、`ky.goal_store` 与 `ky.learner_profile`。
回执校验、评估和前沿计算使用 M82 `ky.step_evidence`，事实读写通过 `learner_profile` 的公开端口完成。

## 数据记录

以下 frozen dataclass 从 `ky.goal_delivery` 导出。

```python
DeliveryPaths(day_dir: Path, plan_path: Path, sheet_path: Path,
              template_path: Path, draft_path: Path | None)
DeliveryResult(plan_id: str, subject_id: str, day: date, plan_unit: UnitKey,
               delivery_unit: UnitKey, paths: DeliveryPaths,
               draft_status: str, draft_problems: tuple[str, ...])
AttemptEvaluation(attempt_id: str, requirement_id: str, evidence_source: str,
                  outcome: str, counted_for_pass: bool, state_after: str, reason: str)
ResponseSubmissionResult(response_id: str, plan_id: str, subject_id: str, day: date,
                         unit: UnitKey, done: bool, dry_run: bool,
                         evaluations: tuple[AttemptEvaluation, ...],
                         frontier_verified: tuple[str, ...],
                         frontier_needs_retest: tuple[str, ...])
```

`draft_status` 的状态词为 `skipped`、`accepted`、`awaiting_result`、`needs_action`。
`deliver_day` 成功返回前两种状态。后两种由 CLI 的草稿收件流程报告，退出码为 2。

## 起草端口

```python
build_draft_spec() -> TaskSpec
build_draft_payload(plan: DayPlan) -> dict[str, object]
validate_draft_reply(reply: Mapping[str, object], plan: DayPlan) -> list[Problem]
prepare_draft_pack(workspace: Workspace, plan: DayPlan) -> Pack
run_or_collect_draft(workspace: Workspace, plan: DayPlan, *, pack: Pack,
                     executor_override: str | None = None,
                     manual_only: bool = False) -> DraftOutcome
```

任务种类为 `goal_daily_sheet`。规格包含中文指令、JSON Schema 与示例。
载荷是分离的 JSON 可序列化映射，包含 `plan_id`、`subject_id`、ISO `as_of`、
`current_stage_id`，以及每项训练的 `requirement_id`、`knowledge_point_id`、`channel`、
`kind`、`estimated_minutes` 和完整 `practice_spec`。

回件顶层须为映射，`plan_id` 严格匹配计划。`items` 须为列表，条目数、要求集合和唯一性
与训练项一对一匹配。每项必填 `requirement_id`、`lesson_blocks`、`variant_id`、`prompt`、
`pass_criterion`，其中四个文本字段均为非空白字符串。
`lesson_blocks` 必须为四项列表，每项为仅含 `id`、`content` 的映射，正文为非空白字符串。
`ky.goal_delivery.draft.LESSON_BLOCK_ORDER` 固定为
`("concept", "principle", "worked_example", "transfer_and_pitfalls")`，ID 序列须严格一致。
缺块、多块、错序、未知键、缺字段和空白正文均返回带精确字段路径的 `Problem`。

起草指令面向零基础学习者，默认未学过对应章节，要求自足中文教学，禁止要求自行回教材查定义。
`concept` 从 0 讲清概念、直觉与用途，`principle` 讲清核心原理与解题步骤，紧扣动作、条件、
通过锚点；`worked_example` 提供完整逐步演算的示范例题，且不得复用当天练习题；
`transfer_and_pitfalls` 提供不同侧重点的延伸思路和常见易错点。
`prompt` 为变式练习题干，`pass_criterion` 含答案步骤与核对标准。
原单字符串讲解字段由 `lesson_blocks` 替换。
`variant_id` 须避开对应
`practice_spec.pass_gap.avoid_variant_ids`。`diagnostic_split` 的 `probe_prompts`
须为列表，一对一覆盖全部 probes，每项有非空白 `requirement_id` 与 `prompt`。

问题返回 `Problem(code, field, hint)`，字段用 `items[0].variant_id` 等路径。
代码包括 `not_mapping`、`not_list`、`empty_text`、`missing_item`、`extra_item`、
`duplicate_item`、`item_count`、`plan_id_mismatch`、`reused_avoid_variant`、
`unknown_key`、`lesson_block_order`。
空问题列表表示验收通过。

包 ID 固定为 `goal-<subject_id>-<ISO 日期>`，使用 M74 `prepare_pack`。
目录名采用 M64 安全段约束。同科目同日沿用同一包。
人工模式仅调用 `collect_result`，模型模式依次调用 `resolve_executor` 和 `run_pack`。
两种模式均传入同一回件校验器。人工回件按 M74 的 `reply_path` 写入，
初次通常为 `<staging>/ai_draft/<pack_id>/attempts/01/result.json`。

## 纯渲染端口

```python
render_daily_markdown(plan: DayPlan, *, draft: Mapping[str, object] | None = None) -> str
render_response_template(plan: DayPlan, *, draft: Mapping[str, object] | None = None,
                         response_id: str | None = None) -> str
```

Markdown 为确定性中文文本，包含科目、日期、计划 ID、当前台阶、总预算、已分配、未用分钟，
四通道的分钟、入选项与延期项，以及被核实门禁排除的未核实目标。空排除集合显示“无”。
训练按计划顺序展示要求、知识点、通道、种类、预计分钟、练习模式、动作、条件、通过锚点
和探针。有验收草稿时按固定顺序输出 `#### 概念与直觉`、`#### 核心原理与步骤`、
`#### 示范例题`、`#### 延伸视角与易错点` 及各块正文，随后输出 `#### variant_id`、
`#### prompt`、`#### pass_criterion`，诊断拆分时再输出 `#### probe_prompts`。空草稿显示
“待起草 / 手填”。渲染入口也校验传入草稿。

`plan.deadline_pacing is not None` 时，在 `## 四通道预算` 之前输出
`## 截止日与进度控速`，展示截止日、模式、剩余总天数、推进与缓冲天数、
剩余未过关要求条数与分钟、今日建议与底线时长、预算来源、进度状态和缺口 / 盈余。
字段语义遵循 `contracts/goal_daily.md`。`deadline_pacing` 为 None 时输出保持原样。

模板为可由 `load_yaml_text` 解析的确定性 UTF-8 YAML，顶层含 `schema_version: 1`、
`kind: goal_response`、`response_id`、`plan_id`、`subject_id`、ISO `day`、`graph_id`、
`graph_revision` 和 `attempts`。默认回执 ID 为 `resp-<ISO 日期>`。

每条训练生成一个空白 attempt，ID 为 `<response_id>-<从 1 开始的训练序号>`。
预填要求 ID、ISO 日期、`evidence_source: learner_attempt`、
`outcome: "<fill: correct|incorrect|stuck>"`、`hints_used: false`，
`variant_id` 使用验收草稿或 `"<fill: variant_id>"`，`variant_relation` 使用
`pass_gap.required_variant_relation`，并预填 `target_id` 与由其是否为空得出的
`in_target_context`。模板等待用户填写实际结果。

## 落地与续做端口

```python
deliver_day(store_root: Path, plan: DayPlan, *,
            draft: Mapping[str, object] | None = None,
            landing_root: Path | None = None, dry_run: bool = False) -> DeliveryResult
resume_delivery(store_root: Path, *, subject_id: str, day: date,
                landing_root: Path | None = None,
                dry_run: bool = False) -> tuple[LandingResult, LandingResult]
read_daily_sheet(store_root: Path, *, subject_id: str, day: date) -> str
```

文件位于 `<store_root>/subjects/<subject_id>/days/<ISO 日期>/`，包括 `plan.json`、
`sheet.md`、`response_template.yaml`，有草稿时追加 `draft_accepted.json`。
JSON 使用 UTF-8、键排序、两空格缩进和末尾换行。

先验收草稿，任何问题均抛带路径的 `ContractError`，发生于交付文件和清单写入之前。
随后经 `goal_store.prepare_day_plan` 和 `resume_goal_unit` 确保计划落地。
交付使用 `UnitKey("goal", (subject_id, "delivery", day.isoformat()))`，
文件项由 M64 `file_item(..., previous=None)` 和受 store 根约束的 `FileTarget` 准备。
`prepare_unit` 冻结清单，`resume_unit` 按原序续做。相同输入重复运行幂等，
同日不同内容由已冻结清单拒绝。

落地根默认 `<store_root>/landings`，可显式指定。预演仍准备 M64 清单，
调用续做时透传 `dry_run=True`，目标文件保持待落地。
`resume_delivery` 依次续做 plan 与 delivery 单元，返回两个结果。
M64 完成标记会跳过目标观察，因此本模块按 M64 公开清单格式对已完成单元逐项
调用 `FileTarget.observe` 复核，目标偏离写后态时抛 `LandingConflict`。
未完成单元由 M64 的三态逻辑判定冲突并停止。
`read_daily_sheet` 读 UTF-8 文本，缺失或读取失败时抛 `ContractError`。

## 作答回执端口

```python
load_response_file(path: Path, *, graph: RequirementGraph) -> ResponseReceipt
submit_response(store_root: Path, receipt: ResponseReceipt, *, graph: RequirementGraph,
                profile_root: Path | None = None, landing_root: Path | None = None,
                dry_run: bool = False) -> ResponseSubmissionResult
```

`load_response_file` 校验 Path 和 RequirementGraph 参数，只读一次 UTF-8 文本，
通过 `ky.models.load_yaml_text` 拒绝重复键。顶层恰含模板的九个键，
`schema_version` 为严格整数 1，`kind` 为 `goal_response`，各 ID 为非空白文本，
科目、图 ID 和严格正整数图修订号须匹配 graph。day 为严格 YYYY-MM-DD 字符串。
attempts 为非空列表，每条恰含 M82 的十个字段，全部经 `validate_log` 校验。
字符串字段以 `<fill:` 开头时抛带字段路径的 `ContractError`，提示模板占位符未填写。

`submit_response` 校验公开参数类型，dry_run 须为严格 bool。提交前必须找到同日冻结计划，
且其 `plan_id` 等于回执的 `plan_id`。证据根目录为显式 `profile_root`，省略时回落到
`store_root`。通过 `learner_profile.record_step_attempts` 写入 M82 事实，不在 `store_root`
保存证据副本或回执文件。返回评估基线取 `record_result.evidence_log` 中本批之前的前缀，
评估逐条调用 `assess_attempt`，并以追加本回执全部 attempts 后的日志截止态作为评估与
前沿状态。
`frontier_verified` 和 `frontier_needs_retest` 按本回执作答截止态及回执日期计算，
不含同日后续追加的其他回执。重复提交幂等，
同 ID 异内容由 learner_profile 拒绝，`dry_run` 原样透传且不持久化。

逐条 `assess_attempt` 的 counts_for_pass、status.state 和 ignored_reason 分别映射到
counted_for_pass、state_after 和 reason。M82 的 ignored_reason 为 None 时返回空字符串。
最终日志以回执 day 为 as_of 调用 `locate_frontier`，两份前沿列表按图顺序去重保序。

结果的 `unit` 和 `done` 直接采用 `record_step_attempts` 返回值。

## CLI

在 `ky.__main__` 显式注册 `ky.goal_delivery.cli.goal_delivery_main`。

```text
ky goal-delivery init --store-root <目录> --subject <科目> --graph <文件> --ladder <文件>
                      --as-of YYYY-MM-DD [--stage-id <id>] [--decision-id <id>]
                      [--reason <理由>] [--landing-root <目录>] [--dry-run]
                      [--json] [--workspace <注册表>]
ky goal-delivery plan --store-root <目录> --subject <科目> --graph <文件> --ladder <文件>
                      --as-of YYYY-MM-DD [--available-minutes N]
                      [--deadline YYYY-MM-DD] [--deadline-mode {hard,soft}]
                      [--meta <文件>] [--profile-root <目录>] [--landing-root <目录>]
                      [--with-draft | --manual-draft] [--executor <档名>]
                      [--dry-run] [--json] [--workspace <注册表>]
ky goal-delivery show --store-root <目录> --subject <科目> --day YYYY-MM-DD [--json]
ky goal-delivery resume --store-root <目录> --subject <科目> --day YYYY-MM-DD
                        [--landing-root <目录>] [--dry-run] [--json]
ky goal-delivery respond --store-root <目录> --subject <科目> --graph <文件>
                         --response <回执文件> [--profile-root <目录>] [--landing-root <目录>]
                         [--dry-run] [--json] [--workspace <注册表>]
```

初始台阶端口 `init_subject_stage` 经 `goal_store.prepare_stage_decision` 与
`resume_goal_unit` 幂等落盘 `decision_kind="init"` 事件，默认选中台阶首级与
`init-<YYYY-MM-DD>` 决议 ID，供新科目纯 CLI 开跑使用。

月度决议端口 `commit_month_decision` 先读取当前 goal_store 状态并生成 M85 月报。
其可选 `profile_root: Path | None = None` 校验后透传给 `load_subject_state`。
默认只返回预览，不准备 M64 清单；显式 `confirm=True` 才准备并续做决议落盘。
`load_channel_candidates` 只读组装到期 FSRS 复习项与已登记科目的卡片候选，供每日计划使用。
`plan --include-channels` 启用这两个通道，`--card-subject` 与 `--card-minutes` 仅在启用时可用。

```text
ky goal-delivery month --store-root <目录> --subject <科目> --graph <文件> --ladder <文件>
                       --as-of YYYY-MM-DD --decision-id <id> [--veto-reason <理由>]
                       [--confirm] [--profile-root <目录>] [--landing-root <目录>]
                       [--dry-run] [--json] [--workspace <注册表>]
```

plan 经 M0 和 M85 加载知识树，再加载要求图与台阶，从 `goal_store.load_subject_state`
获取当前台阶、活跃补枝与证据对象，传给 `goal_daily.build_day_plan`。
`plan --deadline` 使用严格 YYYY-MM-DD，`--deadline-mode` 默认 hard，可选 hard 或 soft。
可选 `--pacing-start YYYY-MM-DD` 与 `--buffer-days N` 透传给 `goal_daily` 控速缓冲池；
传入 `--deadline` 且省略 `--pacing-start` 时，若当前阶段生效日不晚于 `as_of`，自动将其作为 `pacing_start`。
`--available-minutes` 可选，省略时须提供 `--deadline`，由 `goal_daily` 自动反推预算；
显式提供预算时仍计算截止日控速。生成的计划与任务单保存对应控速信息。
plan、respond、month 优先使用显式 `--profile-root`。省略时，若工作区登记了
`state.learner_profile`，使用 `workspace.write_target("state.learner_profile")`，否则传 `None`。
默认生成手填交付。指定草稿模式时先准备包并收件，仅 accepted 后发布。
awaiting_result 和 needs_action 在 stderr 打印状态、回件路径和问题，退出 2。
JSON 模式输出状态与问题结构。成功 plan JSON 为 DeliveryResult 的递归映射，追加
`dry_run`，路径和日期序列化为字符串。show JSON 含 `subject_id`、`day`、`sheet`。
resume JSON 含 `dry_run` 和两个 LandingResult 的递归映射。
respond 经 M0 注册表和 load_subject_tree 加载知识树，再加载要求图、读取回执并提交。
文本输出回执 ID、单元键与完成或预演状态、逐条评估及 verified、needs_retest 列表。
JSON 输出 ResponseSubmissionResult 映射，unit 为 as_text()，day 为 ISO 字符串。
成功退出 0，契约、冲突、文件读写或草稿执行档错误退出 2，用法错误退出 3，帮助退出 0。

## 验收

合成数据覆盖核实门禁、补枝优先、YAML 模板、重复运行、回件逐字段校验、人工起草闭环、
中断续做、冲突停止、截止日控速渲染与 CLI 自动预算落地及 CLI 文本、JSON、退出码。
回执验收覆盖合成缓存映射题的跨日完整闭环、无提示独立作答、非过关证据来源和数值变式、
过关后失败复测、模板占位符、严格字段校验、幂等重跑、预演及 respond 的 CLI 退出码。

```powershell
py -3.12 -m unittest tests.contract.test_goal_store tests.contract.test_goal_delivery tests.contract.test_learner_profile
```
