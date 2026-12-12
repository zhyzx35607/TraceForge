"""Start TraceForge and verify span-note CRUD and report exports over HTTP."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from html import escape as html_escape
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "traces" / "slow-fast-db-comparison.json"
TRACE_ID = "b" * 32
SPAN_ID = "2121212121212121"
SPAN_NAME = "查询订单"
ORIGINAL_BODY = "观察：慢请求路径上查询订单耗时偏高。"
UPDATED_BODY = "复核后确认慢查询；后续：增加订单索引。"


def request(base_url: str, path: str, *, body: object | None = None,
            method: str | None = None) -> tuple[int, bytes, dict[str, str]]:
    encoded = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    request_headers = {"Content-Type": "application/json"} if encoded is not None else {}
    http_request = Request(base_url + path, data=encoded, headers=request_headers, method=method)
    with urlopen(http_request, timeout=5) as response:
        headers = {name.lower(): value for name, value in response.headers.items()}
        return response.status, response.read(), headers


def markdown_span_blocks(markdown: str) -> list[tuple[str, str]]:
    timeline = markdown.split("## 链路时间线\n", 1)[1]
    lines = timeline.splitlines()
    span_starts = [index for index, line in enumerate(lines)
                   if line.lstrip().startswith("- `")]
    return [
        (lines[start], "\n".join(lines[start:span_starts[position + 1]
                                  if position + 1 < len(span_starts) else len(lines)]))
        for position, start in enumerate(span_starts)
    ]


def html_span_articles(report: str) -> list[tuple[str, str]]:
    return [
        (match.group(1), match.group(0))
        for match in re.finditer(
            r'<article\b[^>]*data-span-id="([^"]+)"[^>]*>.*?</article>',
            report,
            flags=re.DOTALL,
        )
    ]


def main() -> int:
    tmpdir_value = os.environ.get("TMPDIR")
    if not tmpdir_value:
        raise RuntimeError("请先显式设置 TMPDIR，例如：TMPDIR=/tmp python scripts/smoke_span_notes.py")
    tmpdir = Path(tmpdir_value).expanduser().resolve()
    if not tmpdir.is_dir():
        raise RuntimeError(f"TMPDIR 必须是已存在的目录：{tmpdir}")

    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    spans = [span for group in payload["resourceSpans"]
             for scope in group["scopeSpans"] for span in scope["spans"]]
    selected_span = next(span for span in spans
                         if span["traceId"] == TRACE_ID and span["spanId"] == SPAN_ID)
    assert selected_span["name"] == SPAN_NAME, selected_span

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"
    process = None

    with tempfile.TemporaryDirectory(prefix="traceforge-span-notes-", dir=tmpdir) as raw_data_dir:
        env = {
            **os.environ,
            "TRACEFORGE_DATA_DIR": raw_data_dir,
            "TRACEFORGE_ALLOWED_ROOTS": "[]",
            "TRACEFORGE_DEMO_ONLY": "1",
            "TRACEFORGE_API_KEY": "",
            "TRACEFORGE_API_TOKEN": "",
        }
        process = subprocess.Popen(
            [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 25
            while True:
                if process.poll() is not None:
                    raise RuntimeError(f"应用启动退出，退出码 {process.returncode}")
                try:
                    status, health_body, _ = request(base_url, "/api/health")
                    if status == 200 and json.loads(health_body)["status"] == "ok":
                        break
                except (OSError, URLError, TimeoutError, json.JSONDecodeError):
                    pass
                if time.monotonic() >= deadline:
                    raise RuntimeError("应用在 25 秒内未就绪")
                time.sleep(0.2)

            status, import_body, _ = request(base_url, "/api/traces/import", body=payload)
            imported = json.loads(import_body)
            assert status == 201 and imported["accepted"] > 0 and imported["rejected"] == 0, imported

            notes_path = f"/api/traces/{TRACE_ID}/spans/{SPAN_ID}/notes"
            status, created_body, _ = request(base_url, notes_path, body={"body": ORIGINAL_BODY})
            created = json.loads(created_body)
            assert status == 201 and created["body"] == ORIGINAL_BODY, created
            assert created["created_at"] == created["updated_at"], created

            status, listed_body, _ = request(base_url, notes_path)
            listed = json.loads(listed_body)
            assert status == 200 and listed["notes"] == [created], listed

            status, updated_body, _ = request(
                base_url, f"{notes_path}/{created['id']}", body={"body": UPDATED_BODY}, method="PATCH")
            updated = json.loads(updated_body)
            assert status == 200 and updated["body"] == UPDATED_BODY, updated
            assert updated["created_at"] == created["created_at"], updated
            assert updated["updated_at"] >= created["updated_at"], updated

            status, listed_body, _ = request(base_url, notes_path)
            listed = json.loads(listed_body)
            assert status == 200 and listed["notes"] == [updated], listed

            status, detail_body, _ = request(base_url, f"/api/traces/{TRACE_ID}")
            detail = json.loads(detail_body)
            assert status == 200, detail
            detail_span = next(span for span in detail["spans"] if span["span_id"] == SPAN_ID)
            assert detail_span["name"] == SPAN_NAME, detail_span
            note_from_detail = next(note for note in detail_span["span_notes"] if note["id"] == created["id"])
            assert {key: note_from_detail[key] for key in ("body", "created_at", "updated_at")} == {
                "body": UPDATED_BODY,
                "created_at": updated["created_at"],
                "updated_at": updated["updated_at"],
            }, note_from_detail

            status, markdown_bytes, markdown_headers = request(
                base_url, f"/api/traces/{TRACE_ID}/incident-report?format=markdown")
            assert status == 200 and markdown_headers["content-type"].startswith("text/markdown"), markdown_headers
            markdown = markdown_bytes.decode("utf-8")

            status, html_bytes, html_headers = request(base_url, f"/api/traces/{TRACE_ID}/share-report")
            assert status == 200 and html_headers["content-type"].startswith("text/html"), html_headers
            html = html_bytes.decode("utf-8")

            markdown_blocks = markdown_span_blocks(markdown)
            target_markdown_blocks = [
                block for title, block in markdown_blocks
                if title.lstrip().startswith(f"- `{SPAN_NAME}`")
            ]
            assert len(target_markdown_blocks) == 1, target_markdown_blocks
            target_markdown_block = target_markdown_blocks[0]
            for expected in (UPDATED_BODY, updated["created_at"], updated["updated_at"]):
                assert expected in target_markdown_block, f"Markdown 目标 Span 未包含 {expected!r}"
                assert all(expected not in block for title, block in markdown_blocks
                           if not title.lstrip().startswith(f"- `{SPAN_NAME}`")), (
                    f"Markdown 其他 Span 包含 {expected!r}"
                )

            html_articles = html_span_articles(html)
            target_html_articles = [article for span_id, article in html_articles if span_id == SPAN_ID]
            assert len(target_html_articles) == 1, target_html_articles
            target_html_article = target_html_articles[0]
            for expected in (UPDATED_BODY, updated["created_at"], updated["updated_at"]):
                escaped_expected = html_escape(expected)
                assert escaped_expected in target_html_article, f"HTML 目标 Span 未包含 {expected!r}"
                assert all(escaped_expected not in article for span_id, article in html_articles
                           if span_id != SPAN_ID), f"HTML 其他 Span 包含 {expected!r}"

            status, deleted_body, _ = request(
                base_url, f"{notes_path}/{created['id']}", method="DELETE")
            deleted = json.loads(deleted_body)
            assert status == 200 and deleted == {"deleted": True}, deleted
            status, listed_body, _ = request(base_url, notes_path)
            listed = json.loads(listed_body)
            assert status == 200 and listed["notes"] == [], listed

            print(json.dumps({
                "status": "passed",
                "trace_id": TRACE_ID,
                "span_id": SPAN_ID,
                "span_name": SPAN_NAME,
                "note_id": created["id"],
                "created_at": updated["created_at"],
                "updated_at": updated["updated_at"],
                "markdown_bytes": len(markdown_bytes),
                "html_bytes": len(html_bytes),
                "data_directory": raw_data_dir,
            }, ensure_ascii=False, indent=2))
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
