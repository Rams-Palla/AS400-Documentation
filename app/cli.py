"""Operator CLI for a headless documentation run."""
import argparse
import asyncio
import getpass
import json
import os
import subprocess
import sys
from pathlib import Path, PurePosixPath
from .staging_lifecycle import staging
import time
from contextlib import contextmanager, nullcontext
from threading import Thread
from uuid import uuid4

import httpx

from .config import AGENT_RUNTIME, DATA, MODE, remote_source_settings
from .agents import TITLES
from .intake import snapshot
from .progress import write_event
from .review import read_packet
from .store import Conflict, get_store
from .workflow import (PHASES, add_run, add_source, command, current, local_tick, new_project, read_json,
                       execution_trace, run_agent_runtime, set_dispatch)


@contextmanager
def local_worker(store):
    lock = store.root / "cli-worker.lock"
    with lock.open("a+b") as handle:
        if os.name == "nt":
            from msvcrt import LK_NBLCK, LK_UNLCK, locking
            handle.seek(0)
            lock_on = lambda: locking(handle.fileno(), LK_NBLCK, 1)
            lock_off = lambda: locking(handle.fileno(), LK_UNLCK, 1)
        else:
            from fcntl import LOCK_EX, LOCK_NB, LOCK_UN, flock
            lock_on = lambda: flock(handle, LOCK_EX | LOCK_NB)
            lock_off = lambda: flock(handle, LOCK_UN)
        try:
            lock_on()
        except OSError as exc:
            raise Conflict("A CLI worker is already processing this data directory.") from exc
        try:
            yield
        finally:
            lock_off()


def show(project):
    run = current(project)
    report = {"project": project["id"], "name": project["name"], "source": project["source"],
              "releases": project["releases"], "controller": MODE, "agent_runtime": AGENT_RUNTIME}
    if run:
        report["readiness"] = run.get("quality", {}).get("repository_completeness", run["artifacts"].get("analysis", {}).get("runtime", {}).get("completeness_gate"))
        report.update(agent_runtime=run_agent_runtime(run), run_id=run["id"], revision=run["revision"],
                      analysis_input=run.get("analysis_input", "facts-v1"),
                      status=run["status"], phase=PHASES[run["phase"]],
                      artifacts=run["artifacts"], review_feedback=run.get("review_feedback", []),
                      error=run["error"], history=run["history"], quality=run["quality"])
        if run.get("hosted_release"):
            report["hosted_release"] = run["hosted_release"]
    print(json.dumps(report, indent=2, ensure_ascii=True))


def watch_status(store, project, interval=15):
    while True:
        run = current(project)
        if not run:
            raise Conflict("This project has no workflow run.")
        details = {}
        if MODE == "local" and run_agent_runtime(run) == "direct":
            folder = store.root / "blobs" / project["id"] / "analysis-cache"
            details["project_cache_files"] = {
                role: sum(1 for _ in (folder / role).glob("*.json")) for role in ("A1", "A2", "A3")}
        write_event(sys.stdout, "status", project_id=project["id"], run_id=run["id"],
                    phase=PHASES[run["phase"]], revision=run["revision"], attempt=run["attempt"],
                    status=run["status"], error_type=(run.get("error") or {}).get("type"), **details)
        if run["status"] not in {"queued", "running"}:
            return
        time.sleep(interval)
        project = store.get(project["id"])


def wait_run(store, project_id, timeout):
    deadline = time.monotonic() + timeout
    if MODE == "local":
        with local_worker(store):
            while current(store.get(project_id))["status"] in {"queued", "running"}:
                if time.monotonic() >= deadline:
                    break
                local_tick(store, project_id)
    else:
        while current(store.get(project_id))["status"] in {"queued", "running"} and time.monotonic() < deadline:
            time.sleep(2)
    return store.get(project_id)


