# M85 台阶与月调

## 边界与公开端口

`ky.stage_ladder` 导出下述全部 frozen dataclass 和加载、校验、推断、月调端口。
序列结果采用 tuple。跨模块使用 M0 `ky.workspace`、M81 `ky.requirement_graph`、
M82 `ky.step_evidence` 与知识树模块的公开接口。

台阶绑定科目和固定版本要求图，登记累计步骤及代表题解法。月调依据 M82 步骤证据。
M83 训练选择结果不能充当过关证据。`infer_step_prefix`、`revise_stage`、
`build_monthly_report` 为纯计算，结果确定，不修改输入，不读系统时钟。
文件读取发生在加载端口、多科装配和 CLI。所有端口只读。

## 文件格式

严格 UTF-8 YAML，拒绝重复键、缺键和未知键。以下均为完整合成示例，
科目、年份、学校、分数目标和台阶数量由调用者的数据决定。

### 台阶文件

```yaml
schema_version: 1
kind: stage_ladder
subject_id: example
graph_id: example-graph
graph_revision: 1
ladder_id: example-ladder
revision: 1
stages:
  - id: foundation
    label: 基础
    basis: foundational
    inference_note: null
    previous_stage_id: null
    required_steps:
      - requirement_id: r.base
        representative_questions:
          - target_id: t.example
            solution_id: main
  - id: extension
    label: 扩展
    basis: inferred
    inference_note: 根据调用者提供的贡献顺序推断
    previous_stage_id: foundation
    required_steps:
      - requirement_id: r.base
        representative_questions:
          - target_id: t.example
            solution_id: main
      - requirement_id: r.next
        representative_questions:
          - target_id: t.example
            solution_id: main
```

每层映射恰含示例字段。schema_version 为严格整数 1，kind 为 stage_ladder。
graph_revision 为至少 1 的严格整数且匹配图版本。subject_id、graph_id 必须匹配图。
revision 为至少 1 的严格整数。严格整数拒绝 bool。所有 ID 和 label 均为非空白文本。

stages、required_steps、representative_questions 均为非空列表。
台阶 ID 唯一，每级 requirement_id 唯一，每步骤的代表题对唯一。
首级 previous_stage_id 为 null，其余级指向紧邻的上一级。
每级包含上一级全部显式步骤，顺序沿用文件顺序。
basis 只接受 foundational 或 inferred。前者 inference_note 必须为 null，
后者必须有非空白说明。步骤必须存在于图中，代表题必须是图内的目标与解法，
且 M81 trace 对应解法的 to_learn 包含该步骤。隐含传递前置仍参与月调阻塞判定。

### 多科月调清单

```yaml
schema_version: 1
kind: stage_month
as_of: "2026-12-02"
subjects:
  - subject_id: example
    graph: example-graph.yaml
    ladder: example-ladder.yaml
    evidence: example-evidence.yaml
    current_stage_id: foundation
    veto_reason: null
  - subject_id: another
    graph: another-graph.yaml
    ladder: another-ladder.yaml
    evidence: another-evidence.yaml
    current_stage_id: start
    veto_reason: 希望保留当前级继续练习
```

顶层及科目项恰含示例字段。schema_version 为严格整数 1，kind 为 stage_month。
as_of 为严格 YYYY-MM-DD 字符串且日期有效。subjects 为非空列表，subject_id 唯一。
subject_id、current_stage_id 和三个文件路径为非空白文本。
veto_reason 为 null 或非空白文本。
load_month_manifest 将相对路径拼接到清单所在目录，绝对路径原样保留。
validate_month_manifest 在 base_dir 为 None 时保留相对路径。
清单校验只装配路径，文件内容由各科加载时检查。

## 数据记录

以下字段顺序即构造顺序，未标默认值的字段均必需。date 来自 datetime，Path 来自 pathlib。

