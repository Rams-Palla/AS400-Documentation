"""Provisioning controls for reviewed material without model or pipeline execution."""

from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import pytest

from app import cli
from app.discovery import discover
from app.material_obligations import material_obligation_report
from app.repository_manifest import build_manifest
from app.reviewed_material import effective_discovery, stage_reviewed_material, validate_reviewed_material
from app.source_cache import load_discovery
from app.source_evidence import SourceEvidence
from app.store import Conflict, LocalStore, encode
from app.workflow import (PHASES, add_run, add_source, command, current, get_discovery_input,
                          new_project, phase_checkpoint_key, pipeline_code_signature)


PATH = "DEMO/ORDER.SQL"
APPOINTMENT = "QRPGLESRC/APPOINTMENT.RPGLE"


def source_archive():
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr(PATH, "CREATE TABLE ORDERS (ID INT, QTY INT);\nUPDATE ORDERS SET QTY=QTY+1 WHERE ID=1;\n")
    return stream.getvalue()


def setup_run(tmp_path):
    store = LocalStore(tmp_path)
    project = new_project("Material review", "", "operator")
    store.create(project)
    raw = source_archive()
    source = add_source(store, project["id"], "source.zip", raw, "zip", "operator")["source"]
    discovery = discover(raw)
    discovery["repository_manifest"] = build_manifest(discovery, raw)
    return store, project["id"], source, discovery


def reviewed(source, discovery, *, obligations=True):
    member = next(row for row in discovery["repository_manifest"]["inventory"] if row.get("path") == PATH)
    row = {"id": "review-1", "roles": ["A2"], "path": PATH, "sha256": member["sha256"],
           "start": 2, "end": 2, "kind": "database", "proposition": "order quantity increases",
           "outcome": "quantity increased"}
    return {"schema": "reviewed-material-obligations/v1", "source_sha256": source["sha256"],
            "reviewed_scope": {"paths": [PATH], "roles": ["A2"]},
            "reviewer": "Independent reviewer", "reviewed_at": "2026-12-31T00:00:00+00:00",
            "obligations": [row] if obligations else []}


def appointment_review():
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr(APPOINTMENT, "**free\nif appointmentCancelled;\n releaseSlot();\nendif;\n")
    raw = stream.getvalue()
    digest = sha256(raw).hexdigest()
    discovery = discover(raw)
    discovery["repository_manifest"] = build_manifest(discovery, raw)
    evidence = SourceEvidence(raw, discovery)
    try:
        span = evidence.read(APPOINTMENT, 2)
    finally:
        evidence.files.close()
    member = next(row for row in discovery["repository_manifest"]["inventory"]
                  if row.get("path") == APPOINTMENT)
    expected = {"id": "appointment-1", "roles": ["A1"], "path": APPOINTMENT,
                "sha256": member["sha256"], "start": 2, "end": 2, "kind": "branch",
                "proposition": "cancelled booking frees slot", "outcome": "slot released",
                "anchors": {"condition": "appointment cancelled", "action": "release slot",
                            "effect": None, "outcome": "slot released"}}
    observation = {key: expected[key] for key in
                   ("path", "sha256", "start", "end", "kind", "outcome")}
    observation["proposition"] = "slot is released when booking is cancelled"
    claim = {"id": "A1-00001", "section": "rules", "text": observation["proposition"],
             "certainty": "observed", "evidence": [span["id"]],
             "detail": {"evidence_locations": [{"evidence_id": span["id"], "start": 2,
                                                "end": 2, "role": "direct"}],
                        "branches": [{"condition": "appointment cancelled", "action": "release slot",
                                      "outcome": "slot released"}]}}
    document = {"schema": "reviewed-material-obligations/v2", "source_sha256": digest,
                "reviewed_scope": {"paths": [APPOINTMENT], "roles": ["A1"]},
                "reviewer": "Independent reviewer", "reviewed_at": "2026-12-31T00:00:00+00:00",
                "obligations": [expected], "equivalences": [{"obligation_id": expected["id"],
                    "role": "A1", "observation": observation}]}
    observation = {**observation, "status": "supported", "claim_id": claim["id"]}
    return discovery, document, claim, observation


