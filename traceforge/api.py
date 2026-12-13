from __future__ import annotations

import asyncio
import csv
import hmac
import io
import json
import logging
import math
import re
import shutil
import subprocess
import sys
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from html import escape as html_escape
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import __version__
from .config import DEMO_ROOT, Settings
from .models import Approval, ProjectCreate, RunCreate
from .paths import WEB_ROOT
from .reports import build_report, render_markdown
from .request_bookmarks import RequestBookmarks
from .request_replay import build_repro_case, capture_http_fields
from .request_search import search_requests
from .saved_queries import SavedQueryConflict, SavedQueryNotFound, SavedQueryStore, filter_spans
from .service_map import build_service_map, edge_trace_details, normalize_span, normalize_status_filter
from .service_timing import summarize_services
from .span_bookmarks import list_span_bookmarks
from .store import TERMINAL, ConflictError, LeaseLostError, Store, encode
from .trace_waterfall import WaterfallInputError, build_waterfall_rows

log = logging.getLogger("traceforge")


class SpanReference(BaseModel):
    trace_id: str = Field(pattern=r"^[0-9a-fA-F]{32}$")
    span_id: str = Field(pattern=r"^[0-9a-fA-F]{16}$")


class SpanAnnotation(BaseModel):
    bookmarked: bool = False
    labels: list[str] = Field(default_factory=list, max_length=20)
    note: str = Field(default="", max_length=4000)
    severity: Literal["low", "medium", "high", "critical"] = "medium"


class SpanNoteRequest(BaseModel):
    body: str = Field(min_length=1, max_length=4000)

    @field_validator("body")
    @classmethod
    def note_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("注释内容不能为空")
        return value


