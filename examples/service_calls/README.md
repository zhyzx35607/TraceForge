# 本地 HTTP 服务链路示例

先启动 TraceForge，再运行本地 HTTP 服务并导入实际请求产生的链路。示例自动启动服务、发送请求并在结束时关闭服务。

```sh
python -m traceforge serve
```

在另一终端生成服务关系示例并导入。

```sh
python examples/service_calls/run.py --service-map | curl -sS -X POST -H 'Content-Type: application/json' --data-binary @- http://127.0.0.1:8710/api/traces/import
```

打开网页中的“服务地图”，可以看到 4 条链路形成的两条关系。

- `gateway → billing` 共调用 3 次，其中 1 次失败。
- `gateway → catalog` 调用 1 次，服务处理时等待约 1 秒。

切换“调用次数”“总耗时”“平均耗时”查看连线热度及关系排序，按服务名和时间范围筛选；可用放大、缩小和重置按钮调整图形大小。请求搜索中的 HTTP 状态码（例如 `500`、`5xx`）也会同步筛选服务图和关系详情。关系统计会显示调用次数、错误数、错误率及耗时摘要；选择关系后，在调用记录中点击“查看实际 spans”可查看实际 span 和服务耗时。点击服务节点可按该服务筛选并跳转请求时间线。时间范围按客户端调用的开始时间筛选。

“匹配的 traces”列表支持勾选最多 100 条链路；开启“仅显示所选 traces”后，图和调用详情只保留选中的链路。请求搜索区域还支持按接口路径、入口服务、HTTP 状态码（如 `500` 或 `5xx`）和耗时筛选，点击结果中的“查看时间线”可打开现有请求详情；状态码条件会与服务图保持一致。

可使用 `--interval 1` 将相邻请求间隔设为 1 秒，便于观察时间筛选。使用 `--output traces.json` 将数据保存为文件。

省略 `--service-map` 时，仅生成 `gateway → billing` 的 2 次调用，其中 1 次失败，用于原有服务耗时示例。

以下命令会自动启动应用、运行示例并检查关系统计、时间筛选和链路详情。

```sh
python scripts/smoke_service_map.py
```