def appointment_report(discovery, document, claim, observation):
    reviewed_discovery = {**discovery, "material_obligations": document["obligations"],
                          "material_equivalences": document.get("equivalences", []),
                          "material_review": {"schema": document["schema"], "reviewer": document["reviewer"],
                                              "reviewed_at": document["reviewed_at"],
                                              "content_sha256": sha256(encode(document)).hexdigest()}}
    return material_obligation_report("A1", {"claims": [claim],
        "material_observations": [observation]}, reviewed_discovery)


def test_ibmi_branch_paraphrase_is_only_an_unapproved_v2_candidate():
    discovery, document, claim, observation = appointment_review()
    document["equivalences"] = []
    report = appointment_report(discovery, document, claim, observation)
    assert report["totals"]["supported"] == 0
    assert report["unapproved_equivalence_candidates"] == [{"obligation_id": "appointment-1",
        "role": "A1", "observation": {key: observation[key] for key in
            ("path", "sha256", "start", "end", "kind", "proposition", "outcome")}}]


def test_appointment_approved_equivalence_is_immutable_and_traceable(tmp_path):
    discovery, document, claim, observation = appointment_review()
    validate_reviewed_material(encode(document), document["source_sha256"],
                               discovery["repository_manifest"])
    store = LocalStore(tmp_path)
    reference = stage_reviewed_material(store, "appointment", document["source_sha256"], encode(document))
    active = effective_discovery(store, "appointment", {"source": {"sha256": document["source_sha256"]},
        "reviewed_material": reference}, discovery)
    report = material_obligation_report("A1", {"claims": [claim],
        "material_observations": [observation]}, active)
    assert report["totals"]["supported"] == 1
    assert report["expected"][0]["match_type"] == "equivalence"
    assert report["expected"][0]["review_digest"] == reference["content_sha256"]
    assert report["expected"][0]["reviewer"] == document["reviewer"]
    assert store.read(reference["key"]) == encode(document)


def test_appointment_unapproved_wording_remains_unresolved_in_v2():
    discovery, document, claim, observation = appointment_review()
    document["equivalences"] = []
    validate_reviewed_material(encode(document), document["source_sha256"],
                               discovery["repository_manifest"])
    report = appointment_report(discovery, document, claim, observation)
    assert report["observed"][0]["direct_support"] is True
    assert report["totals"]["supported"] == 0
    assert report["expected"][0]["match_type"] is None


def test_appointment_v2_exact_text_still_requires_matching_material_anchors():
    discovery, document, claim, observation = appointment_review()
    observation["proposition"] = document["obligations"][0]["proposition"]
    assert appointment_report(discovery, document, claim, observation)["expected"][0]["match_type"] == "exact"
    claim["detail"]["branches"][0]["condition"] = "appointment confirmed"
    report = appointment_report(discovery, document, claim, observation)
    assert report["totals"]["supported"] == 0
    assert report["observed"][0]["direct_support"] is True
    claim["detail"]["branches"][0]["condition"] = "appointment cancelled"
    claim["detail"]["branches"][0]["action"] = "reserve slot"
    assert appointment_report(discovery, document, claim, observation)["totals"]["supported"] == 0


def test_appointment_equivalence_rejects_contradictory_condition_and_different_outcome():
    discovery, document, claim, observation = appointment_review()
    claim["detail"]["branches"][0]["condition"] = "appointment confirmed"
    assert appointment_report(discovery, document, claim, observation)["totals"]["supported"] == 0
    claim["detail"]["branches"][0]["condition"] = "appointment cancelled"
    observation["outcome"] = "slot reserved"
    claim["detail"]["branches"][0]["outcome"] = "slot reserved"
    assert appointment_report(discovery, document, claim, observation)["totals"]["supported"] == 0
    document["equivalences"][0]["observation"]["outcome"] = "slot reserved"
    with pytest.raises(Conflict, match="material outcome"):
        validate_reviewed_material(encode(document), document["source_sha256"],
                                   discovery["repository_manifest"])


