"""Bounded, deterministic tail-based trace sampling for JSON-compatible spans."""
from __future__ import annotations

import hashlib
import json
import sys
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from .cli import ChineseArgumentParser


@dataclass
class Trace:
    trace_id: str
    spans: OrderedDict[str, dict[str, Any]] = field(default_factory=OrderedDict)
    byte_size: int = 0
    started: float = 0.0
    last_seen: float = 0.0


@dataclass(frozen=True)
class Policy:
    """A policy returns True to retain, False to drop, or None to defer."""
    evaluate: Callable[[list[dict[str, Any]]], bool | None]


def any_policy(*policies: Policy) -> Policy:
    def evaluate(spans: list[dict[str, Any]]) -> bool | None:
        deferred = False
        for policy in policies:
            result = policy.evaluate(spans)
            if result is True:
                return True
            deferred |= result is None
        return None if deferred else False
    return Policy(evaluate)


def all_policy(*policies: Policy) -> Policy:
    def evaluate(spans: list[dict[str, Any]]) -> bool | None:
        deferred = False
        for policy in policies:
            result = policy.evaluate(spans)
            if result is False:
                return False
            deferred |= result is None
        return None if deferred else True
    return Policy(evaluate)


def error_policy() -> Policy:
    return Policy(lambda spans: True if any(s.get("error") or s.get("status") == "ERROR" for s in spans) else None)


def latency_policy(threshold_ms: float) -> Policy:
    return Policy(lambda spans: True if any(float(s.get("duration_ms", 0)) >= threshold_ms for s in spans) else None)


def attribute_policy(key: str, value: Any = None) -> Policy:
    return Policy(lambda spans: True if any(key in s.get("attributes", {}) and
                                            (value is None or s["attributes"][key] == value)
                                            for s in spans) else None)


def probability_policy(rate: float, seed: str = "") -> Policy:
    if not 0 <= rate <= 1:
        raise ValueError("rate must be between 0 and 1")
    def evaluate(spans: list[dict[str, Any]]) -> bool | None:
        if not spans:
            return None
        trace_id = str(spans[0].get("trace_id", ""))
        number = int.from_bytes(hashlib.sha256(f"{seed}:{trace_id}".encode()).digest()[:8], "big")
        return number / 2**64 < rate
    return Policy(evaluate)


