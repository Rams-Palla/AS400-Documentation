"""Immutable, source-bound input for independently reviewed material obligations."""

from datetime import datetime
import json
import re

from .store import Conflict, digest


SCHEMA = "reviewed-material-obligations/v1"
EQUIVALENCE_SCHEMA = "reviewed-material-obligations/v2"
KINDS = {"branch", "outcome", "call", "database", "interface"}
ROLES = {"A1", "A2"}
HASH = re.compile(r"[0-9a-f]{64}\Z")
MAX_BYTES = 2 * 1024 * 1024


def _hash(value):
    return isinstance(value, str) and bool(HASH.fullmatch(value))


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 5000


def validate_reviewed_material(raw, source_sha256, manifest=None):
    """Validate the independent review contract; bind rows to a manifest when available."""
    if not isinstance(raw, bytes) or len(raw) > MAX_BYTES:
        raise Conflict("Reviewed material must be a bounded UTF-8 JSON file.")
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise Conflict("Reviewed material is not valid UTF-8 JSON.") from exc
    if not isinstance(document, dict) or document.get("schema") not in {SCHEMA, EQUIVALENCE_SCHEMA}:
        raise Conflict("Unsupported reviewed-material contract.")
    versioned = document["schema"] == EQUIVALENCE_SCHEMA
    if versioned and set(document) != {"schema", "source_sha256", "reviewed_scope", "reviewer",
                                       "reviewed_at", "obligations", "equivalences"}:
        raise Conflict("Versioned reviewed material requires explicit equivalences.")
    if not _hash(document.get("source_sha256")) or document["source_sha256"] != source_sha256:
        raise Conflict("Reviewed material source hash does not match the active snapshot.")
    scope = document.get("reviewed_scope")
    if not isinstance(scope, dict) or not isinstance(scope.get("paths"), list) or not scope["paths"]:
        raise Conflict("Reviewed material requires an explicit nonempty path scope.")
    if (not isinstance(scope.get("roles"), list) or not scope["roles"]
            or not all(isinstance(role, str) for role in scope["roles"])
            or not set(scope["roles"]) <= ROLES):
        raise Conflict("Reviewed material requires A1/A2 role scope.")
    if (not all(_text(path) for path in scope["paths"]) or len(set(scope["paths"])) != len(scope["paths"])
            or len(set(scope["roles"])) != len(scope["roles"])):
        raise Conflict("Reviewed material scope contains invalid or duplicate entries.")
    reviewer = document.get("reviewer")
    reviewed_at = document.get("reviewed_at")
    if not _text(reviewer) or not _text(reviewed_at):
        raise Conflict("Reviewed material requires reviewer provenance and review time.")
    try:
        when = datetime.fromisoformat(reviewed_at)
    except ValueError as exc:
        raise Conflict("Reviewed material review time must be ISO 8601.") from exc
    if when.tzinfo is None:
        raise Conflict("Reviewed material review time must include a time zone.")
    rows = document.get("obligations")
    if not isinstance(rows, list):
        raise Conflict("Reviewed material obligations must be a list.")
    members = {row["path"]: row for row in (manifest or {}).get("inventory", [])
               if row.get("entry_type") == "file"}
    if manifest is not None and any(path not in members or not members[path].get("analysis_eligible")
                                    for path in scope["paths"]):
        raise Conflict("Reviewed material scope names an unavailable source member.")
    ids, identities = set(), set()
    for row in rows:
        keys = {"id", "roles", "path", "sha256", "start", "end", "kind", "proposition", "outcome"}
        if not isinstance(row, dict) or set(row) != keys | ({"anchors"} if versioned else set()):
            raise Conflict("Reviewed material row does not match the required contract.")
        roles = row["roles"]
        if (not _text(row["id"]) or row["id"] in ids or not isinstance(roles, list) or not roles
                or not all(isinstance(role, str) for role in roles) or not set(roles) <= ROLES
                or len(set(roles)) != len(roles) or not set(roles) <= set(scope["roles"])
                or not _text(row["path"]) or row["path"] not in scope["paths"]
                or not _hash(row["sha256"]) or type(row["start"]) is not int or type(row["end"]) is not int
                or not 1 <= row["start"] <= row["end"] or row["end"] - row["start"] >= 24
                or not isinstance(row["kind"], str) or row["kind"] not in KINDS
                or not _text(row["proposition"]) or not _text(row["outcome"])):
            raise Conflict("Reviewed material row has invalid identity, role, hash, coordinates or content.")
        identities_for_row = {(role, row["path"], row["sha256"], row["start"], row["end"],
                               row["kind"], row["proposition"], row["outcome"]) for role in roles}
        if identities & identities_for_row:
            raise Conflict("Reviewed material contains a duplicate obligation identity.")
        ids.add(row["id"])
        identities.update(identities_for_row)
        if versioned:
            anchors = row["anchors"]
            if (not isinstance(anchors, dict) or set(anchors) != {"condition", "action", "effect", "outcome"}
                    or not _text(anchors["outcome"]) or anchors["outcome"] != row["outcome"]
                    or (row["kind"] == "branch" and
                        (not _text(anchors["condition"]) or not _text(anchors["action"])
                         or anchors["effect"] is not None))
                    or (row["kind"] != "branch" and
                        (anchors["condition"] is not None and not _text(anchors["condition"])
                         or anchors["action"] is not None or not _text(anchors["effect"])
                         or anchors["effect"] != row["outcome"]))):
                raise Conflict("Versioned obligation has invalid material anchors.")
        if manifest is not None:
            member = members.get(row["path"])
            if (member is None or not member.get("analysis_eligible") or member.get("sha256") != row["sha256"]
                    or row["end"] > member.get("line_count", 0)):
                raise Conflict("Reviewed material row does not match the source member hash or coordinates.")
    if versioned:
        equivalents = document["equivalences"]
        if not isinstance(equivalents, list):
            raise Conflict("Reviewed equivalences must be a list.")
        by_id = {row["id"]: row for row in rows}
        obligations, observations = set(), set()
        identity_keys = {"path", "sha256", "start", "end", "kind", "proposition", "outcome"}
        for entry in equivalents:
            if (not isinstance(entry, dict) or set(entry) != {"obligation_id", "role", "observation"}
                    or not isinstance(entry["observation"], dict)
                    or set(entry["observation"]) != identity_keys):
                raise Conflict("Reviewed equivalence has an invalid contract.")
            expected = by_id.get(entry["obligation_id"])
            observed = entry["observation"]
            role = entry["role"]
            if (expected is None or role not in expected["roles"]
                    or any(observed[key] != expected[key] for key in
                           ("path", "sha256", "start", "end", "kind", "outcome"))
                    or not _text(observed["proposition"])
                    or observed["proposition"] == expected["proposition"]):
                raise Conflict("Reviewed equivalence changes source or material outcome.")
            obligation_key = (entry["obligation_id"], role)
            observation_key = (role, *(observed[key] for key in
                                       ("path", "sha256", "start", "end", "kind", "proposition", "outcome")))
            if obligation_key in obligations or observation_key in observations:
                raise Conflict("Reviewed equivalence is ambiguous or duplicated.")
            obligations.add(obligation_key)
            observations.add(observation_key)
    return document


