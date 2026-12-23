# 端口规格：自然语言学习记录（M34）

状态：已批准并实现。模块编号 M34；模块地图登记由集成者完成。
实现：`ky/learning_notes/`；提示词：`prompts/learning_notes.md`；契约测试：
`tests/contract/test_learning_notes_port.py`。

## 1. 职责与边界

接收用户直接提供的自然语言学习记录，保留原文，并为规划和出题提供可追溯的真实上下文。
用户不需要把内容改写成模板、填写正确率或证明答对率。自然语言中的学习活动、困难、偏好与
负担可以影响后续复习内容和建议任务量，但不能单独证明掌握，也不能生成 FSRS 复习事件。

本模块不负责创建复习队列、改写路线或计划、推算掌握度、建立诊断题或执行诊断。解释中的
复习建议是供下游参考的上下文，不是已应用的任务。保持 M30 的客观核对门槛、M32 的显式入队
流程和现有 FSRS 状态不变。

真实学习笔记属于本机个人数据；真实笔记只登记在本地补充注册表，不能提交到版本库。合成测试数据
可在主注册表登记。未登记 `state.learning_notes` 时只读接口返回空上下文；明确要求写入的接口返回
带字段路径的 `ContractError`。字段已登记但路径或内容无效时 fail-closed，不把错误伪装成空记录。

## 2. 公开接口

```python
append_note(
    workspace: Workspace,
    original_text: str,
    *,
    recorded_on: date,
) -> Mapping

load_notes(
    workspace: Workspace,
    *,
    through: date | None = None,
) -> tuple[Mapping, ...]

load_note_texts(workspace: Workspace, *, through: date) -> tuple[Mapping, ...]

build_notes_input(
    workspace: Workspace,
    *,
    as_of: date,
    knowledge_point_id: str | None = None,
) -> Mapping

submit_interpretation(
    workspace: Workspace,
    proposal: str | Path,
) -> Mapping

learning_context(
    workspace: Workspace,
    *,
    as_of: date,
    knowledge_point_id: str | None = None,
) -> Mapping
```

- 参数先校验再读写。错误使用 `ContractError(message, path)`；非法 `Workspace`、日期、文本、
  知识点 ID 或路径均报告对应参数路径，不泄漏 `TypeError`。
- `recorded_on` 与 `as_of` 由调用方从对话日期上下文提供；本模块不读系统时钟，也不从原文猜日期。
- `original_text` 必须是非空字符串；判断是否为空时可检查去除空白后的值，但持久化原文必须逐字符
  保留调用方传入的内容，不 trim、不改写、不纠错、不抽取后替代原文。
- `load_notes` 按记录日期升序、同日按记录 ID 升序返回；`through` 非空时只返回不晚于该日期的记录。
  未登记 `state.learning_notes` 时返回 `()`。
- `load_note_texts` 给第 8 包运行器冻结逐科判定及同日补跑共用的原话。只返回 `note_id`、
  `recorded_on`、`original_text`；正常时等于从 `load_notes(through=...)` 取这三列，顺序相同。
  原话文件沿用原校验，读坏是当天判定的公共前置错误，不当作空；未登记时返回 `()`。
  不读解释版本、不加载知识树，因此另一科大纲更新造成旧解释引用失效时仍能读取原话。
  分类由 M40 另读，`load_notes` 不变。
- `build_notes_input` 把当前原文和最新解释组装成可替换的输入包，写入登记的 staging 输入区并返回
  包映射。未登记笔记目录时包中的 `notes` 为空。该接口只准备输入，不创建或应用学习记录。
- `submit_interpretation` 只接受已登记 staging 根目录下的提案文件；目标笔记目录未登记时以受控契约
  错误拒绝提交。
- `learning_context` 是只读下游读模型。未登记笔记目录时返回稳定的空结构；不写文件、不加载投影、
  不读取系统当前日期。

## 3. 持久格式与版本

