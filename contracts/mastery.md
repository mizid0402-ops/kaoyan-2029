# M30 掌握度（路线图 ⑤b：能力画像与目标差距的数据端口）

> 决议来源：用户 2026-10-01（§7）。**第二版（同日晚）**：A 真题门槛（§2）、B 按路线阶段目标算应到（§5）。状态：sol 259 初检 FAIL（M1 权重启用、M2 目标差距边界、M3 遗忘次数输出）→ 本版已改；
> 同日用户改选"接 FSRS 并由它接管复习时间"（`contracts/review_progress.md`"FSRS 算法"），档位改按 FSRS 稳定度（§2）。
> 需求依据：`review/requirements.md` §8.3、§8.4。展示由 M17 负责（`contracts/charts.md` §8）。
> 2026-12-04 修订：新核心掌握度分栏（§6a），`full_exam` 的缺省输出不变。

## 1. 职责与边界

- **只读、纯推导**：输入已加载的复习队列项、各科知识点序列与树语法、可选 408 考频权重、日期与起止日；输出普通映射。不读文件、不写任何状态。
- **自评零特权**（`交接文档.md` §4.1 硬不变量③）：档位只由复习调度状态推导，**不读** `last_self_rating`。
  依据：FSRS 稳定度只在有锚点核对时由 FSRS 更新，未核对的完成不碰它；阶梯模式的间隔只在有锚点核对（correct / partial）时推进变长，
  未核对的完成——无论自评如何——不会让间隔变长，lenient 档最多把它缩短（降档，不提级）（sol 259 已核实两档）。
- 不是预测分数：不把档位换算成考试分数。

## 2. 每个复习项的档位

对状态为 `queued` 或 `scheduled` 的复习项（`suspended`、`retired` 不参与档位，见 §3），取一个"记忆天数" `m`：

- `fsrs` 模式：`m = schedule.stability`（FSRS 记忆稳定度：回忆概率降到 90% 所需天数）；
- 其他模式（阶梯，含尚未核对过的新项）：`m = schedule.interval_days`。

| 档位 | 条件 |
|---|---|
| `learned`（学过） | `m < 7` |
| `progressing`（掌握中） | `7 <= m < 30` |
| `consolidated`（已巩固） | `m >= 30` **且**该复习项有过真题答对（见下） |

门槛 7 / 30 是本端口的常量（用户 2026-10-01 选定），写在一处，测试引用常量名。

**真题门槛**（第二版，用户 2026-10-01 选 A）：只有当该复习项在完成事件里至少有一次 `check: past_question` 且 `outcome: correct` 时，`m >= 30` 才算 `consolidated`；
否则封顶为 `progressing`。改编题、练习、默写对照答对都不够（`contracts/question_bank.md` §2，修订后的 B10）。
调用方从完成事件推出"真题答对过的复习项 ID 集合"传进来（M30 不读文件）。

**assumed 完成记录不参与档位**（设计书 `docs/默认学完与复习自动推进-设计书.md` §0 V4、§2.3）：
`check: assumed` 是"默认当作学完"的排课记录，V4 规定它**只用于排课**，掌握度只算真实作答，所以 M30 把这类记录视为不存在。
调用方把"完成记录只有 assumed"的复习项 ID 集合通过可选参数 `assumed_review_ids` 传进来；命中项按"已入队即学过"落 `learned`，
不论间隔 / FSRS 稳定度多大，真题答对也不升格；状态不是 `queued` / `scheduled` 的项仍按 §3 排除。
真题门槛不变：只有真实的 `past_question` + `correct` 记录才算。混合项（既有真实完成又有 assumed）无法从纯函数反推，
按现有规则计算——调用方只把"全部完成记录都是 assumed"的项放进集合。不传或传空集合时，
所有输出与第二版在同一输入上逐字节一致（V4 增补不改变旧路径）。