def stage_reviewed_material(store, project_id, source_sha256, raw):
    """Persist an immutable review blob; the discovery manifest is checked on attachment."""
    document = validate_reviewed_material(raw, source_sha256)
    content_sha256 = digest(raw)
    key = f"{project_id}/reviewed-material/{content_sha256}.json"
    store.put(key, raw)
    return {"key": key, "content_sha256": content_sha256, "source_sha256": source_sha256,
            "reviewer": document["reviewer"], "reviewed_at": document["reviewed_at"],
            "reviewed_scope": document["reviewed_scope"]}


def effective_discovery(store, project_id, run, discovery):
    """Attach active expectations without changing the raw discovery cache or artifact."""
    result = dict(discovery)
    result.pop("material_obligations", None)
    result.pop("material_review", None)
    result.pop("material_equivalences", None)
    reference = run.get("reviewed_material")
    if not reference:
        return result
    if not discovery.get("repository_manifest", {}).get("inventory"):
        raise Conflict("Reviewed material requires a reconciled repository manifest.")
    key = reference.get("key")
    content_sha256 = reference.get("content_sha256")
    if (not isinstance(key, str) or not _hash(content_sha256)
            or key != f"{project_id}/reviewed-material/{content_sha256}.json"
            or reference.get("source_sha256") != run["source"]["sha256"]
            or discovery.get("archive_sha256") != run["source"]["sha256"]):
        raise Conflict("Reviewed material reference does not match this run and source.")
    raw = store.read(key)
    if digest(raw) != content_sha256:
        raise Conflict("Reviewed material content digest does not match its immutable reference.")
    document = validate_reviewed_material(raw, run["source"]["sha256"], discovery.get("repository_manifest"))
    if any(reference.get(field) != document.get(field) for field in ("reviewer", "reviewed_at", "reviewed_scope")):
        raise Conflict("Reviewed material provenance does not match its immutable reference.")
    result["material_review"] = {**reference, "schema": document["schema"],
                                 "obligations": len(document["obligations"])}
    if document["obligations"]:
        result["material_obligations"] = document["obligations"]
    if document["schema"] == EQUIVALENCE_SCHEMA:
        result["material_equivalences"] = document["equivalences"]
    return result
