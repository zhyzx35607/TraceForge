"""启动本地 TraceForge，导入 OTLP 示例并验证错误聚合 API。"""

from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from traceforge.api import create_app  # noqa: E402
from traceforge.config import Settings  # noqa: E402

FIXTURE = ROOT / "examples" / "error-groups" / "repeated-errors.json"
TRACE_ID = "a" * 32
EXPECTED_ERROR_SPAN = "0000000000000003"


def main() -> int:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="traceforge-error-groups-") as data_dir:
        data_path = Path(data_dir)
        app = create_app(Settings(data_dir=data_path, allowed_roots=[data_path]), start_workers=False)
        with TestClient(app) as client:
            page_response = client.get("/?view=error_groups")
            page = page_response.text
            assert page_response.status_code == 200 and '<div id="root"></div>' in page, "请先构建 web/ 页面"
            bundle_path = re.search(r'<script[^>]+src="([^"]+\.js)"', page)
            assert bundle_path, "错误聚合页面没有加载 JavaScript"
            bundle_response = client.get(bundle_path.group(1))
            assert bundle_response.status_code == 200 and "错误聚合" in bundle_response.text, "页面资源未包含错误聚合界面"

            imported_response = client.post("/api/traces/import", json=payload)
            imported = imported_response.json()
            status = imported_response.status_code
            assert status == 201 and imported["accepted"] == 6, imported

            response = client.get("/api/error-groups")
            result = response.json()
            status = response.status_code
            assert status == 200
            timeout = next(group for group in result["groups"] if group["exception_type"] == "TimeoutError")
            assert timeout["count"] == 2
            assert timeout["error_span_count"] == 3
            assert timeout["services"] == ["payments"]
            assert result["unclassified_failures"]["count"] == 1

            filtered = client.get("/api/error-groups", params={"service": "payments"}).json()
            filtered_timeout = next(group for group in filtered["groups"] if group["exception_type"] == "TimeoutError")
            assert filtered_timeout["count"] == 2
            assert {group["exception_type"] for group in filtered["groups"]} == {"TimeoutError"}

            keyword_filtered = client.get("/api/error-groups", params={"keyword": "IntegrityError"}).json()
            assert [(group["exception_type"], group["count"])
                    for group in keyword_filtered["groups"]] == [("IntegrityError", 1)]
            time_filtered = client.get(
                "/api/error-groups", params={"after": 1796505299, "before": 1796505400}
            ).json()
            assert [(group["exception_type"], group["count"])
                    for group in time_filtered["groups"]] == [("IntegrityError", 1)]

            detail = client.get(f"/api/error-groups/{timeout['id']}").json()
            representative = next(trace for trace in detail["traces"] if trace["trace_id"] == TRACE_ID)
            assert representative["span_id"] == EXPECTED_ERROR_SPAN
            assert representative["span_ids"] == ["0000000000000002", EXPECTED_ERROR_SPAN]
            assert representative["span_count"] == 3
            trace = client.get(f"/api/traces/{TRACE_ID}").json()
            target = next(span for span in trace["spans"] if span["span_id"] == representative["span_id"])
            assert target["error"] is True and target["error_message"] == "payment provider timed out"

            unclassified_response = client.get("/api/error-groups/unclassified")
            unclassified = unclassified_response.json()
            assert unclassified_response.status_code == 200
            unclassified_trace = unclassified["traces"][0]
            assert unclassified_trace["trace_id"] == "d" * 32
            assert unclassified_trace["exception_type"] is None
            assert unclassified_trace["message"] is None
            unclassified_detail = client.get(f"/api/traces/{unclassified_trace['trace_id']}").json()
            unclassified_span = next(
                span for span in unclassified_detail["spans"]
                if span["span_id"] == unclassified_trace["span_id"]
            )
            assert unclassified_span["error"] is True
            assert unclassified_span["exception_type"] is None
            assert unclassified_span["error_message"] is None
            print("错误聚合冒烟验证通过：页面已加载并导入 6 个 span；TimeoutError 两个请求可筛选、无异常内容失败请求可查看、具体错误 span 可定位。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