@pytest.mark.parametrize("field,value", [
    ("role", "A2"), ("path", "QRPGLESRC/OTHER.RPGLE"), ("start", 3),
    ("end", 3), ("kind", "call"),
])
def test_appointment_equivalence_rejects_changed_role_source_coordinates_or_kind(field, value):
    discovery, document, _, _ = appointment_review()
    entry = document["equivalences"][0]
    if field == "role":
        entry["role"] = value
    else:
        entry["observation"][field] = value
    with pytest.raises(Conflict):
        validate_reviewed_material(encode(document), document["source_sha256"],
                                   discovery["repository_manifest"])


def test_appointment_equivalence_rejects_stale_hash_and_ambiguous_mapping():
    discovery, document, claim, observation = appointment_review()
    observation["sha256"] = "0" * 64
    report = appointment_report(discovery, document, claim, observation)
    assert report["totals"]["supported"] == 0
    assert report["observed"][0]["support_exclusion_reason"] == "invalid_observation_identity"
    document["equivalences"][0]["observation"]["sha256"] = "0" * 64
    with pytest.raises(Conflict, match="source or material outcome"):
        validate_reviewed_material(encode(document), document["source_sha256"],
                                   discovery["repository_manifest"])
    document["equivalences"][0]["observation"]["sha256"] = document["obligations"][0]["sha256"]
    document["equivalences"].append(deepcopy(document["equivalences"][0]))
    with pytest.raises(Conflict, match="ambiguous"):
        validate_reviewed_material(encode(document), document["source_sha256"],
                                   discovery["repository_manifest"])
    document["equivalences"].pop()
    observation["sha256"] = document["obligations"][0]["sha256"]
    reviewed_discovery = {**discovery, "material_obligations": document["obligations"],
                          "material_equivalences": document["equivalences"],
                          "material_review": {"schema": document["schema"]}}
    ambiguous = material_obligation_report("A1", {"claims": [claim],
        "material_observations": [observation, deepcopy(observation)]}, reviewed_discovery)
    assert ambiguous["expected"][0]["reason"] == "ambiguous directly supported observations"


def test_appointment_equivalence_requires_direct_structure_and_supported_disposition():
    discovery, document, claim, observation = appointment_review()
    claim["detail"]["branches"] = []
    report = appointment_report(discovery, document, claim, observation)
    assert report["totals"]["supported"] == 0
    assert report["observed"][0]["support_exclusion_reason"] == "structured_effect_does_not_match_observation"
    claim["detail"]["branches"] = [{"condition": "appointment cancelled", "action": "release slot",
                                      "outcome": "slot released"}]
    observation["status"] = "unresolved"
    report = appointment_report(discovery, document, claim, observation)
    assert report["totals"]["supported"] == 0
    assert report["observed"][0]["validated_status"] == "unresolved"


def test_appointment_v1_review_keeps_exact_matching_and_rejects_unapproved_wording():
    discovery, document, claim, observation = appointment_review()
    document["schema"] = "reviewed-material-obligations/v1"
    document.pop("equivalences")
    document["obligations"][0].pop("anchors")
    validate_reviewed_material(encode(document), document["source_sha256"],
                               discovery["repository_manifest"])
    assert appointment_report(discovery, document, claim, observation)["totals"]["supported"] == 0
    observation["proposition"] = document["obligations"][0]["proposition"]
    assert appointment_report(discovery, document, claim, observation)["totals"]["supported"] == 1


