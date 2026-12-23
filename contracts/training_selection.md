# M83 训练选择

## 边界与公开端口

`ky.training_selection` 导出 `select_batch`、`practice_spec`、`validate_metadata`、
`load_metadata` 及下述全部 frozen dataclass。序列字段全部采用 tuple。
跨模块通过 M81 `ky.requirement_graph`、M82 `ky.step_evidence` 的公开接口交互。
两个计算端口只使用输入对象，不写文件、不读系统时钟、不改复习日期、队列、日历或 FSRS。
文件读取仅在 `load_metadata` 与 CLI 输入装配时发生。

## 数据记录

以下字段顺序即构造顺序，未标默认值的字段均必需。

```python
@dataclass(frozen=True)
class RequirementMeta:
    frequency: float = 0.0
    estimated_minutes: int = 15

@dataclass(frozen=True)
class SelectedItem:
    requirement_id: str
    knowledge_point_id: str
    action: str
    condition: str
    pass_anchor: str
    kind: str  # retest | focused | deepen | new
    state: str  # M82 state
    unlocked_targets: tuple[str, ...]
    serving_solutions: tuple[tuple[str, str], ...]
    ready_prerequisites: tuple[str, ...]
    why_ready: str
    frequency: float
    estimated_minutes: int

@dataclass(frozen=True)
class BatchSelection:
    subject_id: str
    graph_id: str
    graph_revision: int
    as_of: date | None
    selected_targets: tuple[str, ...]
    items: tuple[SelectedItem, ...]
    total_minutes: int
    skipped_over_budget: tuple[str, ...]

@dataclass(frozen=True)
class DiagnosticProbe:
    requirement_id: str
    knowledge_point_id: str
    action: str
    condition: str
    pass_anchor: str
    state: str
    why: str

@dataclass(frozen=True)
class PassGap:
    remaining_passes: int
    needs_target_context: bool
    hints_allowed: bool
    required_variant_relation: str
    avoid_variant_ids: tuple[str, ...]
    avoid_dates: tuple[date, ...]

@dataclass(frozen=True)
class PracticeSpec:
    subject_id: str
    graph_id: str
    graph_revision: int
    as_of: date | None
    requirement_id: str
    target_id: str | None
    mode: str
    focus_requirement_id: str
    focus_knowledge_point_id: str
    focus_action: str
    focus_condition: str
    focus_pass_anchor: str
    focus_state: str
    verified_prerequisites: tuple[str, ...]
    probes: tuple[DiagnosticProbe, ...]
    pass_gap: PassGap
    reason: str
```

`serving_solutions` 每项保存 `(target_id, solution_id)`。`state` 使用 M82 的
`unknown`、`in_progress`、`needs_retest`、`verified`。`why_ready`、`reason` 是确定性中文说明。

## 元数据

```python
validate_metadata(raw: object, *, graph: RequirementGraph,
                  source: str = "<metadata>") -> dict[str, RequirementMeta]
load_metadata(path: Path, *, graph: RequirementGraph) -> dict[str, RequirementMeta]
```

顶层必须为映射，以下字段全部必需且拒绝未知键。

| 字段 | 规则 |
|---|---|
| schema_version | 严格整数 1，拒绝 bool |
| kind | `training_metadata` |
| subject_id | 等于 `graph.subject_id` |
| graph_id | 等于 `graph.graph_id` |
| graph_revision | 严格整数，等于 `graph.revision` |
| requirements | 可为空的映射，键为图内要求 ID |

每条要求的映射仅允许可选的 `frequency` 和 `estimated_minutes`。
`frequency` 为 int 或 float，拒绝 bool、非有限值及负数，默认 `0.0`，输出转成 float。
`estimated_minutes` 为严格整数且至少 1，默认 `15`。
只返回显式登记的要求，选择端口对未登记要求使用默认值。

`load_metadata` 以严格 UTF-8 读取，通过 `ky.models.load_yaml_text` 解析 YAML，拒绝重复键，
再调用 `validate_metadata`。读文件、编码或 YAML 错误路径为输入文件路径。
字段错误使用 `schema_version`、`requirements.<id>.frequency` 等路径。

选择端口的内存 `metadata` 若非 None，必须为 Mapping，键必须为图内要求 ID，
值必须为 RequirementMeta，并按同样范围校验其字段，路径为 `metadata.<id>.<field>`。
公开端口对非法 graph 报 `graph`，load_metadata 对非 Path 报 `path`。

## 批量选择

```python
select_batch(graph: RequirementGraph, log: StepEvidenceLog, *,
             target_ids: Collection[str] | None = None, as_of: date | None = None,
             metadata: Mapping[str, RequirementMeta] | None = None,
             max_items: int | None = None, budget_minutes: int | None = None,
             min_new_minutes: int | None = None) -> BatchSelection
```

先显式检查 graph、max_items、budget_minutes、min_new_minutes 与 metadata，再调用 M82
`locate_frontier(graph, log, target_ids=target_ids, as_of=as_of)` 校验其余输入及定位边界。
两个数量限制若非 None，必须为严格整数且至少 1，错误路径为各参数名。
`min_new_minutes` 若非 None，须为严格正整数，拒绝 bool，错误路径为 `min_new_minutes`。
target_ids 及 as_of 采用 M82 语义，None 表示全部目标及全部日志，as_of 必须为严格 date。
selected_targets 保存 report.targets 的顺序。

