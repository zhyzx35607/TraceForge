import json

from traceforge.tail_sampling import (
    TailSampler,
    any_policy,
    attribute_policy,
    error_policy,
    latency_policy,
    probability_policy,
    replay,
)


def span(trace, ident, **values):
    return {"trace_id": trace, "span_id": ident, **values}


def test_out_of_order_duplicate_and_composed_policy():
    sampler = TailSampler(any_policy(error_policy(), latency_policy(100), attribute_policy("keep", True),
                                     probability_policy(0, "fixed")))
    sampler.add_span(span("t", "last", error=True), now=0)
    sampler.add_span(span("t", "last", error=False), now=0.1)
    result = sampler.add_span(span("t", "first", complete=True), now=0.2)
    assert result[0]["decision"] == "retained"
    assert result[0]["reason"] == "policy_match"
    assert sampler.counters["duplicate_spans"] == 1


def test_capacity_eviction_and_timeout_accounting():
    sampler = TailSampler(any_policy(error_policy(), probability_policy(0, "seed")), max_traces=1,
                          decision_timeout=3)
    sampler.add_span(span("old", "1"), now=0)
    sampler.add_span(span("new", "1"), now=1)
    assert sampler.events[0]["reason"] == "capacity_evicted"
    result = sampler.expire(now=5)
    assert result[0]["reason"] == "decision_timeout_drop"
    assert sampler.counters["timed_out"] == 1
    assert sampler.counters["capacity_evicted"] == 1


def test_jsonl_replay_is_identical():
    fixture = [json.dumps({"time": 0, "span": span("a", "1", complete=True, status="ERROR")}),
               json.dumps({"time": 0, "span": span("b", "1", complete=True)})]
    def run():
        return replay(fixture, TailSampler(any_policy(error_policy(), probability_policy(0.5, "seed"))))
    assert run() == run()
    assert run()["decisions"][0]["reason"] == "policy_match"