def test_versioned_database_effect_requires_exact_structured_anchor(tmp_path):
    _, _, source, discovery = setup_run(tmp_path)
    document = reviewed(source, discovery)
    document["schema"] = "reviewed-material-obligations/v2"
    document["equivalences"] = []
    document["obligations"][0]["anchors"] = {"condition": None, "action": None,
        "effect": "quantity increased", "outcome": "quantity increased"}
    validate_reviewed_material(encode(document), source["sha256"], discovery["repository_manifest"])
    evidence = SourceEvidence(source_archive(), discovery)
    try:
        span = evidence.read(PATH, 2)
    finally:
        evidence.files.close()
    claim = {"id": "A2-00001", "section": "database", "certainty": "observed",
             "evidence": [span["id"]], "detail": {"affected_data": ["quantity increased"],
             "evidence_locations": [{"evidence_id": span["id"], "start": 2, "end": 2, "role": "direct"}]}}
    observation = {**document["obligations"][0], "role": "A2", "claim_id": claim["id"],
                   "status": "supported"}
    active = {**discovery, "material_obligations": document["obligations"],
              "material_review": {"schema": document["schema"]}}
    result = {"claims": [claim], "material_observations": [observation]}
    assert material_obligation_report("A2", result, active)["totals"]["supported"] == 1
    claim["detail"]["affected_data"] = ["Quantity Increased"]
    report = material_obligation_report("A2", result, active)
    assert report["observed"][0]["direct_support"] is True
    assert report["totals"]["supported"] == 0


def test_v2_database_block_keeps_each_reviewed_guard_at_its_statement():
    stream = BytesIO()
    path = "STOCK/QSQLSRC/RECOUNT.SQL"
    with ZipFile(stream, "w") as archive:
        archive.writestr(path, "UPDATE STOCK SET QTY = 0 WHERE STATE = 'OPEN';\n"
                               "DELETE FROM STOCK WHERE STATE = 'CLOSED';\n")
    raw = stream.getvalue()
    discovery = discover(raw)
    manifest = build_manifest(discovery, raw)
    discovery["repository_manifest"] = manifest
    evidence = SourceEvidence(raw, discovery)
    try:
        span = evidence.read(path, 1)
    finally:
        evidence.files.close()
    expected = []
    observations = []
    detail = {"affected_data": [], "preconditions": [], "evidence_locations": []}
    claim = {"id": "A2-00001", "section": "database", "certainty": "observed",
             "evidence": [span["id"]], "detail": detail}
    for line, (state, effect) in enumerate((("OPEN", "QTY assigned 0"), ("CLOSED", "Matching rows deleted")), 1):
        guard = f"STATE = '{state}'"
        identity = {"path": path, "sha256": span["sha256"], "start": line, "end": line,
                    "kind": "database", "proposition": f"{guard} causes {effect}", "outcome": effect}
        expected.append({**identity, "id": f"stock-{line}", "roles": ["A2"],
                         "anchors": {"condition": guard, "action": None, "effect": effect, "outcome": effect}})
        observations.append({**identity, "role": "A2", "evidence_id": span["id"],
                             "condition": guard, "claim_id": claim["id"], "status": "supported"})
        detail["affected_data"].append(effect)
        detail["preconditions"].append(guard)
        detail["evidence_locations"].append({"evidence_id": span["id"], "start": line, "end": line,
                                              "role": "direct", "effect": effect, "condition": guard})
    document = {"schema": "reviewed-material-obligations/v2", "source_sha256": sha256(raw).hexdigest(),
                "reviewed_scope": {"paths": [path], "roles": ["A2"]}, "reviewer": "Independent reviewer",
                "reviewed_at": "2026-12-31T00:00:00+00:00", "obligations": expected, "equivalences": []}
    validate_reviewed_material(encode(document), document["source_sha256"], manifest)
    active = {**discovery, "material_obligations": expected, "material_review": {"schema": document["schema"]}}
    result = {"claims": [claim], "material_observations": observations}
    assert material_obligation_report("A2", result, active)["totals"]["supported"] == 2

    observations[1]["condition"] = observations[0]["condition"]
    detail["evidence_locations"][1]["condition"] = observations[0]["condition"]
    report = material_obligation_report("A2", result, active)
    assert report["observed"][1]["direct_support"] is True
    assert [row["id"] for row in report["outstanding"]] == ["stock-2"]


def save_discovery(store, project_id, run_id, discovery, *, status="awaiting_review", phase="assembly"):
    key = f"{project_id}/{run_id}/v1/discovery/artifact.json"
    store.put(key, encode(discovery))

    def update(project):
        run = current(project)
        run["artifacts"]["discovery"] = {"key": key}
        run["phase"] = PHASES.index(phase)
        run["status"] = status

    store.edit(project_id, update)
    return key