候选仅来自 report.targets 下各 solution.entries，按要求 ID 去重。
unlocked_targets 收集出现该入口的目标，按报告目标顺序去重。
serving_solutions 按报告目标及解法顺序去重，保留全部来源。
ready_prerequisites 为图中该要求的全部直接前置 ID，保持边顺序。

训练类别依次判定，首次匹配即生效。

1. 状态为 needs_retest 时为 retest。
2. failure_dates 长度至少 2 时为 focused，直接使用 M82 的跨日失败汇总。
3. report.verified 中存在同知识点的另一要求时为 deepen。
4. 其余为 new。

`min_new_minutes` 默认为 None，沿用元数据分钟。用户 D4=A 允许调用方传入首学下限，
仅对 `kind == "new"` 取 `max(meta.estimated_minutes, min_new_minutes)`。
排序、预算扣减、`SelectedItem.estimated_minutes` 和总分钟均使用生效分钟。
`deepen`、`focused`、`retest` 保持元数据原分钟，不修改元数据对象或文件。

why_ready 明确指出无前置入门，或列出已验证的直接前置，并说明类别原因。
排序键固定为 `(-len(unlocked_targets), -frequency, estimated_minutes, graph_index)`，
graph_index 为 requirements 文件顺序，类别不参与排序。
按排序结果扫描，已选数量达到 max_items 时停止。
加入某项会超过预算时，将要求 ID 记入 skipped_over_budget 并继续扫描。
其余加入 items，累加 total_minutes。

## 单项练习规格

```python
practice_spec(graph: RequirementGraph, log: StepEvidenceLog, requirement_id: str, *,
              target_id: str | None = None, as_of: date | None = None) -> PracticeSpec
```

先检查 graph 类型与严格 date 的 as_of，再调用 `validate_records(log, graph)`。
requirement_id 必须为图内字符串 ID，target_id 若给出必须为图内目标字符串 ID，
错误路径分别为 requirement_id 和 target_id。
target_id 作为调用上下文保留，状态沿用 M82 的要求级证据。

通过 `requirement_status` 读取当前要求及其每条直接前置的状态。
verified_prerequisites 收集直接前置中的 verified ID，保持图边顺序。
unverified_edges 为其余直接前置边。
has_failure 为 `bool(req_status.failure_dates) or req_status.state == "needs_retest"`。
以下六种模式互斥，依次判断。

| 条件 | mode | focus |
|---|---|---|
| 当前状态 verified | verified | 当前要求 |
| 已失败且有前置，未验证前置为 0 | combination | 当前要求 |
| 已失败且有前置，未验证前置为 1 | single_point | 该未验证前置 |
| 已失败且有前置，未验证前置至少 2 | diagnostic_split | 当前要求 |
| 无前置且 needs_retest | retest | 当前要求 |
| 无前置且已失败 | single_point | 当前要求 |
| 其余未失败且未验证 | advance | 当前要求 |

仅 diagnostic_split 含 probes，逐条对应 unverified_edges 并保持边顺序。
探针携带对应前置的要求内容与状态，why 原样取显式边的 edge.why。
focus_* 字段取 focus 对应的图要求与状态。

PassGap 针对 focus 计算。verified 时 remaining_passes 为 0、needs_target_context 为 False。
否则 remaining_passes 为 `max(0, 2 - len(focus_status.qualifying_dates))`，
needs_target_context 为 `not focus_status.has_target_context`。
hints_allowed 固定 False，required_variant_relation 固定 structurally_distinct。
avoid_variant_ids 从已校验日志按出现顺序收集 focus 的变式 ID，应用 as_of 截止并去重，
包含失败或未计为过关的尝试。
avoid_dates 原样取 focus_status.qualifying_dates。

## 只读命令行

```text
ky train-select batch --subject <科目> --graph <文件> --evidence <文件>
                      [--target <id> ...] [--as-of YYYY-MM-DD]
                      [--meta <文件>] [--max-items N] [--budget-minutes M]
                      [--json] [--workspace <注册表>]
ky train-select spec --subject <科目> --graph <文件> --evidence <文件>
                     --requirement <id> [--target <id>] [--as-of YYYY-MM-DD]
                     [--json] [--workspace <注册表>]
```

按 M0 查找并加载工作区，经登记知识树与科目 tree_grammar 加载 M81 图，再加载 M82 证据。
batch 的 --target 支持多值与重复传入，顺序沿用 M82。
默认文本输出关键选择或诊断字段，--json 输出完整 dataclass，日期采用 ISO 格式。
成功返回 0。所有契约错误为 `ky.models.ContractError`，stderr 输出带字段路径的消息并返回 2。
argparse 错误返回 3，帮助返回 0。
--max-items 与 --budget-minutes 解析为整数，非正整数交给端口返回契约错误。

## 验收

合成缓存例子验证 diagnostic_split、single_point、combination 的区分，
并覆盖推进、复测、已验证、focus 证据缺口、排序类别、预算跳过、来源去重、
确定性与只读、错误路径、严格元数据、文本和 JSON CLI。

```powershell
py -3.12 -m unittest tests.contract.test_training_selection
```