class InvestigationMetadata(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    owner: str = Field(default="", max_length=120)

    @field_validator("title")
    @classmethod
    def title_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("调查标题不能为空")
        return value.strip()


class InvestigationCreate(InvestigationMetadata):
    span_ids: list[SpanReference] = Field(min_length=1, max_length=500)


class InvestigationUpdate(InvestigationMetadata):
    span_ids: list[SpanReference] = Field(default_factory=list, max_length=500)


class TraceComparisonRequest(BaseModel):
    baseline_trace_id: str = Field(pattern=r"^[0-9a-fA-F]{32}$")
    current_trace_id: str = Field(pattern=r"^[0-9a-fA-F]{32}$")

    @field_validator("baseline_trace_id", "current_trace_id")
    @classmethod
    def normalize_trace_id(cls, value: str) -> str:
        return value.lower()


class RequestBookmarkRequest(BaseModel):
    note: str = Field(default="", max_length=300)

    @field_validator("note")
    @classmethod
    def normalize_note(cls, value: str) -> str:
        return value.strip()


def capture_exception_type(span: dict) -> str | None:
    attributes = span.get("attributes", {})
    if isinstance(attributes, list):
        attributes = {item.get("key"): item.get("value") for item in attributes if isinstance(item, dict)}
    if not isinstance(attributes, dict):
        attributes = {}
    value = (span.get("exception_type") or span.get("error_type")
             or attributes.get("exception.type") or attributes.get("error.type"))
    if not isinstance(value, str) or not value.strip():
        return None
    from .retrieval import redact
    return redact(value.strip())[:256]


def _render_trace_comparison_report(report: dict) -> str:
    """Render a portable, self-contained report from a stored trace comparison."""
    baseline = report["baseline"]
    current = report["current"]
    baseline_duration = float(baseline["duration_ms"])
    current_duration = float(current["duration_ms"])
    duration_delta = float(report.get("duration_delta_ms", current_duration - baseline_duration))
    duration_pct = report.get("duration_delta_pct")

    def duration(value: float | None) -> str:
        return "—" if value is None else f"{value:.3f} ms"

    def delta(value: float | None, pct: float | None) -> str:
        if value is None:
            return "—"
        percent_text = "" if pct is None else f"（{pct:+.1f}%）"
        return f"{value:+.3f} ms {percent_text}"

    rows = []
    for step in report.get("span_deltas", []):
        before = step.get("baseline")
        after = step.get("current")
        match_kind = step.get("match_kind")
        status = {"added": "新增步骤", "missing": "消失步骤"}.get(
            match_kind, "耗时变化" if step.get("delta_ms") else "基本持平"
        )
        rows.append(
            "<tr>"
            f"<td>{html_escape(str(step.get('name', '未知步骤')), quote=True)}"
            f"<small>{html_escape(str(step.get('service', '未知服务')), quote=True)}</small></td>"
            f"<td>{duration(before.get('duration_ms') if before else None)}</td>"
            f"<td>{duration(after.get('duration_ms') if after else None)}</td>"
            f"<td>{html_escape(delta(step.get('delta_ms'), step.get('delta_pct')), quote=True)}</td>"
            f"<td>{status}</td>"
            "</tr>"
        )
    if not rows:
        rows.append('<tr><td colspan="5" class="empty">没有可比较的步骤。</td></tr>')

    baseline_id = html_escape(str(baseline["trace_id"]), quote=True)
    current_id = html_escape(str(current["trace_id"]), quote=True)
    overall_class = "slower" if duration_delta > 0 else "faster" if duration_delta < 0 else "same"
    total_change = html_escape(delta(duration_delta, duration_pct), quote=True)
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>TraceForge 链路比较报告</title>
<style>
body{{margin:0;background:#0b1220;color:#e8f0fa;font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}}
main{{max-width:1100px;margin:36px auto;padding:0 20px}}h1{{margin-bottom:6px}}p,small{{color:#91a4bd}}.summary{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin:24px 0}}
.card,section{{background:#111c2d;border:1px solid #263750;border-radius:12px;padding:18px}}.card label,.card small{{display:block;color:#91a4bd}}.card strong{{display:block;font-size:22px;margin:8px 0;overflow-wrap:anywhere}}.slower{{color:#fb7185}}.faster{{color:#36d399}}.same{{color:#e8f0fa}}
section{{overflow-x:auto}}table{{width:100%;border-collapse:collapse;min-width:650px}}th{{color:#91a4bd;text-align:left;font-size:12px}}th,td{{padding:12px;border-bottom:1px solid #263750;vertical-align:top}}td small{{display:block}}.empty{{text-align:center;color:#91a4bd}}
@media(max-width:650px){{main{{margin:22px auto}}.summary{{grid-template-columns:1fr}}}}
</style></head><body><main>
<h1>链路耗时比较</h1><p>报告依据 TraceForge 中已导入的追踪数据生成。</p>
<div class="summary">
<article class="card"><label>基线运行</label><strong>{duration(baseline_duration)}</strong><small>Trace ID：{baseline_id}</small></article>
<article class="card"><label>当前运行</label><strong>{duration(current_duration)}</strong><small>Trace ID：{current_id}</small></article>
<article class="card"><label>总耗时变化（当前 − 基线）</label><strong class="{overall_class}">{total_change}</strong><small>百分比以基线总耗时为基准</small></article>
</div>
<section><h2>步骤对比</h2><table><thead><tr><th>步骤 / 服务</th><th>基线耗时</th><th>当前耗时</th><th>变化</th><th>状态</th></tr></thead><tbody>{''.join(rows)}</tbody></table></section>
</main></body></html>'''


def docker_available() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True,
                              timeout=4, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


async def worker_loop(store: Store, settings: Settings, stopped: asyncio.Event, slot: int) -> None:
    from .engine import Engine
    engine = Engine(store, settings)
    owner = f"{uuid.uuid4().hex}:{slot}"
    try:
        while not stopped.is_set():
            job = await asyncio.to_thread(store.claim_job, owner)
            if not job:
                try:
                    await asyncio.wait_for(stopped.wait(), timeout=0.4)
                except TimeoutError:
                    pass
                continue

            async def heartbeat(current_job=job):
                while True:
                    await asyncio.sleep(8)
                    owned = await asyncio.to_thread(store.renew_job, current_job["run_id"], current_job["phase"], owner)
                    if not owned:
                        return

            lease = asyncio.create_task(heartbeat())
            try:
                with store.fenced_job(job["run_id"], job["phase"], owner):
                    try:
                        if job["attempts"] > 3:
                            store.update_run(job["run_id"], status="failed", error="进程恢复已超过 3 次，请检查故障原因后创建新任务")
                        elif job["phase"] == "investigate":
                            await engine.investigate(job["run_id"])
                        else:
                            await engine.verify(job["run_id"])
                    except (asyncio.CancelledError, LeaseLostError):
                        raise
                    except Exception as exc:  # noqa: BLE001 - durable worker boundary
                        from .retrieval import redact
                        message = redact(f"{type(exc).__name__}: {exc}")[:4000]
                        log.error("run %s failed: %s", job["run_id"], message)
                        store.add_event(job["run_id"], "run.error", {"message": message})
                        store.update_run(job["run_id"], status="failed", error=message)
            except asyncio.CancelledError:
                raise
            except LeaseLostError:
                log.warning("Worker lost lease for run %s; writes fenced", job["run_id"])
            finally:
                lease.cancel()
                with suppress(asyncio.CancelledError):
                    await lease
            await asyncio.to_thread(store.finish_job, job["run_id"], job["phase"], owner)
    finally:
        store.release_owner(owner)


def create_app(settings: Settings | None = None, *, start_workers: bool = True) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    store = Store(settings.data_dir / "traceforge.db")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.docker_available = await asyncio.to_thread(docker_available)
        stopped = asyncio.Event()
        tasks = [asyncio.create_task(worker_loop(store, settings, stopped, slot)) for slot in range(2)] if start_workers else []
        yield
        stopped.set()
        # Durable leases let interrupted work resume on restart. Engine/runner
        # cancellation terminates child processes before releasing ownership.
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(title="TraceForge", version=__version__, lifespan=lifespan)
    app.state.store = store
    saved_queries = SavedQueryStore(settings.data_dir / "traceforge.db")
    request_bookmarks = RequestBookmarks(settings.data_dir / "traceforge.db")
    app.state.request_bookmarks = request_bookmarks
    app.state.settings = settings
    app.state.docker_available = False

    @app.middleware("http")
    async def local_security(request: Request, call_next):
        if request.scope["path"].startswith("/api/"):
            def http_origin(value: str, scheme: str | None = None) -> tuple[str, str, int]:
                # Browser Origins serialize an authority, never a URL path or
                # credentials. urlsplit alone accepts empty ports and strips
                # some control characters, so validate the original value too.
                if (not value or len(value) > 2048 or not value.isascii()
                        or any(ord(char) <= 32 or ord(char) == 127 for char in value)
                        or any(char in value for char in "\\?#,")):
                    raise ValueError("invalid origin")
                parts = urlsplit("//" + value if scheme is not None else value)
                normalized_scheme = scheme.lower() if scheme is not None else parts.scheme.lower()
                host, port = parts.hostname, parts.port
                if (normalized_scheme not in {"http", "https"} or not parts.netloc or not host
                        or parts.username is not None or parts.password is not None
                        or parts.path or parts.query or parts.fragment):
                    raise ValueError("invalid origin")
                authority = parts.netloc
                if authority.startswith("["):
                    from ipaddress import IPv6Address
                    closing = authority.index("]")
                    if authority[1:closing].lower() != host:
                        raise ValueError("invalid IPv6 authority")
                    host = IPv6Address(host).compressed
                    suffix = authority[closing + 1:]
                else:
                    host_text, separator, raw_port = authority.partition(":")
                    if (host_text.lower() != host
                            or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789.-_" for char in host)):
                        raise ValueError("invalid hostname")
                    suffix = separator + raw_port
                if suffix and (not suffix.startswith(":") or not suffix[1:].isdigit()):
                    raise ValueError("invalid port")
                return normalized_scheme, host, port if port is not None else (443 if normalized_scheme == "https" else 80)

            origin = request.headers.get("origin")
            try:
                if len(request.headers.getlist("host")) != 1 or len(request.headers.getlist("origin")) > 1:
                    raise ValueError("ambiguous origin")
                target_origin = http_origin(request.headers.get("host", ""), request.scope["scheme"])
                supplied_origin = http_origin(origin) if origin is not None else None
            except ValueError:
                return JSONResponse({"detail": "无效的 Host 或 Origin"}, status_code=400)
            if not settings.api_token and target_origin[1] not in {"127.0.0.1", "localhost", "testserver", "::1"}:
                return JSONResponse({"detail": "远程访问必须配置 TRACEFORGE_API_TOKEN"}, status_code=403)
            if supplied_origin is not None and supplied_origin != target_origin:
                return JSONResponse({"detail": "不允许跨站访问本地工作台"}, status_code=403)
            if settings.api_token:
                expected = f"Bearer {settings.api_token}"
                if not hmac.compare_digest(request.headers.get("authorization", "").encode("utf-8"), expected.encode("utf-8")):
                    return JSONResponse({"detail": "需要有效的 API Token"}, status_code=401)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.exception_handler(ConflictError)
    async def conflict_handler(_request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    def require_run(run_id: str) -> dict:
        run = store.get_run(run_id)
        if not run:
            raise HTTPException(404, "任务不存在")
        return run

    def public_run(run: dict) -> dict:
        # Provider continuation items and internal checkpoints stay server-side.
        state = {key: value for key, value in run["state"].items()
                 if key not in {"agent_messages", "tool_repetitions"} and not key.startswith("swarm_checkpoint_")}
        return {**run, "state": state}

    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": __version__,
                "provider": {"configured": settings.provider_configured, "model": settings.model,
                             "api_style": settings.api_style},
                "capabilities": {"docker_available": app.state.docker_available, "demo_only": settings.demo_only},
                "allowed_roots": [str(p) for p in settings.allowed_roots]}

    def service_map_window(after: float | None, before: float | None) -> tuple[int | None, int | None]:
        if ((after is not None and (not math.isfinite(after) or after < 0))
                or (before is not None and (not math.isfinite(before) or before < 0))
                or (after is not None and before is not None and before < after)):
            raise HTTPException(422, "时间范围无效")
        try:
            return (int(after * 1_000_000_000) if after is not None else None,
                    int(before * 1_000_000_000) if before is not None else None)
        except OverflowError as exc:
            raise HTTPException(422, "时间范围无效") from exc

    def service_map_trace_ids(values: list[str]) -> set[str] | None:
        if len(values) > 100:
            raise HTTPException(422, "最多选择 100 条 Trace")
        if any(len(value) != 32 or not re.fullmatch(r"[0-9a-fA-F]{32}", value) for value in values):
            raise HTTPException(422, "trace_id 必须是 32 位十六进制值")
        return {value.lower() for value in values} if values else None

    def service_map_status_code(value: str | None) -> str | None:
        if value is None:
            return None
        try:
            normalize_status_filter(value)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return value.strip()

    def route_latency_time(value: str | None, field: str) -> int | None:
        if value is None:
            return None
        if len(value) > 64:
            raise HTTPException(422, f"{field} 必须是有效的 ISO-8601 时间")
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                raise ValueError("timezone is required")
            timestamp = parsed.timestamp()
        except (ValueError, OverflowError, OSError) as exc:
            raise HTTPException(422, f"{field} 必须是带时区的 ISO-8601 时间") from exc
        if not math.isfinite(timestamp) or timestamp < 0:
            raise HTTPException(422, f"{field} 时间范围无效")
        return int(timestamp * 1_000_000_000)

    def query_owner(value: str | None) -> str:
        if value is None or re.fullmatch(r"[0-9a-f]{32}", value) is None:
            raise HTTPException(400, "X-TraceForge-User must be a 32-character lowercase hex ID")
        return value

    def trace_search(filters: dict, spans: list[dict] | None = None) -> dict:
        spans = store.trace_spans() if spans is None else spans
        matches = filter_spans(spans, {**filters, "search": ""})
        search = filters.get("search", "").strip().casefold()
        match_ids = {
            span["trace_id"] for span in matches
            if search in span["service"].casefold() or search in span["trace_id"].casefold()
        }
        grouped: dict[str, list[dict]] = defaultdict(list)
        for span in spans:
            if span["trace_id"] in match_ids:
                grouped[span["trace_id"]].append(span)
        traces = []
        for trace_id, trace_spans in grouped.items():
            first = min(span["start_time_unix_nano"] for span in trace_spans)
            traces.append({
                "trace_id": trace_id,
                "span_count": len(trace_spans),
                "services": sorted({span["service"] for span in trace_spans}),
                "started_at": datetime.fromtimestamp(first / 1_000_000_000, UTC).isoformat(),
            })
        traces.sort(key=lambda trace: (trace["started_at"], trace["trace_id"]), reverse=True)
        return {"traces": traces, "total": len(traces)}

    def request_bookmark_metadata(spans: list[dict]) -> dict:
        requests = search_requests(spans)["results"]
        request = requests[0] if requests else None
        starts = [int(span.get("start_time_unix_nano", 0)) for span in spans]
        ends = [int(span.get("end_time_unix_nano", span.get("start_time_unix_nano", 0))) for span in spans]
        started_ns = min(starts, default=0)
        status_code = request.get("http_status_code") if request else None
        failed = any(span.get("error") or span.get("status_code") == 2 for span in spans)
        failed = failed or (status_code is not None and status_code >= 400)
        return {
            "started_at": request["started_at"] if request else datetime.fromtimestamp(
                started_ns / 1_000_000_000, UTC).isoformat(),
            "entry_service": request.get("entry_service") if request else next(
                (span.get("service") for span in spans if span.get("service")), "未知服务"),
            "status": "error" if failed else "ok",
            "http_status_code": status_code,
            "duration_ms": request["duration_ms"] if request else max(0, max(ends, default=started_ns) - started_ns) / 1_000_000,
            "path": request.get("path") if request else None,
            "span_count": len(spans),
        }

    def trace_export_response(result: dict, filename: str) -> Response:
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(["trace_id", "started_at", "span_count", "services"])
        for trace in result["traces"]:
            services = "; ".join(trace["services"])
            if services.startswith(("=", "+", "-", "@", "\t", "\r")):
                services = "'" + services
            writer.writerow([trace["trace_id"], trace["started_at"], trace["span_count"], services])
        return Response(
            content=output.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"},
        )

    def search_filters(search: str, service: str | None, after: float | None,
                       before: float | None, status: str | None) -> dict:
        if len(search) > 256:
            raise HTTPException(422, "搜索内容最长 256 字符")
        service_map_window(after, before)
        filters: dict = {"search": search}
        try:
            if service and service.strip():
                filters["service"] = service.strip()
            if after is not None:
                filters["from"] = datetime.fromtimestamp(after, UTC).isoformat()
            if before is not None:
                filters["until"] = datetime.fromtimestamp(before, UTC).isoformat()
            if status is not None:
                filters["status"] = status
        except (OverflowError, OSError, ValueError) as exc:
            raise HTTPException(422, "Trace 搜索过滤条件无效") from exc
        return filters

    def saved_query_response(row: dict, spans: list[dict] | None = None) -> dict:
        count = len({span["trace_id"] for span in filter_spans(spans if spans is not None else store.trace_spans(), row["filters"])})
        return {key: value for key, value in row.items() if key != "owner_id"} | {"result_count": count}

    @app.post("/api/traces/import", status_code=201)
    async def import_traces(request: Request):
        from .otlp_ingest.core import IngestLimits, ingest

        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > IngestLimits().max_payload_bytes:
                raise HTTPException(413, "OTLP JSON 超过 16 MB 限制")
        try:
            payload = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
            raise HTTPException(400, "请求必须是有效的 OTLP JSON") from exc
        if not isinstance(payload, dict):
            raise HTTPException(422, "OTLP JSON 顶层必须是对象")
        result = ingest(payload, IngestLimits())
        if not result.spans:
            raise HTTPException(422, {"detail": "没有可导入的有效 span", "summary": result.summary,
                                      "diagnostics": result.diagnostics[:50]})
        spans = [{**normalize_span(span), **capture_http_fields(span),
                  "attributes": span.get("attributes", {}),
                  "resource_attributes": span.get("resource_attributes", {}),
                  "scope": span.get("scope", {}),
                  "status": span.get("status", {}),
                  "exception_type": capture_exception_type(span)} for span in result.spans]
        imported = store.import_trace_spans(spans, result.summary)
        return {**imported, "summary": result.summary, "diagnostics": result.diagnostics[:50],
                "diagnostics_truncated": len(result.diagnostics) > 50}

    @app.post("/api/traces/compare")
    def compare_imported_trace_pair(payload: TraceComparisonRequest):
        from .trace_compare import TraceCompareError, compare_imported_traces

        baseline_id = payload.baseline_trace_id
        current_id = payload.current_trace_id
        if baseline_id == current_id:
            raise HTTPException(422, "请选择两条不同的链路")
        baseline = store.trace_details(baseline_id)
        current = store.trace_details(current_id)
        if not baseline or not current:
            raise HTTPException(404, "比较所需的链路不存在")
        try:
            return compare_imported_traces(baseline, current)
        except TraceCompareError as exc:
            raise HTTPException(422, f"链路数据无法比较：{exc}") from exc

    @app.get("/api/traces/compare/report")
    def download_trace_comparison_report(
        baseline_trace_id: str = Query(..., pattern=r"^[0-9a-fA-F]{32}$"),
        current_trace_id: str = Query(..., pattern=r"^[0-9a-fA-F]{32}$"),
    ):
        from .trace_compare import TraceCompareError, compare_imported_traces

        baseline_id = baseline_trace_id.lower()
        current_id = current_trace_id.lower()
        if baseline_id == current_id:
            raise HTTPException(422, "请选择两条不同的链路")
        baseline = store.trace_details(baseline_id)
        current = store.trace_details(current_id)
        if not baseline or not current:
            raise HTTPException(404, "比较所需的链路不存在")
        try:
            report = compare_imported_traces(baseline, current)
        except TraceCompareError as exc:
            raise HTTPException(422, f"链路数据无法比较：{exc}") from exc

        filename = f"trace-comparison-{baseline_id[:8]}-{current_id[:8]}.html"
        return Response(
            content=_render_trace_comparison_report(report),
            media_type="text/html; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )

    @app.get("/api/traces/search")
    def search_traces(search: str = "", service: str | None = Query(None, max_length=256),
                      after: float | None = None, before: float | None = None,
                      status: Literal["error", "ok"] | None = None,
                      path: str | None = Query(None, max_length=256),
                      status_code: str | None = Query(None, max_length=3),
                      min_duration_ms: float | None = Query(None, ge=0),
                      max_duration_ms: float | None = Query(None, ge=0)):
        filters = search_filters(search, service, after, before, status)
        spans = store.trace_spans()
        traces = trace_search(filters, spans)
        trace_ids = {trace["trace_id"] for trace in traces["traces"]}
        try:
            requests = search_requests(
                spans,
                path=path,
                service=service,
                status_code=status_code,
                min_duration_ms=min_duration_ms,
                max_duration_ms=max_duration_ms,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        results = [result for result in requests["results"] if result["trace_id"] in trace_ids]
        bookmarked_by_trace = {item["trace_id"]: item for item in request_bookmarks.list()}
        results = [{**result,
                    "bookmarked": result["trace_id"] in bookmarked_by_trace,
                    "bookmark_note": bookmarked_by_trace.get(result["trace_id"], {}).get("note", "")}
                   for result in results]
        return {
            **traces,
            "results": results,
            "results_total": len(results),
        }

    @app.get("/api/traces/export")
    def export_traces(search: str = "", service: str | None = Query(None, max_length=256),
                      after: float | None = None, before: float | None = None,
                      status: Literal["error", "ok"] | None = None):
        filters = search_filters(search, service, after, before, status)
        return trace_export_response(trace_search(filters), "traceforge-traces.csv")

    @app.get("/api/traces/live-tail")
    def live_tail(cursor: str | None = Query(None, max_length=256), service: str | None = Query(None, max_length=256),
                  operation: str | None = Query(None, max_length=256),
                  status: Literal["error", "ok"] | None = None,
                  min_duration_ms: float | None = Query(None, ge=0),
                  max_duration_ms: float | None = Query(None, ge=0),
                  search: str | None = Query(None, max_length=256), newest_first: bool = True,
                  selected_trace_id: str | None = Query(None, max_length=256),
                  limit: int = Query(100, ge=1, le=500)):
        from .live_tail import query_live_traces

        try:
            return query_live_traces(
                store, cursor=cursor, service=service, operation=operation, status=status,
                min_duration_ms=min_duration_ms, max_duration_ms=max_duration_ms,
                selected_trace_id=selected_trace_id,
                search=search, newest_first=newest_first, limit=limit,
            )
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, "Live-tail 过滤条件无效") from exc

    @app.get("/api/error-groups")
    def list_error_groups(after: float | None = None, before: float | None = None,
                          service: str | None = Query(None, max_length=256),
                          keyword: str | None = Query(None, max_length=256)):
        from .error_groups import query_error_groups

        after_ns, before_ns = service_map_window(after, before)
        service_filter = service.strip() if service and service.strip() else None
        keyword_filter = keyword.strip() if keyword and keyword.strip() else None
        spans = store.trace_spans()
        result = query_error_groups(spans, after_ns=after_ns, before_ns=before_ns,
                                    service=service_filter, keyword=keyword_filter)
        groups = [{key: value for key, value in group.items() if key != "traces"}
                  for group in result["groups"]]
        unclassified_result = result["unclassified_failures"] or {
            "id": "unclassified", "exception_type": None, "message": None, "count": 0,
            "error_span_count": 0, "first_seen": None, "last_seen": None,
            "services": [], "representative": None, "traces": [],
        }
        unclassified = {key: value for key, value in unclassified_result.items() if key != "traces"}
        services = sorted({span["service"] for span in spans
                           if (after_ns is None or span["start_time_unix_nano"] >= after_ns)
                           and (before_ns is None or span["start_time_unix_nano"] <= before_ns)})
        return {"total_failures": result["total_failures"], "groups": groups,
                "unclassified_failures": unclassified, "available_services": services}

    @app.get("/api/error-groups/{group_id}")
    def error_group_details(group_id: str, after: float | None = None, before: float | None = None,
                            service: str | None = Query(None, max_length=256),
                            keyword: str | None = Query(None, max_length=256)):
        from .error_groups import query_error_groups

        after_ns, before_ns = service_map_window(after, before)
        service_filter = service.strip() if service and service.strip() else None
        keyword_filter = keyword.strip() if keyword and keyword.strip() else None
        spans = store.trace_spans()
        result = query_error_groups(spans, after_ns=after_ns, before_ns=before_ns,
                                    service=service_filter, keyword=keyword_filter)
        if group_id == "unclassified":
            group = result["unclassified_failures"]
        else:
            group = next((item for item in result["groups"] if item["id"] == group_id), None)
        if group is None or not group["count"]:
            raise HTTPException(404, "当前筛选范围内没有此错误分组")
        summary = {key: value for key, value in group.items() if key != "traces"}
        span_counts: dict[str, int] = defaultdict(int)
        for span in spans:
            span_counts[span["trace_id"]] += 1
        traces = [{**trace, "span_count": span_counts[trace["trace_id"]]} for trace in group["traces"]]
        return {"group": summary, "traces": traces}

    @app.get("/api/route-latency")
    def route_latency(service: str | None = Query(None, max_length=256),
                      start: str | None = Query(None, max_length=64),
                      end: str | None = Query(None, max_length=64),
                      sort: Literal["request_count", "p95", "error_rate"] = "request_count"):
        from .route_latency import query_route_latency

        start_ns = route_latency_time(start, "start")
        end_ns = route_latency_time(end, "end")
        if start_ns is not None and end_ns is not None and end_ns < start_ns:
            raise HTTPException(422, "结束时间不能早于开始时间")
        service_filter = service.strip() if service and service.strip() else None
        try:
            result = query_route_latency(store.trace_spans(), start_ns=start_ns, end_ns=end_ns,
                                         service=service_filter, sort=sort)
        except ValueError as exc:
            raise HTTPException(422, "路由排行筛选条件无效") from exc
        return result | {"start": start, "end": end}

    @app.get("/api/saved-queries")
    def list_saved_queries(x_traceforge_user: str | None = Header(None, alias="X-TraceForge-User")):
        owner = query_owner(x_traceforge_user)
        spans = store.trace_spans()
        try:
            return [saved_query_response(row, spans) for row in saved_queries.list(owner)]
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    def owned_saved_query(owner: str, query_id: str) -> dict:
        row = next((item for item in saved_queries.list(owner) if item["id"] == query_id), None)
        if row is None:
            raise HTTPException(404, "已保存的查询不存在")
        return row

    @app.get("/api/saved-queries/{query_id}/apply")
    def apply_saved_query(query_id: str,
                          x_traceforge_user: str | None = Header(None, alias="X-TraceForge-User")):
        owner = query_owner(x_traceforge_user)
        row = owned_saved_query(owner, query_id)
        return {"query": saved_query_response(row), **trace_search(row["filters"])}

    @app.get("/api/saved-queries/{query_id}/export")
    def export_saved_query(query_id: str,
                           x_traceforge_user: str | None = Header(None, alias="X-TraceForge-User")):
        owner = query_owner(x_traceforge_user)
        row = owned_saved_query(owner, query_id)
        return trace_export_response(trace_search(row["filters"]), f"traceforge-query-{row['id']}.csv")

    @app.post("/api/saved-queries", status_code=201)
    async def create_saved_query(request: Request, x_traceforge_user: str | None = Header(None, alias="X-TraceForge-User")):
        owner = query_owner(x_traceforge_user)
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise HTTPException(400, "请求必须是有效 JSON") from exc
        if not isinstance(body, dict):
            raise HTTPException(422, "请求必须是 JSON 对象")
        try:
            row = saved_queries.create(owner, body.get("name"), body.get("filters", {}))
            return saved_query_response(row)
        except SavedQueryConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.patch("/api/saved-queries/{query_id}")
    async def rename_saved_query(query_id: str, request: Request,
                                 x_traceforge_user: str | None = Header(None, alias="X-TraceForge-User")):
        owner = query_owner(x_traceforge_user)
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise HTTPException(400, "请求必须是有效 JSON") from exc
        if not isinstance(body, dict):
            raise HTTPException(422, "请求必须是 JSON 对象")
        try:
            return saved_query_response(saved_queries.rename(owner, query_id, body.get("name")))
        except SavedQueryConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except SavedQueryNotFound as exc:
            raise HTTPException(404, "已保存的查询不存在") from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.delete("/api/saved-queries/{query_id}", status_code=204)
    def delete_saved_query(query_id: str, x_traceforge_user: str | None = Header(None, alias="X-TraceForge-User")):
        owner = query_owner(x_traceforge_user)
        try:
            saved_queries.delete(owner, query_id)
        except SavedQueryNotFound as exc:
            raise HTTPException(404, "已保存的查询不存在") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return Response(status_code=204)

    @app.get("/api/service-map")
    def service_map(after: float | None = None, before: float | None = None,
                    service: str | None = None,
                    status_code: str | None = Query(default=None, max_length=3),
                    trace_id: list[str] = Query(default=[])):
        after_ns, before_ns = service_map_window(after, before)
        status_code = service_map_status_code(status_code)
        selected_traces = service_map_trace_ids(trace_id)
        result = build_service_map(store.trace_spans(), after_ns, before_ns,
                                   service.strip() if service and service.strip() else None,
                                   status_code, selected_traces)
        return result

    @app.get("/api/service-map/edges/{edge_id}")
    def service_edge_details(edge_id: str, after: float | None = None, before: float | None = None,
                             service: str | None = None,
                             status_code: str | None = Query(default=None, max_length=3),
                             trace_id: list[str] = Query(default=[])):
        after_ns, before_ns = service_map_window(after, before)
        status_code = service_map_status_code(status_code)
        selected_traces = service_map_trace_ids(trace_id)
        service = service.strip() if service and service.strip() else None
        spans = store.trace_spans()
        edge = next((item for item in build_service_map(spans, after_ns, before_ns, service,
                                                        status_code, selected_traces)["edges"]
                     if item["id"] == edge_id), None)
        if edge is None:
            raise HTTPException(404, "此时间范围内没有匹配的服务调用")
        calls = edge_trace_details(spans, edge_id, after_ns, before_ns, service,
                                   status_code, selected_traces)
        return {"edge": edge, "calls": calls,
                "trace_ids": sorted({call["trace_id"] for call in calls})}

    @app.get("/api/traces/{trace_id}")
    def trace_details(trace_id: str):
        if len(trace_id) != 32 or any(char not in "0123456789abcdefABCDEF" for char in trace_id):
            raise HTTPException(422, "trace ID 必须是 32 位十六进制值")
        normalized_trace_id = trace_id.lower()
        spans = store.trace_details(normalized_trace_id)
        if not spans:
            raise HTTPException(404, "Trace 不存在")
        try:
            projection = build_waterfall_rows(spans)
        except WaterfallInputError as exc:
            raise HTTPException(422, f"无法生成链路瀑布图：{exc}") from exc
        waterfall = {
            "trace_id": normalized_trace_id,
            "start_time_unix_nano": projection["start_time_unix_nano"],
            "end_time_unix_nano": projection["end_time_unix_nano"],
            "duration_ns": projection["duration_ns"],
            "rows": [
                {key: row[key] for key in (
                    "span_id", "parent_span_id", "depth", "children", "start_time_unix_nano",
                    "end_time_unix_nano", "duration_ns", "matches_filter"
                )}
                for row in projection["rows"]
            ],
            "parallel_intervals": projection["parallel_intervals"],
        }
        return {"trace_id": normalized_trace_id,
                "spans": [{key: value for key, value in span.items() if key != "http_attributes"} for span in spans],
                "waterfall": waterfall,
                "bookmark": request_bookmarks.get(normalized_trace_id)}

    @app.get("/api/request-bookmarks")
    def get_request_bookmarks():
        bookmarks = request_bookmarks.list()
        return {"bookmarks": bookmarks, "total": len(bookmarks)}

    @app.put("/api/traces/{trace_id}/bookmark")
    def save_request_bookmark(trace_id: str, data: RequestBookmarkRequest):
        if len(trace_id) != 32 or any(char not in "0123456789abcdefABCDEF" for char in trace_id):
            raise HTTPException(422, "trace ID 必须是 32 位十六进制值")
        normalized_trace_id = trace_id.lower()
        spans = store.trace_details(normalized_trace_id)
        if not spans:
            raise HTTPException(404, "Trace 不存在")
        return request_bookmarks.save(normalized_trace_id, data.note,
                                      metadata=request_bookmark_metadata(spans))

    @app.delete("/api/traces/{trace_id}/bookmark")
    def delete_request_bookmark(trace_id: str):
        if len(trace_id) != 32 or any(char not in "0123456789abcdefABCDEF" for char in trace_id):
            raise HTTPException(422, "trace ID 必须是 32 位十六进制值")
        request_bookmarks.delete(trace_id.lower())
        return {"bookmarked": False}

    @app.get("/api/traces/{trace_id}/waterfall.png")
    def trace_waterfall_png(trace_id: str, collapsed: list[str] = Query(default=[])):
        if len(trace_id) != 32 or any(char not in "0123456789abcdefABCDEF" for char in trace_id):
            raise HTTPException(422, "trace ID 必须是 32 位十六进制值")
        if len(collapsed) > 500:
            raise HTTPException(422, "最多可折叠 500 个 span")
        if any(not re.fullmatch(r"[0-9a-fA-F]{16}", span_id) for span_id in collapsed):
            raise HTTPException(422, "折叠 span ID 必须是 16 位十六进制值")
        normalized_trace_id = trace_id.lower()
        spans = store.trace_details(normalized_trace_id)
        if not spans:
            raise HTTPException(404, "Trace 不存在")
        from .waterfall_export import WaterfallTooLarge, render_trace_waterfall_png

        try:
            content = render_trace_waterfall_png(normalized_trace_id, spans, collapsed_span_ids=collapsed)
        except WaterfallTooLarge as exc:
            raise HTTPException(413, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return Response(
            content=content,
            media_type="image/png",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="traceforge-{normalized_trace_id}-waterfall.png"',
            },
        )

    def trace_flamegraph_data(trace_id: str) -> dict:
        if not re.fullmatch(r"[0-9a-fA-F]{32}", trace_id):
            raise HTTPException(422, "trace ID 必须是 32 位十六进制值")
        normalized_trace_id = trace_id.lower()
        spans = store.trace_details(normalized_trace_id)
        if not spans:
            raise HTTPException(404, "Trace 不存在")

        from .flamegraph_export import build_flamegraph

        return build_flamegraph(normalized_trace_id, spans)

    @app.get("/api/traces/{trace_id}/flamegraph")
    def trace_flamegraph(trace_id: str):
        return JSONResponse(trace_flamegraph_data(trace_id), headers={"Cache-Control": "no-store"})

    @app.get("/api/traces/{trace_id}/flamegraph.svg")
    def trace_flamegraph_svg(trace_id: str):
        from .flamegraph_export.svg import render_flamegraph_svg

        data = trace_flamegraph_data(trace_id)
        return Response(
            content=render_flamegraph_svg(data),
            media_type="image/svg+xml",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'attachment; filename="traceforge-{data["trace_id"]}-flamegraph.svg"',
                "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; "
                                           "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'",
            },
        )

    @app.get("/api/traces/{trace_id}/flamegraph.html")
    def trace_flamegraph_html(trace_id: str):
        from .flamegraph_export.svg import render_flamegraph_html

        return Response(
            content=render_flamegraph_html(trace_flamegraph_data(trace_id)),
            media_type="text/html",
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; "
                                           "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'",
            },
        )

    @app.get("/api/traces/{trace_id}/share-link")
    def trace_share_link(trace_id: str, span_id: str | None = Query(None, pattern=r"^[0-9a-fA-F]{16}$")):
        if len(trace_id) != 32 or any(char not in "0123456789abcdefABCDEF" for char in trace_id):
            raise HTTPException(422, "trace ID 必须是 32 位十六进制值")
        normalized_trace_id = trace_id.lower()
        spans = store.trace_details(normalized_trace_id)
        if not spans:
            raise HTTPException(404, "Trace 不存在")
        normalized_span_id = span_id.lower() if span_id else None
        if normalized_span_id and not any(span["span_id"] == normalized_span_id for span in spans):
            raise HTTPException(404, "Span 不存在")

        from .trace_share_links import build_trace_share_url

        return {"url": build_trace_share_url(normalized_trace_id, normalized_span_id)}

    @app.get("/api/traces/{trace_id}/service-timing")
    def trace_service_timing(trace_id: str, service: str | None = Query(None, max_length=256)):
        if len(trace_id) != 32 or any(char not in "0123456789abcdefABCDEF" for char in trace_id):
            raise HTTPException(422, "trace ID 必须是 32 位十六进制值")
        normalized_trace_id = trace_id.lower()
        spans = store.trace_details(normalized_trace_id)
        if not spans:
            raise HTTPException(404, "Trace 不存在")
        selected_service = service.strip() if service is not None else None
        if selected_service == "":
            selected_service = None
        requests = [
            {key: value for key, value in span.items() if key != "http_attributes"}
            for span in spans
            if selected_service is None or normalize_span(span)["service"] == selected_service
        ]
        return {
            "trace_id": normalized_trace_id,
            "services": summarize_services(spans),
            "selected_service": selected_service,
            "requests": requests,
        }

    @app.get("/api/traces/{trace_id}/incident-report")
    def trace_incident_report(trace_id: str, format: Literal["json", "markdown"] = "json"):
        if len(trace_id) != 32 or any(char not in "0123456789abcdefABCDEF" for char in trace_id):
            raise HTTPException(422, "Trace ID 必须是 32 位十六进制值")
        normalized_trace_id = trace_id.lower()
        spans = store.trace_details(normalized_trace_id)
        if not spans:
            raise HTTPException(404, "Trace 不存在")

        from .incident_report import build_report_from_spans, render_markdown

        report = build_report_from_spans(normalized_trace_id, spans)
        headers = {"Cache-Control": "no-store"}
        if format == "json":
            return JSONResponse(report, headers=headers)

        return Response(
            content=render_markdown(report),
            media_type="text/markdown",
            headers={**headers, "Content-Disposition":
                     f'attachment; filename="traceforge-{normalized_trace_id}-incident-report.md"'},
        )

    @app.get("/api/traces/{trace_id}/share-report")
    def share_trace_report(trace_id: str, hidden_fields: str | None = Query(None, max_length=512)):
        if len(trace_id) != 32 or any(char not in "0123456789abcdefABCDEF" for char in trace_id):
            raise HTTPException(422, "trace ID 必须是 32 位十六进制值")
        spans = store.trace_details(trace_id.lower())
        if not spans:
            raise HTTPException(404, "Trace 不存在")

        from .trace_sharing import normalize_hidden_fields, render_trace_report

        try:
            selected_fields = normalize_hidden_fields(hidden_fields)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        html = render_trace_report(trace_id.lower(), spans, list(selected_fields))
        return Response(
            content=html,
            media_type="text/html",
            headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'",
            },
        )

    @app.post("/api/traces/{trace_id}/spans/{span_id}/repro-case")
    def create_repro_case(trace_id: str, span_id: str):
        if (len(trace_id) != 32 or any(char not in "0123456789abcdefABCDEF" for char in trace_id)
                or len(span_id) != 16 or any(char not in "0123456789abcdefABCDEF" for char in span_id)):
            raise HTTPException(422, "Trace 和 span ID 必须分别是 32 位和 16 位十六进制值")
        trace_id, span_id = trace_id.lower(), span_id.lower()
        spans = store.trace_details(trace_id)
        if not spans:
            raise HTTPException(404, "Trace 不存在")
        try:
            return build_repro_case(trace_id, span_id, spans)
        except KeyError as exc:
            raise HTTPException(404, "Span 不存在") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.put("/api/traces/{trace_id}/spans/{span_id}/annotation")
    def annotate_span(trace_id: str, span_id: str, data: SpanAnnotation):
        if (len(trace_id) != 32 or any(char not in "0123456789abcdefABCDEF" for char in trace_id)
                or len(span_id) != 16 or any(char not in "0123456789abcdefABCDEF" for char in span_id)):
            raise HTTPException(422, "Trace 和 span ID 必须分别是 32 位和 16 位十六进制值")
        labels = [label.strip() for label in data.labels if label.strip()]
        if any(len(label) > 80 for label in labels):
            raise HTTPException(422, "单个标签最多 80 字符")
        try:
            return store.set_span_annotation(trace_id.lower(), span_id.lower(), {**data.model_dump(), "labels": labels})
        except KeyError as exc:
            raise HTTPException(404, "Span 不存在") from exc

    @app.get("/api/traces/{trace_id}/spans/{span_id}/notes")
    def get_span_notes(trace_id: str, span_id: str):
        if (len(trace_id) != 32 or any(char not in "0123456789abcdefABCDEF" for char in trace_id)
                or len(span_id) != 16 or any(char not in "0123456789abcdefABCDEF" for char in span_id)):
            raise HTTPException(422, "Trace 和 span ID 必须分别是 32 位和 16 位十六进制值")
        try:
            return {"notes": store.span_notes(trace_id.lower(), span_id.lower())}
        except KeyError as exc:
            raise HTTPException(404, "Span 不存在") from exc

    @app.post("/api/traces/{trace_id}/spans/{span_id}/notes", status_code=201)
    def create_span_note(trace_id: str, span_id: str, data: SpanNoteRequest):
        if (len(trace_id) != 32 or any(char not in "0123456789abcdefABCDEF" for char in trace_id)
                or len(span_id) != 16 or any(char not in "0123456789abcdefABCDEF" for char in span_id)):
            raise HTTPException(422, "Trace 和 span ID 必须分别是 32 位和 16 位十六进制值")
        try:
            return store.create_span_note(trace_id.lower(), span_id.lower(), data.body)
        except KeyError as exc:
            raise HTTPException(404, "Span 不存在") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.patch("/api/traces/{trace_id}/spans/{span_id}/notes/{note_id}")
    def update_span_note(trace_id: str, span_id: str, note_id: str, data: SpanNoteRequest):
        if (len(trace_id) != 32 or any(char not in "0123456789abcdefABCDEF" for char in trace_id)
                or len(span_id) != 16 or any(char not in "0123456789abcdefABCDEF" for char in span_id)):
            raise HTTPException(422, "Trace 和 span ID 必须分别是 32 位和 16 位十六进制值")
        if not re.fullmatch(r"[0-9a-fA-F]{32}", note_id):
            raise HTTPException(422, "注释 ID 无效")
        try:
            return store.update_span_note(trace_id.lower(), span_id.lower(), note_id.lower(), data.body)
        except KeyError as exc:
            raise HTTPException(404, "注释不存在") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.delete("/api/traces/{trace_id}/spans/{span_id}/notes/{note_id}")
    def delete_span_note(trace_id: str, span_id: str, note_id: str):
        if (len(trace_id) != 32 or any(char not in "0123456789abcdefABCDEF" for char in trace_id)
                or len(span_id) != 16 or any(char not in "0123456789abcdefABCDEF" for char in span_id)):
            raise HTTPException(422, "Trace 和 span ID 必须分别是 32 位和 16 位十六进制值")
        if not re.fullmatch(r"[0-9a-fA-F]{32}", note_id):
            raise HTTPException(422, "注释 ID 无效")
        try:
            store.delete_span_note(trace_id.lower(), span_id.lower(), note_id.lower())
        except KeyError as exc:
            raise HTTPException(404, "注释不存在") from exc
        return {"deleted": True}

    @app.get("/api/span-bookmarks")
    def get_span_bookmarks(service: str | None = Query(None, max_length=256)):
        return list_span_bookmarks(store, service)

    @app.get("/api/investigations")
    def list_investigations():
        return store.list_investigations()

    @app.post("/api/investigations", status_code=201)
    def create_investigation(data: InvestigationCreate):
        try:
            return store.create_investigation(data.title, data.owner,
                                              [item.model_dump() for item in data.span_ids])
        except KeyError as exc:
            raise HTTPException(404, "所选 trace 或 span 不存在") from exc

    @app.get("/api/investigations/{investigation_id}")
    def get_investigation(investigation_id: str, label: str | None = None,
                          severity: Literal["low", "medium", "high", "critical"] | None = None,
                          errors_only: bool = False):
        investigation = store.get_investigation(investigation_id, label=label,
                                                severity=severity, errors_only=errors_only)
        if investigation is None:
            raise HTTPException(404, "调查工作区不存在")
        return investigation

    @app.put("/api/investigations/{investigation_id}")
    def update_investigation(investigation_id: str, data: InvestigationUpdate):
        try:
            investigation = store.update_investigation(investigation_id, data.title, data.owner,
                                                       [item.model_dump() for item in data.span_ids])
        except KeyError as exc:
            raise HTTPException(404, "所选 trace 或 span 不存在") from exc
        if investigation is None:
            raise HTTPException(404, "调查工作区不存在")
        return investigation

    @app.get("/api/investigations/{investigation_id}/export")
    def export_investigation(investigation_id: str, format: Literal["html", "markdown"] = "html"):
        from .investigations import render_html, render_markdown

        investigation = store.get_investigation(investigation_id)
        if investigation is None:
            raise HTTPException(404, "调查工作区不存在")
        html = format == "html"
        content = render_html(investigation) if html else render_markdown(investigation)
        media_type = "text/html; charset=utf-8" if html else "text/markdown; charset=utf-8"
        return Response(content, media_type=media_type,
                        headers={"Content-Disposition": f'attachment; filename="traceforge-investigation-{investigation_id}.{"html" if html else "md"}"',
                                 "Cache-Control": "no-store"})

    @app.get("/api/projects")
    def list_projects():
        return store.list_projects()

    @app.post("/api/projects", status_code=201)
    def create_project(data: ProjectCreate):
        if settings.demo_only:
            raise HTTPException(403, "此演示仅支持内置合成案例")
        try:
            root = settings.validate_root(data.root)
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc
        if data.runner == "local" and not data.trusted:
            raise HTTPException(400, "本机执行仅允许已明确标记为可信的仓库；其他仓库请选择 Docker")
        return store.create_project({**data.model_dump(), "root": str(root)})

    @app.post("/api/demo", status_code=201)
    def create_demo():
        project = None if settings.demo_only else next((p for p in store.list_projects() if Path(p["root"]) == DEMO_ROOT.resolve()), None)
        if project is None:
            project = store.create_project({"name": "Checkout · 数量计算回归", "root": str(DEMO_ROOT.resolve()),
                                            "test_command": [sys.executable, "-m", "unittest", "discover", "-v"],
                                            "runner": "local", "trusted": True, "github_repo": None})
        run = store.create_run({"project_id": project["id"], "title": "结算金额遗漏商品数量",
                                "query": "购买3件19.90元的商品，calculate_total返回19.90，预期59.70。CI的数量、折扣、多行和零数量测试失败。请定位并修复，保留现有测试。",
                                "mode": "replay"})
        return {"project": project, "run": public_run(run)}

    @app.get("/api/runs")
    def list_runs():
        return [public_run(run) for run in store.list_runs()]

    @app.post("/api/runs", status_code=201)
    def create_run(data: RunCreate, idempotency_key: str | None = Header(None)):
        if settings.demo_only:
            raise HTTPException(403, "此演示仅支持内置合成案例")
        if data.swarm_branches and data.mode != "live":
            raise HTTPException(422, "多假设调查需要真实模型模式")
        project = store.get_project(data.project_id)
        if not project:
            raise HTTPException(404, "项目不存在")
        if data.mode == "live" and not settings.provider_configured:
            raise HTTPException(400, "请在服务端设置 TRACEFORGE_API_KEY 和 TRACEFORGE_MODEL")
        if data.mode == "replay" and Path(project["root"]).resolve() != DEMO_ROOT.resolve():
            raise HTTPException(400, "离线回放只支持内置 Checkout 样例；真实项目请选择检索调查或真实模型")
        if idempotency_key and len(idempotency_key) > 200:
            raise HTTPException(400, "Idempotency-Key 最长 200 字符")
        return public_run(store.create_run(data.model_dump(exclude_none=True), idempotency_key=idempotency_key))

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str):
        return public_run(require_run(run_id))

    @app.get("/api/runs/{run_id}/events")
    def get_events(run_id: str, after: int = 0):
        require_run(run_id)
        return store.events(run_id, max(0, after))

    @app.get("/api/runs/{run_id}/report")
    def report(run_id: str, format: Literal["json", "markdown"] = "markdown"):
        snapshot = store.report_snapshot(run_id)
        if snapshot is None:
            raise HTTPException(404, "任务不存在")
        document = build_report(snapshot["run"], snapshot["project"], snapshot["events"],
                                secrets=(settings.api_key, settings.api_token),
                                events_truncated=snapshot["events_truncated"])
        # IDs are generated by the store; use only hexadecimal filename characters.
        name = "".join(char for char in run_id.lower() if char in "0123456789abcdef")[:32] or "run"
        suffix = "json" if format == "json" else "md"
        headers = {"Content-Disposition": f'attachment; filename="traceforge-report-{name}.{suffix}"',
                   "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
        if format == "json":
            return JSONResponse(document, headers=headers)
        return Response(render_markdown(document), media_type="text/markdown; charset=utf-8", headers=headers)

    @app.get("/api/runs/{run_id}/stream")
    async def stream(run_id: str, request: Request, after: int = 0, last_event_id: str | None = Header(None)):
        require_run(run_id)
        try:
            cursor = max(after, int(last_event_id or 0))
        except ValueError:
            raise HTTPException(400, "Last-Event-ID 必须是整数")

        async def events():
            nonlocal cursor
            while not await request.is_disconnected():
                rows = await asyncio.to_thread(store.events, run_id, cursor)
                for event in rows:
                    cursor = event["id"]
                    yield f"id: {cursor}\nevent: trace\ndata: {encode(event)}\n\n"
                run = await asyncio.to_thread(store.get_run, run_id)
                if run["status"] in TERMINAL and len(rows) < 1000:
                    return
                yield ": heartbeat\n\n"
                await asyncio.sleep(1)

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/runs/{run_id}/approve")
    def approve(run_id: str, body: Approval):
        require_run(run_id)
        return public_run(store.decide(run_id, body.decision, body.patch_digest))

    @app.post("/api/runs/{run_id}/cancel")
    def cancel(run_id: str):
        run = require_run(run_id)
        if run["status"] not in TERMINAL:
            run = store.update_run(run_id, status="cancelled", state={"cancel_requested": True})
            store.add_event(run_id, "run.cancelled", {"requested_by": "user"})
        return public_run(run)

    @app.get("/api/runs/{run_id}/artifact")
    def artifact(run_id: str):
        run = require_run(run_id)
        raw = run["state"].get("verification", {}).get("artifact_path")
        if not raw:
            raise HTTPException(404, "当前任务尚无补丁文件")
        path = Path(raw).resolve()
        if not path.is_relative_to(settings.data_dir.resolve()) or not path.is_file():
            raise HTTPException(404, "补丁文件不可用")
        return FileResponse(path, media_type="text/x-diff", filename=f"traceforge-{run_id[:8]}.patch")

    @app.get("/api/metrics")
    def metrics():
        return store.metrics()

    @app.get("/api/memories")
    def memories(project_id: str):
        if not store.get_project(project_id):
            raise HTTPException(404, "项目不存在")
        return store.memories(project_id)

    @app.get("/api/evaluation")
    def evaluation():
        path = settings.data_dir / "evaluation.json"
        if path.is_file():
            return {"available": True, **json.loads(path.read_text(encoding="utf-8"))}
        return {"available": False}

    @app.get("/api/benchmarks/incidents")
    def incident_catalog():
        from .incidents import list_incidents
        return {"cases": list_incidents()}

    @app.get("/api/benchmarks/latest")
    def benchmark_latest():
        path = settings.data_dir / "benchmark" / "latest.json"
        if not path.is_file():
            return JSONResponse({"available": False, "message": "尚未运行多故障基准；请执行 traceforge benchmark"}, status_code=404)
        try:
            return {"available": True, **json.loads(path.read_text(encoding="utf-8"))}
        except (OSError, ValueError) as exc:
            raise HTTPException(500, f"基准报告不可读：{type(exc).__name__}") from exc

    @app.get("/api/retrieval-evaluation")
    def retrieval_evaluation():
        path = settings.data_dir / "retrieval-evaluation.json"
        if not path.is_file():
            return JSONResponse({"available": False, "message": "尚未运行检索消融；请执行 traceforge retrieval-evaluate"},
                                status_code=404)
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(report, dict) or report.get("kind") != "synthetic-retrieval-pilot":
                raise ValueError("unknown retrieval report")
            return {**report, "available": True}
        except (OSError, ValueError) as exc:
            raise HTTPException(500, f"检索消融报告不可读：{type(exc).__name__}") from exc

    dist = WEB_ROOT
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True), name="web")
    else:
        @app.get("/")
        def index():
            return {"name": "TraceForge", "message": "运行 web 目录的 npm install && npm run build，或启动 Vite 开发服务器", "docs": "/docs"}
    return app
