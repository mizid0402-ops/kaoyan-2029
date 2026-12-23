# goal_ui 独立静态前端资源

## 1. 定位与边界

规范模块 ID 为 `goal_ui`，属于九 展示域。实现位于 `ky/goal_ui/`，
契约测试为 `tests/contract/test_goal_ui.py`，登记在 `tests/blocks.yaml` 的 `goal-web` 块。

按用户 2026-12-17 决议（D1=A 原生零构建、D2=B 宽屏左侧栏/窄屏顶部栏、D3=B 保留单日离线导出、
D4=A 首版纯只读、D5=A 用 Git 管理前端版本），`goal_ui` 仅包含静态 HTML/CSS/JS 与受控资源读取口：
- 不直接读取冻结文件或文件系统中的业务数据；
- 不依赖外网 CDN、不引入 Node.js 构建链；
- 在线模式通过 `HttpDataSource` 消费 `/api/v1/`，离线导出通过 `EmbeddedDataSource` 消费内嵌 JSON，
  两套模式共享同一套暖纸视觉与四视图脚本（今日概览、学习内容、历史计划、回执与自测）。

## 2. 公开端口

从 `ky.goal_ui` 导出：

- `list_assets() -> tuple[str, ...]`：返回已登记的前端静态资源相对路径清单。
- `asset_content_type(name: str) -> str`：返回对应资源的 UTF-8 MIME 类型；未知名称抛 `ContractError`。
- `read_asset(name: str) -> bytes`：按清单读取静态资源字节；未知名称或读取失败抛 `ContractError`。
- `render_inline_html(*, context, days_payload, day_payload) -> str`：
  将同一套 `style.css`、按声明顺序排列的脚本与 `window.__GOAL_EMBEDDED__` 打包为可双击/QuickLook
  直接打开的单日离线 HTML 字符串，并对 JSON 与脚本结束标签做安全转义。

## 3. 验收

```powershell
py -3.12 -m unittest tests.contract.test_goal_ui tests.contract.test_goal_web tests.contract.test_goal_api tests.contract.test_select_tests tests.contract.test_dependency_rules
```