def import_review(store, project_id, run, source, document, *, command_id="review-1"):
    reference = stage_reviewed_material(store, project_id, source["sha256"], encode(document))
    return command(store, project_id, run["id"], "import_material_review", None, "Review supplied",
                   "operator", run["revision"], PHASES[run["phase"]], command_id, review=reference)


def test_reviewed_material_cli_provisioning_and_immutable_reference(tmp_path):
    parsed = cli.parser().parse_args(["run", "source.zip", "--material-obligations", "review.json"])
    remote = cli.parser().parse_args(["run-remote", "--material-obligations", "review.json"])
    imported = cli.parser().parse_args(["material-review", "project", "review.json", "--revision", "2",
                                        "--reason", "Reviewed outcomes"])
    assert parsed.material_obligations.name == remote.material_obligations.name == imported.file.name == "review.json"
    store, project_id, source, discovery = setup_run(tmp_path)
    document = reviewed(source, discovery)
    reference = stage_reviewed_material(store, project_id, source["sha256"], encode(document))
    run = current(add_run(store, project_id, [], "operator", reviewed_material=reference))
    assert run["reviewed_material"]["content_sha256"] == reference["content_sha256"]
    assert store.read(reference["key"]) == encode(document)
    assert effective_discovery(store, project_id, run, discovery)["material_obligations"] == document["obligations"]


def test_local_and_remote_cli_start_attach_optional_review_without_pipeline(tmp_path, monkeypatch):
    from app import assembly, stage

    store, _, source, discovery = setup_run(tmp_path / "seed")
    review_file = tmp_path / "review.json"
    review_file.write_bytes(encode(reviewed(source, discovery)))
    monkeypatch.setattr(cli, "DATA", tmp_path / "work")
    monkeypatch.setattr(cli, "MODE", "local")
    monkeypatch.setattr(cli, "AGENT_RUNTIME", "deterministic")
    monkeypatch.setattr(cli, "snapshot", lambda *_args, **_kwargs: ("source.zip", store.read(source["key"]), "zip"))
    monkeypatch.setattr(cli, "dispatch", lambda *_args: None)
    monkeypatch.setattr(cli, "wait_run", lambda active, project_id, _timeout: active.get(project_id))
    monkeypatch.setattr(assembly, "cleanup_package_work", lambda *_args: None)
    local = cli.parser().parse_args(["run", "source.zip", "--material-obligations", str(review_file)])
    project = cli.start(store, local, "operator")
    assert current(project)["reviewed_material"]["source_sha256"] == source["sha256"]

    monkeypatch.setattr(cli, "remote_source_settings", lambda: {
        "remote": "/exports/source", "host": "example", "user": "user", "port": 22,
        "identity": "identity", "known_hosts": "hosts"})
    monkeypatch.setattr(stage, "stage", lambda *_args: None)
    remote = cli.parser().parse_args(["run-remote", "--material-obligations", str(review_file)])
    project = cli.start_remote(store, remote, "operator")
    assert current(project)["reviewed_material"]["source_sha256"] == source["sha256"]


@pytest.mark.parametrize("mutation", [
    lambda row: row.update(source_sha256="0" * 64),
    lambda row: row["obligations"][0].update(sha256="0" * 64),
    lambda row: row["obligations"][0].update(start=9, end=9),
    lambda row: row["obligations"].append(dict(row["obligations"][0])),
    lambda row: row["obligations"][0].update(roles=["A3"]),
    lambda row: row["reviewed_scope"].update(paths=[]),
])
def test_reviewed_material_rejects_stale_hash_coordinates_duplicates_and_roles(tmp_path, mutation):
    _, _, source, discovery = setup_run(tmp_path)
    document = reviewed(source, discovery)
    mutation(document)
    with pytest.raises(Conflict):
        validate_reviewed_material(encode(document), source["sha256"], discovery["repository_manifest"])


