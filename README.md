# TELOS · 以终为始

> **Begin with the end.**  
> 本地优先、目标驱动的个人学习引擎（原名 `kaoyan-2029`，现面向所有长期硬目标与整本教材学习场景开放）。

**[▶ 点击即用 · 在线体验（无需安装）](https://mizid0402-ops.github.io/telos/)** ·
[核心能力](#核心能力) ·
[快速上手](#快速上手) ·
[扫描教材起步](#4-从一本扫描教材起步交给-ai-直接接手) ·
[模块与文档](#模块与文档)

Python 3.12 · 本机单用户 · 文件存储 · 契约解耦 · 零构建暖纸前端

---

## 为什么做 TELOS

绝大多数学习工具只管“列清单”或让 AI 临时生成一段难以落地的计划。TELOS 的设计原则是**规则交给确定程序，内容交给 AI**：

- **AI 负责起草**：在严格契约（`contracts/`）边界内准备四段式讲义、练习变式与规划草稿；
- **确定性引擎负责控速**：从最终目标与截止日倒推阶段台阶、按课表计算每日时间预算、超负荷自动裁剪任务，并用 FSRS / 阶梯算法驱动复习；
- **暖纸网页负责阅读与结算**：零构建原生静态前端，支持在线体验、本机只读服务与单日离线 HTML 导出。

无论是**啃一整本专业教材、备考研究生/职业资格证，还是大学高强度期末攻坚**，只要有明确目标范围与截止日，都可以直接运行这套引擎。

> **数据与隐私边界**：本仓库仅包含可运行框架与 **100% 合成演示数据**。作者个人学习进度、课表、复习记录、真实教材/真题/词库资料均留在本地私有环境，不随公开仓库分发。详见 [公开发布说明](docs/公开发布说明.md)。

---

## 核心能力

| 能力域 | 说明 |
|---|---|
| **逆向目标核心（`goal_*`）** | 目标需求图（M81）、步进证据（M82）、训练选编（M83）、阶段台阶（M85）、逆向每日编排（`goal_daily`）、原子状态存储（`goal_store`）、任务单交付与回执结算（`goal_delivery`） |
| **独立暖纸网页（`goal_web` / `goal_ui`）** | 只读数据投影（`goal_api`）+ 暖纸色调四视图零构建静态前端（今日概览、学习内容、历史计划、回执与自测）；支持本机服务、单日离线 HTML 导出与多日静态演示站导出 |
| **预算与复习调度** | 分科预算、容量裁剪（`preflight`）、延期与积压、冻结与恢复（`resume`）、阶梯 / FSRS 间隔复习推进 |
| **课表与扫描教材接入** | 课表导入与可用时间推导、学习者偏好配置、扫描版教材目录与课后题起步指南 |

框架本身不会在未配置的情况下自动调用付费模型；所有核心读写均按 `contracts/` 下的端口契约校验（命令行入口 `ky` 保持向后兼容）。

---

## 快速上手

### 0. 零安装在线体验

直接打开 [**TELOS 在线合成演示站**](https://mizid0402-ops.github.io/telos/)（由本仓库 `examples/demo/goal_store` 中的两天纯合成数据自动构建），即可在浏览器内体验：
- **今日概览**：预算分配、截止日控速条与任务清单
- **学习内容**：四段式讲义（概念与直觉 / 原理与步骤 / 示范例题 / 迁移与易错点）与可展开参考答案
- **历史计划**：在 `2026-10-01` 与 `2026-10-02` 两天合成计划间自由切换
- **回执与自测**：交互勾选结果并一键复制结构化回执 YAML

### 1. 本地克隆并安装依赖

需要 **Python 3.12+**。克隆后在仓库根目录安装 [`pyproject.toml`](pyproject.toml) 中声明的依赖：

```powershell
git clone https://github.com/mizid0402-ops/telos.git
cd telos

py -3.12 -m pip install "beautifulsoup4>=4.13,<5" "datasette==0.65.4" "filelock>=3.20,<4" `
    "fsrs>=6,<7" "icalendar>=7,<8" "pypdf>=6,<7" "plotly>=6,<7" `
    "python-dateutil>=2.8,<3" "PyYAML>=6,<7" "requests>=2.32,<3" `
    "sqlite-utils>=4.2,<5" tzdata
```

macOS / Linux 可将 `py -3.12` 替换为 `python3.12`（或 `python3`）。如需扫描版教材 OCR，可额外安装：`rapidocr-onnxruntime>=1.4,<2`、`pypdfium2>=4,<6`。

### 2. 启动本机暖纸网页或导出静态演示

```powershell
# 方式 A：启动本机只读服务（浏览器打开 http://127.0.0.1:8760/）
py -3.12 -m ky goal-web serve --store-root examples/demo/goal_store --subject demo --port 8760

# 方式 B：导出多日自包含静态演示页（单个 HTML，双击即用）
py -3.12 -m ky goal-web render-demo --store-root examples/demo/goal_store --subject demo --out dist/index.html

# 方式 C：导出单日离线自包含 HTML
py -3.12 -m ky goal-web render --store-root examples/demo/goal_store --subject demo --day 2026-10-02 --out demo-day.html
```

### 3. 运行核心契约测试

```powershell
py -3.12 -m unittest tests.contract.test_goal_daily tests.contract.test_goal_store tests.contract.test_goal_delivery tests.contract.test_goal_api tests.contract.test_goal_ui tests.contract.test_dependency_rules
```

### 4. 从一本扫描教材起步（交给 AI 直接接手）

如果你手里只有一本**任意学科的教材扫描件（图片/PDF，没有真题卷子）**：
- 直接以**教材目录作为大纲**、以**每章课后习题作为训练与校验基准**；
- 把扫描件放进被 `.gitignore` 忽略的 `local-inputs/raw/` 后，直接对你的 AI 助手说：

> “请完整阅读 `docs/AI接手指南-扫描教材起步.md`，按里面的步骤接手，帮我用 `local-inputs/raw/` 里的扫描教材建表、校验、生成第一天学习单并启动本地网页。”

完整分步规程、最小 YAML 模板与排错表见 [**AI 接手指南：扫描教材起步**](docs/AI接手指南-扫描教材起步.md)。如需多科目/真题/课表配置（例如考研等典型多科备考场景），参考 [`kaoyan.workspace.yaml`](kaoyan.workspace.yaml) 与 [`contracts/workspace.md`](contracts/workspace.md)。

---

## 模块与文档

所有模块均通过 `contracts/` 中的公开端口交互，可按职责单独替换：

| 文档 | 说明 |
|---|---|
| [AI 接手指南（扫描教材起步）](docs/AI接手指南-扫描教材起步.md) | 仅有扫描件教材、无真题卷子时交给 AI 直接接手开跑的全流程 |
| [模块地图](docs/模块地图.md) | 全部域、模块职责、代码位置与定向验收命令 |
| [逆向每日编排](contracts/goal_daily.md) | 逆向核心的每日纯编排逻辑与通道规则 |
| [逆向状态存储](contracts/goal_store.md) | 阶段决议、冻结日计划与证据的原子存储 |
| [逆向每日交付](contracts/goal_delivery.md) | 任务单起草、交付、回执结算与月调 |
| [只读数据适配](contracts/goal_api.md) | 冻结目录读取与 `api_version: 1` JSON 投影 |
| [独立静态前端](contracts/goal_ui.md) | 暖纸四视图零构建静态资源规格 |
| [本地只读网页](contracts/goal_web.md) | `ky goal-web serve / render / render-demo` 装配与接口 |
| [工作区规格](contracts/workspace.md) | 科目、资料、个人配置与本地状态的登记方式 |
| [公开发布说明](docs/公开发布说明.md) | 隐私脱敏、资料边界与公开同步说明 |

---

## 限制与声明

- 本项目定位为**个人、本机、单用户**学习引擎；不承诺适用于公网多租户或高并发写入。
- 内置 `examples/demo/` 中的内容为完全虚构的通用合成样例，仅用于验证界面与接口运行，不代表真实考试资料或个人学习记录。
- 教材、大纲、试卷及参考答案的著作权归各自权利人所有，本仓库不提供任何原始资料下载包。
- 若在公开仓库中发现任何不应公开的文件、路径或摘录，欢迎通过 [Issue](https://github.com/mizid0402-ops/telos/issues) 告知。