数据根目录由 `workspace.write_target("state.learning_notes")` 提供；`Workspace` 对应属性为
`learning_notes: Path | None`。笔记和解释均采用 UTF-8 JSON，
每个记录独立成文件，使用规范 JSON 序列化；目录建议为：

```text
<state.learning_notes>/notes/<recorded_on>/<note_id>.json
<state.learning_notes>/interpretations/<note_id>/<version>.json
<staging>/inputs/learning_notes/<input_id>.json
<staging>/learning_notes/<proposal-name>.json
```

笔记文件只创建一次，已存在时不得覆盖。解释文件按版本追加；纠正解释生成更高版本的新文件，旧版
保留且不可修改。写入遵循仓库只写一次文件的原子发布规则。读取时每条原文只加载一次，并选取每条
笔记最高的有效解释版本。

### 3.1 原文记录

```json
{
  "schema_version": 1,
  "note_id": "<unique-id>",
  "recorded_on": "YYYY-MM-DD",
  "original_text": "用户原话"
}
```

`note_id` 在此工作区唯一；同一天允许多条记录。记录日期由调用方指定。笔记记录不得包含 AI 对原文
的替换文本或掌握度结论。

### 3.2 解释版本

```json
{
  "schema_version": 1,
  "note_id": "<note-id>",
  "version": 1,
  "input_id": "<input-id>",
  "knowledge_points": [
    {
      "knowledge_point_id": "math1.chapter.limit",
      "activity": "touched",
      "mention": "看了极限",
      "evidence_quotes": ["今天看了极限"],
      "uncertainty": null
    }
  ],
  "difficulties": [],
  "preferences": [],
  "burdens": [],
  "review_suggestions": []
}
```

各解释字段均为必需列表；没有足够证据时使用空列表或在条目中写明 `uncertainty`，不得补猜结论。
每个知识点、困难、偏好、负担或复习建议条目都必须带一个或多个 `evidence_quotes`；每条引用必须
是原文的逐字子串。解释文本可归纳原意，但不能超出所引原文能够支持的范围。

- `knowledge_points[].knowledge_point_id` 是工作区已登记生效知识树中的 ID，或 `null`（未能可靠匹配）。
  `activity` 只表示原文支持的接触/活动状态，可取 `touched`、`practiced`、`attempted`、`unknown`；
  不含 `mastered`、答对、掌握分或 FSRS 状态。不得把“看过/接触过”改写成“学完/掌握”。
- `difficulties` 表示用户明确报告的困难；疲劳、时间不足或未完成不能归为答题错误。
- `preferences` 表示用户表达的学习顺序、方式等偏好；不得转换成能力值。
- `burdens` 只记录用户表达或明确可引的实际负担，不推断临床或人格结论。
- `review_suggestions` 可给出关联知识点和针对性复习/练习建议，但每项仍须引原文依据，且不自动
  入队、不设为次日必做。

## 4. AI 输入包与提交解释

`build_notes_input` 返回并保存的输入包形状：

```json
{
  "schema_version": 1,
  "kind": "learning_notes_input",
  "input_id": "<unique-id>",
  "as_of": "YYYY-MM-DD",
  "knowledge_point_id": null,
  "knowledge_point_catalog": [
    {"knowledge_point_id": "math1.chapter.limit", "title": "极限", "scope": "section"}
  ],
  "notes": [
    {
      "note": {"note_id": "...", "recorded_on": "...", "original_text": "..."},
      "latest_interpretation": null
    }
  ]
}
```

`knowledge_point_catalog` 是工作区当前生效知识树中所有可学习节点的确定性列表，按注册科目顺序与
知识树顺序排列，不含 M4 跟踪节点。输入包载入每棵生效树并按该科 `tree_grammar` 构造
`learnable_tree`；任何已登记树或 catalog 数据无效时整个调用失败，不省略无效科目。