def dispatch(store, project_id, run_id):
    set_dispatch(store, project_id, run_id, "sent")
    if MODE == "azure":
        from .integrations import workflow_request
        try:
            workflow_request("start", {"project_id": project_id, "run_id": run_id})
        except httpx.HTTPError:
            set_dispatch(store, project_id, run_id, "failed")
            raise


def start(store, args, actor):
    if MODE == "local" and AGENT_RUNTIME == "direct":
        from .direct import direct_settings
        direct_settings()
    DATA.mkdir(parents=True, exist_ok=True)
    if args.project:
        project_id = args.project
    else:
        project = new_project(args.name, "CLI documentation run", actor)
        store.create(project)
        project_id = project["id"]
    with staging(DATA) as (workspace, bind):
        name, data, origin = snapshot(args.source, workspace=workspace)
        staged = add_source(store, project_id, name, data, origin, actor)
        reviewed = None
        if getattr(args, "material_obligations", None):
            from .reviewed_material import stage_reviewed_material

            reviewed = stage_reviewed_material(store, project_id, staged["source"]["sha256"],
                                               args.material_obligations.read_bytes())
        project = add_run(store, project_id, [], actor, expected_source=staged["source"],
                          allow_partial=args.allow_partial, reviewed_material=reviewed)
        bind(current(project)["id"])
        if hasattr(args, "bind_remote"):
            args.bind_remote(current(project)["id"])
    run_id = current(project)["id"]
    from .assembly import cleanup_package_work
    active_run_ids = {active["id"] for item in store.list() if (active := current(item))
                      and active["status"] in {"queued", "running", "awaiting_dox_review"}}
    cleanup_package_work(active_run_ids)
    print(f"as400: project {project_id}, run {run_id}", file=sys.stderr, flush=True)
    dispatch(store, project_id, run_id)
    return wait_run(store, project_id, args.timeout)


def start_remote(store, args, actor):
    """Stream a source directory over SSH into a temporary snapshot, then run normally."""
    settings = remote_source_settings()
    source_name = PurePosixPath(settings["remote"].rstrip("/")).name
    if not source_name:
        raise Conflict("SOURCE_SSH_REMOTE_PATH must name a source directory.")
    from .stage import stage

    DATA.mkdir(parents=True, exist_ok=True)
    with staging(DATA) as (folder, args.bind_remote):
        args.source = Path(folder) / source_name
        stage(settings["host"], settings["user"], settings["port"], settings["remote"],
              args.source, settings["identity"], settings["known_hosts"])
        return start(store, args, actor)


