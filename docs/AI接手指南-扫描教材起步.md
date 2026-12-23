# AI 接手指南：只有一本扫描件教材、没有真题卷子如何直接开跑

本指南面向**“手里只有一本教材扫描件（图片或无文字层扫描件）、没有历年真题卷子、考试范围是整本书”**的场景：
- **用教材目录替代考试大纲**（生成知识树 `knowledge_tree.yaml`）；
- **用每章课后习题替代真题卷子**（生成目标需求图 `graph.yaml`）；
- **按章节划分阶段台阶**（生成 `ladder.yaml`）；
- **克隆仓库后直接交给任意 AI 编程/学习助手接手**，无需额外配置付费模型 API，就能跑通“每天排课 → 四段式零基础讲义 → 本地暖纸网页学习 → 交回执推进进度”的完整闭环。

---

## 给使用者：你只需要做 3 件小事

1. **安装依赖**：按仓库根目录 [`README.md`](../README.md) 安装 Python 3.12 依赖。
2. **放扫描件**：把教材的**目录页扫描件**和**前 1–2 章课后习题扫描件**（图片 JPG/PNG 等即可，不需要转 PDF）放进仓库内的 `local-inputs/raw/` 目录（已被 `.gitignore` 忽略，不会误提交）。
   > 整本书很厚时，建议**先把整本目录放进去，课后习题先放前 1–2 章**，10 分钟先跑出第一课，学到后面再按章往后补。
3. **把下面这段话直接发给你的 AI 助手**（如 Claude Code、Codex、Gemini、Cursor、Antigravity 等）：

```text
请先完整阅读 docs/AI接手指南-扫描教材起步.md，然后按里面的步骤接手：
1. 扫描件放在 local-inputs/raw/（不是 PDF，是图片/扫描件，没有真题卷子）；
2. 考试范围是整本书，请拿目录作为大纲、拿课后习题作为目标卷子替代；
3. 先帮我核对并生成独立的个人工作区配置、知识树、需求图和阶段台阶，全部跑通校验后，直接为我生成今天的第一份学习单并启动本地网页。
```

---

## 给接手 AI 的执行规程（请严格按步骤执行）

### 铁律（开始前先记住）

1. **不改框架代码，不改 Git 跟踪的 `kaoyan.workspace.yaml`**。
2. **所有用户个人文件一律放在被 `.gitignore` 忽略的目录**：
   - 扫描件与自建 YAML：`local-inputs/`
   - 每日冻结学习状态：`state/`
   - 临时起草包与回执：`staging/`
3. **重要避坑**：不要把新科目 `subjects` 或 `reference.knowledge_trees` 写进 `kaoyan.workspace.local.yaml`（该文件的键受白名单限制）。请新建独立主注册表 `local-inputs/my.workspace.yaml`，后续每条 `ky` 命令显式传入 `--workspace local-inputs/my.workspace.yaml`。
4. **不要编造不存在的教材内容或未核对的题干**：从扫描件读取目录和课后习题后，先向用户展示摘要确认，再标 `verification: checked`。

---

### 第 1 步：向用户确认 4 项基本参数

动手写文件前，只问一次、补齐以下 4 个信息（用户已说过的直接沿用）：

1. **科目 ID 与名称**：例如 ID 用全小写字母/数字 `mybook`（或 `linear_alg`、`os`），中文名如《线性代数》。
2. **目标截止日期（`deadline`）**：例如期末考或二轮复习截止日（ISO 格式 `YYYY-MM-DD`）。
3. **每天大约可用学习分钟数**：例如 `60` 或 `90`。
4. **本次先做到哪几章**：确认 `local-inputs/raw/` 里的目录页和首批课后习题页范围。

---

### 第 2 步：读取扫描件并计算文件校验值

因为用户提供的是**图片/扫描件（不是 PDF）**，不要调用 `ky textbook-toc` 或 `ky textbook-intake`（那两个命令只面向已登记台账的 PDF）。直接按下面方式处理：

1. 直接用多模态能力读取 `local-inputs/raw/` 中的目录页图片，整理出全书（或指定范围）的“章 → 节”清单。
2. 读取对应章节的课后习题图片，挑选或全量整理代表性课后习题（每道题记录清晰题号、题干要点与考查步骤）。
3. 用 Python 计算扫描件文件的真实 64 位小写 SHA-256（知识树 `sources[].sha256` 必填严格 64 位十六进制字符串）：

```powershell
py -3.12 -c "import hashlib; from pathlib import Path; p = Path('local-inputs/raw/<扫描件文件名>'); print(hashlib.sha256(p.read_bytes()).hexdigest())"
```

---

### 第 3 步：创建独立工作区注册表 `local-inputs/my.workspace.yaml`

