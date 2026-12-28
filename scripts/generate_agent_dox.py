"""
Generate a single Doxygen .dox file capturing agent reasoning and planned output.
Usage: python -m scripts.generate_agent_dox [revision_dir] [output_file]
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REVISION = ROOT / "agent-outputs" / "revision-81"
DEFAULT_OUTPUT = ROOT / "agent-outputs" / "agent_reasoning.dox"


def _escape(text: str) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _detail_block(detail: dict) -> list[str]:
    lines = []
    if not detail:
        return lines
    for field in ("purpose", "trigger", "formula", "transaction_boundary"):
        val = detail.get(field)
        if val:
            lines.append(f"  - **{field.replace('_', ' ').title()}**: {_escape(val)}")
    if detail.get("preconditions"):
        lines.append("  - **Preconditions**:")
        for p in detail["preconditions"]:
            lines.append(f"    - {_escape(p)}")
    if detail.get("steps"):
        lines.append("  - **Steps**:")
        for s in detail["steps"]:
            lines.append(f"    - {_escape(s)}")
    if detail.get("branches"):
        lines.append("  - **Branches**:")
        for b in detail["branches"]:
            cond = _escape(b.get("condition", ""))
            action = _escape(b.get("action", ""))
            outcome = _escape(b.get("outcome") or "")
            lines.append(f"    - IF `{cond}` → `{action}`" + (f" → {outcome}" if outcome else ""))
    if detail.get("outputs"):
        lines.append("  - **Outputs**:")
        for o in detail["outputs"]:
            lines.append(f"    - {_escape(o)}")
    if detail.get("exceptions"):
        lines.append("  - **Exceptions**:")
        for e in detail["exceptions"]:
            lines.append(f"    - {_escape(e)}")
    if detail.get("limitations"):
        lines.append("  - **Limitations**:")
        for lim in detail["limitations"]:
            lines.append(f"    - {_escape(lim)}")
    if detail.get("maintenance_impact"):
        lines.append("  - **Maintenance Impact**:")
        for m in detail["maintenance_impact"]:
            lines.append(f"    - {_escape(m)}")
    if detail.get("lineage"):
        lines.append("  - **Lineage**:")
        for ln in detail["lineage"]:
            lines.append(f"    - {_escape(ln)}")
    return lines


def _claims_section(agent_id: str, claims: list[dict]) -> list[str]:
    lines = [f"\\section {agent_id}_claims {agent_id} Claims ({len(claims)} total)", ""]
    by_section: dict[str, list] = {}
    for c in claims:
        by_section.setdefault(c.get("section", "unknown"), []).append(c)

    for section, items in sorted(by_section.items()):
        lines.append(f"\\subsection {agent_id}_{section} Section: {section} ({len(items)} claims)")
        lines.append("")
        for claim in items:
            cid = claim.get("id", "?")
            heading = claim.get("heading") or claim.get("feature") or ""
            certainty = claim.get("certainty", "")
            text = _escape(claim.get("text", ""))
            evidence_ids = ", ".join(f"`{e}`" for e in claim.get("evidence", [])[:5])
            lines.append(f"**[{cid}]** {_escape(heading)}")
            if certainty:
                lines.append(f"*Certainty: {certainty}*")
            lines.append("")
            lines.append(text)
            lines.append("")
            if evidence_ids:
                lines.append(f"*Evidence: {evidence_ids}*")
            detail = claim.get("detail")
            if detail:
                lines += _detail_block(detail)
            lines.append("")
            lines.append("---")
            lines.append("")
    return lines


def _gaps_section(agent_id: str, gaps: list[str]) -> list[str]:
    if not gaps:
        return []
    lines = [f"\\section {agent_id}_gaps {agent_id} Identified Gaps", ""]
    for g in gaps:
        lines.append(f"- {_escape(g)}")
    lines.append("")
    return lines


def _metrics_section(agent_id: str, data: dict) -> list[str]:
    metrics = data.get("metrics", {})
    if not metrics:
        return []
    lines = [f"\\section {agent_id}_metrics {agent_id} Runtime Metrics", ""]
    for k, v in metrics.items():
        if isinstance(v, (str, int, float, bool)) and v is not None:
            lines.append(f"- **{k}**: {_escape(str(v))}")
    lines.append("")
    return lines


def generate(revision_dir: Path, output_file: Path) -> None:
    agents = {}
    for agent_id in ("A1", "A2", "A3"):
        path = revision_dir / f"{agent_id}.json"
        if path.exists():
            agents[agent_id] = json.loads(path.read_text(encoding="utf-8"))

    manifest_path = revision_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}

    lines = [
        "/**",
        f"\\file agent_reasoning.dox",
        f"\\brief Agent Reasoning and Planned Output — Revision {manifest.get('draft_revision', '?')}",
        "",
        "This file captures what each agent (A1, A2, A3) analysed, what it concluded,",
        "and what documentation it planned to generate. It is a complete trace of the",
        "AI pipeline's reasoning and is suitable as input context for document generation.",
        "",
    ]

    # Manifest summary
    if manifest:
        lines += [
            "\\section manifest Pipeline Manifest",
            "",
            f"- **Project**: `{manifest.get('project_id', '?')}`",
            f"- **Run**: `{manifest.get('run_id', '?')}`",
            f"- **Draft Revision**: {manifest.get('draft_revision', '?')}",
            f"- **Source**: {_escape(manifest.get('source', '?'))}",
            "",
        ]

    # Agent descriptions
    agent_roles = {
        "A1": "Program logic analyst — identifies business rules, batch flows, control logic and program behaviour from source.",
        "A2": "Data and structure analyst — identifies database structures, interfaces, dependencies and SQL operations.",
        "A3": "Documentation author — synthesises A1/A2 findings into human-readable documentation with evidence citations.",
    }

    lines += ["\\section agent_overview Agent Roles", ""]
    for aid, role in agent_roles.items():
        if aid in agents:
            n_claims = len(agents[aid].get("claims", []))
            n_gaps = len(agents[aid].get("gaps", []))
            lines.append(f"- **{aid}**: {role} ({n_claims} claims, {n_gaps} gaps)")
    lines.append("")

    # Per-agent sections
    for agent_id, data in agents.items():
        lines.append(f"\\section {agent_id}_overview {agent_id} — {agent_roles[agent_id]}")
        lines.append("")
        lines += _claims_section(agent_id, data.get("claims", []))
        lines += _gaps_section(agent_id, data.get("gaps", []))
        lines += _metrics_section(agent_id, data)

    lines.append("*/")

    output_file.parent.mkdir(parents=True, exist_ok=True)
    output_file.write_text("\n".join(lines), encoding="utf-8")
    print(f"Written {len(lines)} lines to {output_file}")
    total_claims = sum(len(d.get("claims", [])) for d in agents.values())
    print(f"Total claims across all agents: {total_claims}")


if __name__ == "__main__":
    revision_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_REVISION
    output_file = Path(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_OUTPUT
    generate(revision_dir, output_file)
