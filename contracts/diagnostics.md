# 端口规格：M35 通用接入诊断与阶段规划

状态：已实现，按本规格验收。模块编号 M35。实现目录 `ky/diagnostics/`，AI 指引 `prompts/diagnostics.md`，契约测试 `tests/contract/test_diagnostics_port.py`。

## 1. 职责与边界

M35 为新接入的考研用户建立本地诊断会话：把用户声明的考试任务、目标日期、阶段可用时间和自学原话与当前工作区注册的科目、年份、知识树、真题来源配对；经 AI 输入包生成和验证诊断卷、收集原文作答、接收 AI 评分与诊断，再向路线规划者提供阶段规划依据。

M35 不调用外部付费 API，不自行运行模型，不把题目或答案推入复习队列，不写 FSRS、掌握度、完成事件或复习史。AI 只写 `staging/`；提交接口验证其产物并更新本地诊断状态。路线草案由现有路线提案机制应用，用户需显式运行 `ky route submit --from-staging FILE`。

本模块不安排日常测试、不自动提醒、不把没有记录的日期视为未学习。公开默认常量 `DEFAULT_INITIAL_QUESTION_COUNT = 20`、`DEFAULT_MONTHLY_QUESTION_COUNT = 10`；会话可显式覆盖题量，均为跨配置科目的总数，不按科目重复配额。初始诊断只表达本次作答证据；月测仅可在新会话中按用户请求或约月周期启动。

## 2. 工作区与输入约定

读输入使用已加载的 `Workspace` 和既有公开端口。个人会话数据位于 `Workspace.diagnostics` 对应的注册路径；写入使用 `workspace.write_target("state.diagnostics")`。阶段诊断存储未登记时读作空状态；任何需持久化的写操作因未登记失败，抛 `ContractError`，不得自行创建个人目录或回退仓库路径。暂存输出位于 `workspace.write_target("staging")`。

工作区配置决定当前任务科目（`settings.exam_config` 中 active subjects）、考试年份、目标日期、知识树及真题索引。M35 不内置任何用户、学校、科目 ID、年份或知识树。显式选择只能是当前考试配置中的 active 科目；registry-only 或 inactive 科目不自动纳入。建立诊断输入时按用户选择与已登记配置解析可用范围；必须存在可用知识树及可核验的关联真题来源。某科目资料缺失时，接口返回明确的资料缺口，不生成伪造题目，也不把不相关题目冒充真题改编。

`create_session` 的初始资料包含：

- `kind`：`initial` 或 `monthly`；`created_on` 是调用者提供的创建日期；`question_count` 可选，缺省分别采用对应公开默认常量。
- `exam_task`：自然语言考试任务/目标，可保留原文。
- `target_date`：目标考试日期。
- `phase_start`、`phase_end` 与 `available_minutes`：首阶段或本阶段可用时间边界和总预算；日期合法且阶段预算为非负整数。
- `self_study_text`：用户原始自学进度、困难和偏好，原文保存；不要求填固定问卷。
- `subjects`：当前考试配置 `active_subjects` 内的科目选择；省略表示使用全部 active 科目，未知、inactive 或仅在 registry 登记的科目拒绝。
- `previous_session_id`：月测可选关联此前已完成诊断；初始会话禁止关联。

系统生成唯一 `session_id`。不允许用户输入内容覆盖现有会话。

## 3. 公开 API

公开函数位于 `ky.diagnostics.port`；所有公开函数均先校验参数与当前状态，再进行读写。路径、形状、注册或状态违约统一抛 `ContractError`，错误含相关会话 ID 或文件路径。

