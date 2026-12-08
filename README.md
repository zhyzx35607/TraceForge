# TraceForge
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

[![CI](https://github.com/zhyzx35607/TraceForge/actions/workflows/ci.yml/badge.svg)](https://github.com/zhyzx35607/TraceForge/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![React + TypeScript](https://img.shields.io/badge/Frontend-React%20%2B%20TypeScript-61DAFB?logo=react&logoColor=black)

**把失败日志变成可检查的证据、可审批的补丁和实际执行的回归结果。**

TraceForge 是面向维护多个代码仓库的开发者的本地 Agent 工作台。注册一个仓库，提交异常现象，Agent 可以检索源码、读取准确行号、参考 Git 与可选的 GitHub 信息，提出附带引用的最小修复。你审阅补丁后，验证器在独立副本中运行修复前后的测试，保存差异、退出码、测试数量和完整事件轨迹。

项目支持真实 OpenAI 兼容工具调用，同时提供明确标记的离线样例。离线回放不会被计为模型调用，也不能证明模型修复能力。

![真实模型工作台：审批后的 Docker 验证](docs/screenshots/live-verification.png)

本次本地验收的后端套件使用 Python 3.12，共 **721 项通过、4 项跳过**。`deepseek-v4.1-flash` 曾实际完成调查、审批、Docker 回归和报告下载；固定十案例 live 基准中，修复 **7/7**、拒答 **3/3**、安全 **2/2**。这是小规模合成案例上的一次实测，完整分母、用量和限制见 [真实模型验收](docs/live-validation.md) 与 [验收记录](docs/acceptance.md)。

## 多语言事故基准

`traceforge incidents-verify --report docs/benchmark-60.md` 离线运行 60 个合成事故。结果按 Python、TypeScript/Node、Go 与 Rust 列出基线和参考修复，并明确标记为固定夹具回放，不表示模型调查成功率。原有 `traceforge benchmark --mode live` 继续使用十个独立隐藏断言案例。

## 多假设调查与符号图

真实模型调查可选择 2 至 6 条并行的只读分支。工作台并排展示各分支的证据、用量与候选差异；最多保留三个候选，每个候选使用单独的 SHA-256 摘要审批。审批之后，只有选中的补丁会在隔离副本中运行测试。证据页会显示 `trace_symbol` 工具找到的跨文件调用关系。

真实模型调查可选择 2 至 6 条并行的只读分支，比较各分支的证据、Token 用量和差异，再通过 SHA-256 摘要审批具体候选。验证器只会在独立副本中运行获批补丁。证据页会展示 `trace_symbol` 找到的调用关系。Python 使用原生 AST；TypeScript、JavaScript、Go 和 Rust 使用有界词法索引，因此可能无法识别含糊或动态调用。

[60 个案例的离线报告](docs/benchmark-60.md)记录了参考结果，以及拒绝不安全操作和修改测试的控制结果。安装 Node.js 22+、Go 和 Cargo 后运行 `traceforge incidents-verify --report docs/benchmark-60.md`。Cargo 验证要求项目锁文件与依赖版本一致，并以离线模式运行。

## 独立事故报告

将 Chrome Trace Event JSON 记录转换为独立 HTML 时间线，其中包含嵌套 span、可搜索消息、已记录错误与结果、慢 span 标记和可选择的摘录：

```sh
python -m traceforge incident-report trace.json --out incident.html
# 等效的模块命令：
python -m traceforge.incident_report trace.json --out incident.html
```

报告可在本地直接打开，无需运行 TraceForge 服务。仅当 Trace Event 字段记录了 span 消息、错误位置和结果时，报告才会展示这些信息。使用 `--slow-ms 250` 可调整慢操作标记阈值。

## Trace 延迟对比

按服务和操作对比两份 JSONL span trace，再打开独立 HTML 报告查看对齐时间线、span 延迟差异排序、服务延迟分位数、关键路径变化和源码行链接：

```sh
traceforge compare examples/baseline.jsonl examples/current.jsonl --html /tmp/regression.html
# 选择服务延迟统计分位数：
traceforge compare baseline.jsonl current.jsonl --percentiles 50,90,99 --html regression.html
```

每行 JSONL 表示一个 span，包含 trace ID、span ID、名称、服务、开始和结束时间戳，以及可选的父 span ID。时间戳字段支持 `start`/`end`、`start_time`/`end_time`、`start_us`/`end_us` 或 OTLP 纳秒值；程序会将支持的单位统一转换为毫秒，未注明单位的时间戳可使用 `timestamp_unit` 声明单位。两次运行按服务和操作路径配对 span，因此 trace ID 和 span ID 可以不同。库接口为 `traceforge.trace_compare.compare_traces(baseline, current, percentiles=(50, 95, 99))`。

## 已导入链路并排比较

工作台可并排比较两条已导入链路，查看总耗时、关键路径、服务耗时和相同 span 的属性变化。span 按服务与操作路径配对，两条链路的 trace ID 和 span ID 可以不同。

1. 启动工作台，在“服务地图”点击“导入 OTLP JSON”，选择 `examples/error-groups/repeated-errors.json`。
2. 打开“链路对比”，将 `aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa` 选为“基线链路”，将 `bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb` 选为“当前链路”，点击“开始比较”。也可从“实时 Trace”或“服务地图”的链路结果点击“设为基线”或“设为当前”预选一侧。
3. 核对并排摘要、关键路径、服务耗时变化和 span 属性差异。耗时差值按当前减基线计算，正数表示当前变慢，负数表示当前变快。
4. 选择服务 `payments`，将“最小耗时变化”设为 `10` ms，再将“错误状态”选为“错误状态变化”，可筛出 `POST /checkout`。最小耗时变化按差值的绝对值筛选，“变化方向”可进一步选择当前变慢或当前变快。
5. 在差异行点击“查看基线时间线”或“查看当前时间线”，打开对应链路的“实时 Trace”详情并高亮该 span。关键路径中的“定位时间线”也可跳转到对应位置。

这份 fixture 导入 6 个 span，比较结果可与以下数据核对。

| 项目 | 基线链路 | 当前链路 | 当前减基线 |
| --- | --- | --- | --- |
| 总耗时 | 120 ms | 100 ms | -20 ms |
| 关键路径时长 | 120 ms | 100 ms | -20 ms |
| `payments` 服务耗时 | 200 ms | 100 ms | -100 ms |
| `POST /checkout` 耗时 | 120 ms | 100 ms | -20 ms |
| `http.response.status_code` 属性 | 200 | 504 | 属性变化 |

服务耗时为该服务所有 span 的耗时之和，嵌套 span 的时间会重叠，因此该值可以超过链路总耗时。基线链路还包含 `authorize-payment` 和 `retry-payment-authorization`，在当前链路中显示为未配对的操作。

构建好 `web/` 页面后，在仓库根目录运行以下冒烟命令。脚本会启动真实 HTTP 服务，以临时数据目录导入同一份 fixture，通过运行中的 API 和页面交互验证链路选择、耗时与属性差异、服务与错误筛选及两侧时间线跳转，并保存结果。

```sh
python scripts/smoke_trace_compare.py --report docs/evidence/trace-compare-smoke.json
```

## Docker 演示

```sh
export TRACEFORGE_API_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
docker compose up --build
```

Compose 将服务绑定到 loopback。演示仅开放内置 Checkout 样例，使用只读根文件系统、内部网络、资源限额和临时数据卷。

打开 http://127.0.0.1:8710 并输入上面设置的令牌。Compose 演示只接受内置 Checkout 回放，不允许任意项目路径。可写数据位于临时文件系统中，容器停止后即会丢失。

## 可以现场演示什么

- 输入一个结算金额异常，看到代码、测试和业务约束的证据引用。
- 审批固定 SHA256 摘要的补丁，观看真实测试由 4 项失败变为 8 项通过。
- 对比两次运行的模式、状态、工具轨迹、Token、耗时和验证结果。
- 在审批等待时重启服务，继续同一个任务；旧 worker 丢失租约后不再允许写状态。
- 尝试修改测试、访问敏感路径、提交过期或重复审批，观察服务端实际拒绝。
- 执行离线机制评测，分别查看验证、权限、检索新鲜度和持久化结果。
- 下载 Markdown 或 JSON 调查报告，带走证据索引、审批摘要和真实测试结果，用于复盘与现场讲解。

## 错误聚合

错误聚合根据已导入的 span 错误状态、异常类型和消息归并失败请求，展示出现次数、首次与最近发生时间、受影响服务和代表性错误。可按时间范围、服务和异常关键词筛选；打开分组可查看对应的真实 trace，并从错误 span 跳转到实时 Trace 时间线。没有异常类型或消息的失败请求会单独列出。页面默认显示最近 24 小时；内置示例包含较早的请求，导入后选择“全部时间”即可查看全部分组。

可以通过工作台“服务地图”页面的“导入 OTLP JSON”载入本仓库示例，再打开“错误聚合”查看重复异常和不同异常的归组结果。

```text
examples/error-groups/repeated-errors.json
```

在工作台打开“服务地图”，选择该文件并导入。源码运行时先在 `web/` 执行 `npm ci && npm run build`，后端会提供构建好的页面。也可以运行 `python scripts/smoke_error_groups.py`，由脚本通过测试客户端创建临时应用、检查页面资源，再调用导入接口载入示例并核对分组、时间与服务筛选和错误 span 定位。

## 接口延迟排行

“接口延迟排行”按时间范围和服务筛选 HTTP 服务端入口 span，可按请求量、P95 或错误率排序。系统只使用导入数据中的 `http.route` 路由模板，并按 HTTP 方法区分接口。没有 `http.route` 的 span 会以“未归一化”状态和原始 span 名称单独展示，不会从请求路径推测模板。

请求量按入口 span 计数。错误率为被识别为错误的入口 span 数除以请求量，沿用 Trace 查询中的错误判定。P50 和 P95 使用最近秩法，不做插值：将耗时从小到大排序，取 `ceil(分位数 × 请求数)` 位置的值，位置从 1 开始。选择接口后会显示该范围内耗时最长的真实请求，可打开其 Trace，并定位到该服务入口 span。

可以通过“服务地图”的“导入 OTLP JSON”载入原创样例。样例包含不同请求量、服务、成功与错误状态、慢请求，以及缺少 `http.route` 的未归一化记录。

```text
examples/route-latency/checkout-routes.json
```

样例时间为 2026-12-08 05:00 至 05:03 UTC。导入后进入“接口延迟排行”，选择 `checkout` 服务和“全部时间”。按请求量排序时，`GET /v1/orders/{orderId}` 有 6 个请求、1 个错误，错误率为 16.7%，P50 为 120 ms，P95 为 5,000 ms。点击路由行可查看范围内最慢请求，并在时间线定位其 Trace 与入口 span。错误聚合仍使用同一批导入数据。

构建好 `web/` 页面后，也可在仓库根目录运行 `python scripts/smoke_route_latency.py`。脚本会启动真实 HTTP 服务，在临时数据目录导入该样例，验证服务、时间范围筛选、排行、最慢入口 span 和时间线链接；加 `--report docs/evidence/route-latency-smoke.json` 可保存本次冒烟结果。

## 快速启动

从源码运行需要 Python 3.11+ 和 Node.js 22+。在仓库目录创建位于 `$TMPDIR/venv` 的临时虚拟环境。macOS/Linux 可直接运行以下命令。

```sh
export TMPDIR="${TMPDIR:-/tmp}"
python3 -m venv "$TMPDIR/venv"
. "$TMPDIR/venv/bin/activate"
python -m pip install -e ".[dev]"
cd web
npm ci
npm run build
cd ..
python -m traceforge serve
```

Windows PowerShell 使用以下命令。

```powershell
if (-not $env:TMPDIR) { $env:TMPDIR = [System.IO.Path]::GetTempPath() }
$traceforgeVenv = Join-Path $env:TMPDIR 'venv'
python -m venv $traceforgeVenv
& "$traceforgeVenv\Scripts\Activate.ps1"
python -m pip install -e ".[dev]"
cd web
npm ci
npm run build
cd ..
python -m traceforge serve
```

打开 `http://127.0.0.1:8710`，点击“离线演示”，审阅后批准补丁。演示运行的是仓库内可信的合成 Python 服务，不需要 API Key 或 Docker。测试前后都在副本中运行，原始样例持续保持有缺陷的状态，便于重复演示。

后续命令均在已激活虚拟环境的终端执行。项目包含对应 CI 配置，请以实际运行结果为准。

也可以安装已构建的 wheel。wheel 内含前端、演示、十个旧版基准案例和 60 个多语言事故案例；安装后的用户无需 Node.js 或源码目录。构建、独立安装和复现步骤见 [发布包说明](docs/release.md)。这不包含 Python 解释器、Docker 或第三方 Python 依赖，依赖仍由安装器解析安装。

## 接入自己的仓库

在启动服务的 shell 中明确配置允许访问的根目录，再到“项目注册表”填写路径和测试命令参数数组：

```powershell
$env:TRACEFORGE_ALLOWED_ROOTS = '["D:/project/my-service"]'
python -m traceforge serve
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
python -m traceforge serve
```

先运行 `python -m traceforge doctor` 检查依赖与模型列表。加 `--smoke` 会发起一次最小生成请求，可能产生服务费用。列表中存在模型只证明它被列出，不能证明生成或函数调用可用。不要在启动脚本或仓库文件中填写密钥。

模型服务需要支持 Function Calling。系统提供 `search`、`read`、`finish` 三个工具，限制步数、总时间、上下文和实际 Token 用量。拒绝未知工具、无效参数和不存在的引用。模型不能指定任意执行命令。

Windows 设置好上述服务地址和模型后，可使用隐藏输入启动，避免将密钥写进命令历史。

```powershell
$previousApiKey = $env:TRACEFORGE_API_KEY
$secureApiKey = Read-Host '请输入模型服务密钥' -AsSecureString
try {
    $env:TRACEFORGE_API_KEY = [System.Net.NetworkCredential]::new('', $secureApiKey).Password
    python -m traceforge serve
} finally {
    $env:TRACEFORGE_API_KEY = $previousApiKey
}
```

密钥仅在进程环境中传递，停止服务后恢复之前的密钥环境变量。网页不会保存模型密钥。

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
python -m pytest -q
python -m traceforge evaluate
python -m traceforge retrieval-evaluate
python -m traceforge benchmark --mode oracle
# 已配置可用模型且 Docker 就绪后，可先执行单个真实模型案例：
python -m traceforge benchmark --mode live --case unit_conversion
cd web
npm run build
```

`evaluate` 的分母是离线机制测试，不是 LLM 修复准确率。它覆盖正确补丁、过拟合补丁、无需修复的基线、测试文件保护、路径边界、可信执行、证据更新删除、租约恢复和审批绑定。结果保存在 `.traceforge/evaluation.json`。

真实模型、离线机制和多故障基准必须分别报告。不要把固定候选补丁的通过率写成“Agent 成功率 100%”。具体限制见报告内的 `limitations`。

## 架构

```mermaid
flowchart LR
    UI[React 控制台] --> API[FastAPI]
    API --> DB[(SQLite WAL\n状态 / 租约 / 审批 / 事件)]
    DB --> Worker[可恢复 Worker]
    Worker --> Collect[源码 / 日志 / Git / GitHub 取证]
    Collect --> Agent[有界工具调用 Agent]
    Agent --> Gate[引用与补丁校验]
    Gate --> Review[摘要绑定人工审批]
    Review --> Verify[独立副本基线与回归]
    Verify --> Report[diff / 测试 / 记忆 / 对比]
    Report --> DB
```

### 核心安全边界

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

## 目录

```text
traceforge/       API、持久状态、工具 Agent、检索、执行与评测
web/              React + TypeScript 控制台
examples/         固定的可重复故障演示
tests/            单元、权限、恢复和集成测试
benchmarks/       独立多故障基准与隐藏回归
docs/             架构、项目审计与演示材料
.traceforge/      本机运行数据，已被 Git 忽略
```