`ky.workspace` 要求注册表内登记的相对路径都相对于该注册表文件所在目录，且不能用 `..` 越出其目录边界。
因此请直接把独立注册表建在 `local-inputs/my.workspace.yaml`（已被 `.gitignore` 忽略，完全不污染 Git），并把 `state` 和 `staging` 一并收敛在 `local-inputs/` 内（请替换 `<科目ID>` 与 `<科目中文名>`）：

```yaml
schema_version: 2

subjects:
  <科目ID>: {name: <科目中文名>, tree_grammar: flat}

reference:
  knowledge_trees:
    <科目ID>: <科目ID>/knowledge_tree.yaml
  exam_indexes: {}
  paper_shapes: {}
  topic_weights: topic_weights.json
  vocabulary_db: vocabulary.sqlite
  ledger: materials.yaml

supplementary: {}
materials:
  raw_root: raw
products: {}
settings: {}
state:
  review_queue: state/review_queue
  plans: state/plans
  routes: state/routes
  learner_profile: state/learner_profile
staging: staging
projection: state/projection.sqlite
```

后文所有命令统一使用 `--workspace local-inputs/my.workspace.yaml` 与 `--store-root local-inputs/state/goal_store`，整套个人文件全在被 `.gitignore` 忽略的 `local-inputs/` 内，干净且防误推。

---

### 第 4 步：目录即大纲 → 生成 `local-inputs/<科目ID>/knowledge_tree.yaml`

把整本书目录的每个小节写成一个 `scope: item` 叶子节点（完整契约见 [`contracts/knowledge_tree.md`](../contracts/knowledge_tree.md)）：

- 顶层：`schema_version: 1` + `items: [...]`；
- `knowledge_point_id` 必须以 `<科目ID>.` 开头（如 `mybook.ch01.s01`）；
- `status: raw`（不需要填 `transition_history`）；
- `source_kind: textbook`；
- `sources` 为非空列表，每项必须含 `path`、`sha256`（64 位小写十六进制）、`locator`（至少一个定位键如 `page`、`section`）。

最小合法示例（已实测通过）：

```yaml
schema_version: 1
items:
  - knowledge_point_id: mybook.ch01.s01
    title: 第1章 第1节 基本概念与定义
    status: raw
    source_kind: textbook
    scope: item
    sources:
      - path: raw/toc-scan-01.jpg
        sha256: "<替换为64位小写SHA-256>"
        locator:
          page: 1
          section: "1.1 基本概念与定义"
  - knowledge_point_id: mybook.ch01.s02
    title: 第1章 第2节 核心方法与计算
    status: raw
    source_kind: textbook
    scope: item
    sources:
      - path: raw/toc-scan-01.jpg
        sha256: "<替换为64位小写SHA-256>"
        locator:
          page: 8
          section: "1.2 核心方法与计算"
```

---

### 第 5 步：课后习题替代卷子 → 生成 `local-inputs/<科目ID>/graph.yaml`

完整契约见 [`contracts/requirement_graph.md`](../contracts/requirement_graph.md)。严格遵守以下字段约束（禁止多余键、缺键、重复键或循环前置依赖）：

1. **`requirements`**：把每个目录小节拆成 1–3 条可检验的能力要求（每条对应一个 `knowledge_point_id`，写清 `action`、`condition`、`hints: none`、`pass_anchor` 和显式 `prerequisites`）。
2. **`targets`**：把**教材课后习题**直接登记为目标题：
   - `source: {question_ref: "textbook:ch01-ex01", step: 1}` —— 契约允许任意非空 `question_ref` 字符串，用 `textbook:章-题号` 替代真题编号即可，`step` 为 `>= 1` 的整数；
   - **`verification: checked`**：经用户确认课后习题内容无误后必须写 `checked`；如果写 `unchecked`，每日编排的核实门禁会将其排除在排课之外；
   - `solutions` 至少包含 1 个解法（如 `id: main`），`requires` 列出解答该课后习题所需的终极要求（系统会自动沿 `prerequisites` 倒推前置要求）。

最小合法示例（已实测通过）：

```yaml
schema_version: 1
kind: requirement_graph
subject_id: mybook
graph_id: mybook-full-toc
revision: 1
requirements:
  - id: r.ch01.s01.concept
    knowledge_point_id: mybook.ch01.s01
    action: 准确复述基本定义并辨析关键前提条件
    condition: 给定常见正反例场景
    hints: none
    pass_anchor: 判定结果正确并能说明所依据的定义条款
    prerequisites: []
  - id: r.ch01.s02.calc
    knowledge_point_id: mybook.ch01.s02
    action: 按教材标准步骤完成基础推导与计算
    condition: 给定第1章课后习题同等难度的已知条件
    hints: none
    pass_anchor: 推导步骤完整且最终结果无误
    prerequisites:
      - requirement: r.ch01.s01.concept
        why: 需要先掌握第1节基本定义才能套用第2节计算方法
targets:
  - id: t.ch01.ex01
    source: {question_ref: "textbook:ch01-ex01", step: 1}
    task: 完成第1章课后习题第1题（概念辨析与基础计算）
    verification: checked
    solutions:
      - id: main
        requires:
          - requirement: r.ch01.s02.calc
            why: 解答该课后习题需要完成第2节计算步骤（并依赖第1节定义）
```

