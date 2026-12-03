# Local service-call trace example

Run the TraceForge app, then run the instrumented `gateway` and `billing` HTTP services and import their successful and failing calls:

```sh
python examples/service_calls/run.py | curl -sS -X POST -H 'Content-Type: application/json' --data-binary @- http://127.0.0.1:8710/api/traces/import
```

Open Service Map. The `gateway → billing` edge should contain two calls, one failure, and observed gateway client-span durations. Selecting the edge shows the two trace IDs and their client/server span IDs.
