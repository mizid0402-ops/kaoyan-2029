# learner_profile

`learner_profile` 保存学习者的 M82 步骤作答事实与显式提交的背景、偏好上下文。
实现位于 `ky/learner_profile/`，使用以下公开依赖。

- M0（`ky.workspace`）提供工作区发现、加载与注册的写目标。
- M64（`ky.unit_landing`）提供文件目标、单元清单与可恢复落盘。
- M81（`ky.requirement_graph`）提供需求图谱记录与加载。
- M82（`ky.step_evidence`）提供作答记录、日志与校验。
- `ky.knowledge` 提供知识树加载与可学习树转换。
- `ky.models` 提供 `ContractError` 与 `load_yaml_text`。
- M34/M40 提供学习记录读取及展示分类，M35 提供诊断会话只读列表。
- M41 提供确认批次及词卡事件读取，M13/M4/M30 提供队列、知识树及派生掌握计算。

## 存储

存储根为 `profile_root`，独立于其他学习状态。

- `subjects/<subject_id>/evidence/<graph_id>@r<revision>.yaml` 保存 M82 `StepEvidenceLog`。
- `subjects/<subject_id>/context/<fact_id>.yaml` 保存一次写入的背景或偏好事实。
- 落地清单默认在 `<profile_root>/landings`，写入端口可传入 `landing_root`。

作答落地单元使用命名空间 `learner_profile`，各段依次为 `subject_id`、`evidence`、
`f"{graph.graph_id}.r{graph.revision}"` 和 `f"b-{digest}"`。证据文件名仍使用 `@r`。
批次取本次 `added_ids`，幂等全命中时取 `existing_ids`，保持 ID 顺序，通过
`json.dumps(ids, ensure_ascii=False, separators=(",", ":")).encode("utf-8")` 编码，
再取 `hashlib.sha256(...).hexdigest()[:16]` 作为 `digest`。
作答 ID 遵循 M82 的非空白与唯一性约束，允许中文、冒号等字符。

两个写入端口在 `dry_run=True` 时使用 `tempfile.TemporaryDirectory()` 作为临时清单根，
执行 M64 `prepare_unit` 与 `resume_unit(..., dry_run=True)`，随后清理临时目录。
预演不会占用持久 `landing_root` 中的单元，也不会写入事实文件。
正式写入使用持久 `landing_root`。

`subject_id`、`graph_id` 与 `fact_id` 匹配
`^[A-Za-z0-9][A-Za-z0-9_.-]*$`。`ProfileContextFact` 的字段为
`schema_version=1`、`kind="profile_context"`、`fact_id`、`subject_id`、
`context_kind`（`background` 或 `preference`）、`recorded_on`、`source` 与 `text`。
日期为严格的 `date`，文本字段不得为空白。

## Python 接口

以下冻结记录和函数由 `ky.learner_profile` 导出：

- `ProfileContextFact` 表示显式背景或偏好。
- `SubjectFacts` 含 `subject_id`、`as_of`、证据日志元组和上下文元组。
- `RecordAttemptsResult` 含科目、图谱、变更的记录 ID、M64 单元、完成状态、
  `dry_run` 状态与更新后的日志。
- `load_step_evidence(profile_root, *, graph)` 读取匹配图谱的日志，缺失时返回空日志。
- `record_step_attempts(profile_root, *, graph, attempts, landing_root=None, dry_run=False)`
  按 ID 幂等追加 M82 记录，并通过 M64 落盘。
- `append_profile_context(profile_root, fact, *, landing_root=None, dry_run=False)`
  一次写入上下文，完全相同的重试幂等，冲突内容报 `ContractError`。
- `load_profile_facts(profile_root, *, subject_id, as_of, graph=None)`
  返回截止日期内的上下文和作答记录。上下文按日期及事实 ID 排序，证据文件按文件名排序。

`load_profile_facts` 未传入 `graph` 时，对作答内容仅做 M82 记录形态校验，
并检查科目和文件名中的图谱绑定。该读取方式无法核实需求或目标是否属于真实图谱，
也无法核实真实图谱的内容。传入 `graph` 时，M82 会按提供的图谱校验引用归属。

所有公开端口先验证输入类型。契约违例抛出带字段或文件路径的
`ky.models.ContractError`。M82 负责证据字段与图谱绑定校验，M64 负责可恢复落盘。

## 只读画像视图

`ky.learner_profile` 另行导出以下冻结 dataclass 与只读端口。

```python
@dataclass(frozen=True)
class ProfileSourceView:
    source_id: str
    kind: str
    status: str
    summary: dict[str, object]

@dataclass(frozen=True)
class ProfileView:
    subject_id: str
    as_of: date
    facts: SubjectFacts
    sources: tuple[ProfileSourceView, ...]

def load_profile_view(
    workspace: Workspace,
    *,
    subject_id: str,
    as_of: date,
    graph: RequirementGraph | None = None,
    profile_root: Path | None = None,
) -> ProfileView:
    ...
```

