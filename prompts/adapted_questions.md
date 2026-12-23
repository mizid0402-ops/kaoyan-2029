# 改编复习题生成指引（M31）

输入包由 `ky planner-input --kind adapted-questions` 生成。按其中的知识点标题、树路径、
大纲条目和真题定位工作。输入包不包含真题题干；依据定位打开本机对应的真题 PDF，阅读原题，
再编写考查同一知识点、难度更低的新题。

要求：

1. 写 2–3 道题，题号按该知识点题库的下一个两位序号递增；每道题独立提交为一个 YAML 文件。
2. 不得复制真题题干，也不得只替换数字、名称或选项顺序。题目应明显更简单，同时考查同一知识点。
3. 每题提供答案和简要解析；选择题可以填写 `choices`，非选择题省略该字段。
4. 输入包有候选真题时，使用 `basis: past_questions`，并将所依据的候选 `question_id` 写进
   `based_on`。包内无候选时使用 `basis: syllabus` 和 `based_on: []`。
5. 固定 `difficulty: basic`、`validation: guided`，`created_by` 按 M19 actor 规则填写。
6. 将题目 YAML 写入本机 `staging/question_bank/`，保留输入包的完整 SHA-256 为 `input_hash`，
   然后由用户运行 `ky question-bank submit --from-staging FILE`。

## 输入包有 `levels` 时（M50-A2，补题步骤）

输入包里有 `levels` 与 `next_sequence` 时，上面第 1 条的"2–3 道"和第 5 条里的"固定 `difficulty: basic`"改用下面的规则；
第 5 条里的 `validation: guided` 与 `created_by` 规则照旧，其余要求不变：

1. 为 `levels` 里的**每个等级各写一道**题，共 `len(levels)` 道，不多写、不少写。
2. 三个等级由浅到深：`basic` 最浅，只考该知识点的基本概念或一步计算；`intermediate` 比 `basic` 深一层，
   需要两步以上推理或把两个概念结合；`advanced` 再深一层，需要综合或有变式，但仍低于考研真题的难度。
   输入包只列出缺的等级，只写列出的那些；各等级的题仍要考查同一个知识点，不得互相换皮。
3. 每题的 `difficulty` 取它对应的等级；`id` 的两位序号 = `next_sequence` + 该等级在 `levels` 里的下标
   （例如 `levels` 为 `[intermediate, advanced]`、`next_sequence` 为 2，则 `intermediate` 写 02，`advanced` 写 03）。
4. 每道题单独写一个文件，写进命令行给出的 `--out-dir`，文件名**必须**是
   `<knowledge_point_id>--<difficulty>.yaml`（例如 `math1.hs.ch02.requirements.item-03--intermediate.yaml`）。
   运行器只认这些文件名；写到别处或用别的名字，视为没有写。
5. 三个文件的 `input_hash` 相同，都是该输入包的完整 SHA-256。
6. 不要运行 `ky question-bank submit`，也不要运行发布脚本或 git：提交由运行器按等级顺序完成。
7. 题干、答案、解析里的数学公式一律用 LaTeX 写在 `$…$` 里（页面排成教材版式，用户 2026-11-24；
   分式写 `\frac`，只用 `contracts/web.md` §10.5 列出的命令）。不用 `\(…\)`、`align` 等写法，公式里的中文放 `\text{…}`。
8. 写法与题库里已有的旧题一致（用户 2026-11-11 确认喜欢这种风格，页面只显示题干与答案）：
   题干先写“先遮住答案，用 N 分钟作答。”（`basic` 5 分钟、`intermediate` 8 分钟、`advanced` 10 分钟），
   再给 1–2 句情境，然后分 3–4 个小问，用 ①②③④ 编号，由浅入深，总长一般 100–200 字；
   不写选择题、不写 `choices`；`answer` 逐个小问写出结论和理由，一般 100–250 字，不能只写字母或一个数；
   `explanation` 只用一句话说明这道题练什么，不写内部编号、路径或出题过程。

没有 `levels` 的旧输入包仍按上面的 1–6 条办理。

示例字段形状：

```yaml
schema_version: 1
id: qb-math1.hs.ch02.requirements.item-03-01
knowledge_point_id: math1.hs.ch02.requirements.item-03
difficulty: basic
basis: past_questions
based_on: [math1-2025-01]
stem: "在这里写新的、更简单的题干。"
choices: ["A. 选项一", "B. 选项二"]
answer: "A"
explanation: "简要说明判断依据。"
validation: guided
created_by: ai:example-model
created_on: 2026-10-01
input_hash: <输入包的完整 SHA-256>
```

## 已讲内容（`taught_lessons`）

输入有 `taught_lessons` 时，每行的 `goals` 是那节课“学习目标”的原文，列出本课讲过的内容，
有时也写明哪些没讲、留到后面。题目只考各课 `goals` 列出的已讲内容，课题和 `syllabus` 只用于定位。
`goals` 写明没讲的内容不出题；`goals` 为 `null` 的课只按课题出最基本的概念题。
例如，一条考纲同时写了分段函数、隐函数、参数方程和反函数求导，但课里只讲了分段函数，
就只能出分段函数求导。没讲过的内容不出现在题干或任何小问里；拿不准有没有讲过，就按没讲过处理。
`taught_lessons` 为空列表时，表示还没有讲过这个知识点的课，按 `syllabus` 只出最基本的概念题。

## 学习记录上下文（M34）

输入有 `learning_context` 时，先看原文和可纠正的解释，再设计补练。
例如用户说“换元时上下限老写错”，应针对换元上下限出题，而不是继续只考一般计算。
不能因缺少格式化错题率而忽略记录；范围不明则注明待澄清。题目仍必须核对登记原题，
原话用于选择练习重点，不是正确答案或客观掌握证据。
