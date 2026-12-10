"""Seeded oracle checks and named scenarios for critical-path reconstruction."""

from __future__ import annotations

import json
import math
import random
import sys
from collections.abc import Sequence
from itertools import pairwise
from typing import Any

from ..cli import ChineseArgumentParser
from .core import analyze, parse_trace

_SCENARIOS = ("fork-join", "async-link", "cycle", "clock-skew", "missing-reference")


def _diagnostic_codes(result: dict[str, Any]) -> set[str]:
    codes: set[str] = set()
    for item in result.get("diagnostics_structured", []):
        if isinstance(item, dict) and isinstance(item.get("code"), str):
            codes.add(item["code"])
    for item in result.get("diagnostics", []):
        if isinstance(item, str):
            codes.add(item.partition(":")[0])
        elif isinstance(item, dict) and isinstance(item.get("code"), str):
            codes.add(item["code"])
    return codes


def _analyze(data: dict[str, Any]) -> dict[str, Any]:
    spans, diagnostics = parse_trace(data)
    return analyze(spans, diagnostics)


def _no_path(result: dict[str, Any], name: str) -> None:
    path = result.get("critical_path")
    if path not in (None, []):
        raise AssertionError(f"{name}: invalid graph returned a critical path {path!r}")


def _scenario(name: str) -> dict[str, Any]:
    if name == "fork-join":
        data = {
            "spans": [
                {"span_id": "root", "start": 0, "end": 1},
                {"span_id": "left", "start": 1, "end": 5},
                {"span_id": "right", "start": 1, "end": 8},
                {"span_id": "join", "start": 8, "end": 10},
            ],
            "causal_links": [
                {"source_span_id": "root", "target_span_id": "left"},
                {"source_span_id": "root", "target_span_id": "right"},
                {"source_span_id": "left", "target_span_id": "join"},
                {"source_span_id": "right", "target_span_id": "join"},
            ],
        }
        result = _analyze(data)
        if result.get("critical_path") != ["root", "right", "join"]:
            raise AssertionError(f"fork-join: expected the longer branch, got {result.get('critical_path')!r}")
        if not math.isclose(float(result.get("critical_path_duration", math.nan)), 10.0):
            raise AssertionError("fork-join: selected path duration must be 10")
        return result

    if name == "async-link":
        result = _analyze(
            {
                "spans": [
                    {"span_id": "producer", "start": 0, "end": 4},
                    {"span_id": "callback", "start": 8, "end": 10},
                ],
                "causal_links": [{"source_span_id": "producer", "target_span_id": "callback"}],
            }
        )
        if result.get("critical_path") != ["producer", "callback"]:
            raise AssertionError(f"async-link: causal link not selected: {result.get('critical_path')!r}")
        if not math.isclose(float(result.get("critical_path_duration", math.nan)), 10.0):
            raise AssertionError("async-link: elapsed path duration must retain the four-unit wait")
        timing = result.get("timing", {})
        if not math.isclose(float(timing.get("inferred_wait_duration", math.nan)), 4.0):
            raise AssertionError("async-link: expected four units of separately attributed inferred wait")
        if not math.isclose(float(timing.get("critical_path_exclusive_time", math.nan)), 6.0):
            raise AssertionError("async-link: measured span work must remain six units")
        return result

    if name == "cycle":
        result = _analyze(
            {
                "spans": [
                    {"span_id": "a", "start": 0, "end": 1},
                    {"span_id": "b", "start": 1, "end": 2},
                ],
                "causal_links": [
                    {"source_span_id": "a", "target_span_id": "b"},
                    {"source_span_id": "b", "target_span_id": "a"},
                ],
            }
        )
        _no_path(result, name)
        if not _diagnostic_codes(result).intersection({"cycle", "causal_cycle"}):
            raise AssertionError("cycle: expected an explicit cycle diagnostic")
        return result

    if name == "missing-reference":
        result = _analyze(
            {
                "spans": [{"span_id": "orphan", "start": 1, "end": 2}],
                "causal_links": [{"source_span_id": "absent", "target_span_id": "orphan"}],
            }
        )
        _no_path(result, name)
        if not _diagnostic_codes(result).intersection(
            {"missing_link", "missing_reference", "missing_causal_reference", "link_target_missing"}
        ):
            raise AssertionError("missing-reference: expected an explicit missing-reference diagnostic")
        return result

    if name == "clock-skew":
        result = _analyze(
            {
                "spans": [
                    {"span_id": "parent", "start": 5, "end": 10},
                    {"span_id": "child", "start": 2, "end": 4, "parent_span_id": "parent"},
                ]
            }
        )
        codes = _diagnostic_codes(result)
        flags = {str(flag) for flag in result.get("uncertainty_flags", [])}
        if not (
            codes.intersection({"clock_skew", "inconsistent_timestamps", "causal_time_inconsistency"})
            or "clock_skew" in flags
        ):
            raise AssertionError("clock-skew: expected a clock-inconsistency finding")
        findings = result.get("clock_skew_findings")
        if isinstance(findings, list) and findings:
            finding = findings[0]
            if isinstance(finding, dict):
                raw_start = finding.get("observed_start", finding.get("child_start"))
                if raw_start is not None and raw_start != 2:
                    raise AssertionError("clock-skew: reported timestamp was adjusted")
        return result

    raise AssertionError(f"unknown scenario {name!r}")


def _interval_union_length(intervals: list[tuple[float, float]]) -> float:
    ordered = sorted((start, end) for start, end in intervals if end > start)
    if not ordered:
        return 0.0
    total = 0.0
    left, right = ordered[0]
    for start, end in ordered[1:]:
        if start > right:
            total += right - left
            left, right = start, end
        else:
            right = max(right, end)
    return total + right - left