```python
@dataclass(frozen=True)
class RepresentativeQuestion:
    target_id: str
    solution_id: str

@dataclass(frozen=True)
class StageStep:
    requirement_id: str
    representative_questions: tuple[RepresentativeQuestion, ...]

@dataclass(frozen=True)
class StageDefinition:
    id: str
    label: str
    basis: str
    inference_note: str | None
    previous_stage_id: str | None
    required_steps: tuple[StageStep, ...]

@dataclass(frozen=True)
class StageLadder:
    schema_version: int
    kind: str
    subject_id: str
    graph_id: str
    graph_revision: int
    ladder_id: str
    revision: int
    stages: tuple[StageDefinition, ...]

@dataclass(frozen=True)
class VetoRequest:
    reason: str

@dataclass(frozen=True)
class SubjectRevisionInput:
    subject_id: str
    ladder_path: Path
    graph_path: Path
    evidence_path: Path
    current_stage_id: str
    veto: VetoRequest | None = None

@dataclass(frozen=True)
class MonthManifest:
    schema_version: int
    kind: str
    as_of: date
    subjects: tuple[SubjectRevisionInput, ...]

@dataclass(frozen=True)
class ScoreTarget:
    label: str
    target_score: float
    maximum_score: float | None = None

@dataclass(frozen=True)
class OrderedStepCandidate:
    requirement_id: str
    contribution: float

@dataclass(frozen=True)
class InferenceResult:
    label: str
    basis: str
    target_score: float
    maximum_score: float | None
    accumulated: float
    target_reached: bool
    selected_requirement_ids: tuple[str, ...]

@dataclass(frozen=True)
class StepAssessment:
    requirement_id: str
    state: str
    measured: bool
    passed: bool
    has_target_context: bool
    qualifying_dates: tuple[date, ...]
    failure_dates: tuple[date, ...]
    persistent_failure: bool
    representative_questions: tuple[RepresentativeQuestion, ...]

@dataclass(frozen=True)
class StageRevision:
    subject_id: str
    ladder_id: str
    ladder_revision: int
    graph_id: str
    graph_revision: int
    as_of: date
    old_stage_id: str
    recommended_decision: str
    recommended_stage_id: str
    final_decision: str
    final_stage_id: str
    next_stage_id: str | None
    at_top: bool
    assessments: tuple[StepAssessment, ...]
    blocking_prerequisites: tuple[StepAssessment, ...]
    unmeasured_requirement_ids: tuple[str, ...]
    missing_requirement_ids: tuple[str, ...]
    remediation_requirement_ids: tuple[str, ...]
    veto: VetoRequest | None
    stage_basis: str
    stage_inference_note: str | None

@dataclass(frozen=True)
class MonthlyReport:
    subject_id: str
    as_of: date
    old_stage_id: str
    recommended_stage_id: str
    final_stage_id: str
    recommended_decision: str
    final_decision: str
    at_top: bool
    basis: str
    inference_note: str | None
    capable_count: int
    required_count: int
    capable_requirement_ids: tuple[str, ...]
    missing_requirement_ids: tuple[str, ...]
    blocking_prerequisite_ids: tuple[str, ...]
    unmeasured_requirement_ids: tuple[str, ...]
    remediation_requirement_ids: tuple[str, ...]
    veto_reason: str | None
    rationale: tuple[str, ...]

@dataclass(frozen=True)
class SubjectRevisionResult:
    subject_id: str
    status: str
    report: MonthlyReport | None
    error_path: str | None
    error_message: str | None

@dataclass(frozen=True)
class MonthRevision:
    as_of: date
    subjects: tuple[SubjectRevisionResult, ...]
```

## 加载与校验

```python
validate_ladder(raw: object, *, graph: RequirementGraph,
                source: str = "<stage_ladder>") -> StageLadder
validate_ladder_records(ladder: StageLadder, graph: RequirementGraph) -> StageLadder
load_ladder(path: Path, *, graph: RequirementGraph) -> StageLadder
validate_month_manifest(raw: object, *, base_dir: Path | None = None,
                        source: str = "<stage_month>") -> MonthManifest
load_month_manifest(path: Path) -> MonthManifest
load_subject_tree(workspace: Workspace, subject: str) -> LearnableTree
```

