# 链路服务耗时验证

使用仓库内 `examples/service_calls/run.py` 产生的 OTLP 数据启动本地 TraceForge 服务，并通过真实 API 与浏览器界面检查服务耗时汇总。示例数据包含 2 条 trace、6 个 spans；验证未使用 mock 数据。

## API 结果

健康检查返回 HTTP 200，导入返回 HTTP 201，6 个 spans 全部接收、0 个拒绝。API 冒烟报告中的 trace `7de39f8cf4c74e3ebda33e84d21d8d65` 显示服务按累计耗时降序排列：

| 排序 | 服务 | 调用数 | 累计耗时 | 平均耗时 |
| --- | --- | ---: | ---: | ---: |
| 1 | `gateway` | 2 | 4.974384 ms | 2.487192 ms |
| 2 | `billing` | 1 | 0.015399 ms | 0.015399 ms |

选中 `gateway` 后，请求详情返回 `/checkout`（span `773b916fd7e247b9`）和 `GET billing/charge`（span `2b963262a5364219`）。trace 详情共 3 个 spans，包含这两个请求。原始 API 数值和服务响应保存在 [API 冒烟报告](evidence/service-timing-api-smoke.json)。

## 浏览器结果

使用真实应用页面打开导入的 trace，在“服务耗时分布”区域检查调用次数、累计耗时和平均耗时与 API 返回一致，再点击 `gateway` 汇总项。页面只显示该服务的 `/checkout` 和 `GET billing/charge` 请求卡片，span ID、服务名和请求名均与 API 返回一致，页面将首个匹配请求作为 `scrollIntoView` 目标，浏览器无页面异常。实际浏览器运行记录见 [UI 验证报告](evidence/service-timing-live-ui.json)。

浏览器显示的耗时按毫秒保留两位小数，服务排序与 API 返回的累计纳秒值一致。API 冒烟脚本可用以下命令复跑：

```sh
python3 scripts/smoke_service_timing.py --report docs/evidence/service-timing-api-smoke.json
```

API 与浏览器验证是两次独立运行，示例每次生成新的 trace ID 和实际运行时长；各自的报告记录对应数据。前端组件测试另行覆盖汇总排序和筛选行为，但不作为真实服务数据的证据。