```python
create_session(workspace, *, kind, exam_task, target_date, phase_start,
                phase_end, available_minutes, self_study_text,
                subjects=None, question_count=None, created_on,
                previous_session_id=None) -> Session
build_diagnostic_input(workspace, session_id, *, as_of) -> InputPackage
submit_paper(workspace, session_id, staged_path) -> Session
record_answers(workspace, session_id, answers, *, recorded_on) -> Session
submit_result(workspace, session_id, staged_path, *, revision) -> Session
submit_stage_plan(workspace, session_id, staged_path, *, confirmed,
                  expected_plan=None) -> ActiveStagePlan
active_stage_plan(workspace, *, as_of) -> ActiveStagePlan | None
diagnostic_context(workspace, session_id=None, *, as_of) -> PlanningContext | None
```

所有公开函数在读文件或写入之前校验类型、日期、revision 和路径参数。`created_on`、`recorded_on`、`as_of` 为调用者提供的日期；纯构造逻辑不自行读取系统日期。日期按 ISO `YYYY-MM-DD` 解析，拒绝 datetime、布尔及无效日历值。`answers` 为 `{question_id: 原文字符串}`；空字符串表示未作答，文本逐字符保存，不裁剪、不改写、不推断正确性。键须为当前有效试卷中的题号，未知题号拒绝。

`Session` 返回稳定公开字段：`session_id`、`kind`、`question_count`、`status`、`created_on`、`target_date`、`phase_start`、`phase_end`、`available_minutes`、`subjects`、`previous_session_id`（可空）、`input_path`（可空）、`paper_path`（可空）、`result_path`（可空）。不暴露可变内部对象。

`create_session` 未指定 `subjects` 时，按考试配置的活跃科目选科，但跳过 `textbook_only`；
筛完为空时抛 `ContractError`（`subjects`）。显式点名 `textbook_only` 时抛 `ContractError`
（`subjects.<id>`）；这类科目可用教材自测，不走本诊断端口。

状态单向推进：`created → input_ready → paper_ready → answers_ready → result_ready`。只有 `monthly` 可关联先前 `result_ready` 会话。纸卷和答案只提交一次；评分结果以显式 revision 版本追加，旧版本保留。重复提交同 revision 的完全相同内容可幂等重试，内容不一致则拒绝，不静默覆盖。写入诊断状态使用原子替换；每次转换验证前态、暂存产物和目标数据后再落盘。

## 4. 输入包与 AI 暂存产物

`build_diagnostic_input` 在 `created` 或重建输入用的 `input_ready` 状态运行，生成规范 JSON 到
`write_target("staging")/inputs/diagnostics--<session_id>--<input_hash[:12]>.json`，返回完整路径与 64 位 SHA-256。规范化字节规则与 M19 一致：UTF-8、Unicode 不转义、键排序、紧凑分隔符、无末尾换行；包不自含 `input_hash`。

输入包包含 `schema_version: 1`、`kind: diagnostic_input`、`session_id`、`as_of`、`diagnostic_kind`、`question_count`、初始任务/阶段时间预算/用户自学原文、配置科目及 `subject_features`、有效知识树中可诊断节点的 ID/标题/层级、逐知识点关联真题候选的题号/年份/定位/知识点映射，以及月测时已核验的先前诊断摘要。可用时纳入 M34 `learning_context` 的结构化记录上下文；M35 只消费 M34 的公开输出映射，不反向导入 M35，M34 不可用时仍完整保留 `self_study_text`。候选题通过 M24 的公开来源加载/筛选端口装配。包不得含真题题干全文或答案、个人路径、无关学习记录。每个来源至少保留可回溯的资源 ID、真题题号、年份、页码/定位和关联知识点。

所选科目有非 `full_exam` 时，输入包用 `subject_question_sources` 列出所有所选科目的题源；
全为 `full_exam` 时省略该字段。`partial_recall` 没登记索引就没有候选，所选科目全无候选仍报资料缺口。

