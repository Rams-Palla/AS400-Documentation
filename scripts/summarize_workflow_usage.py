"""Summarize the provider usage preserved in a project run's actual checkpoints."""

import argparse
from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path


def summarize(data, status):
    project, run = status["project"], status["run_id"]
    root = data / "blobs" / project / run
    measures = ("requests", "cache_hits", "input_tokens", "output_tokens", "completed_invocation_attempts",
                "failed_invocations", "split_batches", "contract_refinement_requests", "walkthrough_refinement_requests")
    totals = defaultdict(lambda: defaultdict(int))
    checkpoints = []

    def record(path, role, metrics, purpose):
        if not isinstance(metrics, dict):
            return
        recorded = {key: metrics[key] for key in measures if isinstance(metrics.get(key), int)}
        if not recorded:
            return
        checkpoints.append({"artifact": path.relative_to(root).as_posix(), "role": role,
                            "purpose": purpose, "model": metrics.get("model"), **recorded})
        for key, value in recorded.items():
            totals[role][key] += value

    for path in sorted(root.glob("v*/analysis/*/*-data.json")):
        result = json.loads(path.read_text(encoding="utf-8"))
        record(path, path.name.split("-")[0], result.get("metrics"), "analysis")
    for path in sorted(root.glob("v*/documentation/*/artifact.json")):
        result = json.loads(path.read_text(encoding="utf-8"))
        metrics = result.get("metrics", {})
        record(path, "A3", metrics, "documentation")
        for role in ("A1", "A2"):
            record(path, role, metrics.get("targeted_reanalysis", {}).get(role), "targeted reanalysis")
    cache = data / "blobs" / project / "analysis-cache"
    responses = {role: sum(1 for _ in (cache / role).glob("*.json")) for role in ("A1", "A2", "A3")}
    started = next((row["time"] for row in status["history"] if row["action"] == "run_started"), None)
    completed = status["history"][-1]["time"] if status["history"] else None
    seconds = (datetime.fromisoformat(completed) - datetime.fromisoformat(started)).total_seconds() if started and completed else None
    return {"project": project, "run_id": run, "status": status["status"], "revision": status["revision"],
            "elapsed_seconds_from_first_start": seconds, "provider": "Azure OpenAI",
            "response_cache_records": responses, "recorded_usage_by_role": dict(totals), "checkpoints": checkpoints,
            "phase_failures": [row for row in status["history"] if row["action"] == "phase_failed"],
            "usage_scope": "Checkpoint totals are lower bounds. Cache records from failed phase attempts may lack provider usage.",
            "independent_semantic_validation": "not validated"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("status", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = summarize(args.data, json.loads(args.status.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
