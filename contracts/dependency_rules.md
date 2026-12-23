# 包依赖规则（M22）

用户 2026-11-24 同意结构审查的顺序：不追求全图无环，只切无业务必要的反向依赖，并防止新增。

契约测试 `tests/contract/test_dependency_rules.py`，单位是 `ky/` 下的顶层包或模块（如 `ky.planner`、`ky.models`），
函数体内的 import、字面量 `__import__` / `import_module` 也算；运行时拼出的模块名看不到，不要用来绕过规则。

- R1：环内的边必须与测试里的 `CYCLE_EDGES` 完全相同。新增一条环边 → 失败；切掉一条 → 同时从清单删掉，清单只减不增。
- R2：跨包 import 以单个 `_` 开头的名字或子模块必须与 `PRIVATE_IMPORTS` 完全相同，同样只减不增（`AGENTS.md` 模块边界规则）。
- 清单里的都是 2026-11-24 已有的；要新增，先说明为什么不能走端口，由决策者改清单。

已切：`canonical_json_bytes` 从 M19 移到 `ky/file_io/canonical_json.py`（字节不变），计划 / 节奏 / 诊断 / 题库 / 今日 / 课表导入
不再为了算哈希依赖规划者，第二个环由 10 个包减到 7 个。