---

### 第 6 步：整本书分阶段 → 生成 `local-inputs/<科目ID>/ladder.yaml`

完整契约见 [`contracts/stage_ladder.md`](../contracts/stage_ladder.md)。把整本书按章分成若干累计台阶（例如每 1–2 章一个阶段）：

- 首级台阶：`basis: foundational`、`inference_note: null`、`previous_stage_id: null`；
- 后续台阶：`basis: inferred`、`inference_note: "<非空说明>"`、`previous_stage_id: "<上一级ID>"`，并且 **`required_steps` 必须累计包含上一级的全部步骤**；
- 每个步骤的 `representative_questions` 必须指向 `graph.yaml` 中真实存在的 `(target_id, solution_id)`，且该解法回溯链 `to_learn` 必须包含该 `requirement_id`。

最小合法示例（已实测通过）：

```yaml
schema_version: 1
kind: stage_ladder
subject_id: mybook
graph_id: mybook-full-toc
graph_revision: 1
ladder_id: mybook-ladder
revision: 1
stages:
  - id: stage-ch01
    label: 第1章通关（课后习题达标）
    basis: foundational
    inference_note: null
    previous_stage_id: null
    required_steps:
      - requirement_id: r.ch01.s01.concept
        representative_questions:
          - target_id: t.ch01.ex01
            solution_id: main
      - requirement_id: r.ch01.s02.calc
        representative_questions:
          - target_id: t.ch01.ex01
            solution_id: main
```

---

### 第 7 步：运行三道校验 + 初始化开局

依次执行，必须全部退出码为 `0`（若报错，直接根据报错字段路径修复 YAML 后重跑）：

```powershell
# 1. 校验需求图结构与知识点合法性
py -3.12 -m ky req-graph check --subject <科目ID> --graph local-inputs/<科目ID>/graph.yaml --workspace local-inputs/my.workspace.yaml

# 2. 检查整本书目录（知识树）有哪些小节还没被需求图覆盖（整本考试防漏章）
py -3.12 -m ky req-graph gaps --subject <科目ID> --graph local-inputs/<科目ID>/graph.yaml --workspace local-inputs/my.workspace.yaml

# 3. 校验阶段台阶与代表题回溯链
py -3.12 -m ky stage-ladder check --subject <科目ID> --graph local-inputs/<科目ID>/graph.yaml --ladder local-inputs/<科目ID>/ladder.yaml --workspace local-inputs/my.workspace.yaml

# 4. 初始化起始台阶（每科只跑一次）
py -3.12 -m ky goal-delivery init `
  --store-root local-inputs/state/goal_store `
  --subject <科目ID> `
  --graph local-inputs/<科目ID>/graph.yaml `
  --ladder local-inputs/<科目ID>/ladder.yaml `
  --as-of <今天YYYY-MM-DD> `
  --workspace local-inputs/my.workspace.yaml
```

---

### 第 8 步：生成每日计划 + 由接手 AI 直接写四段式讲义（零额外 API 配置）

1. **首次运行 `plan --manual-draft` 生成起草包**（这一步返回退出码 `2` 且提示 `awaiting_result` 属于**正常行为**）：

```powershell
py -3.12 -m ky goal-delivery plan `
  --store-root local-inputs/state/goal_store `
  --subject <科目ID> `
  --graph local-inputs/<科目ID>/graph.yaml `
  --ladder local-inputs/<科目ID>/ladder.yaml `
  --as-of <今天YYYY-MM-DD> `
  --available-minutes <每日分钟数> `
  --deadline <考试截止日YYYY-MM-DD> `
  --manual-draft `
  --json `
  --workspace local-inputs/my.workspace.yaml
```