def test_cold_warm_scanner_cache_stays_raw_while_effective_discovery_has_review(tmp_path):
    store, project_id, source, discovery = setup_run(tmp_path)
    reference = stage_reviewed_material(store, project_id, source["sha256"], encode(reviewed(source, discovery)))
    run = current(add_run(store, project_id, [], "operator", reviewed_material=reference))
    cold, _, cold_metrics = load_discovery(store, project_id, source)
    warm, _, warm_metrics = load_discovery(store, project_id, source)
    assert cold_metrics["status"] == "created" and warm_metrics["status"] == "persistent-hit"
    assert "material_obligations" not in cold and "material_obligations" not in warm
    raw = {**warm, "repository_manifest": discovery["repository_manifest"]}
    save_discovery(store, project_id, run["id"], raw)
    loaded = get_discovery_input(store, project_id, current(store.get(project_id)))
    assert loaded["material_obligations"][0]["id"] == "review-1"
    assert "material_obligations" not in warm


def test_import_increments_revision_invalidates_downstream_and_checkpoint_identity(tmp_path):
    store, project_id, source, discovery = setup_run(tmp_path)
    run = current(add_run(store, project_id, [], "operator"))
    discovery_key = save_discovery(store, project_id, run["id"], discovery)
    before = current(store.get(project_id))
    task = {"project_id": project_id, "run_id": run["id"], "phase": "analysis", "revision": 1, "attempt": 1}
    old_key = phase_checkpoint_key(store.get(project_id), before, task, "A2", discovery, None, "")

    def add_downstream(project):
        current(project)["artifacts"].update(analysis={"key": "old-analysis"}, assembly={"key": "old-draft"})
        current(project)["approvals"]["assembly"] = {"key": "old-draft"}

    store.edit(project_id, add_downstream)
    revised = current(import_review(store, project_id, before, source, reviewed(source, discovery)))
    active = get_discovery_input(store, project_id, revised)
    new_key = phase_checkpoint_key(store.get(project_id), revised, {**task, "revision": 2}, "A2", active, None, "")
    assert revised["revision"] == 2 and revised["status"] == "queued"
    assert revised["artifacts"] == {"discovery": {"key": discovery_key}}
    assert "assembly" not in revised["approvals"]
    assert old_key != new_key
    assert active["material_obligations"][0]["id"] == "review-1"


def test_cached_agent_observation_is_revalidated_against_changed_review(tmp_path):
    store, project_id, source, discovery = setup_run(tmp_path)
    first = reviewed(source, discovery)
    reference = stage_reviewed_material(store, project_id, source["sha256"], encode(first))
    run = current(add_run(store, project_id, [], "operator", reviewed_material=reference))
    evidence = SourceEvidence(store.read(source["key"]), discovery)
    try:
        span = evidence.read(PATH, 2)
    finally:
        evidence.files.close()
    claim = {"id": "A2-00001", "section": "database", "text": "The quantity increases.",
             "certainty": "observed", "evidence": [span["id"]],
             "detail": {"affected_data": ["quantity increased"], "evidence_locations": [
                 {"evidence_id": span["id"], "start": 2, "end": 2, "role": "direct"}]}}
    observation = {**first["obligations"][0], "role": "A2", "status": "supported",
                   "claim_id": claim["id"], "batch": "cached-1"}
    output = {"claims": [claim], "material_observations": [observation]}
    initial = material_obligation_report("A2", output, effective_discovery(store, project_id, run, discovery))
    revised_document = reviewed(source, discovery)
    revised_document["obligations"][0]["outcome"] = "quantity removed"
    revised_ref = stage_reviewed_material(store, project_id, source["sha256"], encode(revised_document))
    revised = material_obligation_report("A2", output, effective_discovery(
        store, project_id, {**run, "reviewed_material": revised_ref}, discovery))
    assert initial["totals"]["supported"] == 1
    assert revised["totals"]["supported"] == 0
    assert [row["id"] for row in revised["outstanding"]] == ["review-1"]


