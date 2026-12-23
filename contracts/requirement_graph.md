# M81 要求图（requirement graph）

按结果往回推：从目标题的某一步出发，沿各解法的显式前置关系往下追溯，找到学习者今天能开始学的入口。

## 文件格式

UTF-8 YAML，一个文件一张图。示例：

```yaml
schema_version: 1
kind: requirement_graph
subject_id: example
graph_id: cache-direct-mapped
revision: 1
requirements:
  - id: r.cache.block-number
    knowledge_point_id: example.cache.item-02
    action: 给定主存地址和块大小，求块号
    condition: 容量、块大小、地址都直接给出
    hints: none
    pass_anchor: 块号数值正确，并写出除法依据
    prerequisites: []
  - id: r.cache.line-index
    knowledge_point_id: example.cache.item-03
    action: 由块号和行数求行号
    condition: 块号、行数已给出
    hints: none
    pass_anchor: 行号正确
    prerequisites:
      - requirement: r.cache.block-number
        why: 不会求块号就没有行号的输入
targets:
  - id: t.cache-conflict.s3
    source: {question_ref: "exam:example-cache", step: 3}
    task: 块大小改变后，判断两个地址是否仍冲突
    verification: unchecked
    solutions:
      - id: main
        requires:
          - requirement: r.cache.line-index
            why: 冲突与否取决于两地址的行号是否相同
```

- 每层映射恰有示例对应的字段，拒绝重复键、缺键和未知键。`schema_version` 必须是整数 1，
  `kind` 固定为 `requirement_graph`，`revision`、`source.step` 是 ≥ 1 的整数（不接受布尔）。
- 文本字段去掉首尾空白后必须非空，校验不改写原文；`hints` 只接受 `none` 或 `allowed`，
  `verification` 只接受 `unchecked` 或 `checked`。`subject_id` 必须与调用方传入的科目相等。
- `requirements`、`targets`、`solutions`、`requires` 都是非空列表，`prerequisites` 可以为空。
  要求和目标的 ID 合起来在全图唯一；解法 ID 在所属目标内唯一。
- 每条边的 `requirement` 必须指向本图中的要求，同一边列表不能重复引用。`requires` 和
  `prerequisites` 各自列出全部必须满足的要求（AND）；同一目标的解法任选其一（OR）。前置关系不能有环。
- `knowledge_point_id` 必须在给定的生效知识树里，且不在 `LearnableTree.trackers` 中。
  树只提供知识点 ID 的合法性，不用树的父子关系或顺序推断要求之间的边。

## 公开端口

从 `ky.requirement_graph` 导入。返回的记录为 frozen dataclass，列表转成元组并保持文件顺序。

- `load_graph(path: Path, *, subject_id: str, tree: LearnableTree) -> RequirementGraph`：
  读取一份图文件，拒绝重复 YAML 键，再调用 `validate_graph`。读文件或解析失败时路径为文件路径。
- `validate_graph(raw: object, *, subject_id: str, tree: LearnableTree, source: str = "<graph>")`
  `-> RequirementGraph`：校验已解析的数据，不读文件。根不是映射时用 `source` 定位，
  其余形状和语义错误用 `requirements[1].prerequisites[0].requirement` 等字段路径定位。
  有环时路径指向环上的一条边，消息列出环上的 ID。
- `trace(graph: RequirementGraph, target_id: str, *, verified: Collection[str] = ())`
  `-> tuple[SolutionTrace, ...]`：输入为已校验的图。对目标的每个解法按文件顺序返回一个
  `SolutionTrace(solution_id, to_learn, entries)`，后二者为要求 ID 的元组。
  - 从解法的 `requires` 沿显式前置关系走。遇到 `verified` 中的要求时在该路径停下，
    不收录这条要求，也不再追溯它的前置。
  - `to_learn` 去重，前置在前：先输出当前整层可学的要求，再输出下一层；同层按要求的文件顺序。
    `entries` 只包含其中没有前置、或所有直接前置都已验证的要求，按要求的文件顺序。
  - 解法的所有直接要求均已验证时，两个元组都为空。目标的 `verification` 不影响追溯。
  - 目标不存在在 `target_id` 报错；`verified` 含不属于本图要求的 ID 时在 `verified` 报错。
- `coverage_gaps(graph: RequirementGraph, *, tree: LearnableTree) -> CoverageGaps`：
  纯计算端口，按 `tree.leaves` 原序将可学叶子节点划分为 `covered_leaves`（至少被图中一条要求的 `knowledge_point_id` 命中）与 `uncovered_leaves`（未命中），并给出 `total_leaves`。参数类型非法时在 `graph` 或 `tree` 报错。

端口校验失败均抛带路径的 `ky.models.ContractError`。

## 只读命令行

```text
ky req-graph check --subject <科目> --graph <文件> [--workspace <注册表>]
ky req-graph trace --subject <科目> --graph <文件> --target <id>
                   [--verified <id> ...] [--json] [--workspace <注册表>]
ky req-graph gaps --subject <科目> --graph <文件> [--json] [--workspace <注册表>]
```

按 M0 规则查找与加载工作区，从 `reference.knowledge_trees.<科目>` 取生效知识树，
按该科目档案的 `tree_grammar` 构造 `LearnableTree`。未登记知识树在该注册表键报错。
成功退出 0；契约错误向标准错误输出 `字段路径: 消息`，退出 2。

`check` 打印一行要求数与目标数。`gaps` 只读对照生效知识树可学叶子与要求图覆盖情况，默认打印汇总与未覆盖叶子清单，`--json` 输出机器可读映射。`trace` 逐解法打印 `to_learn` 与 `entries`；
`--verified` 后可跟一个或多个要求 ID，也可重复指定，全部合并。`--json` 输出如下形状（ID 集合为数组）：

```json
{"target":"t.cache-conflict.s3","solutions":[
  {"solution_id":"main","to_learn":["r.cache.block-number","r.cache.line-index"],
   "entries":["r.cache.block-number"]}
]}
```

## 不做

不做 AI 起草、存储与版本发布，不增加注册表键，不核验题目来源，不做作答与选题。