`workspace` 必须为 `Workspace`，`subject_id` 遵循上述 ID 规则，`as_of` 必须为严格的
`date`。可选 `graph` 必须为 `RequirementGraph` 且科目与 `subject_id` 一致。
`profile_root` 必须为 `Path` 或 `None`。所有入参在读取前校验。
显式目录通过 `load_profile_facts` 读取。省略目录且已登记 `state.learner_profile` 时，
使用 `workspace.write_target("state.learner_profile")`。未登记时 `facts` 为
`SubjectFacts(subject_id, as_of, (), ())`，其他来源仍照常聚合。

`sources` 固定按下列顺序返回。每项含 `kind`（`fact` 或 `derived`）、
`status`（`available` 或 `unavailable`），摘要仅含可 JSON 序列化的值。
`unavailable` 的摘要恒为 `{}`，表示未知或未提供。已登记但无记录时按底层端口语义
返回 `available` 与空记录计数。底层读取的契约错误向调用方传播。

- `learning_notes` 的 `kind="fact"`。已登记 `workspace.learning_notes` 时可用。
  调用 M34 `load_notes(workspace, through=as_of)` 后经 M40 `visible_learning_notes`
  排除 `planning_context`。摘要含 `visible_count`、`latest_recorded_on` 及 `recent_notes`，
  后者按日期及 ID 倒序取最近五条，仅含 `note_id`、`recorded_on`、`original_text`。
  无记录时最新日期为 `None`。
- `diagnostics` 的 `kind="fact"`。已登记 `workspace.diagnostics` 时可用。
  调用 M35 `list_sessions(workspace, as_of=as_of)` 并按会话 `subjects` 筛选科目。
  摘要含 `session_count`、`latest_session_id`、`latest_status`、`latest_created_on`。
  沿用 M35 的日期及 ID 倒序，无会话时后三项为 `None`。
- `vocabulary_review` 的 `kind="fact"`。已登记 `workspace.vocabulary_review` 时可用。
  调用 M41 `confirmed_batches(workspace, subject_id)` 及
  `word_events_between(workspace, subject_id, date.min, as_of)`。
  确认批次也按日期截止至 `as_of`。摘要含 `confirmed_batch_count`、`event_count`、
  `latest_event_on`，无事件时最新日期为 `None`。
  M41 对未登记科目抛出的 `ContractError` 正常传播。
- `mastery_snapshot` 的 `kind="derived"`。队列已登记且路径存在，科目存在于
  `subject_profiles` 且已登记知识树时可用。调用 M13 `load_review_queue`、
  M4 `load_knowledge_points`、M30 `subject_mastery`，使用注册的 `tree_grammar`、
  `weights=None`、`past_question_passed=()`。摘要含 `level_counts`（M30 各档位叶节点数量）、
  `item_count`（该科目队列条目数）及
  `derived_notice="derived_from_review_queue_not_m82_pass"`。

上述条件不满足的来源返回 `unavailable`。摘要日期为 ISO 字符串。
学习记录按 M40 可见范围聚合，保留 M34 记录原有的跨科目范围。
掌握快照使用读取时的当前队列，M30 端口无法还原历史 `as_of` 的队列状态。
视图只调用公开只读端口，不复制或修改上游文件，不落盘缓存，也不将派生掌握或词卡
活动写入 M82 过关事实。

## CLI

命令入口为 `ky learner-profile`。

- `validate --subject <id> --graph <file>` 校验证据与该科目全部上下文文件。
- `show --subject <id> [--graph <file>] [--as-of YYYY-MM-DD] [--json] [--with-sources]` 展示事实，
  默认日期为今天。
- `context add --subject <id> --fact-id <id> --kind background|preference`
  `--recorded-on YYYY-MM-DD --source <text> --text <text> [--dry-run] [--json]`
  提交一条上下文事实。

三个命令均支持 `--profile-root` 和 `--workspace`。显式指定 `--profile-root` 时直接使用。
否则从工作区的 `state.learner_profile` 写目标取得目录。契约错误退出码为 2。

`show --with-sources` 调用 `load_profile_view`，同时加载工作区以读取来源登记，
支持显式 `--profile-root`。JSON 模式输出整个 `ProfileView` 字典，日期转 ISO 字符串。
文本模式先输出原有事实摘要，再逐行输出 `source_id [kind] status` 及摘要中的计数，
包括 `level_counts`。未传此开关时沿用原有输出。
此开关下未登记 `state.learner_profile` 时仍可展示空事实及其他来源。
