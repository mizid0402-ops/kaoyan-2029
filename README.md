# 考研学习 AI 系统 · kaoyan-2029

**以目标为驱动、以契约与冻结文件为边界的本机个人备考学习框架。**

Python 3.12 · 本机单用户 · 文件存储 · 模块按端口解耦 · 零构建原生前端

AI 负责在既定契约内准备讲义草稿、练习变式与规划建议，确定性程序负责校验、冻结、进度控速与复习调度，
本地网页用于只读查看每日计划、学习讲义与交互填写学习回执。

[框架能力](#框架能力) · [快速上手](#快速上手) · [数据与发布边界](#数据与发布边界) ·
[模块与文档](#模块与文档) · [限制与声明](#限制与声明)

> **本仓库只发布可运行框架与 100% 合成演示数据。**
> 作者个人学习进度、课表、复习记录、真实教材/真题/词库资料，以及审查和开发过程文档均留在本地私有环境，不随公开仓库分发。
> 克隆后即可用内置合成示例直接启动本地网页与核心命令；**如果你手里只有一本教材扫描件、没有真题卷子，可直接把 [`docs/AI接手指南-扫描教材起步.md`](docs/AI接手指南-扫描教材起步.md) 交给任意 AI 助手接手开跑**。详见 [公开发布说明](docs/公开发布说明.md)。

## 框架能力

| 能力域 | 已提供的框架能力 |
|---|---|
| 逆向目标核心（`goal_*`） | 目标需求图（M81）、步进证据（M82）、训练选编（M83）、阶段台阶（M85）、逆向每日编排（`goal_daily`）、状态与原子存储（`goal_store`）、任务单交付与回执结算（`goal_delivery`） |
| 独立本地网页（`goal_web`） | 只读数据投影（`goal_api`）+ 暖纸色调四视图原生静态前端（`goal_ui`）：今日概览、学习内容、历史计划、回执与自测；支持在线本地服务与离线单日 HTML 导出 |
| 时间预算与复习调度 | 分科预算、容量裁剪（`preflight`）、延期与积压、冻结与恢复（`resume`）、阶梯 / FSRS 复习推进 |
| 课表与学习档案 | 课表导入暂存与可用时间推导、学习者画像与偏好配置、可选多执行档 AI 起草接口（M74） |

框架本身不会在未配置的情况下自动调用付费模型；所有核心读写均按 `contracts/` 下的端口契约校验。

## 快速上手

### 1. 克隆仓库并安装依赖

需要 **Python 3.12+**。克隆后直接在仓库根目录安装 [`pyproject.toml`](pyproject.toml) 中声明的依赖：

```powershell
git clone https://github.com/mizid0402-ops/kaoyan-2029.git
cd kaoyan-2029

py -3.12 -m pip install "beautifulsoup4>=4.13,<5" "datasette==0.65.4" "filelock>=3.20,<4" `
    "fsrs>=6,<7" "icalendar>=7,<8" "pypdf>=6,<7" "plotly>=6,<7" `
    "python-dateutil>=2.8,<3" "PyYAML>=6,<7" "requests>=2.32,<3" `
    "sqlite-utils>=4.2,<5" tzdata
```

macOS / Linux 可将 `py -3.12` 替换为 `python3.12`（或 `python3`）。
如需扫描版教材 OCR 能力，可额外安装可选依赖：`rapidocr-onnxruntime>=1.4,<2`、`pypdfium2>=4,<6`。

### 2. 启动新版暖纸本地网页（合成演示）

仓库内置了两天的纯合成演示数据 [`examples/demo/goal_store`](examples/demo/goal_store)（不含任何真实真题或个人记录），可直接启动本地只读网页：

```powershell
py -3.12 -m ky goal-web serve --store-root examples/demo/goal_store --subject demo --port 8760
```

终端提示启动后，在浏览器打开 `http://127.0.0.1:8760/`，即可浏览：
- **今日概览**：预算分配、截止日控速条、通道与任务清单
- **学习内容**：四段式讲义（概念与直觉 / 原理与步骤 / 示范例题 / 迁移与易错点）与可展开参考答案
- **历史计划**：在 `2026-10-01` 与 `2026-10-02` 两天合成计划间切换
- **回执与自测**：交互勾选结果并一键复制结构化回执 YAML

也可以直接导出单日离线自包含 HTML（无需启动服务即可用浏览器打开）：

```powershell
py -3.12 -m ky goal-web render --store-root examples/demo/goal_store --subject demo --day 2026-10-02 --out demo-day.html
```

服务仅绑定 `127.0.0.1` 回环地址，面向个人本机只读浏览，不提供公网或多人写入支持。

### 3. 试跑只读时间预算与复习裁剪

```powershell
py -3.12 -m ky preflight --config tests/fixtures/config/config-minimal.yaml `
    --items tests/fixtures/reviews/reviews-overloaded.yaml --date 2026-09-12
```

该命令完全只读，使用 `tests/fixtures/` 中的合成样例计算当天复习软/硬上限与新学预算，不写入任何学习状态。

查看全部 CLI 子命令：

```powershell
py -3.12 -m ky --help
```

### 4. 运行核心合成测试

公开仓库附带契约测试与合成样例，克隆后可直接运行不依赖本地私有资料的逆向核心与展示层测试：

```powershell
py -3.12 -m unittest tests.contract.test_goal_daily tests.contract.test_goal_store tests.contract.test_goal_delivery tests.contract.test_goal_api tests.contract.test_goal_ui tests.contract.test_dependency_rules
```

注：部分测试依赖用户自备的本地资料目录（`data/`）或本地开发仓库的历史基线提交，在干净的公开克隆中不会作为默认启动条件。

### 5. 开始你自己的教材任务（直接交给 AI 接手）

如果你手里只有一本**教材扫描件（图片/扫描件，没有真题卷子）**，且考试范围是整本书：
- 直接以**教材目录作为大纲**、以**每章课后习题替代真题卷子**，无需手动研究复杂配置；
- 把扫描件（目录页 + 前 1–2 章课后习题页）放到被 `.gitignore` 忽略的 `local-inputs/raw/` 后，直接对你的 AI 助手说：

> “请完整阅读 `docs/AI接手指南-扫描教材起步.md`，按里面的步骤接手，帮我用 `local-inputs/raw/` 里的扫描教材建表、校验、生成第一天学习单并启动本地网页。”

完整分步规程、经实测验证的最小 YAML 模板与排错表见 [**AI 接手指南：扫描教材起步**](docs/AI接手指南-扫描教材起步.md)。

如需对接更复杂的多科目/真题/课表配置，可参考 [`kaoyan.workspace.yaml`](kaoyan.workspace.yaml) 与 [`contracts/workspace.md`](contracts/workspace.md)。

## 数据与发布边界

| 内容类别 | 公开仓库处理方式 |
|---|---|
| 框架源码（`ky/`）、端口规格（`contracts/`）、通用工具（`tools/`）、提示词（`prompts/`） | 保留 |
| 合成演示数据（`examples/demo/`）与合成测试样例（`tests/fixtures/`） | 保留，供开箱启动与契约验证 |
| 真实知识树、真题索引、题型结构、词库、权重、来源台账与教材扫描件 | 仅留本地，不随公开仓库分发 |
| 个人课表、学校信息、学习进度、计划状态、复习队列、回执与暂存区 | 仅留本地私有环境，不进公开仓库 |
| 审查报告、交接文档、阶段记录、本地执行规则与派发配置 | 开发过程产物，不随公开仓库分发 |

详见 [公开发布说明](docs/公开发布说明.md)。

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
| [本地只读网页](contracts/goal_web.md) | `ky goal-web serve / render` 装配与接口 |
| [工作区规格](contracts/workspace.md) | 科目、资料、个人配置与本地状态的登记方式 |
| [公开发布说明](docs/公开发布说明.md) | 隐私脱敏、资料边界与公开同步说明 |

## 限制与声明

- 本项目定位为**个人、本机、单用户**学习框架；不承诺适用于公网部署、多租户或高并发写入。
- 内置 `examples/demo/` 中的内容为完全虚构的通用演示样例，仅用于验证界面与接口运行，不代表真实考试资料或个人学习记录。
- 教材、大纲、试卷及参考答案的著作权归各自权利人所有，本仓库不提供任何原始资料下载包。
- 若在公开仓库中发现任何不应公开的文件、路径或摘录，欢迎通过 [Issue](https://github.com/mizid0402-ops/kaoyan-2029/issues) 告知，维护者会及时核实清理。