输入资料不足时，返回明确资料缺口且不产生可出题输入包。诊断覆盖策略不预先为每科分配题数；AI 在声明范围内选择总计固定题数，并需在产物中列明知识点抽样依据。系统通过 M24 的公开 `load_check_question_sources` 与 `candidate_check_questions_loaded` 端口一次装载所选科目的索引和权重，再按有效知识树与来源定位组装候选；M35 不反向依赖 M31 私有读取实现。模型必须根据候选定位实际读取登记真题来源，再做改编；不得只凭真题 ID 编造题目或答案。关联候选不足以支撑全部题目时，不得用无来源的合成题凑数，须返回“无法组成足量来源题”并要求补资料或缩小科目/范围。

AI 按 `prompts/diagnostics.md` 写试卷到
`write_target("staging")/diagnostics/<session_id>/paper.yaml`。映射字段严格为：

```yaml
schema_version: 1
kind: diagnostic_paper
session_id: dgn-...
input_hash: <64 位小写十六进制>
questions:
  - question_id: q01
    subject_id: <配置科目 ID>
    knowledge_point_ids: [<有效树节点 ID>]
    source_question_id: <已登记真题 ID>
    source_location: {exam_year: <年份>, page: <页码>, locator: <原登记定位>}
    stem: <AI 改编题题干>
    answer: <标准答案>
    explanation: <解法>
    rubric: <可核验评分点>
    difficulty: basic | intermediate | advanced
```

题目总数必须等于会话固定题量，question_id 在卷内唯一；每题恰有一个已登记来源真题和至少一个本会话有效知识点。真题 ID/年份/页码/知识点须可在本次输入包及对应登记索引中核验。M35 校验题目未遗漏来源与答案，不声明题干改编质量已人工认证；由 prompt 约束改编而非照抄。`submit_paper` 只接受 staging 下真实文件，校验路径在解析后的 `staging/diagnostics/<session_id>/` 内、输入哈希与会话匹配、题量/引用有效后保存并转为 `paper_ready`。不可信暂存答案仍视为 AI 声明，不作为官方答案。

## 5. 作答与评分结果

`record_answers` 只接受 `paper_ready` 状态，保存用户逐题原文字符串及记录日期，随后进入 `answers_ready`。未提供的题视为未作答；未作答不等于错误。答案以题号关联试卷，不进行语言规范化、摘要代替或 AI 重述。

AI 依 prompt 对照已保存试卷、标准答案、评分点和作答原文，写结果至
`staging/diagnostics/<session_id>/result.yaml`：

```yaml
schema_version: 1
kind: diagnostic_result
session_id: dgn-...
result_revision: 1
paper_ref: <本会话已提交试卷标识>
graded_on: YYYY-MM-DD
items:
  - question_id: q01
    status: graded
    score: <非负数>
    max_score: <正数>
    rationale: <graded 必填，简短评分依据须引用答案证据>
  - question_id: q02
    status: unanswered
    score: null
    max_score: null
  - question_id: q03
    status: excluded
    score: null
    max_score: null
    excluded_reason: <仅 status=excluded 时必填>
    exclusion_evidence: <仅 status=excluded 时必填>
knowledge_findings:
  - knowledge_point_id: <本次输入有效节点 ID>
    assessment: demonstrated | needs_review | needs_foundation | untested | insufficient_evidence
    evidence_question_ids: [q01]
    rationale: <AI 推断及其题目证据；不得由程序按分数推断>
```

所有试卷题目必须恰有一条结果；不可添加未知题。`graded` 必须对应非空原文作答且有分数、评分依据；`unanswered` 与 `excluded` 的 score/max_score 均必须是 null；`unanswered` 必须没有已记录答案；`excluded` 因坏题、来源/答案错误或超出登记范围而排除，不计答对/错、不计能力短板，须带原因及证据。只有 `graded` 要求 `0 <= score <= max_score` 且 `max_score > 0`。每个 knowledge finding 是 AI 提交的明确推断，代码只校验知识点/证据题号属于有效试卷，不按分数自行分类；`demonstrated`、`needs_review`、`needs_foundation` 至少引用一题 `graded`。仅由 `unanswered` / `excluded` 支撑的发现只能是 `untested` 或 `insufficient_evidence`；`untested` 不带证据题号，其他分类必须带至少一题证据。首次 `submit_result` 接受 `answers_ready`，评分修订接受 `result_ready`；显式要求 `revision` 为下一个连续正整数，或为已存在且内容相同的 revision 以便幂等重试。结果保存为独立版本并保留旧版；同 revision 不同内容拒绝。校验结果与本会话试卷、答案及题目 ID 一一对应后转为 `result_ready`。缺评分、错会话、重复/未知题或结果引用另一张卷均拒绝。

