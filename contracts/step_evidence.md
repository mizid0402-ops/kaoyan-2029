# M82 步骤证据与边界

步骤证据记录对 M81 要求图中的独立要求逐项评估。它只读取图和证据，不解析题干、不验证题目来源，也不写入记录。

## 文件格式

UTF-8 YAML。一个文件对应一个科目和一个固定版本的要求图，`attempts` 是追加式作答事件列表。

```yaml
schema_version: 1
kind: step_evidence
subject_id: example
graph_id: cache-direct-mapped
graph_revision: 1
attempts:
  - id: att-001
    requirement_id: r.cache.block-number
    date: "2026-12-10"
    evidence_source: learner_attempt
    outcome: correct
    hints_used: false
    variant_id: cache-block-a
    variant_relation: structurally_distinct
    in_target_context: false
    target_id: null
```

顶层和每条作答记录必须恰含示例字段，拒绝重复 YAML 键、缺键和未知键。版本必须是严格整数 `1`，
`kind` 固定为 `step_evidence`，`graph_revision` 必须是严格整数且等于图的 `revision`。科目、图 ID、
记录 ID、要求 ID、变式 ID 都是去空白非空字符串。记录 ID 在文件内唯一。`attempts` 可为空。

日期必须是严格 `YYYY-MM-DD` 字符串。来源只接受 `learner_attempt`、`published`、`assumed`、
`self_report`、`target_final_only`。结果只接受 `correct`、`incorrect`、`stuck`。提示和目标情境字段
必须是严格布尔值。变式关系只接受 `structurally_distinct` 或 `numeric_only`。

目标情境为真时，`target_id` 必须是图中目标；为假时必须为 null。科目、图 ID、图版本必须匹配图，
要求 ID 必须属于图。校验失败抛出带字段路径的 `ky.models.ContractError`。

## 公开端口

从 `ky.step_evidence` 导入。所有记录是 frozen dataclass，列表转换为元组并保留输入顺序。

- `load_log(path: Path, *, graph: RequirementGraph) -> StepEvidenceLog` 读取严格 UTF-8 YAML 并校验。
- `validate_log(raw: object, *, graph: RequirementGraph, source: str = "<step_evidence>")`
  `-> StepEvidenceLog` 校验已解析数据。
- `validate_records(log: StepEvidenceLog, graph: RequirementGraph) -> StepEvidenceLog` 校验已构造的冻结记录，
  并返回规范化副本。
- `requirement_status(log: StepEvidenceLog, requirement_id: str, *, graph: RequirementGraph,
  as_of: date | None = None) -> RequirementStatus` 按日期重放单项要求，
  用于直接查看某项状态。要求 ID 必须属于图，`as_of` 必须为严格 `datetime.date`。
- `assess_attempt(log, attempt, *, graph) -> (new_log, assessment, status)` 校验新作答并返回内存中的新日志，
  不修改输入。只有无提示、正确、结构不同的学习者作答可计入过关。错误或卡住触发重测；非学习者来源、
  提示作答和仅数值变式不计入过关。
- `locate_frontier(graph, log, *, target_ids=None, as_of=None) -> FrontierReport` 汇总各要求状态并逐解法调用
  M81 `trace`。目标 ID 去重保序；省略时按图顺序选择全部目标。

要求事件按日期升序重放，同日有任何真实失败时该日不进入过关窗口。过关需要一对有效事件，日期不同、
变式 ID 不同且至少一条在完整目标题情境中作答。之后日期的错误或卡住会将已验证状态变成
`needs_retest` 并清空过关窗口。重新满足条件后恢复 `verified`。所有状态计数只考虑 `as_of` 当日及以前。

状态为 `unknown`、`in_progress`、`verified` 或 `needs_retest`。前沿报告的要求状态按图文件顺序排列。
每个解法的 `requirement_states` 包含完整可达要求，包括 M81 前沿已截断的已验证要求。

## 只读命令行

```text
ky step-evidence check --subject <科目> --graph <文件> --evidence <文件> [--workspace <注册表>]
ky step-evidence frontier --subject <科目> --graph <文件> --evidence <文件>
                        [--target <id> ...] [--as-of YYYY-MM-DD] [--json] [--workspace <注册表>]
```

命令按 M0 查找工作区，并从 `reference.knowledge_trees.<科目>` 读取知识树，以科目档案的
`tree_grammar` 构造可学习知识树。成功退出 0，契约错误输出 `字段路径: 消息` 并退出 2。

## 不做

不解析题干、不核查外部题库、不读系统时钟、不持久化、不写文件、不加并发锁。