validate_ladder_records 检查记录类型及 tuple 序列后按同一 YAML 语义重新校验，
返回规范化副本。graph 必须为 RequirementGraph。source 为非空白文本，
base_dir 为 Path 或 None，加载端口的 path 为 Path。
两个文件加载端口使用 ky.models.load_yaml_text。
load_subject_tree 通过工作区 require 读取登记知识树，使用科目 tree_grammar 构造 LearnableTree。

所有错误使用 ky.models.ContractError，path 指向参数、字段或文件。

| 条件 | path |
|---|---|
| 非法 graph、path、source、base_dir 参数 | 对应参数名 |
| 顶层非映射 | source |
| 文件缺失、编码错误、YAML 语法、重复键或解析器 ValueError | 文件 POSIX 路径 |
| 缺键、未知键、身份或版本错误 | 字段名，如 graph_revision |
| 非法步骤、代表题 | stages[i].required_steps[j].representative_questions[k] 等 |
| 非累计步骤 | stages[i].required_steps |
| 非法清单项或日期 | subjects[i].subject_id、subjects[i].graph、as_of 等 |
| 知识树未登记、科目档案缺失、树装配 ValueError | reference.knowledge_trees.&lt;subject&gt; |
| tree_grammar 为 None | subjects.&lt;subject&gt;.tree_grammar |

load_subject_tree 对非法 workspace 和 subject 参数报对应参数名。
M0 require 产生的 ContractError 保留其路径。

## 台阶推断

```python
infer_step_prefix(candidates: Sequence[OrderedStepCandidate],
                  target: ScoreTarget) -> InferenceResult
```

target 必须为 ScoreTarget，label 为非空白文本。分值与贡献接受 int 或 float，
必须有限且大于 0，拒绝 bool。maximum_score 为 None 或不小于 target_score 的有效分值。
candidates 为非文本 Sequence。先校验全部候选均为 OrderedStepCandidate，且
requirement_id 非空白并在全列表唯一，贡献为有限正数。全部校验通过后，按输入顺序
累加并在首次达到 target_score 时停止选择。候选可为空或不足，target_reached 据累计值给出。
输出 basis 为 inferred，数值规范化为 float。
错误路径为 target、target.label、target.target_score、target.maximum_score、
candidates、candidates[i]、candidates[i].requirement_id 或 candidates[i].contribution。

## 单科月调

```python
revise_stage(ladder: StageLadder, graph: RequirementGraph, log: StepEvidenceLog,
             current_stage_id: str, *, as_of: date,
             veto: VetoRequest | None = None) -> StageRevision
build_monthly_report(revision: StageRevision) -> MonthlyReport
```

as_of 必须为严格 date，拒绝 datetime。veto 为 None 或 reason 非空白的 VetoRequest。
ladder、log 经 M85、M82 记录校验，current_stage_id 必须存在于台阶中。
非法参数报 graph、as_of、veto、ladder、current_stage_id 或下游字段路径。
build_monthly_report 对非法记录类型报 revision。

评估范围为当前级显式 required_steps 及其全部传递前置。
显式项保持台阶顺序，隐含前置按图 requirements 顺序列出，排除显式项。
每项通过 M82 requirement_status 按 as_of 当日及以前的日志重放。

- measured 表示截止日内 total_attempts 大于 0。
- passed 仅在 state 为 verified 时为真。
- qualifying_dates、failure_dates、has_target_context 采用 M82 状态。
- persistent_failure 在 state 为 in_progress 或 needs_retest，且 failure_dates
  至少有两个不同日期时为真。重新 verified 后该项不再要求补枝。
- M82 过关要求跨日、不同变式且至少一次完整目标题情境中的有效作答。
  错误或卡住重置过关窗口，随后满足条件可恢复 verified。

依次匹配以下规则。

1. 任一显式步骤或隐含前置 persistent_failure 为真，推荐 remediate，保持当前级。
2. 显式项全部 passed 且隐含前置全部 passed，推荐 advance。有下一级时只升一级，
   recommended_stage_id 和 next_stage_id 为下一级。已为末级时推荐级保持当前级，
   next_stage_id 为 None，at_top 为 True。
3. 其余推荐 hold，保持当前级。末级全部过关条件之外 at_top 为 False。