2. **接手 AI 直接起草讲义**：
   - 从上一步 JSON 输出读取 `reply_path`（通常为 `local-inputs/staging/ai_draft/goal-<科目ID>-<日期>/attempts/01/result.json`）。
   - 读取同起草包目录下的 `TASK.md`、`input.json`、`output.schema.json`、`example.json`。
   - 结合教材扫描件对应章节的内容与课后习题风格，按严格 JSON 格式写回 `reply_path`（UTF-8）：
     - 顶层：`plan_id`（必须与 `input.json` 完全一致）与 `items`（与 `training_items` 的 `requirement_id` 一对一）；
     - 每项必须包含固定顺序的 4 个 `lesson_blocks`：
       1. `concept`（从零讲清概念、直觉与用途，自足中文教学，不让用户自己翻书查定义）
       2. `principle`（核心原理、条件与逐步推导）
       3. `worked_example`（完整逐步演算的示范例题——**不得照抄当天 `prompt` 练习题**）
       4. `transfer_and_pitfalls`（迁移思路与常见易错点）
     - 以及 `variant_id`（避开 `avoid_variant_ids`）、`prompt`（结合课后习题风格编写的自测题干）、`pass_criterion`（详细参考答案步骤与判定标准）。
     - 若某项 `practice_spec.mode == "diagnostic_split"`，还须补齐 `probe_prompts`。

3. **重跑同一条 `plan --manual-draft` 命令完成验收与冻结落地**（退出码为 `0` 即成功）：

```powershell
py -3.12 -m ky goal-delivery plan `
  --store-root local-inputs/state/goal_store `
  --subject <科目ID> `
  --graph local-inputs/<科目ID>/graph.yaml `
  --ladder local-inputs/<科目ID>/ladder.yaml `
  --as-of <今天YYYY-MM-DD> `
  --available-minutes <每日分钟数> `
  --deadline <考试截止日YYYY-MM-DD> `
  --manual-draft `
  --workspace local-inputs/my.workspace.yaml
```

---

### 第 9 步：启动暖纸网页学习 + 提交回执推进到明天

1. **启动本地只读网页**（或导出单日离线 HTML）：

```powershell
# 在线本地网页（浏览器打开 http://127.0.0.1:8760/）
py -3.12 -m ky goal-web serve --store-root local-inputs/state/goal_store --subject <科目ID> --port 8760

# 或导出单日离线自包含 HTML
py -3.12 -m ky goal-web render --store-root local-inputs/state/goal_store --subject <科目ID> --day <今天YYYY-MM-DD> --out local-inputs/day-<今天YYYY-MM-DD>.html
```

2. **学完提交回执，推进学习进度**：
   - 用户在网页「回执与自测」页勾选每道题结果（`correct` / `incorrect` / `stuck`、是否用了提示），点击「复制回执 YAML」发给 AI；
   - AI 将回执保存为 `local-inputs/staging/resp-<今天YYYY-MM-DD>.yaml`（确认已替换掉所有 `<fill:...>` 占位符），执行结算：

```powershell
py -3.12 -m ky goal-delivery respond `
  --store-root local-inputs/state/goal_store `
  --subject <科目ID> `
  --graph local-inputs/<科目ID>/graph.yaml `
  --response local-inputs/staging/resp-<今天YYYY-MM-DD>.yaml `
  --workspace local-inputs/my.workspace.yaml
```

3. **后续日常推进与扩章**：
   - **第二天**：重复第 8–9 步（换新的 `--as-of` 日期），系统会根据昨日回执自动跳过已过关项、优先安排复测薄弱项与下一条主线。
   - **阶段升阶**：当前阶段达标后，跑 `ky goal-delivery month --dry-run` 查看评估，确认后加 `--confirm` 推进到下一阶段。
   - **补入后续章节**：用户放入后面章节的课后习题扫描件后，扩充 `graph.yaml`（`revision` 加 1）和 `ladder.yaml`（同步更新 `graph_revision` 与 `revision`），先过第 7 步三道校验即可无缝续学。

---

## 常见报错速查（供 AI 自修）

| 报错现象 | 原因与修法 |
|---|---|
| `local.<键>: unknown key` | 把 `subjects` 或 `knowledge_trees` 误写进了 `kaoyan.workspace.local.yaml`；请改用独立 `local-inputs/my.workspace.yaml` 并加 `--workspace` |
| `path escapes workspace root` | 注册表里的相对路径用 `..` 跑出了注册表所在目录；请把 `state`、`staging` 放在与 `my.workspace.yaml` 同级的子目录下 |
| `plan` 排出的 `training_items` 为空 | 检查 `graph.yaml` 里 `targets[].verification` 是否误写成了 `unchecked`（确认题干后须改为 `checked`） |
| `stage-ladder check` 报代表题不覆盖步骤 | `representative_questions` 指向的 `target_id/solution_id` 的依赖链 `to_learn` 未包含该 `requirement_id`；检查 `graph.yaml` 的 `requires`/`prerequisites` 边 |
| `goal-delivery plan --manual-draft` 退出码 2 | 首次运行是正常的（提示写入 `reply_path`）；如果写入 `result.json` 后仍退 2，查看同目录 `error.json` 按精确字段路径修正 JSON 后重跑 |
