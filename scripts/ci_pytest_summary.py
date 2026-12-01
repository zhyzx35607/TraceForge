"""Expose pytest failures as GitHub annotations when runner logs are unavailable."""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) != 2:
        raise SystemExit("usage: ci_pytest_summary.py JUNIT_XML")
    report = Path(sys.argv[1])
    if not report.is_file():
        return 0
    try:
        root = ET.parse(report).getroot()
    except (OSError, ET.ParseError) as exc:
        detail = f"JUnit report could not be parsed: {exc}\n{report.read_text(encoding='utf-8', errors='replace')[:5000]}"
        detail = detail[:6000].replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(f"::warning title=pytest JUnit report unavailable::{detail}")
        return 0
    for case in root.iter("testcase"):
        failure = case.find("failure")
        if failure is None:
            failure = case.find("error")
        if failure is None:
            continue
        name = f"{case.get('classname', '')}::{case.get('name', 'unknown')}"
        detail = (failure.get("message", "") + "\n" + (failure.text or "")).strip()
        detail = detail[:6000].replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        title = name.replace("%", "%25").replace(",", "%2C").replace(":", "%3A")
        print(f"::warning title=pytest failure: {title}::{detail}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
