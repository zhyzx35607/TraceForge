import html
import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings

FIXTURE = Path(__file__).parents[1] / "examples/traces/investigation-sample.json"
TRACE_ID = "a" * 32
SPAN_ID = "2" * 16
SPAN_NAME = "SELECT orders"


def _markdown_span_blocks(markdown: str) -> list[tuple[str, str]]:
    timeline = markdown.split("## 链路时间线\n", 1)[1]
    lines = timeline.splitlines()
    span_starts = [index for index, line in enumerate(lines)
                   if line.lstrip().startswith("- `")]
    return [
        (lines[start], "\n".join(lines[start:span_starts[position + 1]
                                  if position + 1 < len(span_starts) else len(lines)]))
        for position, start in enumerate(span_starts)
    ]


def _html_span_articles(report: str) -> list[tuple[str, str]]:
    return [
        (match.group(1), match.group(0))
        for match in re.finditer(
            r'<article\b[^>]*data-span-id="([^"]+)"[^>]*>.*?</article>',
            report,
            flags=re.DOTALL,
        )
    ]


def test_imported_span_notes_crud_and_report_exports(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", allowed_roots=[tmp_path])
    app = create_app(settings, start_workers=False)
    notes_url = f"/api/traces/{TRACE_ID}/spans/{SPAN_ID}/notes"
    body = "观察：查询超时；后续：检查索引 <script>alert(1)</script>"

    with TestClient(app) as client:
        imported = client.post("/api/traces/import", json=json.loads(FIXTURE.read_text(encoding="utf-8")))
        assert imported.status_code == 201

        created = client.post(notes_url, json={"body": body})
        assert created.status_code == 201
        original = created.json()
        assert original["body"] == body
        assert original["created_at"] == original["updated_at"]
        unsafe_share_report = client.get(f"/api/traces/{TRACE_ID}/share-report")
        assert "&lt;script&gt;" in unsafe_share_report.text
        assert "<script>alert(1)</script>" not in unsafe_share_report.text

        updated_body = "观察：复现后确认慢查询；后续：增加索引"
        updated = client.patch(f"{notes_url}/{original['id']}", json={"body": updated_body})
        assert updated.status_code == 200
        assert updated.json()["body"] == updated_body
        assert updated.json()["created_at"] == original["created_at"]
        assert updated.json()["updated_at"] >= original["updated_at"]

        listed = client.get(notes_url)
        assert listed.status_code == 200 and listed.json()["notes"] == [updated.json()]
        detail = client.get(f"/api/traces/{TRACE_ID}").json()
        span = next(item for item in detail["spans"] if item["span_id"] == SPAN_ID)
        assert span["span_notes"] == [{
            key: updated.json()[key] for key in ("id", "body", "created_at", "updated_at")
        }]

        markdown = client.get(f"/api/traces/{TRACE_ID}/incident-report?format=markdown")
        share_report = client.get(f"/api/traces/{TRACE_ID}/share-report")
        assert markdown.status_code == share_report.status_code == 200

        markdown_blocks = _markdown_span_blocks(markdown.text)
        target_markdown_blocks = [
            block for title, block in markdown_blocks
            if title.lstrip().startswith(f"- `{SPAN_NAME}`")
        ]
        assert len(target_markdown_blocks) == 1
        target_markdown_block = target_markdown_blocks[0]
        for expected in (updated_body, updated.json()["created_at"], updated.json()["updated_at"]):
            assert expected in target_markdown_block
            assert all(expected not in block for title, block in markdown_blocks
                       if not title.lstrip().startswith(f"- `{SPAN_NAME}`"))

        html_articles = _html_span_articles(share_report.text)
        target_html_articles = [article for span_id, article in html_articles if span_id == SPAN_ID]
        assert len(target_html_articles) == 1
        target_html_article = target_html_articles[0]
        for expected in (updated_body, updated.json()["created_at"], updated.json()["updated_at"]):
            escaped_expected = html.escape(expected)
            assert escaped_expected in target_html_article
            assert all(escaped_expected not in article for span_id, article in html_articles
                       if span_id != SPAN_ID)

        deleted = client.delete(f"{notes_url}/{original['id']}")
        assert deleted.status_code == 200
        assert client.get(notes_url).json()["notes"] == []

        with app.state.store.connect() as db:
            events = list(db.execute(
                "SELECT kind,payload FROM investigation_events WHERE kind LIKE 'span.note.%' ORDER BY id"))
        assert [event["kind"] for event in events] == [
            "span.note.created", "span.note.updated", "span.note.deleted",
        ]
        assert "复现后确认慢查询" in json.loads(events[1]["payload"])["after"]["body"]