def decision(store, project, args, actor):
    run = current(project)
    if not run:
        raise Conflict("This project has no workflow run.")
    phase, revision = PHASES[run["phase"]], run["revision"]
    payload = {"project_id": project["id"], "run_id": run["id"], "actor": actor, "phase": None,
               "feedback": "", "expected_revision": revision, "expected_phase": phase, "command_id": uuid4().hex}
    if args.command in {"promote", "abandon"}:
        payload.update(action=args.command, expected_revision=args.revision,
                       execution_id=args.execution_id, feedback=args.reason)
    elif args.command == "material-review":
        from .reviewed_material import stage_reviewed_material

        if args.revision != revision or not args.reason.strip():
            raise Conflict("Use the current revision and provide a reason for the reviewed-set import.")
        reviewed = stage_reviewed_material(store, project["id"], run["source"]["sha256"],
                                           args.file.read_bytes())
        payload.update(action="import_material_review", review=reviewed, feedback=args.reason)
    elif args.command == "feedback":
        draft = run["artifacts"].get("assembly")
        if not draft or phase != "assembly" or run["status"] != "awaiting_review":
            raise Conflict("A draft must be awaiting review to submit structured feedback.")
        review = read_packet(args.file, project["id"], store, read_json(store, draft["key"]))
        if review["draft_revision"] == draft["revision"]:
            payload.update(action="record_feedback", review=review)
        else:
            raise Conflict("Feedback JSON must target the current draft revision.")
    elif args.command == "address":
        if not args.change_ref.strip() or len(args.change_ref) > 500:
            raise Conflict("Enter a change reference of up to 500 characters.")
        payload.update(action="address_feedback", review={"id": args.item, "change_ref": args.change_ref})
    elif args.command == "rerun":
        if args.automatic and not (args.item or args.comment.strip()):
            raise Conflict("Provide a comment or feedback item for automatic rework.")
        section = getattr(args, "section", None)
        payload.update(action="rerun", phase=args.phase, routing="feedback" if args.automatic else "manual",
                       feedback_ids=args.item, feedback=args.comment, section=section)
        if args.preserve_draft:
            if MODE != "local" or args.phase != "documentation" or section != "material-gaps":
                raise Conflict("Preserving an earlier bundle requires local material-gap refinement.")
            from .semantic_recovery import previous_document
            from .store import digest, encode
            previous = previous_document(args.preserve_draft, run["source"]["sha256"])
            raw = encode(previous)
            key = f'{project["id"]}/{run["id"]}/recovery/{digest(raw)}.json'
            store.put(key, raw)
            payload["preservation_key"] = key
    elif args.command == "approve" and run["status"] == "awaiting_dox_review":
        review = run.get("artifacts", {}).get("assembly", {}).get("runtime", {}).get("dox_review", {})
        path = getattr(args, "dox_file", None) or review.get("path")
        if not path:
            raise Conflict("The prepared consolidated Doxygen source path is unavailable; pass --dox-file.")
        data = Path(path).read_bytes()
        from .store import digest
        sha = digest(data)
        key = f'{project["id"]}/{run["id"]}/v{revision}/dox-approved/{sha}.dox'
        store.put(key, data)
        payload.update(action="approve", expected_revision=getattr(args, "revision", None) or revision,
                       dox_key=key, dox_sha256=sha)
    else:
        payload.update(action=args.command, expected_revision=getattr(args, "revision", None) or revision)
    if getattr(args, "accept_partial", False):
        payload["accept_partial"] = True
    return submit_decision(store, project, args.timeout, payload)


def submit_decision(store, project, timeout, payload):
    if MODE == "local":
        command(store, **payload)
    else:
        from .integrations import workflow_request
        workflow_request("command", payload)
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            updated = current(store.get(project["id"]))
            event = next((row for row in reversed(updated["history"]) if row.get("command_id") == payload["command_id"]), None)
            if event:
                if event["action"] == "decision_conflict":
                    raise Conflict(event["reason"])
                break
            time.sleep(1)
        else:
            raise Conflict("Decision submitted. Check status before sending it again.")
    return wait_run(store, project["id"], timeout)