`knowledge_point_id` 为空时包含截至 `as_of` 的全部笔记。指定知识点时，包含明确关联该知识点的笔记、
未匹配知识点或仍有歧义的笔记，以及其他记录中与知识点无关的用户偏好和负担上下文；不得仅因 AI
未能识别知识点而丢弃原文。不得包含 `as_of` 之后的记录。

提示词 `prompts/learning_notes.md` 指示 AI 依据包中的原文提出解释，保留不确定项，并输出
`kind: learning_note_interpretation_proposal`、`input_id`、`note_id`、`based_on_version` 与解释内容。
新解释的 `based_on_version` 为 `null`；纠正既有解释时为输入包所含最新版本号。提示词不要求固定
学习报告模板，不要求正确率，也不得把解释写回个人状态。

`submit_interpretation` 校验 staging 路径、包 ID、笔记 ID、解释形状、当前版本新鲜度、知识点 ID 和
每条原文引用。新提交版本必须比当前最高版本恰好多 1；`based_on_version` 必须等于当前版本（首次为
`null`）。若最新一版的 `input_id` 与提案相同、版本号等于 `based_on_version`（`null` 按 0 算）加 1，
且解释内容完全相同，这是中断续做：在输入包与当前目录的校验之前返回该版，不写文件。除此之外，输入包对应记录在创建后已新增解释、
删除或无法读取时，拒绝为过期提案。新提案校验全部通过后，追加新解释文件并返回已保存解释。
路径越界、未知知识点、非原文子串引用、错误基版或同版本不同内容均在写文件前拒绝。

### 4.1 提案与条目字段校验

Proposal 是恰好含下列字段的 JSON object（不接受未知键）：

| 字段 | 类型与规则 |
|---|---|
| `schema_version` | 整数 1，布尔值不算整数 |
| `kind` | 字符串 `learning_note_interpretation_proposal` |
| `input_id` | 非空字符串，必须与 staging 输入包一致 |
| `note_id` | 非空字符串，必须存在于该输入包 |
| `based_on_version` | `null` 或正整数，必须与包内当前最高版本一致 |
| `interpretation` | §3.2 的解释 object；其 `note_id`、`input_id` 与 proposal 一致，`version` 恰好是基版 + 1（首次为 1） |

解释对象及嵌套对象也拒绝未知字段。`schema_version`、`version` 必须是非布尔整数；文本字段必须为
非空字符串；五个解释列表必须是列表，每项必须是 object。每项的键集合及类型固定如下：

| 列表 | 每项的精确字段与类型 |
|---|---|
| `knowledge_points` | `knowledge_point_id`: 有效可学习节点 ID 字符串或 `null`；`activity`: `touched`、`practiced`、`attempted` 或 `unknown`；`mention`: 非空字符串；`evidence_quotes`: 非空字符串列表；`uncertainty`: `null` 或非空字符串 |
| `difficulties` | `description`: 非空字符串；`evidence_quotes`: 非空字符串列表 |
| `preferences` | `description`: 非空字符串；`evidence_quotes`: 非空字符串列表 |
| `burdens` | `description`: 非空字符串；`evidence_quotes`: 非空字符串列表 |
| `review_suggestions` | `knowledge_point_id`: 有效可学习节点 ID 字符串或 `null`；`description`: 非空字符串；`evidence_quotes`: 非空字符串列表 |

每个 quote 必须是对应原文 `original_text` 的逐字、区分大小写子串。任何记录或历史解释版本存在无效
字段、非法知识点、无效引用、重复版本、坏 JSON 或文件名/内容 ID 不一致时，读取完整失败；不得跳过
损坏文件、只返回其余历史或把损坏历史当作不存在。日期筛选只影响返回集合，不缩小历史校验范围。

## 5. 下游上下文

`learning_context` 返回稳定映射：

```json
{
  "schema_version": 1,
  "as_of": "YYYY-MM-DD",
  "knowledge_point_id": null,
  "notes": [
    {
      "note_id": "...",
      "recorded_on": "...",
      "original_text": "...",
      "interpretation": null
    }
  ]
}
```

