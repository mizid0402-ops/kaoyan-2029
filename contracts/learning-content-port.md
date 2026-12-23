# SW-LC01：可复制的学习内容核心

模块版本 1，原项目 `study_workspace/learning_content/`，当前实现
`ky/daily_learning_content/core/`；登记于 `reference.module_catalog`。

公开接口：`collect_sources`、`heading_violations`、`read_module_catalog`。
行为与源项目 `docs/maintainer/learning-content-port.md` 一致：来源顺序、首次读取理由、
去重前计数和独立结构化通道；纯文本章节检查；模块身份、接口、依赖和位置查询。
只依赖标准库，不访问源项目的路径、记录或状态。目录可独立复制或替换。

M36 提供科目、阶段、预算、知识目录、资料和正式存储；核心不调用模型，不代表教学正确。
上游迁移基线 `4383f263d06f150143328d5258d28db5fb72089e`。
源项目通过固定基线定向测试；考研验收见 `contracts/daily_learning_content.md`。