class TailSampler:
    def __init__(self, policy: Policy, *, max_spans: int = 1000, max_bytes: int = 8_000_000,
                 max_traces: int = 10_000, decision_timeout: float = 5.0):
        if min(max_spans, max_bytes, max_traces) < 1 or decision_timeout <= 0:
            raise ValueError("limits and decision_timeout must be positive")
        self.policy = policy
        self.max_spans, self.max_bytes, self.max_traces = max_spans, max_bytes, max_traces
        self.decision_timeout = decision_timeout
        self.traces: OrderedDict[str, Trace] = OrderedDict()
        self.counters = {key: 0 for key in ("retained", "dropped", "timed_out", "capacity_evicted", "duplicate_spans")}
        self.events: list[dict[str, Any]] = []

    def _decide(self, trace: Trace, decision: bool, reason: str) -> dict[str, Any]:
        result = {"trace_id": trace.trace_id, "decision": "retained" if decision else "dropped",
                  "reason": reason, "reason_code": reason, "incomplete": reason.startswith(("decision_timeout", "incomplete")),
                  "span_count": len(trace.spans)}
        self.counters[result["decision"]] += 1
        self.events.append(result)
        return result

    def _remove(self, trace_id: str) -> Trace:
        trace = self.traces.pop(trace_id)
        self._bytes -= trace.byte_size
        self._spans -= len(trace.spans)
        return trace

    def _evict(self) -> None:
        while self.traces and (len(self.traces) > self.max_traces or self._spans > self.max_spans or self._bytes > self.max_bytes):
            trace = self._remove(next(iter(self.traces)))
            self.counters["capacity_evicted"] += 1
            result = {"trace_id": trace.trace_id, "decision": "dropped", "reason": "capacity_evicted",
                      "reason_code": "capacity_evicted", "incomplete": True, "span_count": len(trace.spans)}
            self.counters["dropped"] += 1
            self.events.append(result)

    def add_span(self, span: dict[str, Any], *, now: float | None = None) -> list[dict[str, Any]]:
        timestamp = time.monotonic() if now is None else now
        before = len(self.events)
        self.expire(now=timestamp)
        trace_id = str(span.get("trace_id", ""))
        span_id = str(span.get("span_id", ""))
        if not trace_id or not span_id:
            raise ValueError("span requires trace_id and span_id")
        encoded_size = len(json.dumps(span, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())
        trace = self.traces.get(trace_id)
        if trace is None:
            trace = Trace(trace_id, started=timestamp, last_seen=timestamp)
            self.traces[trace_id] = trace
        if span_id in trace.spans:
            self.counters["duplicate_spans"] += 1
            return self.events[before:]
        trace.spans[span_id] = dict(span)
        trace.byte_size += encoded_size
        trace.last_seen = timestamp
        self._spans += 1
        self._bytes += encoded_size
        # Enforce per-trace constraints immediately. An oversized trace cannot
        # be made admissible by evicting unrelated traces.
        if len(trace.spans) > self.max_spans or trace.byte_size > self.max_bytes:
            self._remove(trace_id)
            self.counters["capacity_evicted"] += 1
            self.counters["dropped"] += 1
            self.events.append({"trace_id": trace_id, "decision": "dropped", "reason": "capacity_evicted",
                                "reason_code": "capacity_evicted", "incomplete": True,
                                "span_count": len(trace.spans)})
            return self.events[before:]
        if span.get("complete") is True:
            trace = self._remove(trace_id)
            result = self.policy.evaluate(list(trace.spans.values()))
            self._decide(trace, result is True, "policy_match" if result is True else "policy_no_match")
        self._evict()
        return self.events[before:]

    def expire(self, *, now: float | None = None) -> list[dict[str, Any]]:
        timestamp = time.monotonic() if now is None else now
        before = len(self.events)
        for trace_id, trace in list(self.traces.items()):
            if timestamp - trace.started >= self.decision_timeout:
                trace = self._remove(trace_id)
                result = self.policy.evaluate(list(trace.spans.values()))
                self._decide(trace, result is True, "decision_timeout_retain" if result is True else "decision_timeout_drop")
                self.counters["timed_out"] += 1
        return self.events[before:]

    def finish(self) -> list[dict[str, Any]]:
        before = len(self.events)
        for trace_id in list(self.traces):
            trace = self._remove(trace_id)
            result = self.policy.evaluate(list(trace.spans.values()))
            self._decide(trace, result is True, "incomplete_retain" if result is True else "incomplete_drop")
        return self.events[before:]

    @property
    def _spans(self) -> int:
        return getattr(self, "__spans", 0)

    @_spans.setter
    def _spans(self, value: int) -> None:
        self.__spans = value

    @property
    def _bytes(self) -> int:
        return getattr(self, "__bytes", 0)

    @_bytes.setter
    def _bytes(self, value: int) -> None:
        self.__bytes = value


def replay(lines: Iterable[str], sampler: TailSampler) -> dict[str, Any]:
    for line in lines:
        if line.strip():
            item = json.loads(line)
            sampler.add_span(item["span"], now=float(item.get("time", 0)))
    sampler.finish()
    return {"decisions": sampler.events, "counters": sampler.counters}


def stream(lines: Iterable[str], sampler: TailSampler) -> dict[str, Any]:
    """Consume JSONL incrementally and report all terminal outcomes by class."""
    for line in lines:
        if line.strip():
            item = json.loads(line)
            sampler.add_span(item["span"], now=float(item.get("time", 0)))
    sampler.finish()
    return {"events": sampler.events, "counters": dict(sampler.counters),
            "retained": sampler.counters["retained"], "dropped": sampler.counters["dropped"],
            "timed_out": sampler.counters["timed_out"],
            "capacity_evicted": sampler.counters["capacity_evicted"]}


def main(argv: list[str] | None = None) -> int:
    parser = ChineseArgumentParser(description="将 JSONL span 输入确定性尾部采样器进行回放")
    parser.add_argument("--input", default="-", help="JSONL 文件，使用 - 从标准输入读取")
    parser.add_argument("--latency-ms", type=float, default=float("inf"), help="保留超出此耗时阈值的 trace（毫秒）")
    parser.add_argument("--sample-rate", type=float, default=0.0, help="按概率采样的比例，范围为 0 到 1")
    parser.add_argument("--seed", default="", help="概率采样使用的种子")
    parser.add_argument("--stream", action="store_true", help="同时输出流式处理结果计数")
    args = parser.parse_args(argv)
    def run(source: Iterable[str]) -> None:
        policy = any_policy(error_policy(), latency_policy(args.latency_ms), probability_policy(args.sample_rate, args.seed))
        sampler = TailSampler(policy)
        result = stream(source, sampler) if args.stream else replay(source, sampler)
        print(json.dumps(result, sort_keys=True))
    if args.input == "-":
        run(sys.stdin)
    else:
        with open(args.input, encoding="utf-8") as source:
            run(source)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
