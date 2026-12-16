# TraceForge

[![许可证：MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![CI](https://github.com/zhyzx35607/TraceForge/actions/workflows/ci.yml/badge.svg)](https://github.com/zhyzx35607/TraceForge/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![React + TypeScript](https://img.shields.io/badge/前端-React%20%2B%20TypeScript-61DAFB?logo=react&logoColor=black)

**TraceForge 是一个本地优先的工程事故工作台：从链路和日志中定位问题，并用可追溯的证据验证修复。**它可以导入并筛选 OpenTelemetry 链路、保存和分享常用查询、比较链路性能；也可以检查代码仓库，生成带证据引用的修复建议，经人工审批后在隔离副本中运行测试。

![真实模型工作台：审批后的 Docker 验证](docs/screenshots/live-verification.png)

## 功能亮点

- **复用链路筛选。** 在“服务地图”按服务、关键词、状态和时间范围筛选，保存为命名查询，之后一键恢复并查询最新数据。可以重命名、删除查询，复制分享链接，或导出匹配链路的 JSON/CSV 摘要。
- **查看服务依赖与调用热度。** 从已导入的真实链路生成有向服务调用图，查看调用次数、错误数和客户端耗时，按时间范围和服务筛选并缩放图形；从调用关系可打开相关 Trace 的时间线与请求详情。
- **排查 Trace。** 导入 OTLP JSON，查看服务地图、链路详情、服务耗时汇总、重复错误分组和接口延迟排行，从匹配结果跳转到对应链路时间线。
- **用火焰图和瀑布图定位耗时调用。** 按时间与父子关系查看跨度，搜索名称或服务、缩放并定位调用，检查总耗时与独占耗时；瀑布图还会把嵌套和并行区间放在同一时间轴上，并支持点击查看跨度详情。
- **重放链路请求。** 在请求详情中按 trace 记录生成 cURL、Python 或 JSON 示例，可编辑请求字段并复制命令；敏感请求头默认隐藏，选择保留时只输出环境变量占位符。
- **记录步骤排查注释。** 在 Trace 时间线的具体 span 上新增、编辑或删除注释，记录观察和后续处理事项；注释会显示时间信息，并随故障报告导出，方便团队共享上下文。
- **生成故障分析报告。** 从链路详情预览请求信息、耗时概览、异常调用和链路时间线，并下载简体中文 Markdown，便于贴入问题跟踪单或分享给团队。
- **分享排查报告。** 在链路详情预览并导出独立 HTML 报告，保留时间线、请求信息和错误摘要，可在预览中选择隐藏敏感字段。下载内容与预览一致，接收者无需登录 TraceForge 即可打开。
- **比较已导入链路。** 选择两次已保存的追踪运行，查看总耗时、服务和步骤变化，并打开或下载独立 HTML 对比报告；也可用命令行比较 JSONL trace。
- **检查代码并验证修复。** 搜索源码、读取准确行号、参考 Git 和可选的 GitHub 信息，提出带引用的补丁。审批绑定补丁摘要，修复前后的测试在独立副本中运行。
- **支持离线演示。** 固定样例回放无需模型密钥；它会明确标记为回放，不代表真实模型调用或模型修复能力。

## 安装与启动

从源码运行需要 Git、Python 3.11+、Node.js 22+ 和 npm；导入链路的命令还使用 cURL。首次安装需要联网下载依赖；“离线演示”指不调用模型，并不代表免安装或离线安装。以下命令从克隆仓库开始，适用于 macOS/Linux；虚拟环境放在临时目录中。

如果只需运行已构建的发行版，可安装 wheel，无需源码目录、Git 或 Node.js；仍需 Python 3.11+。首次安装通常要联网下载 Python 依赖，因此仅有 wheel 不代表可以离线安装。独立安装步骤见[本地发布与独立安装](docs/release.md)。

```sh
git clone https://github.com/zhyzx35607/TraceForge.git
cd TraceForge
export TMPDIR="${TMPDIR:-/tmp}"
python3 -m venv "$TMPDIR/venv"
. "$TMPDIR/venv/bin/activate"
python -m pip install -e ".[dev]"
(cd web && npm ci && npm run build)
export TRACEFORGE_DATA_DIR="$PWD/.traceforge"
python -m traceforge serve
```

打开 <http://127.0.0.1:8710>，选择“离线演示”即可运行内置示例。示例是仓库内固定的合成 Python 项目，不需要 API Key 或 Docker；验证器会在副本中运行测试，原始示例保持不变。

环境准备完成后，后续在仓库目录和已激活的虚拟环境中只需运行 `python -m traceforge serve` 即可启动。

Windows PowerShell 可这样启动：

```powershell
git clone https://github.com/zhyzx35607/TraceForge.git
cd TraceForge
if (-not $env:TMPDIR) { $env:TMPDIR = [System.IO.Path]::GetTempPath() }
$traceforgeVenv = Join-Path $env:TMPDIR 'venv'
python -m venv $traceforgeVenv
& "$traceforgeVenv\Scripts\Activate.ps1"
python -m pip install -e ".[dev]"
cd web
npm ci
npm run build
cd ..
$env:TRACEFORGE_DATA_DIR = Join-Path (Get-Location) '.traceforge'
python -m traceforge serve
```

### 首次运行：生成、查看并验证真实链路

保持服务运行，在另一终端进入同一仓库并激活上面的虚拟环境。以下 Bash 命令启动临时的本地 HTTP 服务，实际发送请求，将产生的 OTLP JSON 保存在已忽略的 `.traceforge/` 目录，再导入工作台；不需要模型密钥或 Docker。

```sh
mkdir -p .traceforge
python examples/service_calls/run.py --service-map --output .traceforge/service-map.json
curl -fsS -X POST http://127.0.0.1:8710/api/traces/import \
  -H 'Content-Type: application/json' --data-binary @.traceforge/service-map.json
```

打开“服务地图”，应看到四条 Trace、十二个 spans：`gateway → billing` 调用三次，其中一次失败；`gateway → catalog` 调用一次，处理等待约一秒。选择服务关系，再点击“查看实际 spans”进入链路时间线，核对请求、状态和服务耗时。这些是真实执行的本地示例请求，不是生产流量，也不是模型调用。更多筛选操作见[服务调用关系与热度](#查看服务调用关系与热度)。PowerShell 请使用 `curl.exe` 并将上面的导入命令写在同一行。

PowerShell 可用以下命令生成并导入同一组链路：

```powershell
New-Item -ItemType Directory -Force .traceforge | Out-Null
python examples/service_calls/run.py --service-map --output .traceforge/service-map.json
curl.exe -fsS -X POST http://127.0.0.1:8710/api/traces/import -H "Content-Type: application/json" --data-binary "@.traceforge/service-map.json"
```

自动检查同一生成与导入路径，并保存本次验收证据：

```sh
python scripts/smoke_service_map.py --report .traceforge/service-map-smoke.json
```

脚本使用独立临时数据目录和随机端口，重新生成真实 HTTP 请求并检查服务关系、筛选与链路详情；结束后清理临时服务和数据，只保留指定的 JSON 报告。它验证 API 路径，不替代手动查看 UI，也不证明模型调查成功。

### 复现 CI 与追踪查看恢复验收

`TraceForge verification` 使用真实后端、前端和已安装发行版进行验证。冷机器完成上述依赖安装后，可按工作流原始命令复现主要门禁：

```sh
python -m ruff check traceforge tests scripts
python -m pytest -q
python -m traceforge evaluate
(cd web && npm test && npm run build)
python -m traceforge incidents-verify --report benchmark-60.md
diff -u docs/benchmark-60.md benchmark-60.md
```

发行版追踪查看使用构建后的 wheel，而不是源码目录中的可编辑安装。下面的命令覆盖构建、独立安装、真实本地 HTTP 链路生成、CLI/API 导入、搜索、详情、分享链接、故障报告和异常输入；报告只记录脱敏后的验收结果，不把离线回放描述为模型成功：

```sh
(cd web && npm ci && npm run build)
python -m pip install build
python -m build
python -m venv "$TMPDIR/traceforge-wheel-smoke"
"$TMPDIR/traceforge-wheel-smoke/bin/python" -m pip install dist/*.whl
python scripts/smoke_release.py \
  --python "$TMPDIR/traceforge-wheel-smoke/bin/python" \
  --report .traceforge/release-report.json
python scripts/smoke_trace_view.py \
  --python "$TMPDIR/traceforge-wheel-smoke/bin/python" \
  --report .traceforge/trace-view-report.json
```

若需要复现本轮曾出现的前端红灯，直接在 `web/` 运行 `npm test`；修复后仍必须运行完整测试与构建，不能跳过失败测试。仓库级最终检查为：

```sh
python -m pytest -q
ruff check .
git diff --check
```

`ruff check .` 会检查产品代码、测试和脚本，但明确排除 `benchmarks/incidents_60/*/workspace` 与 `examples/checkout-service`：两者是为验证修复能力而故意包含缺陷/非规范代码的输入夹具，修改这些夹具会改变基准或离线演示语义。CI 原有的 `traceforge tests scripts` 扫描范围保持不变。

## 保存和分享链路查询

1. 在“服务地图”导入链路数据，调整服务、关键词、状态和时间范围筛选条件。
2. 点击“保存当前查询”，输入名称并保存。已保存列表会显示结果数量；点击名称即可重新应用筛选并查询当前数据。
3. 使用名称旁的编辑和删除按钮维护查询。保存、重命名、删除都会写入本地审计事件。
4. 点击“复制分享链接”可分享当前筛选条件。链接不包含 Trace 数据或凭据；接收者需要访问同一个工作台和它的本地数据。
5. 点击“导出 CSV”或“导出 JSON”下载当前匹配的链路摘要。

可用 `examples/error-groups/repeated-errors.json` 试用：导入后选择 `payments` 服务和“错误”状态，保存为“支付错误链路”；样例应匹配两条链路。刷新页面后点击已保存查询可重新应用，也可复制链接或导出结果。

运行本地端到端验收脚本，可自动导入该 trace 夹具，保存查询，重启服务后重新加载并应用查询，检查 CSV 导出内容以及审计事件：

```sh
python scripts/smoke_saved_queries.py
```

脚本使用临时数据目录和本地随机端口，完成后会清理数据。通过时会输出匹配的 trace ID、导出数量和审计事件。

## 链路分析

“服务地图”支持导入 OTLP JSON，示例文件包括：

- `examples/error-groups/repeated-errors.json`：重复错误聚合和 Trace 定位。
- `examples/route-latency/checkout-routes.json`：服务、时间范围、请求量、P95 和错误率筛选。

错误聚合和接口排行共用已导入的链路数据。接口排行仅使用 `http.route` 路由模板，不会从请求路径猜测模板。P50、P95 使用最近秩法。

### 按请求特征搜索链路

在“服务地图”的 Trace 查询区域可以按路径关键词、服务名、HTTP 状态码和总耗时范围组合筛选已导入的请求。快捷筛选可直接查看 5xx 请求或耗时超过 1 秒的请求。结果列出请求时间、路径、状态码、总耗时和入口服务，点击“打开”会进入现有 Trace 详情和时间线。

可以导入包含成功、失败和慢请求的固定样例来试用：

```sh
curl -sS -X POST http://127.0.0.1:8710/api/traces/import \
  -H 'Content-Type: application/json' \
  --data-binary @examples/route-latency/checkout-routes.json
```

打开“服务地图”中的请求搜索，选择“5xx 请求”应找到状态码为 503 和 500 的两条链路；选择“超过 1 秒”可找到耗时 1.5 秒、2.5 秒和 5 秒的请求。输入 `/v1/payments` 可匹配两条支付请求，也可以同时设置服务名或其他条件缩小结果。打开任一结果后，详情会显示同一 Trace 的请求时间线。

### 分享链路和调用链接

从侧栏打开“实时 Trace”，在“到达记录”中选择目标链路。在右侧“Trace 详情”标题栏点击“复制链路链接”，即可复制该链路的分享链接；在时间线中找到具体调用，点击对应的“复制调用链接”可复制定位到该调用的链接。

在新页面打开链接后，TraceForge 会切换到“服务地图”，读取同一工作台中已导入的链路并打开链路详情。调用链接还会定位到指定 span。链接只包含链路和调用标识，不包含 Trace 数据；接收者需要访问同一工作台，并且目标链路已导入。链路链接的 URL 含 `view=service_map`、`trace_id` 和 `#trace-detail`，调用链接还含 `span_id`。

### 收藏请求链路

在“服务地图”的请求搜索结果或已打开的请求详情中，选择收藏操作并填写一句简短备注，说明这条请求为什么值得持续关注。已收藏的请求可从“请求收藏”页面集中查看，列表展示请求时间、服务、状态和备注；选择“打开”会回到该请求的原 Trace 详情和时间线，也可以继续查看服务依赖图。再次选择取消收藏即可移除记录。请求收藏保存在当前 TraceForge 工作区，应用重启后仍可查看。

可以沿用上文导入的 `examples/route-latency/checkout-routes.json`：在“服务地图”的请求搜索中选择“5xx 请求”，分别收藏状态码为 503 和 500 的两条请求，并填写例如“跟进结账失败”与“核对上游错误”。进入“请求收藏”确认两条记录、服务、时间、状态和备注均已显示；重启 TraceForge 后重新打开该页面，逐条点击“打开”，应返回对应请求的详情与链路时间线。之后可在列表中取消收藏。

### 收藏异常调用片段

在“服务地图”导入并打开 Trace 后，可在链路时间线或请求详情中为值得继续排查的 span 添加收藏。填写备注并保存标注后，该调用会出现在页面顶部的“收藏的异常 spans”清单中。清单显示服务名、span 耗时、Trace 时间和备注，支持按服务筛选；点击“跳转到 span”会打开原 Trace 并定位到准确调用，点击“取消收藏”可移除记录。收藏和备注保存在本地 TraceForge 工作区，刷新页面后仍然可用。

下面用内置的慢、快链路样例演示。先启动 TraceForge，再导入样例：

```sh
curl -sS -X POST http://127.0.0.1:8710/api/traces/import \
  -H 'Content-Type: application/json' \
  --data-binary @examples/traces/slow-fast-db-comparison.json
```

在“服务地图”打开 Trace `bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb`，在时间线找到 `订单数据库` 的 `查询订单`（70 ms）和 `库存服务` 的 `GET /库存`（15 ms）。分别收藏这两个 span，在各自的备注框填写“检查订单查询计划”和“核对库存接口耗时”，然后保存标注。顶部清单应显示这两条记录及各自的服务、耗时、Trace 时间和备注。按 `订单数据库` 或 `库存服务` 筛选可单独查看对应调用。刷新浏览器后重新打开清单，逐条点击“跳转到 span”，应分别回到原 Trace 中的 `查询订单` 和 `GET /库存`；要移除记录时，在该行选择“取消收藏”。

### 为链路步骤记录排查注释

打开“服务地图”中的 Trace，在时间线展开需要排查的步骤，即可新增注释记录观察和后续处理事项；已有注释可直接编辑或删除。每条注释会显示创建时间和最近更新时间，并保存在当前 TraceForge 工作区，刷新页面后仍可查看。

可沿用上文导入的 `examples/traces/slow-fast-db-comparison.json`：打开 Trace `bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb`，在 `查询订单` 步骤添加“观察：查询耗时升高；后续：检查数据库执行计划”，再修改或删除该注释确认操作生效。点击“生成故障报告”下载 Markdown，或点击“生成分享报告”导出 HTML；报告会在对应步骤旁展示注释及时间信息。HTML 文件可独立打开并分享给团队，分享前请检查报告内容。

需要脚本化验收时，也可以直接调用注释 API。先导入上面的样例并启动服务，再用实际的 Trace ID 和 span ID 执行：

```sh
trace_id=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
span_id=2121212121212121

# 创建注释；响应中的 id 可用于后续编辑或删除
curl -sS -X POST "http://127.0.0.1:8710/api/traces/$trace_id/spans/$span_id/notes" \
  -H 'Content-Type: application/json' \
  -d '{"body":"观察：查询耗时升高；后续：检查数据库执行计划"}'

# 查看该步骤的全部注释
curl -sS "http://127.0.0.1:8710/api/traces/$trace_id/spans/$span_id/notes"

# 编辑注释：将示例 ID 替换为创建响应中的 id
note_id=0123456789abcdef0123456789abcdef
curl -sS -X PATCH "http://127.0.0.1:8710/api/traces/$trace_id/spans/$span_id/notes/$note_id" \
  -H 'Content-Type: application/json' \
  -d '{"body":"观察：确认查询计划；后续：持续监控耗时"}'

# 导出包含注释和创建、更新时间的 Markdown 或 HTML 报告
curl -sS -o traceforge-report.md \
  "http://127.0.0.1:8710/api/traces/$trace_id/incident-report?format=markdown"
curl -sS -o traceforge-report.html \
  "http://127.0.0.1:8710/api/traces/$trace_id/share-report"

# 确认不再需要时删除注释
curl -sS -X DELETE "http://127.0.0.1:8710/api/traces/$trace_id/spans/$span_id/notes/$note_id"
```

页面操作和 API 使用同一份本地工作区数据；创建、编辑、删除注释以及报告导出都会保留对应的时间信息。端到端冒烟验证应检查导出的文件中同时出现步骤名称、注释正文和时间字段。

### 从请求详情复制重放命令

先启动 TraceForge 并导入内置请求样例：

```sh
curl -sS -X POST http://127.0.0.1:8710/api/traces/import \
  -H 'Content-Type: application/json' \
  --data-binary @examples/traces/repro-case-demo.json
```

在“服务地图”打开 Trace `eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee`，展开链路时间线并选择 span `aaaaaaaaaaaaaaaa`，再打开请求详情并点击“生成重放命令”。选择 cURL 后可点击“复制”。该样例生成的 cURL 为：

```sh
# Expected HTTP 200 · observed 12.00 ms
curl --silent --show-error --request 'GET' \
  --header 'accept: application/json' \
  --header 'user-agent: TraceForge repro fixture' \
  --url-query 'source=trace_fixture' \
  'http://127.0.0.1:8710/api/health'
```

命令使用 trace 中记录的 `GET`、地址、查询参数和请求头；trace 有可用请求体时会附加 `--data-raw`，此样例没有请求体，所以省略。trace 没有记录的字段不会被补造。将命令粘贴到终端会向本地示例服务发出请求；健康检查应返回 HTTP 200。

复制前可编辑方法、URL、查询参数、请求头和正文，命令会随编辑更新。敏感请求头默认勾选“隐藏（命令中排除）”；需要保留字段时可取消隐藏，命令会使用环境变量占位符（例如 `${API_TOKEN}`），不会把 trace 中的凭据写入复制结果。先在本机设置对应变量，再运行含占位符的命令：

```sh
export API_TOKEN='在本机填写令牌'
# 将含 ${API_TOKEN} 占位符的 cURL 粘贴到此处执行
```

请求头、查询参数和可识别的正文密钥会在导入时脱敏；也可在编辑器中将字段替换为脱敏标记或环境变量占位符。执行前请核对目标地址、变量名和正文内容，并确认这些数据适合发送到目标服务。TraceForge 只生成并复制请求，不会自动发送重放请求。

上面的 `repro-case-demo.json` 导入和执行步骤也可用于快速验证本地重放；请求详情中的生成结果应与样例记录一致。

### 导出链路瀑布图 PNG

打开“服务地图”中的目标 Trace 后，在“链路详情”标题栏点击“导出瀑布图 PNG”。导出内容跟随当前时间线的展开状态，包含 Trace ID、服务名称、调用名称、每个 span 的耗时、父子调用关系和关键时间刻度。图片会按 span 数量自动增加纵向高度，长链路也能完整阅读，适合直接粘贴到工单或聊天中。

可以用固定的多层示例验证完整流程。先启动服务并导入包含父子 span 的样例：

```sh
curl -sS -X POST http://127.0.0.1:8710/api/traces/import \
  -H 'Content-Type: application/json' \
  --data-binary @examples/traces/investigation-sample.json
```

在“服务地图”打开 Trace `aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa`，展开需要查看的调用后点击“导出瀑布图 PNG”。样例包含 `checkout-api` 的 `POST /checkout`（250 ms）、`orders-db` 的 `SELECT orders`（190 ms）及其子调用 `orders query`（170 ms）。下载的 PNG 会显示三层父子关系与相对时间刻度。

不启动独立服务也可复核 PNG 导出：

```sh
python3 -m pytest -q tests/test_waterfall_export.py
```

本轮记录为 5 项通过。测试把上述 OTLP 样例导入临时实例，解码展开和折叠状态的 PNG，并核对 Trace ID、调用名称、各 span 耗时、父 span 与层级、完整显示的 0–250 ms 时间刻度；展开图为 1440×340，收起根调用后为 1440×268 且只显示根行。完整记录见[瀑布图导出冒烟验证](docs/evidence/waterfall-export-smoke.json)。

分享 HTML 排查报告的步骤如下：

1. 在“服务地图”打开目标 trace 的链路详情，点击“生成分享报告”。
2. 在预览上方选择要隐藏的字段。授权头、Cookie 和客户端地址默认隐藏；也可按需隐藏查询参数、请求体和 User-Agent。每次更改都会刷新预览。
3. 检查预览后点击“导出 HTML”。下载文件与当前预览一致，并包含对应步骤的排查注释及创建、更新时间；可独立打开并转发给无需登录 TraceForge 的接收者。分享前请检查报告中保留的链路、请求信息和注释。

### 生成并下载 Markdown 故障分析报告

在“服务地图”打开目标 Trace 后，在“链路详情”操作栏点击“生成故障报告”。面板会预览请求信息、入口耗时、调用与异常数量、异常信息和按父子关系排列的链路时间线，以及对应步骤的排查注释和创建、更新时间。检查预览后点击“下载 Markdown”，即可把文件粘贴到问题跟踪单或发给团队。报告汇总链路中已记录的信息；缺失的请求字段会标为未记录，不会推断未采集的根因。

可以用固定的多层 OTLP 示例快速核对报告。先启动 TraceForge 并导入样例：

```sh
curl -sS -X POST http://127.0.0.1:8710/api/traces/import \
  -H 'Content-Type: application/json' \
  --data-binary @examples/traces/investigation-sample.json
```

在“服务地图”打开 Trace `aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa`，点击“生成故障报告”检查预览，再点击“下载 Markdown”。样例记录的入口请求为 `POST /checkout`（250 ms）；异常调用包括 `SELECT orders`（190 ms）和子调用 `orders query`（170 ms），两者都记录了 `database timeout`。下载文件中的异常信息、耗时和父子时间线应与这些链路记录相符。

### 查看服务调用关系与热度

从侧栏打开“服务地图”，导入 OTLP JSON 后即可查看服务之间的有向调用关系。设置开始时间和结束时间可限定统计范围，时间输入使用浏览器所在的本地时区；搜索服务名称可查看匹配服务及其上下游连接。通过放大、缩小和重置按钮调整图形大小。请求搜索中的 HTTP 状态码筛选（支持具体值，如 `500`，或类别，如 `4xx`/`5xx`）会同步应用到服务图和关系详情。

在“关系热度”中选择“调用次数”“总耗时”或“平均耗时”，图中连接的线宽与下方“调用关系热度”排行会随之更新。每条关系列出调用次数、错误数、错误率、总耗时和平均耗时；错误率为当前筛选结果中错误调用数除以调用次数。耗时来自实际记录的客户端 span，总耗时为这些调用耗时之和，平均耗时按有客户端耗时的调用计算。客户端与服务端配对的 span 合计一次调用，缺少客户端耗时时显示“—”。

点击图中的节点会把请求搜索限定到该服务并打开对应请求时间线；点击连接或排行中的服务关系，即可查看当前筛选范围内的实际调用记录、错误数、错误率和客户端耗时。可在“匹配的 traces”结果中勾选最多 100 条 Trace，再开启“仅显示所选 traces”缩小图和连接详情。点击调用记录中的“查看实际 spans”会打开对应 Trace 的时间线、请求详情和服务耗时汇总。也可以在“请求搜索”中按路径、入口服务、HTTP 状态码或耗时筛选请求，再点击“查看时间线”打开结果；状态码可填写具体值（如 `500`）或类别（如 `5xx`），筛选条件会同时作用于服务图和边详情。

可用本地 HTTP 示例生成链路。先启动 TraceForge，再在另一个终端运行下面的命令，示例会启动临时的 `gateway`、`billing` 和 `catalog` 服务，实际发起请求后退出并导入四条 Trace、十二个 spans。

```sh
set -o pipefail
python3 examples/service_calls/run.py --service-map | curl -sS -X POST http://127.0.0.1:8710/api/traces/import \
  -H 'Content-Type: application/json' \
  --data-binary @-
```

导入后，`gateway → billing` 应显示三次调用、一次错误，`gateway → catalog` 显示一次调用。选择“调用次数”时，`billing` 连接排在前面。选择“平均耗时”时，等待约 1 秒的 `catalog` 连接排在前面，具体耗时以本机实测为准。调整时间范围或服务搜索可缩小调用记录；在匹配的 Trace 结果中选中链路并打开“仅显示所选 traces”，再点击连接查看调用详情，使用“查看实际 spans”打开对应时间线和请求详情。每次运行都会生成新的 Trace ID 和实测耗时，默认请求间隔为 0.2 秒，可用 `--interval` 调整。

运行 `python3 scripts/smoke_service_map.py` 可启动隔离的本地实例，生成并导入同一示例，检查关系统计、时间筛选与相关链路详情。

### 按服务查看链路耗时

在“服务地图”打开一条 Trace 后，详情中的“服务耗时分布”会按累计耗时从高到低列出各服务的调用次数、累计耗时和平均耗时。调用次数按该服务的 span 数计，累计耗时为这些 span 耗时之和，平均耗时为累计耗时除以调用次数。嵌套和并行 span 的区间可能重叠，因此累计值不一定等于整条 Trace 的墙钟耗时。

点击服务汇总项后，页面会筛出该服务的请求详情并定位到首个相关 span。点击“全部服务”可恢复该 Trace 的完整请求列表。

导入上面的本地 HTTP 示例后，在“服务地图”的 Trace 列表中打开新导入的链路，即可查看服务耗时分布并下钻请求。也可以运行 `python3 scripts/smoke_service_timing.py`，由脚本启动隔离的本地 TraceForge 实例，使用该 HTTP 示例的默认模式生成两条 `gateway → billing` 链路，并检查服务排序、服务筛选和请求详情 API。浏览器实跑记录见[链路服务耗时验证](docs/service-timing-validation.md)。

固定 OTLP 示例 `examples/traces/repro-case-demo.json` 也适合快速浏览。链路 `eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee` 包含 `traceforge-demo-client` 和 `traceforge` 两个服务，示例 span 耗时分别为 12 ms 和 7 ms。导入后打开该链路，可在服务汇总中查看两个服务，再点击服务项下钻到对应请求。

### 查看与导出交互式火焰图

在“服务地图”打开一条已导入的 Trace，在链路详情中点击“打开火焰图”。图块横向按跨度的相对起始时间排列，纵向保留父子层级，并行调用分行显示。选择图块可查看跨度名称、服务、总耗时、独占耗时、调用次数和原始 JSON，点击“查看原始跨度详情”会定位到对应 Trace 的原始调用。

在“搜索跨度”中输入跨度名、服务名或跨度 ID，再点击匹配项定位图块。可以双击图块或点击“缩放到选中跨度”聚焦调用，通过“放大”“缩小”“重置缩放”和“时间位置”控件查看其他时间范围。下方按服务与跨度名称汇总调用次数、总耗时和独占耗时。独占耗时从跨度总耗时中扣除直接子调用覆盖的时间区间，重叠区间只扣一次。

点击“导出 SVG”可下载独立 SVG 文件，用浏览器打开后继续搜索、缩放和查看图块详情，也可放入报告。

也可以在浏览器打开 `/api/traces/{trace_id}/flamegraph.html`，或调用 SVG 下载接口。将下面的 Trace ID 替换为已导入的链路 ID。

```sh
curl -sS 'http://127.0.0.1:8710/api/traces/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/flamegraph.svg' \
  -o "$TMPDIR/trace-flamegraph.svg"
```

火焰图数据接口 `GET /api/traces/{trace_id}/flamegraph` 返回每个 span 的开始偏移、总耗时、独占耗时、深度和绘制行。页面和 SVG 均从已导入 Trace 的跨度生成。运行 `python3 scripts/smoke_flamegraph.py` 可通过真实本地 HTTP 请求采集跨度，并验证页面搜索、详情和 SVG 下载。完整浏览器验收、依赖安装方式和实跑记录见[火焰图验证](docs/flamegraph-validation.md)。

### 按时间查看跨度瀑布图

在“服务地图”打开一条 Trace，在链路详情中找到“链路瀑布图”。每个跨度占一行，横向位置对应相对 Trace 起始时间，条形长度对应实际耗时；缩进和父级标识保留调用树关系。多个子跨度在时间轴上相互重叠时会并排显示，便于区分等待时间、串行步骤和并行阶段。

图表顶部的筛选框支持按跨度名称、服务或跨度 ID 查找，结果会保留父级上下文。点击任意跨度行可查看服务、跨度 ID、起止时间、耗时以及该跨度记录的输入、输出和属性；点击详情中的“定位父跨度”可回到直接父跨度。父跨度左侧的折叠按钮可以收起或展开子树，当前选中的跨度会自动滚动到可见位置。

使用放大、缩小和“适合宽度”控件查看长链路的局部区间；缩放只改变时间轴视图，不会修改已导入的 Trace。并行跨度的重叠区间仍按各自的真实起止时间绘制，因此可以直接比较等待阶段和实际执行阶段。

可以导入包含嵌套跨度的固定样例快速体验：

```sh
curl -sS -X POST http://127.0.0.1:8710/api/traces/import \
  -H 'Content-Type: application/json' \
  --data-binary @examples/traces/investigation-sample.json
```

导入后在“服务地图”打开链路 `aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa`，展开“链路瀑布图”中的 `POST /checkout`，再点击 `SELECT orders` 或 `orders query` 检查父级定位和耗时详情。若导入的 Trace 含有同一父级下的多个子跨度，时间轴会显示它们的并行重叠。

### 比较两次已导入的追踪链路

在服务地图导入两次运行的 OTLP JSON 后，从侧栏打开“链路对比”。刷新链路列表，分别选择“基线链路”和“当前链路”，点击“开始比较”。页面会按服务和调用信息对齐步骤，显示耗时变化以及当前运行中新增或已消失的调用；总耗时差值按“当前 − 基线”计算，正数表示当前运行更慢。选择某项可并排查看两侧时间线和调用详情。

对比结果下方可点击“打开对比报告”，在浏览器中打开或保存独立 HTML 报告。报告从本地已保存的两条链路生成，包含总耗时和步骤变化。也可直接调用报告接口下载；将示例中的链路 ID 换成已导入运行的 ID：

```sh
curl -sS 'http://127.0.0.1:8710/api/traces/compare/report?baseline_trace_id=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa&current_trace_id=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb' \
  -o "$TMPDIR/trace-comparison.html"
```

#### 用慢、快样例核对差异

启动 TraceForge 后，在“服务地图”使用“导入 OTLP JSON”入口加载 `examples/traces/slow-fast-db-comparison.json`，再从侧栏打开“链路对比”。搜索 `订单数据库`，将 `aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa` 选为基线、`bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb` 选为当前链路并开始比较。样例中基线总耗时为 80 ms，当前为 150 ms，总耗时增加 70 ms；`订单数据库` 的“查询订单”从 10 ms 增至 70 ms，增加 60 ms。当前链路多出第二次“读取购物车”调用及 `POST /授权`；重复“读取购物车”调用按出现顺序对应，“GET /库存”因父调用路径变化标为“近似对应”。差异项会并排显示两侧时间线并提供原始调用详情，选择某一侧即可定位对应时间线。服务耗时是该服务所有 span 耗时之和，嵌套 span 可能重叠。

也可通过现有导入 API 加载同一份样例：

```sh
curl -sS -X POST http://127.0.0.1:8710/api/traces/import \
  -H 'Content-Type: application/json' \
  --data-binary @examples/traces/slow-fast-db-comparison.json
```

运行本地服务、通过真实 Chromium 导入样例并检查比较页面、差异配对、原始调用详情和双侧时间线定位：

```sh
python3 scripts/smoke_trace_compare.py
```

浏览器实跑记录见[链路对比浏览器验证](docs/trace-compare-validation.md)。

若已有 Chrome Trace Event JSON，可生成可独立打开的 HTML 时间线：

```sh
python -m traceforge incident-report trace.json --out incident.html
```

两份 JSONL span trace 可生成性能对比报告：

```sh
traceforge compare examples/baseline.jsonl examples/current.jsonl --html /tmp/regression.html
```

## 接入自己的代码仓库

服务只索引 `TRACEFORGE_ALLOWED_ROOTS` 明确允许的目录。启动服务时配置目录白名单，再到“项目注册表”填写仓库路径和测试命令参数数组：

```powershell
$env:TRACEFORGE_ALLOWED_ROOTS = '["D:/project/my-service"]'
python -m traceforge serve
```

测试命令示例：`["python", "-m", "pytest", "-q"]`。命令按参数数组执行，不会拼成 shell 字符串。Docker 是默认 runner，需预先提供含测试依赖的镜像；验证时禁用网络。Docker 不可用会明确报错，不会自动改用本机执行。只有显式信任的仓库才适合选用 `local` runner；本机进程不是安全沙箱。

源码仓库保持只读，补丁仅应用到隔离快照。索引会过滤 `.git`、依赖目录、构建产物、敏感路径、二进制和符号链接。默认最多索引 1,200 个文件，单文件上限为 250 KB。

## 配置真实模型

模型配置和密钥只从服务端环境读取，不要写入仓库文件：

```powershell
$env:TRACEFORGE_BASE_URL = 'https://your-compatible-provider/v1'
$env:TRACEFORGE_API_KEY = '<在本机设置>'
$env:TRACEFORGE_MODEL = '<服务实际支持的模型>'
$env:TRACEFORGE_API_STYLE = 'responses' # 或 chat
python -m traceforge serve
```

可先运行 `python -m traceforge doctor` 检查依赖和模型列表；添加 `--smoke` 会发送最小生成请求，可能产生费用。模型服务必须支持 Function Calling。Agent 只提供 `search`、`read`、`finish` 工具，不接受模型指定任意执行命令。仓库材料和输入日志会发送到所配置的模型服务，请先确认符合你的数据处理要求。

注册项目后，在“新建调查”选择“模型调查”（`live`），提交症状或日志。待审批时审阅实际检索到的证据和补丁，再点击“批准并验证”；查看“验证结果”和“执行轨迹”，不要把 `doctor --smoke` 连通、调查完成或进程退出码为 0 当作已验证修复。

模型名称是请求配置，不证明上游实际使用的模型。拒绝、超时或失败的请求不会记作模型成功；离线回放也不会计作模型调用。

## Docker 演示

```sh
export TRACEFORGE_API_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
docker compose up --build
```

访问 <http://127.0.0.1:8710> 并输入生成的令牌。Compose 演示仅开放内置 Checkout 样例，绑定 loopback，使用只读根文件系统、内部网络、资源限制和临时数据卷。容器停止后临时数据会丢失。

## 运行模式和成功口径

| 模式 | 行为 | 能证明的内容 |
| --- | --- | --- |
| `replay` | 对指纹匹配的内置样例回放预设候选补丁并执行测试 | 工作流和验证器可用；不证明模型能力 |
| `investigate` | 检索与读取证据，不调用模型 | 检索和证据展示有效；不表示根因已确认 |
| `live` | 调用真实模型工具并提交结构化诊断 | 可追溯单次模型行为；需用独立任务集评估可靠性 |

只有基线测试确实失败、应用补丁后通过、测试集合没有减少且原先执行的测试没有被跳过，才会记作已验证修复。固定夹具基准、离线回放和机制评测必须与真实模型结果分开报告。

## 故障复现与重启恢复

内置 Checkout 是明确可信的合成故障仓库，可直接复现其基线失败：

```sh
(cd examples/checkout-service && python -m unittest discover -v)
```

预期退出码为 `1`，八项测试中四项失败、四项通过；这是故意保留的业务回归，不是 TraceForge 自身测试失败。然后在工作台点击“离线演示”，等待“待审批”，审阅证据和补丁并批准验证；应看到基线四项失败、快照修复后八项通过，源文件不变。候选补丁来自固定 `replay` 夹具，只有测试实际执行，不是一次真实 LLM 修复。

服务停止后，在相同仓库和已激活的虚拟环境中保留原来的数据目录，使用相同命令重新启动：

```sh
export TRACEFORGE_DATA_DIR="$PWD/.traceforge"
python -m traceforge serve
```

不要删除数据库或换成空目录来“恢复”。项目白名单、runner 和真实模型配置也应保持一致；`live` 恢复会核对原模型、API 风格和端点。持久队列与租约可恢复未完成阶段，待审批记录仍需按原补丁摘要批准，不会绕过审批；恢复是至少一次处理，不保证模型请求或测试只执行一次。已失败的任务不会因重启自动变成成功，超过恢复次数限制时应检查错误后创建新任务。Compose 演示使用临时数据卷，不适用于这一持久恢复流程。

用隔离测试复现实际服务进程的终止与重启，不必杀掉正在使用的工作台：

```sh
python -m pytest -q tests/test_process_recovery.py
```

该用例验证待审批记录和补丁摘要跨进程保留，随后显式批准、执行基线与修复后测试，并核对源文件哈希不变；它不测试真实模型服务中断后的可用性。更细的审批冲突和观察器失败复现见[现场演示流程](docs/demo-script.md)。

## 验证

### 复现 CI 检查

以下命令对应 `.github/workflows/ci.yml` 中各 job 的检查步骤。后端 CI 矩阵为 Ubuntu/Windows 与 Python 3.11/3.12；本机复现只验证当前操作系统和 Python 环境，不等同于整个 CI 矩阵通过。应按步骤检查实际退出码和报告，不要仅凭 README 命令或状态徽章宣称 CI 全绿。

后端 job：

```sh
python -m pip install -e ".[dev]"
python -m ruff check traceforge tests scripts
PYTEST_ADDOPTS=--junitxml=pytest-results.xml python -m pytest -q
python scripts/ci_pytest_summary.py pytest-results.xml
python -m traceforge evaluate
```

前端 job：

```sh
cd web
npm ci
npm test
npm run build
```

多语言回放 job：

```sh
python -m pip install -e "."
python -m traceforge incidents-verify --report benchmark-60.md
diff -u docs/benchmark-60.md benchmark-60.md
```

installed-release job（以下路径对应 Ubuntu runner）：

```sh
cd web && npm ci && npm run build
cd ..
python -m pip install build
python -m build
python -m venv "$TMPDIR/traceforge-wheel-smoke"
"$TMPDIR/traceforge-wheel-smoke/bin/python" -m pip install dist/*.whl
python scripts/smoke_release.py --python "$TMPDIR/traceforge-wheel-smoke/bin/python" --report release-report.json
python scripts/smoke_trace_view.py --python "$TMPDIR/traceforge-wheel-smoke/bin/python" --report trace-view-report.json
```

### 安装版 Trace-view 冒烟

`TraceForge verification` 的 installed-release job 会在上一步发布冒烟后运行隔离的 trace-view 端到端冒烟：

```sh
python scripts/smoke_trace_view.py --python .wheel-smoke/bin/python --report trace-view-report.json
```

脚本确认目标解释器从独立虚拟环境导入已安装 wheel，而非源码检出；随后生成本地 HTTP 服务调用并导出 OTLP，检查已安装 CLI 的导入与独立 HTML 报告，以及本地 API 的导入、搜索、Trace 详情/瀑布图、分享链接、JSON/Markdown/HTML 事故报告和无效请求响应。结果写入 `trace-view-report.json`，成功状态为 `passed`；脚本使用临时数据目录和随机 loopback 端口并在结束时清理。此检查不运行浏览器 UI，也不测量模型能力；该 job 会将追踪查看验收报告与发行版一并上传为 artifact。

其他离线评测命令：

```sh
python -m traceforge evaluate
python -m traceforge retrieval-evaluate
python -m traceforge benchmark --mode oracle
python -m traceforge incidents-verify --report docs/benchmark-60.md
```

`evaluate` 检查证据校验、审批、权限边界和验证流程等机制，不是模型准确率测试。60 案例多语言基准是固定夹具回放，不代表真实模型调查成功率。模型和 Docker 可用时，可用 `python -m traceforge benchmark --mode live --case unit_conversion` 运行单个真实模型案例。

## 架构与安全边界

```mermaid
flowchart LR
    UI[React 控制台] --> API[FastAPI]
    API --> DB[(SQLite WAL：状态、审批、审计事件)]
    DB --> Worker[可恢复 Worker]
    Worker --> Collect[源码、日志、Git 与可选 GitHub 取证]
    Collect --> Agent[有界工具调用 Agent]
    Agent --> Gate[证据引用与补丁校验]
    Gate --> Review[摘要绑定的人工审批]
    Review --> Verify[隔离副本中的基线与回归测试]
    Verify --> DB
```

- 引用必须来自本轮实际检索或读取的证据；无效引用会使诊断校验失败。
- 人工审批绑定补丁 SHA-256 摘要；源码变化、过期摘要和重复审批会被拒绝。
- Docker 验证使用无网络、只读根文件系统和受限容器；`local` 仅适用于明确可信的仓库。不会静默回退执行方式。
- 持久化状态转换、审批和已保存查询变更都会写入审计事件。SQLite WAL 和 Worker 租约用于单机并发恢复，不是分布式任务队列。
- 检索组合 BM25、字符 n-gram TF-IDF 和 RRF，属于词法混合检索，不是神经向量检索。

## 更多文档

- [架构与取舍](docs/architecture.md) · [项目审计](docs/project-audit.md) · [验收记录](docs/acceptance.md)
- [多故障基准](docs/benchmark.md) · [60 案例离线报告](docs/benchmark-60.md) · [检索评测](docs/retrieval-evaluation.md)
- [现场演示流程](docs/demo-script.md) · [源码导览](docs/code-tour.md) · [发布包说明](docs/release.md)
- [接口与模块契约](docs/implementation-contract.md) · [报告格式](docs/reports.md) · [环境配置模板](.env.example)

## 目录

```text
traceforge/       Python API、状态存储、Agent、检索、执行与评测
web/              React + TypeScript 控制台
examples/         固定链路与故障演示数据
tests/            后端功能、权限、恢复和集成测试
scripts/          本地验收和冒烟脚本
docs/             架构、验收、基准和使用说明
```