诊断结果必须提供 `knowledge_findings`，列明 AI 对知识点的判断、推断依据与题号证据；程序不从题分自行推断分类。完全未测到的范围应标 `untested`，证据不充分可标 `insufficient_evidence`。未学内容、未作答和疲劳/时间限制作为不同信息保存，不等同能力错误。单次测验不得推导记忆稳定度、FSRS 参数或“已巩固”。

## 6. 阶段规划上下文与应用

`diagnostic_context(workspace, session_id, *, as_of)` 返回指定结果的 `PlanningContext`；`session_id=None` 时按 `(created_on, session_id)` 降序稳定选择最新 `result_ready` 会话，无已完成诊断则返回 `None`。上下文顶层含 `session_id`、未改写的 `self_study_text`、`diagnostic_response`、目标日期、阶段日期与预算、配置科目/年份及 `subject_features`、经核验的知识点诊断与证据题号、未覆盖范围、学习困难/疲劳/偏好、历史诊断摘要、活动阶段方案和待补资料列表。M34 学习记录由其公开接口读取（如已启用）。结果区分事实、用户声明与 AI 推断；不把建议包装成既有进度事实。AI 必须说明用户原话如何影响规划，建议需分类为针对性补练、负担调整、保持当前安排或范围不明需澄清；不得因自然语言非结构化而丢弃原话。

AI 据该上下文和 M19 路线输入包、`prompts/route_planning.md` 生成现有格式 `route_proposal` 到 `staging/routes/`，并在 `staging/diagnostics/<session_id>/stage_plan.yaml` 写阶段草案。草案应有整体路线、首阶段知识内容、各科建议学习数量、阶段复核建议与约一个月后的检查日期。学习数量每项同时列 `quantity`、`unit` 和 `estimated_minutes`，同一阶段预计分钟之和不超过该会话 `available_minutes`。英语词汇数量仅在科目配置 `features` 含 `vocabulary` 且资料允许时提供，单位为 `new_words`。日期/预算不得超出目标考试日期和可用时间。非空 `self_study_text` 必须有 `diagnostic_response: {session_id, decision, reason, evidence_quote}`；decision 为 `adjust|retain|clarify`，引用须为原始原文的连续片段。自学原文为空时回应可以为 null。未覆盖范围明确标注，不因未测到而降级。

`stage_plan.yaml` 严格形状如下，未知键拒绝：

```yaml
schema_version: 1
kind: diagnostic_stage_plan
session_id: dgn-...
result_revision: 1
effective_from: YYYY-MM-DD
next_diagnostic_on: YYYY-MM-DD
available_minutes: 1200
diagnostic_response:
  session_id: dgn-...
  decision: adjust | retain | clarify
  reason: <原话如何改变或维持安排>
  evidence_quote: <self_study_text 连续原文>
overall_route: <路线简述>
phases:
  - index: 0
    start: YYYY-MM-DD
    end_exclusive: YYYY-MM-DD
    content:
      - subject_id: <配置科目>
        knowledge_point_ids: [<有效节点 ID>]
        activity: <阶段学习内容>
        quantity: 6
        unit: lessons | exercises | pages | new_words | minutes
        estimated_minutes: 300
    review_minutes: {<配置科目>: 30}
```