`item_level` 与 `subject_mastery` 的仅关键字参数 `consolidation_requires_exam` 缺省为 `True`，
沿用上述真题门槛。传 `False` 时，`m >= 30` 即为 `consolidated`，不看真题答对记录；
`assumed_review_ids` 命中的参与项仍是 `learned`。非布尔值报
`ContractError("expected a boolean", "consolidation_requires_exam")`。

## 3. 知识点（叶子）的档位

层级与"可学节点 / 叶子"与 M17 §4.3 相同：父子关系用 M4 `tree_parent`，去掉无非 `subject` 后代的 `subject` 级跟踪节点。

- 挂在某节点上的复习项 = `knowledge_point_id` 等于该节点、状态为 `queued` / `scheduled` 的项。
- 叶子的档位：
  1. 叶子自己挂有复习项 → 取这些项档位中**最低**的（一个知识点有多条复习项时，全部巩固才算巩固）；
  2. 否则沿 `tree_parent` 向上找**最近**挂有复习项的祖先 → 取该祖先上各项档位的最低值（按较粗粒度引入的复习视为覆盖整棵子树，同 M17 §4.3）；
  3. 都没有 → `unlearned`（未学）。
- 叶子的**遗忘次数** `lapses` = 第 1 / 2 步取到的那组复习项 `schedule.lapses` 的最大值（未学为 0）；**薄弱** = `lapses >= 2`（用户 2026-10-01：只看遗忘次数）。
  M17 的薄弱清单直接显示这个数，不自己重推（sol 259 M3）。
- 只有 `suspended` / `retired` 项挂着的叶子按"没有复习项"处理（继续向上找或为未学），并在 `excluded_refs` 里列出这些项的 ID。
- 引用不在生效树里或引用了跟踪节点的复习项：不参与，分别列进 `unknown_refs` / `tracker_refs`。

## 4. 科目能力（加权分布）

- 权重启用由**注册表显式开关**决定，不看考频文件里有没有该科的键（sol 259 M1：文件里数学一、英语一也有权重）：
  - 科目档案 `features` 含 `weighted_mastery`（`contracts/workspace.md`）**且**登记了 `reference.topic_weights` → 调用方传该科的 `topic_weight[<科目>]`；
    叶子权重 = 其最近的、出现在该映射里的祖先（含自身）的权重 ÷ 该祖先下可学叶子数；没有这样的祖先 → 权重 0，叶子列入 `unweighted_leaves`
    （"近年真题未覆盖"，页面单独显示，不悄悄消失）。开关打开但没登记考频文件或文件里没有该科 → 契约错误（找到但不能用，fail-closed）。
  - 其他科目调用方传 `weights=None`：每个叶子权重 1。
  - 仓库注册表只给 408 打开 `weighted_mastery`（用户 2026-10-01：408 按考频加权，数一英一等权）；不写死科目 ID（D6）。
- 输出每科四个档位的权重占比（和为 1；总权重为 0 时全部为 `null`）、**覆盖值 = 非 `unlearned` 的权重占比**与**能力值 = `consolidated` 的权重占比**；
  另给不加权的叶子计数（四档各多少个）。占比保留 4 位小数，ROUND_HALF_EVEN，用 `fractions.Fraction` 计算后再舍入（不用浮点累加）；
  四个展示值各自舍入，和可能差 0.0001，这是展示值，不再强行凑 1。

## 5. 目标差距（第二版：按路线阶段目标，用户 2026-10-01 选 B）

第一版按"起点到考试线性"算应到，用户指出不合理：两年计划是基础 → 强化 → 冲刺几轮，第一轮几个月就覆盖完，之后是加深。改为：

- 目标写在路线阶段上：阶段可选 `targets: {covered: 0–100, consolidated: 0–100}`，表示**该阶段末**（`end_exclusive` 那天）应达到的覆盖值与能力值百分比
  （`contracts/route_plan.md` "阶段目标"）。
