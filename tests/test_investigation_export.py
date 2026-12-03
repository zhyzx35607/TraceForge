from traceforge.investigations import render_html, render_markdown


def test_investigation_exports_include_selected_span_details_and_safe_source_links():
    investigation = {
        "id": "case-1", "title": "Checkout incident", "owner": "on-call",
        "created_at": "2026-12-03T00:00:00Z", "updated_at": "2026-12-03T00:01:00Z",
        "spans": [{
            "trace_id": "a" * 32, "span_id": "b" * 16, "name": "charge",
            "service": "payments", "start_time_unix_nano": 1_700_000_000_000_000_000,
            "duration_ns": 2_500_000, "status_code": 2, "error": True,
            "error_message": "gateway timeout",
            "bookmarked": True, "labels": ["checkout", "urgent"], "note": "Retry after deploy",
            "severity": "critical", "source_url": "/api/traces/" + "a" * 32,
        }],
    }

    html = render_html(investigation)
    markdown = render_markdown(investigation)
    for content in (html, markdown):
        assert "payments" in content and "charge" in content
        assert "2.500 ms" in content and "gateway timeout" in content
        assert "status 2" in content
        assert "Retry after deploy" in content and "critical" in content
        assert "api/traces/" + "a" * 32 in content
    assert "<script" not in html and "https://" not in html


def test_exports_escape_span_content_and_reject_unsafe_source_url():
    report = {"title": "<img src=x>", "owner": "ops", "spans": [{
        "trace_id": "safe-trace", "span_id": "s1", "name": "<script>alert(1)</script>",
        "service": "api", "note": "[unsafe](javascript:alert(1))", "error": "<b>failed</b>",
        "source_url": "javascript:alert(1)",
    }]}

    html = render_html(report)
    markdown = render_markdown(report)
    assert "<img src=x>" not in html and "<script>alert" not in html
    assert "&lt;script&gt;" in html and "&lt;b&gt;failed&lt;/b&gt;" in html
    assert "<img" not in markdown and "<script" not in markdown
    assert 'href="javascript:' not in html and "[Open trace](javascript:" not in markdown
    assert "\\[unsafe\\]\\(" in markdown


def test_span_error_boolean_and_status_code_are_fallbacks():
    investigation = {"spans": [{"error": True, "status_code": 2}, {"status_code": 1}]}
    assert "Error · status 2" in render_html(investigation)
    assert "status 1" in render_markdown(investigation)