所有阶段区间连续、非空且位于本会话 `phase_start`/`phase_end` 内；`effective_from` 等于首阶段开始日期。每项数量为正整数且单位非空，分钟预算为非负整数。各阶段 `estimated_minutes` 与每日 `review_minutes` 乘以阶段天数的总和不超过会话可用分钟总额。`new_words` 只允许用于 `features` 含 `vocabulary` 的科目。下一次诊断日期须晚于当前会话创建日且不晚于目标考试日，建议约一个月后；代码只校验日期边界，不要求固定 30 天。知识点覆盖、数量、阶段安排和自学原话响应是 AI 提案，代码不猜测分类。

`submit_stage_plan(workspace, session_id, staged_path, *, confirmed, expected_plan=None)` 只接受 `result_ready` 会话和对应 staging 草案；校验 schema、revision、来源会话、预算、日期、科目与知识点。阶段右开区间必须完整落在 session `phase_start`/`phase_end` 内；每日复习分钟按阶段天数计入预算。阶段知识点可来自已核验知识树，不限于本次测到的点。必须显式传入 `confirmed=True` 才能保存并设为活动方案；False 不改变状态。网页确认须传入预览时保存的 `expected_plan` 映射；单次读取方案、完成验证后比较整个映射（含评分 revision），有变化则契约错误且不写入；比较成功后应用同一对象，不再次读暂存文件。CLI 省略该参数沿原显式确认行为。保存后保留活动方案历史。`active_stage_plan(workspace, as_of)` 只返回日期命中某阶段的最近已确认方案及 `current_phase`，否则为 `None`。诊断上下文可读取此活动方案，供后续规划参考。

路线提案按既有 `contracts/route_plan.md` 与 `contracts/planner_port.md` 验证并经用户显式调用 `ky route submit --from-staging FILE` 应用。`stage_plan.yaml` 经 `submit_stage_plan(..., confirmed=True)` 作为本地活动阶段数量方案保存，不改变 RoutePlan 的严格字段格式；M35 不直接修改 RoutePlan、队列、设置或今日计划。规划建议在提交前均为草案。没有 `features: vocabulary` 的科目不得生成词汇数量；新词数量不能视为已接触或记住。

阶段方案幂等只复用最新已发布 revision 的相同内容，供重复确认或方案已写入但索引失败后的重试使用。重新确认较早的内容（A→B→A）发布新 revision，不复用历史 A，以确保最后确认真正生效；各已发布版本保持不变。

## 7. 持久化与恢复

每个会话保存为 `state.diagnostics/session--<session_id>.yaml`。记录 schema 版本、初始资料原文、当前状态、所提交输入/试卷/答案/结果的相对路径及摘要字段。路径均相对个人诊断根目录或 staging 根目录，禁止存储绝对用户目录。状态转换验证完整已落盘数据后发生；若进程在写入中断，重读仍为前一有效状态或新完整状态，不接受半份会话。`diagnostic_context` 从已保存结果重建，不需要重新评分。

如果 AI 评分错误，可在用户修正/复核后重新评分：同一会话保留原结果版本，新增更高 `result_revision` 并显式指定当前 revision；错误的旧结果不被静默覆盖。修订提交须仍与同一试卷和答案匹配。可恢复流程为重新读取会话状态、试卷和原文作答后再次调用 `submit_result`；其他状态不允许跳转。

## 8. 错误与验收

缺失注册表读空仅适用于只读枚举/查询；创建、输入包写入或状态变更缺 `state.diagnostics` 时抛契约错误。已登记但无效的路径、配置、知识树或真题索引 fail-closed。暂存路径越界、伪造引用、输入过期、阶段顺序错误、写入冲突、无效题量和结果错配都抛 `ContractError`，不得产生部分可见结果。

