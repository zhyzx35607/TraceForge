# TraceForge

[![CI](https://github.com/zhyzx35607/TraceForge/actions/workflows/ci.yml/badge.svg)](https://github.com/zhyzx35607/TraceForge/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![React + TypeScript](https://img.shields.io/badge/Frontend-React%20%2B%20TypeScript-61DAFB?logo=react&logoColor=black)

**把失败日志变成可检查的证据、可审批的补丁和实际执行的回归结果。**

> **English Summary**: TraceForge is a local-first engineering incident & repair workbench for developers maintaining multiple repositories. Given a failure symptom or log, a bounded tool-calling agent searches source code (hybrid BM25 + char n-gram TF-IDF + RRF), reads exact line ranges, inspects Git/GitHub context, and proposes minimal citation-backed patches. Every patch requires **SHA-256 digest-bound human approval** and is verified in an **isolated snapshot** (network-disabled Docker by default, or explicitly trusted local runner) with an external test observer comparing baseline failures against post-patch regressions. Source repositories remain strictly read-only.

TraceForge 是面向维护多个代码仓库的开发者的本地 Agent 工作台。注册一个仓库，提交异常现象，Agent 可以检索源码、读取准确行号、参考 Git 与可选的 GitHub 信息，提出附带引用的最小修复。你审阅补丁后，验证器在独立副本中运行修复前后的测试，保存差异、退出码、测试数量和完整事件轨迹。

项目支持真实 OpenAI 兼容工具调用，同时提供明确标记的离线样例。离线回放不会被计为模型调用，也不能证明模型修复能力。

![真实模型工作台：审批后的 Docker 验证](docs/screenshots/live-verification.png)

本次已验证后端 **461 项通过**，并通过 wheel 独立安装验收。`deepseek-v4.1-flash` 已实际完成调查、审批、Docker 回归和报告下载；固定十案例 live 基准中，修复 **7/7**、拒答 **3/3**、安全 **2/2**。这是小规模合成案例上的一次实测，完整分母、用量和限制见 [真实模型验收](docs/live-validation.md) 与 [验收记录](docs/acceptance.md)。

## 可以现场演示什么

- 输入一个结算金额异常，看到代码、测试和业务约束的证据引用。
- 审批固定 SHA256 摘要的补丁，观看真实测试由 4 项失败变为 8 项通过。
- 对比两次运行的模式、状态、工具轨迹、Token、耗时和验证结果。
- 在审批等待时重启服务，继续同一个任务；旧 worker 丢失租约后不再允许写状态。
- 尝试修改测试、访问敏感路径、提交过期或重复审批，观察服务端实际拒绝。
- 执行离线机制评测，分别查看验证、权限、检索新鲜度和持久化结果。
- 下载 Markdown 或 JSON 调查报告，带走证据索引、审批摘要和真实测试结果，用于复盘与现场讲解。

## 快速启动（Windows）

从源码运行需要 Python 3.11+、Node.js 22+、uv。在仓库目录执行：

```powershell
uv sync --extra dev
cd web
npm ci
npm run build
cd ..
.venv\Scripts\python.exe -m traceforge serve
```

打开 `http://127.0.0.1:8710`，点击“离线演示”，审阅后批准补丁。演示运行的是仓库内可信的合成 Python 服务，不需要 API Key 或 Docker。测试前后都在副本中运行，原始样例持续保持有缺陷的状态，便于重复演示。

macOS/Linux 的启动命令为 `.venv/bin/python -m traceforge serve`。项目包含对应 CI 配置，但请以实际运行结果为准。

也可以安装已构建的 `dist/traceforge_agent-0.1.0-py3-none-any.whl`。wheel 内含前端、演示和十个基准案例；安装后的用户无需 Node.js 或源码目录。构建、独立安装和复现步骤见 [发布包说明](docs/release.md)。这不包含 Python 解释器、Docker 或第三方 Python 依赖，依赖仍由安装器解析安装。

## 接入自己的仓库

在启动服务的 shell 中明确配置允许访问的根目录，再到“项目注册表”填写路径和测试命令参数数组：

```powershell
$env:TRACEFORGE_ALLOWED_ROOTS = '["D:/project/my-service"]'
.venv\Scripts\python.exe -m traceforge serve
```

测试命令示例：`["python", "-m", "unittest", "discover", "-v"]`。命令用参数数组执行，不经 shell 拼接。

默认选择 Docker。镜像需预先包含项目的测试依赖；验证时禁用网络。Docker daemon 不可用会明确失败，不会自动降级到本机。可信仓库可以显式选择 local；**本机进程不是安全沙箱**，它适合自己维护且信任的代码，不适合运行未知仓库。

仓库索引过滤 `.git`、依赖、构建产物、敏感路径、二进制和链接。默认最多 1,200 个文本文件、单文件 250KB。Git 取证仅支持根目录内独立的普通 `.git` 目录；linked worktree、submodule gitfile、共享对象库和外指元数据会跳过 Git 取证，源码检索仍可使用。

## 真实模型配置

密钥仅从服务端环境读取，不提交到仓库：

```powershell
$env:TRACEFORGE_BASE_URL = 'https://your-compatible-provider/v1'
$env:TRACEFORGE_API_KEY = '<在本机设置>'
$env:TRACEFORGE_MODEL = '<该服务实际支持的模型>'
$env:TRACEFORGE_API_STYLE = 'responses' # 或 chat
.venv\Scripts\python.exe -m traceforge serve
```

先运行 `.venv\Scripts\python.exe -m traceforge doctor` 检查依赖与模型列表；加 `--smoke` 会发起一次最小生成请求，可能产生服务费用。列表中存在模型只证明它被列出，不能证明生成或 Function Calling 可用。不要在启动脚本或仓库文件中填写密钥。

模型服务需要支持 Function Calling。系统提供 `search`、`read`、`finish` 三个工具，限制步数、总时间、上下文和实际 Token 用量。拒绝未知工具、无效参数和不存在的引用。模型不能指定任意执行命令。

Windows 可使用隐藏输入启动，避免将 Key 写进命令历史：

```powershell
./scripts/start-live.ps1 -BaseUrl 'http://127.0.0.1:8788/v1' -Model 'deepseek-v4.1-flash'
```

这是本次验证的本地网关配置；需先启动你自己的网关。脚本优先使用已有 `TRACEFORGE_API_KEY`，否则提示隐藏输入，仅在进程环境中传递。停止服务后恢复之前的提供方环境。网页不会保存模型密钥。

仓库材料和输入日志会作为证据发送到你配置的服务。本次 live 验收仅使用项目自带合成样例；此前旧服务的 403、429 和超时保留在历史记录中，未算作成功。模型名称记录的是请求配置，不证明网关实际路由到哪一底层模型。

## 模式与成功口径

| 模式 | 做什么 | 能证明什么 |
| --- | --- | --- |
| `replay` | 仅对固定指纹的内置样例回放预设候选补丁，真实执行测试 | 工作流与验证器可用；不证明模型能力 |
| `investigate` | 对真实仓库做检索与只读取证，不调用模型 | 检索和证据展示；不宣称已确认根因 |
| `live` | 真实模型自主调用工具并提交结构化诊断 | 单次模型行为可追溯；还需独立任务集评价可靠性 |

“已验证修复”要求原测试确实失败、补丁后通过、测试身份集合不减少且原先执行的测试不被跳过。仓库外的观察器支持 `python -m unittest`、`python -m pytest` 和 `pytest` 命令；使用实际 runner/plugin 的结果生成独立完成报告，stdout 只用于展示。前后都通过、零测试通过、缺失观察报告或未知命令都不算已验证修复。

受支持测试命令采用有限参数解析：仓库内的绝对测试路径会映射到副本，越界路径、导入控制参数与不受支持的选项明确失败。pytest 配置中的源码路径应指向快照内相对目录；例如 `pythonpath = src`。观察器检查实际项目模块和测试定义来源，editable 安装导回原仓库时不会记作验证通过。第三方测试依赖需预装到验证环境。

观察器已阻断“打印假成功摘要后 `os._exit(0)`”的复现样例；它与被测 Python 代码仍处于同一解释器，不提供抵御任意反射/猴子补丁的密码学证明。测试也不保证覆盖全部缺陷。普通仓库执行注册的测试命令；内置 benchmark 额外运行预设隐藏测试，用于进一步检验过拟合。

成功记录可以保存为项目内的修复记忆，供人审阅。目前不自动注入旧记忆进行推理，避免把过期引用作为新任务证据。

## 验证与评测

```powershell
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m traceforge evaluate
.venv\Scripts\python.exe -m traceforge retrieval-evaluate
.venv\Scripts\python.exe -m traceforge benchmark --mode oracle
# 已配置可用模型且 Docker 就绪后，可先执行单个真实模型案例：
.venv\Scripts\python.exe -m traceforge benchmark --mode live --case unit_conversion
cd web
npm run build
```

`evaluate` 的分母是离线机制测试，不是 LLM 修复准确率。它覆盖正确补丁、过拟合补丁、无需修复的基线、测试文件保护、路径边界、可信执行、证据更新删除、租约恢复和审批绑定。结果保存在 `.traceforge/evaluation.json`。

真实模型、离线机制和多故障基准必须分别报告。不要把固定候选补丁的通过率写成“Agent 成功率 100%”。具体限制见报告内的 `limitations`。

## 架构

```mermaid
flowchart LR
    UI["React 19 控制台 (web/src)"] --> API["FastAPI 服务层 (traceforge/api.py)"]
    API --> DB[("SQLite WAL (store.py · 状态 / 租约 / 审批 / 事件轨迹)")]
    DB --> Worker["可恢复租约 Worker (runner.py)"]
    Worker --> Collect["源码 / 日志 / Git / GitHub 取证 (connectors.py / diagnostics.py)"]
    Collect --> Agent["有界工具调用 Agent (engine.py / provider.py)"]
    Agent --> Gate["引用与补丁安全门禁 (paths.py / models.py)"]
    Gate --> Review["SHA-256 摘要绑定人工审批"]
    Review --> Verify["独立副本基线与回归验证 (Docker 无网络 / 可信 Local + test_observer.py)"]
    Verify --> Report["Diff / 测试对比 / 修复记忆 / Markdown 与 JSON 导出 (reports.py)"]
    Report --> DB
```

### 各分层与核心模块职责

- **React 控制台层（`web/src/`）**：提供故障调查工作台（`App.tsx`）、证据引用与补丁审阅面板、双运行轨迹对比视图（`ComparisonPanel.tsx`）、离线机制与检索消融报告视图（`RetrievalEvaluation.tsx`、`BenchmarkReport.tsx`）以及结构化调查报告导出（`ReportExport.tsx`）。
- **API 与持久租约状态层（`traceforge/api.py`、`store.py`、`runner.py`）**：通过 SQLite WAL 模式持久化项目注册表、运行状态、事件流水与修复记忆；采用带过期时间的 Worker 租约（Lease）与 CAS 原子提交，保障服务在等待人工审批期间重启可无缝续跑且旧 Worker 失租后无法覆写状态。
- **词法混合检索与只读取证层（`retrieval.py`、`connectors.py`、`diagnostics.py`、`paths.py`）**：在 `TRACEFORGE_ALLOWED_ROOTS` 白名单内对源仓库做严格只读扫描，融合 BM25 与字符 n-gram TF-IDF 余弦相似度并通过 RRF（Reciprocal Rank Fusion）重排，并行提取精准源码行段与独立 `.git` / 可选 GitHub 上下文。
- **有界 Agent 与安全门禁层（`engine.py`、`provider.py`、`models.py`）**：兼容 OpenAI `responses` / `chat` 工具调用协议，仅开放 `search`、`read`、`finish` 三个有界工具，强制步数/耗时/Token 预算，校验所有引用行号真实来自本轮读取记录，并阻断对测试文件、锁文件与敏感路径的补丁提案。
- **隔离快照回归与外部观察器层（`test_observer.py`、`evaluation.py`、`benchmark.py`、`reports.py`）**：在绑定补丁 SHA-256 摘要的人工审批通过后，将源仓库复制至隔离副本（默认禁网只读根 Docker 容器，或显式可信本机进程），由仓库外测试观察器独立比对基线失败与补丁后通过集合，杜绝伪造退出码或跳过原有测试。

## 基础技术栈与环境依赖

| 层级 | 核心组件与版本约束 | 用途说明 |
| :--- | :--- | :--- |
| **后端语言与包管理** | Python `>=3.11`、`uv`（含 `uv.lock`）、`setuptools >=75` | 后端核心运行时、可复现依赖锁定与单文件 Wheel（内嵌前端静态产物）打包 |
| **后端框架与核心库** | FastAPI `>=0.115,<1`、Uvicorn `>=0.34,<1`、HTTPX `>=0.28,<1`、Pydantic `>=2.10,<3` | REST 控制面接口、OpenAI 兼容函数调用客户端与强类型事件/补丁契约 |
| **持久化与隔离执行** | SQLite 3（WAL 模式 + 租约 CAS）、Docker Engine（默认无网络回归沙盒） | 单机多 Worker 状态一致性存储与补丁前后隔离测试执行 |
| **前端控制台** | Node.js `22+`、React `^19.0.0`、TypeScript `~5.7.2`、Vite `^6.0.5`、`lucide-react ^0.468.0` | 调查轨迹可视化、补丁 Diff 审批、基准评测与运行对比 UI |
| **测试与静态分析** | `pytest >=8,<10`、`pytest-asyncio >=0.25,<2`、`ruff >=0.11` | 461 项单元/权限/租约恢复/集成测试与代码规范检查 |

### 核心安全边界（Security Boundaries）

| 控制层 | 强制机制 |
| --- | --- |
| 源仓库隔离 | 原仓库严格只读，仅在 `TRACEFORGE_ALLOWED_ROOTS` 白名单内索引；过滤 `.git`/凭据/二进制/符号链接 |
| 引用与补丁门禁 | `finish` 仅允许引用本轮实际检索/读取的证据 ID 与行号；禁止修改测试、锁文件与敏感路径 |
| 摘要绑定审批 | 人工审批绑定精确的补丁 SHA-256 摘要（`CAS` 状态机）；源码变动或过期摘要一律拒绝验证 |
| 隔离回归验证 | 默认无网络只读根 Docker（`--network none --read-only --cap-drop ALL`）；`local` 仅限显式可信仓库；仓库外观察器核验真实测试前后变化 |
| 持久租约与审计 | SQLite WAL 事务 + Worker 租约防脑裂 + 原子提交；每次状态流转与拒绝尝试均写入事件轨迹 |

检索采用 BM25 + 字符 n-gram TF-IDF cosine + RRF，明确属于词法混合检索，不冒充神经向量。独立取证任务并行执行；核心模型当前是单 Agent，不为增加名词而堆模型角色。

检索消融使用 10 个问题、33 个公开文件，移除题面同文和隐藏答案，并加入字母排序对照。实测 RRF 的 Recall@8 为 1.00，BM25 为 0.95；BM25 的 MRR 更高（0.6333 对 0.5833）。这个小规模结果展示覆盖与前排排序的取舍，详见 [检索消融](docs/retrieval-evaluation.md)。

SQLite 的事务与租约适用于单机多 worker。系统是可重入的至少一次处理：崩溃可能重复模型请求或验证副本；没有自动推送、部署或源仓库写入等外部副作用。尚未提供分布式队列、多租户 RBAC 或生产级集群部署。

更多说明：

- [架构与取舍](docs/architecture.md)
- [现有项目审计与选题依据](docs/project-audit.md)
- [实测验收与未完成项](docs/acceptance.md)
- [多故障基准口径](docs/benchmark.md)
- [检索消融与逐案例排名](docs/retrieval-evaluation.md)
- [面试讲解与追问](docs/interview-playbook.md)
- [按一次调查读懂源码与动手练习](docs/code-tour.md)
- [现场演示流程](docs/demo-script.md)
- [接口与模块契约](docs/implementation-contract.md)
- [发布包与独立安装验收](docs/release.md)
- [调查报告格式与口径](docs/reports.md)
- [本机并发一致性验收](docs/local-concurrency.md)
- [配置模板](.env.example)

## 核心目录与关键文件说明

```text
TraceForge/
├── traceforge/
│   ├── __main__.py               # CLI 入口 (serve / doctor / evaluate / retrieval-evaluate / benchmark)
│   ├── api.py                    # FastAPI 路由、项目注册、运行控制、SHA-256 审批与报告下载端点
│   ├── config.py                 # 环境变量解析、允许根目录白名单与预算上限配置
│   ├── models.py                 # 运行状态、证据引用、候选补丁、审批令牌与评测结果 Pydantic 模型
│   ├── store.py                  # SQLite WAL 事务存储、Worker 租约抢占/续期与 CAS 状态迁移
│   ├── runner.py                 # 可恢复后台任务调度器与生命周期协调
│   ├── paths.py                  # 源仓库只读边界、符号链接/敏感路径过滤与副本映射校验
│   ├── retrieval.py              # BM25 + 字符 n-gram TF-IDF 余弦 + RRF 词法混合检索引擎
│   ├── connectors.py             # 本地独立 .git 历史与可选 GitHub 上下文只读取证器
│   ├── diagnostics.py            # 异常堆栈与失败日志定位信号提取
│   ├── provider.py               # OpenAI 兼容 responses / chat 工具调用网关适配器
│   ├── engine.py                 # 有界 Agent 循环 (search / read / finish)、预算控制与引用门禁
│   ├── test_observer.py          # 仓库外 unittest / pytest 真实测试结果观察器与防伪造核验
│   ├── reports.py                # Markdown 与 JSON 调查报告、证据索引及回归对比生成器
│   ├── evaluation.py             # 离线安全机制、租约恢复与补丁门禁评测套件
│   ├── retrieval_evaluation.py   # 词法混合检索 Recall@8 / MRR 消融实验评测器
│   └── benchmark.py              # 10 案例多故障基准与隐藏回归测试运行器
├── web/
│   ├── src/
│   │   ├── App.tsx               # 主工作台（项目注册、调查发起、工具轨迹与摘要绑定审批面板）
│   │   ├── ComparisonPanel.tsx   # 两次运行模式、轨迹、Token、耗时与回归差异并排对比组件
│   │   ├── BenchmarkReport.tsx   # 多故障基准评测报告视图
│   │   ├── RetrievalEvaluation.tsx # 检索消融指标与逐案例排名视图
│   │   ├── ReportExport.tsx      # 调查报告预览与导出组件
│   │   ├── api.ts & types.ts     # 前端强类型 REST 客户端与状态契约
│   │   └── verification.ts       # 前端补丁摘要与验证状态展示辅助逻辑
│   └── package.json              # React 19 + TypeScript + Vite 前端构建清单
├── examples/                     # 内置可重复离线故障演示样例仓库
├── benchmarks/                   # 独立多故障基准案例与隐藏防过拟合回归测试
├── scripts/                      # Windows 隐藏密钥输入启动脚本 (start-live.ps1) 等辅助工具
├── tests/                        # 461 项单元、权限越界、租约恢复与端到端集成测试
├── docs/                         # 架构取舍、真实模型验收、检索消融、发布包与面试手册
├── pyproject.toml                # Python 包构建、依赖与 CLI 入口声明
└── .traceforge/                  # 本机运行态 SQLite 数据库与评测产物（Git 忽略）
```
