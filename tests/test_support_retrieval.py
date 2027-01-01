"""Focused, offline checks for bounded supporting-source retrieval."""

import json
import sys
from types import SimpleNamespace

from app import agent_runner, agents
from app.store import encode


class Sources:
    def __init__(self, spans):
        self.records = spans
        self.paths = {path: {} for path in spans}

    def read(self, path, line):
        return next((row for row in self.records[path]
                     if row["start"] <= line <= row["end"]), {"status": "unavailable", "path": path})

    def spans(self, path):
        return self.records[path]

    def index(self):
        return list(self.paths)


def span(path, start, end=None, width=20):
    return {"id": f"{path}:{start}", "path": path, "start": start, "end": end or start,
            "source": "x" * width}


def edge(path, line, resolved, declaration=None):
    row = {"path": path, "start": line, "category": "program call", "resolved": resolved}
    if declaration:
        row["declaration"] = declaration
    return row


def discovery(edges):
    return {"edges": edges, "facts": [], "analysis_groups": []}


def test_source_support_prioritizes_exact_target_declaration_beyond_line_one():
    sources = Sources({"MAIN": [span("MAIN", 1, 12)], "COPY": [span("COPY", 1), span("COPY", 20)],
                       "TARGET": [span("TARGET", 1)]})
    found, hints = agents.source_support(
        discovery([edge("MAIN", 5, "TARGET", {"path": "COPY", "line": 20})]),
        sources, "MAIN", limit=len(encode(sources.read("COPY", 20))), source_range=(1, 12))
    assert [row["id"] for row in found] == ["COPY:20"]
    assert hints[0]["support_role"] == "declaration" and hints[0]["support_line"] == 20


def test_source_support_prioritizes_in_range_operative_call_under_byte_limit():
    sources = Sources({"MAIN": [span("MAIN", 1, 24)], "EARLY": [span("EARLY", 1)],
                       "LATE": [span("LATE", 1)]})
    found, _, omitted = agents.source_support(
        discovery([edge("MAIN", 2, "EARLY"), edge("MAIN", 20, "LATE")]),
        sources, "MAIN", limit=len(encode(sources.read("LATE", 1))),
        source_range=(13, 24), diagnostics=True)
    assert [row["path"] for row in found] == ["LATE"]
    assert omitted == [{"reason": "byte_limit", "count": 1, "paths": ["EARLY"]}]


def test_source_contexts_select_support_for_each_source_batch(monkeypatch):
    from app import repository_manifest

    monkeypatch.setattr(repository_manifest, "assigned", lambda sources, path, agent: path == "MAIN")
    monkeypatch.setattr(agents, "batches", lambda rows, budget: [[row] for row in rows])
    sources = Sources({"MAIN": [span("MAIN", 1, 12), span("MAIN", 13, 24)],
                       "EARLY": [span("EARLY", 1, width=1000)],
                       "LATE": [span("LATE", 1, width=1000)]})
    contexts = list(agents.source_contexts(
        discovery([edge("MAIN", 2, "EARLY"), edge("MAIN", 20, "LATE")]),
        sources, "", ["programs"], "A1"))
    assert [[row["path"] for row in context.evidence[1:]] for context in contexts] == [["EARLY"], ["LATE"]]


def test_source_contexts_report_bounded_byte_hint_and_unavailable_omissions(monkeypatch):
    from app import repository_manifest

    monkeypatch.setattr(repository_manifest, "assigned", lambda sources, path, agent: path == "MAIN")
    sources = Sources({"MAIN": [span("MAIN", 1, 24)], "SMALL": [span("SMALL", 1)],
                       "HUGE": [span("HUGE", 1, width=2000)], "BLOCKED": []})
    edges = [edge("MAIN", line, "SMALL") for line in range(1, 19)]
    edges.extend([edge("MAIN", 19, "HUGE"), edge("MAIN", 20, "MISSING"),
                  edge("MAIN", 21, "BLOCKED")])
    context, = agents.source_contexts(discovery(edges), sources, "", ["programs"], "A1")
    diagnostic, = [hint for hint in context.static_hints if "support_omissions" in hint]
    omissions = {row["reason"]: row for row in diagnostic["support_omissions"]}
    assert omissions["byte_limit"] == {"reason": "byte_limit", "count": 1, "paths": ["HUGE"]}
    assert omissions["hint_limit"] == {"reason": "hint_limit", "count": 12, "paths": ["SMALL"]}
    assert omissions["unavailable_support"] == {"reason": "unavailable_support", "count": 2,
                                                  "paths": ["MISSING", "BLOCKED"]}
    assert "do not infer absent functionality" in diagnostic["note"]


def test_read_source_fifth_call_reports_four_read_exhaustion(monkeypatch):
    monkeypatch.setitem(sys.modules, "agent_framework", SimpleNamespace(
        Agent=lambda **kwargs: SimpleNamespace(**kwargs), tool=lambda function: function))
    monkeypatch.setattr(agent_runner, "blueprint", lambda role: (
        {"tools": ["read_source"]}, "", {"read_source": {}}, None))
    sources = SimpleNamespace(read=lambda member, line: span(member, line))
    context = agents.AgentContext(evidence=[], claims=[], feedback="", sections=["programs"])
    calls, reads = [], []
    agent, _ = agent_runner.make_agent("A1", context, None, False, sources, reads, calls)
    for _ in range(4):
        assert "id" in json.loads(agent.tools[0]("MAIN", 1))
    exhausted = json.loads(agent.tools[0]("MAIN", 1))
    assert exhausted == {"status": "limit_reached", "reason": "retrieval_exhausted",
                         "reads_used": 4, "read_limit": 4, "reads_remaining": 0}
    assert calls[-1]["status"] == "limit_reached" and len(reads) == 4
