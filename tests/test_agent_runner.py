import asyncio
from types import SimpleNamespace

from app import agent_runner
from app.agents import AgentContext, output_contract


def test_run_role_returns_the_request_scoped_tool_call_records(monkeypatch):
    schema = output_contract("A1", source_first=True)
    payload = {"claims": [], "gaps": [], "dependencies": []}

    class FakeAgent:
        async def run(self, prompt, options):
            return SimpleNamespace(value=payload, text="", usage_details={}, finish_reason="stop")

    def fake_make_agent(role, context, client, feedback_routing, sources, source_reads, tool_calls):
        tool_calls.append({"tool": "lookup_evidence", "evidence_id": "S1", "found": True})
        return FakeAgent(), schema

    monkeypatch.setattr(agent_runner, "make_agent", fake_make_agent)
    context = AgentContext(evidence=[], claims=[], feedback="", sections=["programs"], scope="A.RPGLE")

    result = asyncio.run(agent_runner.run_role("A1", context.model_dump(mode="json"), None, "gpt-5-mini"))

    assert result.data == payload
    assert result.tool_calls == [{"tool": "lookup_evidence", "evidence_id": "S1", "found": True}]