- 目标点序列 = `(route.start_date, 0, 0)` 加上每个写了 `targets` 的阶段的 `(end_exclusive, covered, consolidated)`，按日期升序。
- 今天 `T` 的应到：落在两个相邻目标点之间 → 两点间按天数线性插值（`Fraction`，输出 4 位小数）；早于起点 → 0；晚于最后一个目标点 → 取最后一个目标点的值。
- 没有当前路线 → `status: missing_route`（"目标差距需要路线"）；路线没有任何阶段写 `targets` → `status: no_targets`（"路线还没写阶段目标"）；两者 `expected` 为 `null`。
  复盘设置不再作为起止日期来源（第一版的同源规则随之作废）。
- 每科两个差距：`gap_covered = 覆盖值 − 应到覆盖`、`gap_consolidated = 能力值 − 应到巩固`；该科值为 `null` 时对应差距为 `null`，其他科照算。
- 目标对三科相同（路线是全局的）；以后要分科目标再另议。

## 6. 端口

```python
LEARNED_MAX_DAYS = 7          # interval < 7 → learned
CONSOLIDATED_MIN_DAYS = 30    # interval >= 30 → consolidated
WEAK_MIN_LAPSES = 2
SOURCE_STATES = ("no_source", "unverified", "verified")
SCHEDULE_TIERS = ("unlearned", "learned", "progressing", "stable")

item_level(item: ReviewItem, past_question_passed: bool,
           assumed_review_ids: Collection[str] = (), *,
           consolidation_requires_exam: bool = True) -> str | None
    # queued/scheduled → 档位；其余 None
subject_mastery(subject_id, points, grammar, items, weights: Mapping[str, float] | None,
                past_question_passed: Collection[str],
                assumed_review_ids: Collection[str] = (), *,
                consolidation_requires_exam: bool = True) -> Mapping
    # past_question_passed: 真题答对过的 review_id 集合（§2）
    # assumed_review_ids: 完成记录只有 assumed 的 review_id 集合（§2，V4）；默认空集 = 旧行为
subject_columns(subject_id: str, points: Sequence[KnowledgePoint], grammar: str,
                items: Sequence[ReviewItem], question_source: str, *,
                exercise_passed: Collection[str], past_question_passed: Collection[str],
                quiz_correct: Sequence[Mapping[str, Any]] = (),
                assumed_review_ids: Collection[str] = ()) -> dict[str, Any]
    # 非 full_exam 科目的三栏映射（§6a）
mastery_gap(subjects: Sequence[Mapping], today, route: RoutePlan | None) -> Mapping
    # {status: "ok" | "missing_route" | "no_targets",
    #  expected: {covered: "0.xxxx", consolidated: "0.xxxx"} | null,
    #  subjects: [{subject_id, covered, ability, gap_covered, gap_consolidated}]}   # 差距 "±0.xxxx" | null
```

`subject_mastery` 映射：

```
{subject_id, leaves: {<leaf_id>: {level, lapses: int, weak: bool, weight: str(Fraction 4 位小数)}},
 counts: {unlearned, learned, progressing, consolidated},
 shares: {unlearned, learned, progressing, consolidated} | 全 null,
 covered: "0.xxxx" | null, ability: "0.xxxx" | null,
 weak_leaves: [leaf_id, ...],            # 按树文件顺序
 unweighted_leaves: [leaf_id, ...],
 unknown_refs, tracker_refs: [knowledge_point_id, ...], excluded_refs: [review_id, ...]}   # sol 263：引用清单口径按实现统一
```

参数先校验再运算（`AGENTS.md` 已知缺陷 6）：类型不对、`today` 不是 `date`、树语法未知 → `ContractError` 带参数名。

## 6a. 非 `full_exam` 科目的分栏

`subject_columns` 只接受 `partial_recall` 和 `textbook_only`。其他值（含 `full_exam`）报
`ContractError("subject_columns is for partial_recall or textbook_only", "question_source")`；
`full_exam` 科目仍用 `subject_mastery`。叶子、可学节点、跟踪节点和复习项引用清单沿用 §3。

- `schedule`（调度稳定度）只说明排程。按 §3 取叶子自己或最近祖先的复习项组，组内取最低档：
  §2 的 `m < 7` 为 `learned`，`7 <= m < 30` 为 `progressing`，`m >= 30` 为 `stable`，
  不设真题门槛。`assumed_review_ids` 命中的项仍是 `learned`，无选中项为 `unlearned`。