def test_independent_promotion_requires_active_review_identity(tmp_path):
    store, project_id, source, discovery = setup_run(tmp_path)
    reference = stage_reviewed_material(store, project_id, source["sha256"], encode(reviewed(source, discovery)))
    run = current(add_run(store, project_id, [], "operator", reviewed_material=reference))
    discovery_key = save_discovery(store, project_id, run["id"], discovery)

    def prepare(project):
        active = current(project)
        active["artifacts"]["analysis"] = {"key": "analysis"}
        active["agent_reruns"] = [{"id": "independent", "agent": "A2", "status": "SUCCEEDED",
                                   "revision": 1, "source_sha256": source["sha256"],
                                   "pipeline_signature": pipeline_code_signature(),
                                   "validation": {"status": "INCOMPLETE"}, "artifact_ref": "independent.json",
                                   "input_refs": {"discovery": discovery_key, "material_review": "0" * 64}}]

    store.edit(project_id, prepare)
    with pytest.raises(Conflict, match="Promotion requires"):
        command(store, project_id, run["id"], "promote", None, "Reason", "operator", 1,
                "assembly", "promote-wrong", execution_id="independent")

    def correct(project):
        current(project)["agent_reruns"][0]["input_refs"]["material_review"] = reference["content_sha256"]

    store.edit(project_id, correct)
    revised = current(command(store, project_id, run["id"], "promote", None, "Reason", "operator", 1,
                              "assembly", "promote-right", execution_id="independent"))
    assert revised["revision"] == 2 and revised["reviewed_material"]["content_sha256"] == reference["content_sha256"]


def test_active_review_survives_analysis_and_discovery_selective_reruns(tmp_path):
    store, project_id, source, discovery = setup_run(tmp_path)
    reference = stage_reviewed_material(store, project_id, source["sha256"], encode(reviewed(source, discovery)))
    run = current(add_run(store, project_id, [], "operator", reviewed_material=reference))
    save_discovery(store, project_id, run["id"], discovery)
    analysis = current(command(store, project_id, run["id"], "rerun", "analysis", "", "operator", 1,
                               "assembly", "rerun-analysis"))
    assert get_discovery_input(store, project_id, analysis)["material_obligations"]
    rediscovery = current(command(store, project_id, run["id"], "rerun", "discovery", "", "operator", 2,
                                  "analysis", "rerun-discovery"))
    assert rediscovery["reviewed_material"]["content_sha256"] == reference["content_sha256"]
    assert "discovery" not in rediscovery["artifacts"]
    assert effective_discovery(store, project_id, rediscovery, discovery)["material_obligations"]


def test_missing_and_empty_reviews_are_not_measured_and_old_runs_remain_valid(tmp_path):
    store, project_id, source, discovery = setup_run(tmp_path)
    run = current(add_run(store, project_id, [], "operator"))
    assert "material_obligations" not in effective_discovery(store, project_id, run, discovery)
    assert material_obligation_report("A2", {}, discovery)["status"] == "NOT_MEASURED"
    empty = reviewed(source, discovery, obligations=False)
    reference = stage_reviewed_material(store, project_id, source["sha256"], encode(empty))
    assert "material_obligations" not in effective_discovery(
        store, project_id, {**run, "reviewed_material": reference}, discovery)
    assert material_obligation_report("A2", {}, {**discovery, "material_obligations": []})["status"] == "NOT_MEASURED"


def test_reviewed_reference_digest_and_provenance_mismatch_are_rejected(tmp_path):
    store, project_id, source, discovery = setup_run(tmp_path)
    reference = stage_reviewed_material(store, project_id, source["sha256"], encode(reviewed(source, discovery)))
    run = current(add_run(store, project_id, [], "operator", reviewed_material=reference))
    bad = deepcopy(run)
    bad["reviewed_material"]["reviewer"] = "Other reviewer"
    with pytest.raises(Conflict, match="provenance"):
        effective_discovery(store, project_id, bad, discovery)
    bad = deepcopy(run)
    bad["reviewed_material"]["content_sha256"] = "0" * 64
    with pytest.raises(Conflict, match="reference"):
        effective_discovery(store, project_id, bad, discovery)