每条记录保留原文和最新解释；无解释时 `interpretation` 为 `null`。知识点过滤规则与 §4 输入包相同：
匹配记录、未匹配/有歧义记录，以及跨知识点偏好与负担均保留。规划器和出题器可据此理解已接触内容、
困难、实际完成情况、偏好和负担；消费方应保留原文与引用，不得把解释建议冒充客观答题证据。

此端口不提供达成率、连续打卡、记忆稳定度、答题结果或掌握度；也不向 M30/M32/M33 写入任何状态。

## 6. 错误与未登记行为

| 情况 | 规则 |
|---|---|
| `state.learning_notes` 未登记，调用 `load_notes` 或 `learning_context` | 返回空记录/空上下文，不创建目录 |
| 未登记，调用 `build_notes_input` | 写入 staging 输入包，笔记列表为空 |
| 未登记，调用 `append_note` 或 `submit_interpretation` | `ContractError`，路径为 `state.learning_notes` |
| 已登记目录尚无笔记 | 视为空笔记集合 |
| 已登记路径存在但类型错误、JSON 无效、重复 ID/版本冲突 | `ContractError`，带文件或字段路径；不得静默跳过 |
| 非法知识点、引用不在原文中、过期提案、proposal 不在 staging 下 | `ContractError`；不写解释文件 |

解析自然语言只由替换式 AI 工作流完成。本模块不以正则、关键词表或规则分类器解析原文，也不在
记录/读取阶段自动请求模型。所有文件读写都在本机工作区内，不使用网络服务。

## 7. CLI（`ky learn-note`）

模块入口：`ky.learning_notes.cli.note_main(argv) -> int`。`ky/__main__.py` 只负责将
`learn-note` 子命令转交给该入口；参数解析、端口调用、JSON 输出和本模块错误映射由本模块负责。

```text
py -3.12 -m ky learn-note append --date D (--text TEXT | --text-file FILE) [--workspace W]
py -3.12 -m ky learn-note input --as-of D [--knowledge-point ID] [--workspace W]
py -3.12 -m ky learn-note interpret --proposal FILE [--workspace W]
py -3.12 -m ky learn-note list [--through D] [--workspace W]
```

- `append` 要求且只接受 `--text` / `--text-file` 其中一项，日期必须显式给出；文件用 UTF-8 读取并保留
  解码后的原文。命令输出已保存笔记 JSON。
- `input` 写入 AI 输入包，并将包映射以 JSON 输出，供 prompt 消费；不会调用模型。
- `interpret` 对 staging 下的提案调用 `submit_interpretation`，输出新解释版本 JSON。
- `list` 输出 `load_notes` 结果；缺省列出所有记录，可用 `--through` 截止日期。
- 未给 `--workspace` 时使用现有工作区发现规则。所有结果均为 JSON；stdout 不输出人类格式摘要。
- 成功退出 0；参数用法错误退出 3；数据、注册表或 staging 违约退出 2，stderr 前缀为
  `learning note violation: `。错误时 stdout 为空。

## 8. 契约验收

`tests/contract/test_learning_notes_port.py` 只覆盖本端口与本模块 CLI：

1. 原文逐字符保真，允许同日多条笔记且不覆盖旧笔记；
2. 解释的引文必须是原文子串；非法引用和无效知识点在写入前拒绝；
3. 修正解释追加新版本，历史版本仍可读；过期提案、同版本不同内容的提案拒绝；
   与最新一版完全相同的重放返回该版；
4. 未登记时只读上下文为空，明确写入请求受控报错；
5. `learning_context` 含本地原文、困难和偏好，且不会生成掌握度或 FSRS 字段；
6. 知识点过滤保留未解析记录与跨知识点偏好/负担，且不读取未来记录。
7. CLI 的自由文本 / UTF-8 文件两种写入、输入包与提案提交返回 JSON，错误保持受控退出码。

全量测试按仓库 `AGENTS.md` 由决策者提交前统一执行；本工作包只运行本端口契约模块。
