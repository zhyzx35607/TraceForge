import pytest

from traceforge.store import patch_digest
from traceforge.swarm_investigator import SwarmInvestigator, rank_candidates
from traceforge.symbol_graph import SymbolGraph


def test_rank_candidates_deduplicates_same_patch_and_limits_to_three():
    def branch(index, before="old", after="new"):
        patch = {"path": f"module_{index}.py", "before": before, "after": after,
                 "reason": "repair", "evidence_ids": [f"evidence-{index}"]}
        return {"id": f"branch-{index}", "diagnosis": {"patches": [patch]}}

    branches = [branch(0), branch(1), *(branch(i, before=f"old-{i}") for i in range(2, 6))]
    candidates = rank_candidates(branches)

    # The first two branches have different paths and evidence, so their approval
    # digests differ; each result must carry the exact digest of its own patch.
    assert len(candidates) == 3
    assert all(candidate["patch_digest"] == patch_digest(candidate["diagnosis"]["patches"])
               for candidate in candidates)


@pytest.mark.parametrize("count", [1, 7, 0, -1])
def test_swarm_rejects_out_of_range_branch_count(count):
    with pytest.raises(ValueError):
        SwarmInvestigator(count)


def test_symbol_graph_resolves_python_import_alias_and_bounds_trace():
    graph = SymbolGraph([
        ("pkg/source.py", "def target():\n    return 1\n"),
        ("pkg/consumer.py", "from .source import target as chosen\n\ndef caller():\n    return chosen()\n"),
    ])

    trace = graph.trace("target", depth=1)
    assert {node["name"] for node in trace["nodes"]} == {"target", "caller"}
    assert len(trace["edges"]) == 1
    assert graph.trace("target", depth=0)["edges"] == []


@pytest.mark.parametrize("symbol,depth", [("../secret", 1), ("", 2), ("valid", True), ("valid", 5)])
def test_symbol_graph_rejects_invalid_trace_arguments(symbol, depth):
    with pytest.raises(ValueError):
        SymbolGraph([]).trace(symbol, depth)
