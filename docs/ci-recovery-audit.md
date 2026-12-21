# CI 恢复证据审计

## 运行身份

- GitHub Actions run [#133 / 48916866953](https://github.com/zhyzx35607/TraceForge/actions/runs/48916866953) 由 `main` push 触发，head SHA 为 `8ce3efb8f8853c6d94650b383fcc5ee77b49f253`。
- 运行状态为 `completed / failure`，开始时间为 `2026-12-12T02:04:14Z`，更新时间为 `2026-12-12T02:09:52Z`。

## 矩阵结果

| job | check-run | 结论 |
| --- | ---: | --- |
| `installed-release` | `150445916739` | success |
| `frontend` | `150445916948` | failure，`npm test` 有前端测试断言失败 |
| `multilingual-replay` | `150445917032` | success |
| `backend (windows-latest, 3.12)` | `150445917034` | failure，pytest step 9 |
| `backend (ubuntu-latest, 3.11)` | `150445917149` | success |
| `backend (ubuntu-latest, 3.12)` | `150445917389` | success |
| `backend (windows-latest, 3.11)` | `150445919437` | failure，pytest step 9 |

所有 job 的 head SHA 都是上述完整 SHA。run、job、check-run 及公开 annotation 的原始响应保存在本机
`/data/factory-tmp/auto-20261220-traceforge-ruff-matrix-causal-repair/ci-evidence/`，其中 `jobs-48916866953-api-retry.json`、`run-48916866953-api-retry.json` 和 `check-run-*-retry.json` 是机器可读索引。

## Windows 根因

两个 Windows Python 版本都出现同一组失败，公开 check-run annotations 提供了可复核的测试位置。

1. `tests/test_span_bookmarks.py:15` 未指定编码读取 UTF-8 fixture。Windows 默认 `cp1252` 解码中文字节时抛出 `UnicodeDecodeError`。
2. `tests/test_request_replay.py:56` 与 `tests/test_repro_cases.py:119` 直接调用 `bash` 执行生成的 POSIX curl。Windows runner 上该命令解析为不可用的程序或兼容层，分别产生 `CalledProcessError` 和包含 UTF-16 NUL 字节的安装提示。修复后的测试从 Git for Windows 定位 `bash.exe`，在其他平台使用 PATH 中的 Bash。

## Ubuntu 独立根因核查

历史 run [#132 / 48893570020](https://github.com/zhyzx35607/TraceForge/actions/runs/48893570020) 的 Ubuntu 3.11 与 3.12 曾独立报告 `tests/test_span_notes_api.py::test_imported_span_notes_crud_and_report_exports`。失败来自 `span_notes` 返回了内部 `trace_id`、`span_id` 字段，而测试契约只要求 `id`、`body`、`created_at`、`updated_at`。#133 的 commit patch 已加入嵌套 note 的字段投影，#133 的两个 Ubuntu job 均为 success，说明该问题与 Windows 编码及 shell 问题相互独立。

## raw logs 访问限制

匿名 REST 请求以下端点均返回 HTTP 403，响应正文为 `Must have admin rights to Repository`：

- `GET /repos/zhyzx35607/TraceForge/actions/jobs/150445916948/logs`
- `GET /repos/zhyzx35607/TraceForge/actions/jobs/150445917034/logs`
- `GET /repos/zhyzx35607/TraceForge/actions/jobs/150445919437/logs`
- `GET /repos/zhyzx35607/TraceForge/actions/runs/48916866953/logs`

对应响应和 metadata 保存在 `job-*-logs-api-retry.bin`、`run-48916866953-logs-api-retry.bin` 及同名 `.metadata.json`。因此本审计只引用公开 annotations，不把 annotations 表述为完整原始日志。`gh auth status` 显示当前未登录，`git ls-remote origin` 只确认了 `main` 的读取权限，未执行 push 或 dry-run push，不能据此确认写权限。

## 最终验证要求

交付前应在修复后的同一工作树运行并保存结果：

- `python -m pytest`
- `npm run test` 和 `npm run build`（工作目录为 `web/`）
- Windows 3.11 与 3.12 矩阵，确认 UTF-8 fixture、Git Bash curl replay 和原有 Ubuntu note projection 均通过
- 重新核对 run 的完整 head SHA、七个 job 结论及公开 annotations，并保留对应证据路径

