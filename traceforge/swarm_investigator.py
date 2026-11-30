"""Run independent, bounded hypotheses and rank validated diagnoses."""
from __future__ import annotations

import asyncio
from difflib import SequenceMatcher

from .store import patch_digest

HYPOTHESES = (
    ("stack", "Trace the reported symptoms through the affected call chain."),
    ("history", "Look for a regression in recent changes and compare it with current code."),
    ("boundaries", "Check input boundaries, configuration and exceptional states."),
    ("state", "Check state transitions and interacting components."),
    ("contracts", "Compare interfaces, return values and their callers."),
    ("alternatives", "Seek counterexamples and consider alternative root causes."),
)


def rank_candidates(branches: list[dict]) -> list[dict]:
    candidates = {}
    for branch in branches:
        diagnosis = branch.get("diagnosis", {})
        patches = diagnosis.get("patches", [])
        if not patches:
            continue
        digest = patch_digest(patches)
        paths = len({patch["path"] for patch in patches})
        changed = 0
        for patch in patches:
            matcher = SequenceMatcher(None, patch["before"].splitlines(), patch["after"].splitlines())
            changed += sum(max(b - a, d - c) for tag, a, b, c, d in matcher.get_opcodes() if tag != "equal")
        citations = len({key for patch in patches for key in patch["evidence_ids"]})
        score = round(citations / max(1, changed) + 1 / (1 + changed) + 1 / (1 + paths), 6)
        candidate = {"branch_id": branch["id"], "patch_digest": digest, "diagnosis": diagnosis, "score": score,
                     "impact": {"files": paths, "changed_lines": changed, "patch_citations": citations}}
        if digest not in candidates or candidates[digest]["score"] < score:
            candidates[digest] = candidate
    return sorted(candidates.values(), key=lambda row: (-row["score"], row["branch_id"]))[:3]


class SwarmInvestigator:
    def __init__(self, count: int):
        if count not in range(2, 7):
            raise ValueError("A swarm requires 2–6 branches")
        self.hypotheses = HYPOTHESES[:count]

    async def investigate(self, execute) -> tuple[list[dict], list[dict]]:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(execute(key, hypothesis)) for key, hypothesis in self.hypotheses]
        branches = [task.result() for task in tasks]
        return branches, rank_candidates(branches)