missing_requirement_ids 仅列显式未过关项，blocking_prerequisites 仅列隐含未过关项。
unmeasured_requirement_ids 与 remediation_requirement_ids 覆盖显式和隐含项，
按先显式、后隐含顺序排列。隐含项的 representative_questions 为空 tuple。

veto 存在时保留推荐、next_stage_id 和 at_top，final_decision 为 veto，
final_stage_id 保持当前级。无 veto 时最终决定等于系统推荐。
MonthlyReport 的 capable_count 和 required_count 仅统计显式步骤，
分别为 passed 数和显式项总数，capable_requirement_ids 保持显式顺序。
basis、inference_note 来自当前级，veto_reason 来自 veto.reason。
rationale 依次汇总本级 capable/required、缺失项、隐含前置阻塞、未测范围、补枝要求，
按条件追加已到顶、inferred 推断依据和用户否决理由。

## 多科隔离

```python
revise_subjects(subjects: Sequence[SubjectRevisionInput], *, as_of: date,
                workspace: Workspace | Path | None = None) -> MonthRevision
```

先检查 subjects 为非文本 Sequence、as_of 为严格 date、workspace 为 Workspace、Path
或 None。加载前检查全部 SubjectRevisionInput 的字段。subject_id、current_stage_id
为非空白字符串，subject_id 唯一，ladder_path、graph_path、evidence_path 为 Path，
veto 为 None 或 reason 非空白的 VetoRequest。
错误路径为 subjects、as_of、workspace、subjects[i] 或 subjects[i].&lt;field&gt;，
veto 内部错误统一报 subjects[i].veto。输入装配错误使整个调用失败。

Workspace 对象直接复用，Path 或 None 交给 M0 load_workspace，工作区加载错误属于整批错误。
各科独立加载登记知识树、M81 图、M85 台阶和 M82 日志并计算月报。
每科的 ContractError、OSError、ValueError 收为 status 为 error 的记录，继续其余科目，
顺序与输入一致。缺档案、缺 tree_grammar、文件缺失或损坏均为该科错误。
成功项 status 为 ok，report 为完整 MonthlyReport，两个 error 字段为 None。
失败项 report 为 None。ContractError 保留 path 与 message，其余错误的 error_path
为 None，error_message 为 str(exc)。

## 只读命令行

```text
ky stage-ladder check --subject <科目> --graph <文件> --ladder <文件>
                      [--workspace <注册表>]
ky stage-ladder revise --subject <科目> --graph <文件> --ladder <文件>
                       --evidence <文件> --current-stage <id> --as-of YYYY-MM-DD
                       [--veto-reason <理由>] [--json] [--workspace <注册表>]
ky stage-ladder month --manifest <文件> [--json] [--workspace <注册表>]
```

入口为 ky.stage_ladder.cli.stage_ladder_main(argv: list[str] | None = None) -> int，
由主 CLI 分派，按 M0 查找和加载工作区。
check 文本输出 ladder ID、revision 和台阶数。
revise 文本输出新旧级、推荐与最终决定、capable N/M、缺失项、阻塞前置、未测项、
补枝项、at_top、basis、可选推断说明和否决理由及全部 rationale 行。
month 按清单顺序输出各科月报或错误。

revise 的 --json 输出完整 asdict(MonthlyReport)，month 的 --json 输出完整
asdict(MonthRevision)，其中各科 report 与单科 JSON 字段形状一致。
日期为 ISO 字符串，tuple 为数组，None 为 null。check 仅提供文本输出。
成功返回 0。契约错误向 stderr 输出带路径消息并返回 2。
month 含科目错误时完整输出全部结果并返回 2，科目错误随结果输出到 stdout。
argparse 用法错误返回 3，帮助返回 0。

## 验收

临时目录与合成数据覆盖严格 YAML、字段路径、相对路径、多科文件与登记错误隔离、
CLI 文本与 JSON、0/2/3 退出码、日期截断、失败恢复、隐含前置与显式 N/M、
完整 rationale、确定性及输入不可变。

```powershell
py -3.12 -m unittest tests.contract.test_stage_ladder
```