@contextmanager
def draft_preview(store, run, port):
    from .viewer import documentation_server

    with documentation_server(store.read(run["artifacts"]["assembly"]["bundle"]), port) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        print(f"Draft revision {run['revision']} at http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            yield
        finally:
            server.shutdown()
            worker.join()


def interactive_run(store, project, args, actor):
    while True:
        run = current(project)
        phase = PHASES[run["phase"]]
        status = run["status"]
        if status == "published":
            show(project)
            if args.port:
                from .viewer import serve_bundle
                serve_bundle(store.read(project["releases"][-1]["bundle"]), args.port)
            return 0
        if status in {"queued", "running", "dispatch_failed", "cancelled"}:
            show(project)
            return int(status == "dispatch_failed")
        options = {
            "awaiting_review": "approve / reject / revise SECTION / rerun PHASE / leave",
            "awaiting_dox_review": "approve / leave",
            "awaiting_publication": "proceed / leave",
            "failed": "retry / leave",
            "rejected": "revise SECTION / rerun PHASE / leave",
        }
        if status == "awaiting_review" and run["quality"].get("repository_completeness", {}).get("publication_readiness") == "PARTIAL_ONLY":
            options[status] += " / approve-partial (accept documented limitations)"
        if status not in options:
            show(project)
            return 1
        if status == "awaiting_dox_review":
            review = run.get("artifacts", {}).get("assembly", {}).get("runtime", {}).get("dox_review", {})
            print(f"Consolidated Doxygen source: {review.get('path', '(path unavailable)')}  SHA256 {review.get('sha256', '(unknown)')}", flush=True)
        preview = draft_preview(store, run, args.port) if args.port and status == "awaiting_review" and phase == "assembly" else nullcontext()
        try:
            with preview:
                if status == "failed":
                    print(f"as400: {run['error']['message']}", file=sys.stderr)
                response = input(f"{phase} revision {run['revision']} [{options[status]}]: ").strip()
                action, _, target = response.casefold().partition(" ")
                target = target.strip()
                if action == "approve-partial" and status == "awaiting_review":
                    action = "approve"
                    response = "approve-partial"
                if action == "leave":
                    show(project)
                    return int(status == "failed")
                allowed = options[status].split(" / ")
                if action not in {option.split()[0] for option in allowed}:
                    print("Choose an action shown in the prompt.", file=sys.stderr)
                    continue
                if action == "revise" and (target not in TITLES or target in {"traceability", "quality"}):
                    print("Choose an authored section: " + ", ".join(key for key in TITLES
                                                                   if key not in {"traceability", "quality"}))
                    continue
                if action == "rerun" and target not in PHASES[:min(run["phase"] + 1, len(PHASES) - 1)]:
                    print("Choose the current or an earlier phase.", file=sys.stderr)
                    continue
                feedback = input("Review feedback: ").strip() if action in {"reject", "revise", "rerun"} else ""
                if action in {"reject", "revise", "rerun"} and not feedback:
                    print("Enter a reason for the requested change.", file=sys.stderr)
                    continue
            if action == "reject":
                # Preserve the reviewed draft so the next command can target a section.
                payload = {"action": "record_rejection", "phase": None}
            elif action == "revise":
                payload = {"action": "rerun", "phase": "documentation", "section": target}
            elif action == "approve" and status == "awaiting_dox_review":
                review = run.get("artifacts", {}).get("assembly", {}).get("runtime", {}).get("dox_review", {})
                path = Path(review["path"])
                data = path.read_bytes()
                from .store import digest
                sha = digest(data)
                key = f'{project["id"]}/{run["id"]}/v{run["revision"]}/dox-approved/{sha}.dox'
                store.put(key, data)
                payload = {"action": "approve", "phase": None, "dox_key": key, "dox_sha256": sha}
            else:
                payload = {"action": "publish" if action == "proceed" else action,
                           "phase": target if action == "rerun" else None}
            if response.casefold() == "approve-partial":
                payload["accept_partial"] = True
            project = submit_decision(store, project, args.timeout, {
                **payload, "project_id": project["id"], "run_id": run["id"], "actor": actor,
                "feedback": feedback, "expected_revision": run["revision"], "expected_phase": phase,
                "command_id": uuid4().hex,
            })
        except EOFError:
            show(project)
            return int(status == "failed")
        except Conflict as exc:
            print(f"as400: {exc}", file=sys.stderr)
            project = store.get(project["id"])


def bundle(project, args):
    if args.draft:
        run = current(project)
        item = next((row for row in reversed(run["versions"] if run else []) if row["phase"] == "assembly"
                     and row["revision"] == args.draft), None)
    else:
        item = next((row for row in reversed(project["releases"]) if not args.release or row["id"] == args.release), None)
    if not item:
        raise Conflict("The requested documentation bundle is unavailable.")
    return item["bundle"]


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("check-model", aliases=["check-foundry"], help="Verify Azure model access with a live call per role")
    compare = commands.add_parser("compare-docs", help="Compare two documentation bundles generated from the same source")
    compare.add_argument("candidate", type=Path)
    compare.add_argument("reference", type=Path)
    compare.add_argument("--output", type=Path, help="Write the JSON assessment to a new file")
    run = commands.add_parser("run", help="Snapshot a local or mapped directory or ZIP, and run to the next gate")
    run.add_argument("source", type=Path)
    run.add_argument("--project")
    run.add_argument("--name", default="IBM i Documentation")
    run.add_argument("--timeout", type=int, default=900)
    run.add_argument("--interactive", action="store_true", help="Review and publish in one session")
    run.add_argument("--port", type=int, help="Serve the draft at review and the final release after publication")
    remote = commands.add_parser("run-remote", help="Stream the configured source folder over SSH, snapshot it, and run")
    remote.add_argument("--project")
    remote.add_argument("--name", default="IBM i Documentation")
    remote.add_argument("--timeout", type=int, default=900)
    remote.add_argument("--interactive", action="store_true", help="Review and publish in one session")
    remote.add_argument("--port", type=int, help="Serve the draft at review and the final release after publication")
    for source_command in (run, remote):
        source_command.add_argument("--allow-partial", action="store_true")
        source_command.add_argument("--material-obligations", type=Path,
                                    help="Import an independently reviewed material-obligations JSON file")
    material_review = commands.add_parser("material-review", help="Import a versioned reviewed obligation set")
    material_review.add_argument("project")
    material_review.add_argument("file", type=Path)
    material_review.add_argument("--revision", type=int, required=True)
    material_review.add_argument("--reason", required=True)
    material_review.add_argument("--timeout", type=int, default=900)
    for operation in ("promote", "abandon"):
        control = commands.add_parser(operation)
        control.add_argument("project")
        control.add_argument("execution_id")
        control.add_argument("--revision", type=int, required=True)
        control.add_argument("--reason", required=True)
        control.add_argument("--timeout", type=int, default=900)
    agent_run = commands.add_parser("agent-run", help="Run A1, A2, or A3 independently against a saved run")
    agent_run.add_argument("project")
    agent_run.add_argument("--agent", choices=("A1", "A2", "A3"), required=True)
    agent_run.add_argument("--reason", required=True, help="Record why this isolated agent execution was requested")
    for name in ("list", "stage"):
        commands.add_parser(name)
    stage = commands.choices["stage"]
    for name in ("host", "user", "remote"):
        stage.add_argument("--" + name, required=True)
    for name in ("destination", "identity", "known-hosts"):
        stage.add_argument("--" + name, type=Path, required=True)
    stage.add_argument("--port", type=int, default=22)
    for name in ("status", "trace", "resume", "approve", "publish", "cancel", "retry", "feedback", "address", "rerun",
                 "export", "serve", "attachment"):
        sub = commands.add_parser(name)
        sub.add_argument("project")
        sub.add_argument("--timeout", type=int, default=900)
        if name == "status":
            sub.add_argument("--watch", action="store_true", help="Show live progress every 15 seconds until a gate or stop")
        if name == "approve":
            sub.add_argument("--revision", required=True, type=int)
            sub.add_argument("--dox-file", type=Path, help="Review and approve a consolidated Doxygen source file")
        if name == "feedback":
            sub.add_argument("file", type=Path)
        if name == "trace":
            sub.add_argument("--run-id")
        if name == "address":
            sub.add_argument("item")
            sub.add_argument("--change-ref", required=True)
        if name == "rerun":
            method = sub.add_mutually_exclusive_group(required=True)
            method.add_argument("--phase", choices=PHASES[:-1])
            method.add_argument("--automatic", action="store_true")
            sub.add_argument("--comment", default="")
            sub.add_argument("--item", action="append", default=[])
            sub.add_argument("--section", choices=[*[key for key in TITLES if key not in {"traceability", "quality"}],
                                                   "material-gaps", "calculation-gaps", "operation-ownership", "workflow-narratives"],
                             help="Regenerate one authored section or refine material gaps with --phase documentation")
            sub.add_argument("--preserve-draft", type=Path, help="Reuse compatible same-source findings from an archived draft")
        if name == "resume":
            sub.add_argument("--interactive", action="store_true")
            sub.add_argument("--port", type=int)
        if name in {"export", "serve"}:
            which = sub.add_mutually_exclusive_group()
            which.add_argument("--draft", type=int)
            which.add_argument("--release")
        if name == "serve":
            sub.add_argument("--port", type=int, default=8000)
        if name in {"export", "attachment"}:
            sub.add_argument("output", type=Path)
        if name == "attachment":
            sub.add_argument("item")
            sub.add_argument("--index", type=int, default=1)
    commands.choices["approve"].add_argument("--accept-partial", action="store_true")
    return root


def write_new(path, data):
    with path.open("xb") as stream:
        stream.write(data)
    print(path.resolve())


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    actor = getpass.getuser()
    try:
        if args.command == "compare-docs":
            from .benchmark import compare_files
            result = json.dumps(compare_files(args.candidate, args.reference), indent=2)
            if args.output:
                write_new(args.output, result.encode("utf-8"))
            else:
                print(result)
            return 0
        if args.command in {"check-model", "check-foundry"}:
            if MODE != "local" or AGENT_RUNTIME != "direct":
                raise Conflict("Use APP_MODE=local and AGENT_RUNTIME=direct for the model check.")
            from .direct import check_model

            print(json.dumps(asyncio.run(check_model()), indent=2))
            return 0
        if args.command == "stage":
            from .stage import stage
            print(stage(args.host, args.user, args.port, args.remote, args.destination, args.identity, args.known_hosts))
            return 0
        store = get_store()
        if args.command == "agent-run":
            from .workflow import run_agent_independently
            report = run_agent_independently(store, args.project, args.agent, args.reason, actor)
            report.pop("result", None)
            print(json.dumps(report, indent=2))
            return 0
        if args.command == "list":
            print(json.dumps([{"project": p["id"], "name": p["name"],
                               "status": (current(p) or {}).get("status")} for p in store.list()], indent=2))
            return 0
        if args.command == "trace":
            print(json.dumps(execution_trace(store, store.get(args.project), args.run_id), indent=2))
            return 0
        if args.command in {"run", "run-remote"}:
            if args.port and not args.interactive:
                raise Conflict("--port requires --interactive.")
            project = start_remote(store, args, actor) if args.command == "run-remote" else start(store, args, actor)
        else:
            project = store.get(args.project)
            if args.command == "status" and args.watch:
                try:
                    watch_status(store, project)
                except KeyboardInterrupt:
                    pass
                return 0
            if args.command in {"export", "serve"}:
                data = store.read(bundle(project, args))
                if args.command == "export":
                    write_new(args.output, data)
                else:
                    from .viewer import serve_bundle
                    serve_bundle(data, args.port)
                return 0
            if args.command == "attachment":
                from .review import feedback_item
                _, item = feedback_item(current(project), args.item)
                if not 1 <= args.index <= len(item["attachments"]):
                    raise Conflict("Attachment index is out of range.")
                write_new(args.output, store.read(item["attachments"][args.index - 1]["key"]))
                return 0
            if args.command == "resume":
                if args.port and not args.interactive:
                    raise Conflict("--port requires --interactive.")
                run = current(project)
                if not run:
                    raise Conflict("This project has no workflow run.")
                if run["status"] == "dispatch_failed":
                    dispatch(store, args.project, run["id"])
                project = wait_run(store, args.project, args.timeout)
            elif args.command != "status":
                project = decision(store, project, args, actor)
        if getattr(args, "interactive", False):
            return interactive_run(store, project, args, actor)
        show(project)
        return 1 if (current(project) or {}).get("status") in {"failed", "dispatch_failed"} else 0
    except (ValueError, OSError, KeyError, httpx.HTTPError, subprocess.SubprocessError, RuntimeError) as exc:
        print(f"as400: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