契约测试 `tests/contract/test_diagnostics_port.py` 覆盖：默认首次 20 题/月测 10 题总量及显式覆盖；来源校验与拒绝无依据的题；用户答案原文保真；结果严格对应已提交试卷；坏题排除不计能力失败；没测到与能力边界；阶段学习数量/新词建议受阶段预算与目标约束；重新评分/读取恢复；科目与年份通用；staging 真实写入路径及越界拒绝。只使用合成工作区和已登记公共 fixture，不写死个人学校/年份/科目。

## 9. CLI

入口 `ky.diagnostics.cli.diagnostic_main(argv) -> int` 负责参数解析和公开端口装配；根代理在 `ky/__main__.py` 注册 `diagnostic` 子命令。支持：

- `diagnostic start --kind initial|monthly --exam-task TEXT --target-date D --phase-start D --phase-end D --available-minutes N --self-study TEXT --created-on D [--subject ID ...] [--question-count N] [--previous-session ID]`
- `diagnostic input --session ID --as-of D`
- `diagnostic submit-paper --session ID --from-staging FILE`
- `diagnostic answer --session ID --from-file FILE --recorded-on D`（UTF-8 JSON 映射题号到原文答案，逐字符保真）
- `diagnostic submit-result --session ID --revision N --from-staging FILE`
- `diagnostic submit-stage-plan --session ID --confirmed --from-staging FILE`
- `diagnostic active-stage-plan --as-of D`
- `diagnostic status --session ID`
- `diagnostic context [--session ID] --as-of D`（无 session ID 时取最新完成诊断，并合并活动阶段方案）

`--question-count` 覆盖单次会话总题量，不按科目复制配额。CLI 不调用模型、不提交路线。缺参/未知命令退出 3，契约或存储错误退出 2，成功退出 0。输出显示会话 ID、当前状态和相关路径；支持 JSON 供 AI 调用者读取。

## 10. 本机网页只读展示（第三版，2026-10-11）

公开导出于 `ky.diagnostics` 与 `ky.diagnostics.port`：

```python
list_sessions(workspace, *, as_of) -> tuple[Mapping, ...]
session_view(workspace, session_id, *, as_of) -> Mapping
stage_plan_preview(workspace, session_id) -> Mapping | None
```

日期/Workspace/会话 ID 使用现行参数校验。全部接口不写文件、不创建目录、输入或会话。
未登记存储或目录未创建时列表返回 `()`；明确请求不存在、未登记或创建日在 as_of 之后
的会话为带路径 ContractError。已登记坏来源不能当作空列表。

列表按 `(created_on, session_id)` 降序，每项为 §3 Session 字段，加 `exam_task`、
`self_study_text`、`current_result_revision`（可空）。session_view 顶层固定字段为
`session`（同列表项）、`questions`（卷内顺序的题目列表）、`answers`（题号到原文字符串
映射）、`result`（可空当前评分）、`stage_plan`（可空已验证暂存方案）、`stage_plan_confirmed`
（布尔：此暂存方案是否与该会话最新确认的活动索引版本相同）。只落方案但索引失败不算已确认。
比较该会话最高确认 revision 时仅移除存储的 stage_plan_revision；未来阶段也可显示已确认，生效日期
仍由活动阶段端口判断。相同评分的暂存方案改变内容后，此标志为 False。
未评分时 questions 移除 answer/explanation/rubric；只有 result_ready 且 graded_on
不晚于 as_of 时返回这些字段。未作答 answers 为 `{}`，未提交卷 questions 为 `[]`。
同一次会话展示中 session/result 只加载一次并用于方案校验，不另调用读取端口重读。

stage_plan_preview 使用固定 `staging/diagnostics/<session_id>/stage_plan.yaml`，仅
result_ready 时读取；无文件或尚未评分返回 None，有文件但无效抛契约错误。结果为 §6
验证后的完整方案映射，可作为确认令牌保存的 expected_plan。仅预览不等于已确认；
用户点确认时重新单读比较并应用同对象。过时评分或已改方案不得静默应用。
