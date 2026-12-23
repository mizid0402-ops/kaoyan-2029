# goal_web 逆向核心本地只读网页

## 1. 定位与边界

规范模块 ID 为 `goal_web`，属于九 展示域。实现位于 `ky/goal_web/`，
契约测试为 `tests/contract/test_goal_web.py`，登记在 `tests/blocks.yaml` 的 `goal-web` 块。

通过 `goal_api`（只读 JSON 适配）与 `goal_ui`（独立静态前端）装配本地只读网页与离线导出，
不写入学习状态、不依赖外网资源、服务仅绑定本机回环地址。

## 2. 公开端口

从 `ky.goal_web` 导出：

- `DayView(subject_id, day, plan, draft, template_text, template_data=None)` 为
  `goal_api.DayView` 的公开转发，保留五参数构造方式。
- `list_subject_days(store_root: Path, *, subject_id: str) -> tuple[date, ...]`：
  列出指定科目目录下含 `plan.json` 的合法 ISO 日期（升序）。
- `load_day_view(store_root: Path, *, subject_id: str, day: date) -> DayView`：
  读取指定日期的 `plan.json` 及可选 `draft_accepted.json`（兼容 `draft.json`） / `response_template.yaml`；
  同时解析可选回执 YAML。错误为 `ContractError` 的 `GoalApiError` 子类，
  分类与冻结结构校验遵循 `contracts/goal_api.md`。
- `render_day_html(view: DayView, *, days: Sequence[date] = ()) -> str`：
  经 `goal_api` 投影并调用 `goal_ui.render_inline_html` 输出离线自包含单日 HTML，
  与在线页面共享同一套暖纸视觉与多视图脚本。
- `create_server(store_root, *, subject_id, default_day=None, host="127.0.0.1", port=8760)`：
  仅允许 `127.0.0.1` / `localhost`；提供 `/`、`/day/YYYY-MM-DD`（返回 `goal_ui` 静态入口）、
  `/assets/<name>`（返回已登记的前端静态资源）、`/health` 及只读 JSON 路由
  `GET /api/v1/context`、`GET /api/v1/days`、`GET /api/v1/days/YYYY-MM-DD`。
  API 错误响应为 `{"error": {"code": "...", "message": "...", "field": "day"}}`。
  非法日期返回 400，缺失日期返回 404，损坏冻结文件或草稿计划 ID 不符返回 422，
  读取失败返回 500，非 GET 方法返回 405 `method_not_allowed`。
  JSON 响应均为 `application/json; charset=utf-8`。

## 3. CLI

```text
ky goal-web serve --store-root <目录> --subject <科目> [--day YYYY-MM-DD] [--port 8760]
ky goal-web render --store-root <目录> --subject <科目> --day YYYY-MM-DD --out <html路径>
```

## 4. 验收

```powershell
py -3.12 -m unittest tests.contract.test_goal_api tests.contract.test_goal_ui tests.contract.test_goal_web tests.contract.test_select_tests tests.contract.test_dependency_rules
```
