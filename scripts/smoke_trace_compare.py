"""通过真实 OTLP fixture 冒烟验证 Trace 并排比较流程。"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

REPOSITORY = Path(__file__).resolve().parents[1]

FIXTURE = REPOSITORY / "examples" / "error-groups" / "repeated-errors.json"
BASELINE_ID = "a" * 32
CURRENT_ID = "b" * 32


def main() -> None:
    sys.path.insert(0, str(REPOSITORY))
    from traceforge.api import create_app
    from traceforge.config import Settings

    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix=".trace-compare-smoke-", dir=REPOSITORY) as data_dir:
        data_path = Path(data_dir)
        app = create_app(Settings(data_dir=data_path, allowed_roots=[data_path]), start_workers=False)
        with TestClient(app) as client:
            imported = client.post("/api/traces/import", json=payload)
            assert imported.status_code == 201, imported.text
            assert imported.json()["accepted"] == 6, imported.json()

            selection = client.get("/api/traces/search", params={"search": "payments", "status": "error"})
            assert selection.status_code == 200, selection.text
            selected_ids = {trace["trace_id"] for trace in selection.json()["traces"]}
            assert selected_ids == {BASELINE_ID, CURRENT_ID}, selected_ids

            comparison = client.post("/api/traces/compare", json={
                "baseline_trace_id": BASELINE_ID,
                "current_trace_id": CURRENT_ID,
            })
            assert comparison.status_code == 200, comparison.text
            report = comparison.json()
            assert report["baseline"]["duration_ms"] == 120, report["baseline"]
            assert report["current"]["duration_ms"] == 100, report["current"]

            root_delta = next(row for row in report["span_deltas"] if row["name"] == "POST /checkout")
            assert root_delta["delta_ms"] == -20, root_delta
            assert root_delta["error_changed"] is True, root_delta
            assert {
                (row["key"], row["baseline"], row["current"])
                for row in root_delta["attribute_deltas"]
            } >= {("http.response.status_code", 200, 504)}, root_delta["attribute_deltas"]

            removed = {row["name"] for row in report["span_deltas"] if row["current"] is None}
            assert {"authorize-payment", "retry-payment-authorization"} <= removed, removed
            assert {row["service"] for row in report["span_deltas"]} == {"payments"}
            payment_delta = next(row for row in report["service_deltas"] if row["service"] == "payments")
            assert payment_delta["delta_ms"] == -100, payment_delta

            for trace_id, side in ((BASELINE_ID, "baseline"), (CURRENT_ID, "current")):
                target = root_delta[side]
                timeline = client.get(f"/api/traces/{trace_id}")
                assert timeline.status_code == 200, timeline.text
                span_ids = {span["span_id"] for span in timeline.json()["spans"]}
                assert target["span_id"] in span_ids, (trace_id, target["span_id"], span_ids)

            print("Trace 比较冒烟通过：已从 fixture 搜索并选择两条链路。")
            print("总耗时：120.00 ms → 100.00 ms；POST /checkout：-20.00 ms；HTTP 状态码：200 → 504。")
            print("错误状态、服务筛选数据、未配对 Span 和两侧时间线定位均已核对。")


if __name__ == "__main__":
    main()
