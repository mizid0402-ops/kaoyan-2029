# 独立学习内容核心

2026-10-12 从 Study Workspace 抽取。只有标准库依赖，可整目录复制到其他项目。

模块接口查询：`py -3.12 -m ky workspace modules --module SW-LC01`。
`collect_sources` 的选择回调是关键字专用参数，调用示例：

```python
from pathlib import Path

from ky.daily_learning_content.core import collect_sources

sources, counts, structured = collect_sources(
    Path("."), ("today",),
    select_paths=lambda selector: [],
    structured_fields={},
    select_structured=lambda selector: [],
    reason_for=lambda selector, path: "selected for today",
)
```

- `collect_sources`：调用宿主的选择器，按次序汇集来源、去重、保留读取理由与选择数量；
  结构化状态与可读文件分开返回。
- `heading_violations`：校验正文使用的章节及必需章节；不读取工作区，也不决定异常类型。

宿主负责时间预算、知识点、资料选择、具体生成提示、AI 调用和正式保存。
原项目的 `context_builder.py` 与 `template_contracts.py` 是宿主适配器。
本模块不携带 `.study`、个人记录、周关闭、恢复或能力图谱。

教学内容结构来源：`.study/templates/daily_log.md` 的“今日关键内容”“材料、案例或示范观察”
“渐进实践”“今日完成标准”。接入新项目时据此建立宿主自己的内容契约，
不能把本模块当成现成课程或自动教学模型。

迁移基线固定为 `4383f263d06f150143328d5258d28db5fb72089e`；
`tests.test_learning_content` 对照旧提交的来源装配与正文检查行为。