def _oracle(spans: list[dict[str, Any]], links: list[dict[str, str]]) -> tuple[list[str], float, float]:
    """Exhaustively rank paths by elapsed score, measured union, then span IDs."""
    by_id = {span["span_id"]: span for span in spans}
    successors = {span_id: set() for span_id in by_id}
    for link in links:
        source, target = link["source_span_id"], link["target_span_id"]
        successors[source].add(target)

    candidates: list[tuple[float, float, tuple[str, ...]]] = []

    def visit(path: tuple[str, ...]) -> None:
        intervals = [(float(by_id[span_id]["start"]), float(by_id[span_id]["end"])) for span_id in path]
        measured = _interval_union_length(intervals)
        elapsed_score = sum(end - start for start, end in intervals)
        for source_id, target_id in pairwise(path):
            source_end = float(by_id[source_id]["end"])
            target_start = float(by_id[target_id]["start"])
            elapsed_score += max(0.0, target_start - source_end)
        candidates.append((elapsed_score, measured, path))
        for target in sorted(successors[path[-1]]):
            if target in path:
                raise AssertionError("oracle input unexpectedly contains a cycle")
            visit((*path, target))

    for span_id in sorted(by_id):
        visit((span_id,))
    best_score = max(score for score, _measured, _path in candidates)
    score_ties = [candidate for candidate in candidates if candidate[0] == best_score]
    best_measured = max(measured for _score, measured, _path in score_ties)
    tied = [candidate for candidate in score_ties if candidate[1] == best_measured]
    best_path = min(path for _score, _measured, path in tied)
    return list(best_path), best_score, best_measured


def _random_case(rng: random.Random) -> tuple[dict[str, Any], list[str], float, float]:
    count = rng.randint(2, 9)
    spans: list[dict[str, Any]] = []
    cursor = 0
    for index in range(count):
        duration = rng.randint(1, 9)
        span_id = f"s{index:02d}"
        spans.append({"span_id": span_id, "start": cursor, "end": cursor + duration})
        cursor += duration

    links: list[dict[str, str]] = []
    for target_index in range(1, count):
        for source_index in range(target_index):
            if rng.random() < 0.27:
                links.append(
                    {
                        "source_span_id": f"s{source_index:02d}",
                        "target_span_id": f"s{target_index:02d}",
                    }
                )
    data = {"spans": spans, "causal_links": links}
    path, score, measured = _oracle(spans, links)
    return data, path, score, measured


def verify(
    *, seed: int = 731, cases: int = 100, scenarios: Sequence[str] = (), require_oracle_equality: bool = False
) -> dict[str, Any]:
    if isinstance(cases, bool) or not isinstance(cases, int) or not 1 <= cases <= 100_000:
        raise ValueError("cases must be an integer in [1, 100000]")
    rng = random.Random(seed)
    oracle_checks = 0
    for case_number in range(cases):
        data, expected_path, expected_score, expected_measured = _random_case(rng)
        result = _analyze(data)
        actual_path = result.get("critical_path")
        actual_duration = result.get("critical_path_duration")
        expected_elapsed = max(float(span["end"]) for span in data["spans"] if span["span_id"] in expected_path) - min(
            float(span["start"]) for span in data["spans"] if span["span_id"] in expected_path
        )
        actual_timing = result.get("timing", {})
        actual_score = float(actual_timing.get("critical_path_exclusive_time", 0.0)) + float(
            actual_timing.get("inferred_wait_duration", 0.0)
        )
        if actual_path != expected_path:
            raise AssertionError(f"case {case_number}: path mismatch, expected {expected_path!r}, got {actual_path!r}")
        if not isinstance(actual_duration, (int, float)) or not math.isclose(
            float(actual_duration), expected_elapsed, rel_tol=1e-12, abs_tol=1e-12
        ):
            raise AssertionError(
                f"case {case_number}: path elapsed mismatch, expected {expected_elapsed}, got {actual_duration!r}"
            )
        if not math.isclose(actual_score, expected_score, rel_tol=1e-12, abs_tol=1e-12):
            raise AssertionError(
                f"case {case_number}: elapsed score mismatch, expected {expected_score}, got {actual_score!r}"
            )
        if not math.isclose(
            float(actual_timing.get("critical_path_exclusive_time", 0.0)),
            expected_measured,
            rel_tol=1e-12,
            abs_tol=1e-12,
        ):
            raise AssertionError(
                f"case {case_number}: measured-time mismatch, expected {expected_measured}, "
                f"got {actual_timing.get('critical_path_exclusive_time')!r}"
            )
        oracle_checks += 1

    scenario_results = {name: _scenario(name) for name in scenarios}
    if require_oracle_equality and oracle_checks != cases:
        raise AssertionError("oracle equality was required but not checked for every generated case")
    return {
        "status": "ok",
        "seed": seed,
        "cases": cases,
        "oracle_equal": oracle_checks == cases,
        "require_oracle_equality": require_oracle_equality,
        "scenarios": sorted(scenario_results),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = ChineseArgumentParser(description="使用小规模穷举基准校验关键路径分析")
    parser.add_argument("--seed", type=int, default=731, help="生成测试用例的随机种子")
    parser.add_argument("--cases", type=int, default=100, help="生成的测试用例数量")
    parser.add_argument("--scenario", action="append", choices=_SCENARIOS, default=[], help="仅运行指定场景，可重复指定")
    parser.add_argument("--require-oracle-equality", action="store_true", help="要求所有测试用例均与穷举基准一致")
    args = parser.parse_args(argv)
    try:
        result = verify(
            seed=args.seed,
            cases=args.cases,
            scenarios=args.scenario,
            require_oracle_equality=args.require_oracle_equality,
        )
    except (AssertionError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, sort_keys=True), file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