- `textbook`（教材要点核对）：两种题源都提供教材练习，只有 `unverified` 与 `verified`。
- `exam`（真题验证）：`partial_recall` 有 `unverified` 与 `verified`；`textbook_only` 全为
  `no_source`，真题答对记录不改变任何栏的状态。

验证状态：`no_source` = 无此题源；`unverified` = 有题源、未验证；`verified` = 已验证（有真实答对）。
未验证不等于答错；答错、部分对、`recall_vs_notes` 和 `assumed` 都不是验证证据。

调用方从完成事件取 `exercise_passed`（`check: exercise` + `outcome: correct`）和
`past_question_passed`（`check: past_question` + `outcome: correct`），均为 review_id 集合。
M30 只取本科目、状态为 `queued` / `scheduled`、指向树中非跟踪节点的复习项作为证据；
集合里没有对应项的 ID 忽略。前一集合的复习项所在知识点进教材栏证据，后一集合进真题栏证据。

`quiz_correct` 接收 M71 `correct_answers` 的返回行，只看 `point_id`（非空字符串）和 `source`。
`adapted` 行的点进教材栏证据，`past_question` 行的点进真题栏证据；测验不改排程或档位。
非法字段报 `ContractError`，路径 `quiz_correct[i].point_id` 或 `quiz_correct[i].source`；
非映射行报在首个必需字段 `quiz_correct[i].point_id`。树外点和跟踪节点分别记入
`unknown_refs` 与 `tracker_refs`，先记录复习项引用，再记录测验引用，按首次出现顺序去重。

有题源的栏在叶子自身或任一祖先有该栏证据时为 `verified`，否则为 `unverified`。
祖先证据覆盖整棵子树，不会被更近的复习项盖掉。`lapses` 和 `weak` 按 §3 的调度选中组计算。

```
{subject_id, question_source,
 leaves: {<leaf_id>: {schedule, lapses: int, weak: bool, textbook, exam}},
 counts: {schedule: {unlearned, learned, progressing, stable},
          textbook: {no_source, unverified, verified},
          exam: {no_source, unverified, verified}},
 weak_leaves: [leaf_id, ...],
 unknown_refs, tracker_refs, excluded_refs}
```

`leaves` 与 `weak_leaves` 按树文件顺序；计数包含每栏的全部状态，未出现的记 0。
即使启用了 `weighted_mastery`，分栏也只给计数，不加权，不给合成档位、`shares`、`covered` 或
`ability`；调用方不把分栏科目传入 `mastery_gap`。本次不改已有调用方或展示。

## 7. 决议记录（用户 2026-10-01）

| 问题 | 选择 |
|---|---|
| 档位 | 四档：未学 / 学过 / 掌握中（≥ 7 天）/ 已巩固（≥ 30 天）；同日改选 FSRS 后"天数"= FSRS 稳定度，阶梯项仍用间隔（§2） |
| 薄弱点 | 只看遗忘次数 ≥ 2 |
| 科目能力 | 408 按考频权重加权，数学一、英语一等权 |
| 应完成度 | 按时间从起点到考试线性推进 |（第一版）
| 档位第二版 | A：已巩固须真题答对过（§2） |
| 应到第二版 | B：按路线阶段末目标插值，覆盖与巩固两项（§5）；第一版的时间线性作废 |
| 分栏 | 用户 2026-12-02 拍板第 6 条，N0-3 §3：非 `full_exam` 分三栏，不合成档位（§6a） |

决策者自拟、待 sol 初检的细则：§2 档位按 `interval_days` 而不是 `repetitions`；§3 多项取最低、粗粒度向上继承、`suspended`/`retired` 不计；
§4 章权重均摊到叶子、无权重叶子权重 0 并单列；能力值只算 `consolidated` 占比（不给"掌握中"折算分）；§5 起点 / 终点的取法与目标 = 全部巩固。
