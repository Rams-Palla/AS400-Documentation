"""Bounded, read-only evidence from a run's immutable IBM i source export."""
import os
import re
from collections import defaultdict
from functools import lru_cache

from .discovery import DDS, PROGRAMS, decode, manifest, unpack
from .manual import redact_lines
from .store import digest

SOURCE_KINDS = PROGRAMS | DDS | {"Db2 SQL", "Copybook", "Binder", "Operational notes",
                                 "Operational script", "Interface sample", "Data fixture", "Text", "Other"}
EVIDENCE_ID = re.compile(r"S([a-f0-9]{32})-(\d{1,8})")
SPAN_BYTES = 1600
SPAN_COORDINATES = ("start", "end", "column", "end_column")
UNAVAILABLE_SOURCE = {"unsupported_ccsid", "evidence_projection_rejected", "decode_failed"}


def scoped_security_observation(claim):
    detail = claim.get("detail") or {}
    locations = detail.get("evidence_locations", [])
    return (claim["section"] == "rules" and claim.get("certainty") == "inferred"
            and detail.get("site_topic") == "security" and detail.get("capability_type") == "operational"
            and bool(detail.get("limitations")) and bool(locations)
            and all(loc["role"] == "context" for loc in locations)
            and not any(detail.get(key) for key in ("steps", "branches", "transitions", "formula")))


def declaration_support(claim, ref, member, lines):
    """Check a callable declaration claim against the member's parsed signature."""
    from .maintenance import member_declarations

    text = claim["text"]
    if (claim["section"] != "programs" or claim.get("certainty") != "observed"
            or (claim.get("detail") or {}).get("kind") != "interface"
            or not re.search(r"\b(?:signature|prototype|parameters?)\b", text, re.I)
            or not re.search(r"\b" + re.escape(member["member"]) + r"\b", text, re.I)
            or re.search(r"\b(?:calls|invokes|executes|validates|reads|writes|inserts|updates|deletes|commits)\b", text, re.I)):
        return []
    declarations = [loc for loc in ref["locations"] if loc["role"] == "declaration"]
    if not declarations:
        return []
    _, contracts, _ = member_declarations(member, lines, [])
    matches = []
    for contract in contracts:
        params = contract["parameters"]
        matched = []
        for parameter in params:
            if not parameter["type"]:
                continue
            pattern = rf'(?<![\w@$#]){re.escape(parameter["name"])}[\s(:]+{re.escape(parameter["type"])}(\s+const\b)?'
            mention = re.search(pattern, text, re.I)
            if mention and (not mention[1] or parameter["passing"] == "Read-only reference"):
                matched.append(parameter)
        if contract["kind"] == "Prototype" or not params or len(matched) != len(params):
            continue
        first = contract["line"]
        last = max(first, *(param["line"] for param in params))
        if any(loc["start"] <= first <= last <= loc["end"] for loc in declarations):
            matches.append({"start": first, "end": last, "role": "declaration"})
    return matches


def caller_locations(claim, span, location, member, lines, facts):
    """Locate a quoted invocation that the assertion attributes to its executing member."""
    narrative = claim["text"]
    if claim.get("certainty") != "observed" or not re.search(
        r"\b" + re.escape(member) + r"\b[^.]{0,100}\b(?:calls?|invokes?)\b", narrative, re.I
    ):
        return []

    def compact(value):
        return re.sub(r"\s+", "", value.casefold())

    result = []
    for fact in facts:
        line = fact["start"]
        if (fact["path"] != span["path"] or fact["category"] not in {"program invocation", "program call"}
                or not location["start"] <= line <= location["end"]):
            continue
        statement = lines[line - 1].strip().removesuffix(";")
        if not re.fullmatch(r"\w+\([^;]*\)", statement) or compact(statement) not in compact(narrative):
            continue
        last = line
        if line < location["end"]:
            guard = re.match(r"\s*if\s+([^;]+);\s*return\s*;", lines[line], re.I)
            branches = (claim.get("detail") or {}).get("branches", [])
            if guard and any(compact(guard[1]) in compact(branch["condition"]) for branch in branches):
                last += 1
        result.append({"evidence_id": span["id"], "start": line, "end": last, "role": "direct"})
    return result


def normalize_caller_evidence(author, discovery, sources):
    """Keep contextual caller citations and add only explicitly attested executable coordinates."""
    calls = defaultdict(list)
    for fact in discovery["facts"]:
        if fact["category"] in {"program invocation", "program call"}:
            calls[fact["path"]].append(fact)
    revised, repaired = [], []
    for claim in author["claims"]:
        detail = claim.get("detail") or {}
        locations = detail.get("evidence_locations", [])
        additions = []
        if not any(loc["role"] == "direct" for loc in locations):
            for location in locations:
                key = location["evidence_id"]
                if location["role"] != "caller" or key not in claim["evidence"]:
                    continue
                ref = sources.resolve(key)
                if ref and calls[ref["path"]] and ref["start"] <= location["start"] <= location["end"] <= ref["end"]:
                    path = ref["path"]
                    additions.extend(caller_locations(claim, ref, location, sources.paths[path]["member"],
                                                      sources.lines(path), calls[path]))
        if additions:
            claim = {**claim, "detail": {**detail, "evidence_locations": [*locations, *additions]}}
            repaired.append(claim["id"])
        revised.append(claim)
    return {**author, "claims": revised}, repaired


class SourceEvidence:
    @staticmethod
    def current_policy_signature():
        policy = os.getenv("IBMI_SQL_EVIDENCE_POLICY", "structured")
        protected = os.getenv("IBMI_PROTECTED_LITERALS", "")
        return digest(f"projected-source-v2:{policy}:{protected}".encode())

    def __init__(self, archive, discovery):
        if digest(archive) != discovery["archive_sha256"]:
            raise ValueError("Source archive does not match the discovery fingerprint.")
        self.archive_sha256 = discovery["archive_sha256"]
        self.policy = os.getenv("IBMI_SQL_EVIDENCE_POLICY", "structured")
        self.policy_signature = self.current_policy_signature()
        self.files = unpack(archive, lazy=True)
        self.metadata = manifest(self.files)
        self.repository_manifest = discovery.get("repository_manifest", {})
        self.responsibilities = {r["path"]: r["responsibilities"] for r in self.repository_manifest.get("inventory", []) if "responsibilities" in r}
        self.processing_roles = {r["path"]: r["processing_roles"] for r in self.repository_manifest.get("inventory", []) if "processing_roles" in r}
        self.paths = {row["path"]: row for row in discovery["inventory"] if row["kind"] in SOURCE_KINDS}
        self.members = defaultdict(list)
        self.ids = {}
        self._decoded_lines = {}
        for path, row in self.paths.items():
            self.ids[digest(path.encode())[:32]] = path
            self.members[row["member"].casefold()].append(path)

        self.spans = lru_cache(maxsize=128)(self._spans)

    @classmethod
    def from_cached_lines(cls, discovery, policy_signature, cached_lines, loader=None):
        """Create an evidence view from integrity-checked project-scoped file entries."""
        if policy_signature != cls.current_policy_signature():
            raise ValueError("Cached source evidence uses a different redaction policy.")
        instance = cls.__new__(cls)
        instance.archive_sha256 = discovery["archive_sha256"]
        instance.policy = os.getenv("IBMI_SQL_EVIDENCE_POLICY", "structured")
        instance.policy_signature = policy_signature
        instance.files = {}
        instance.metadata = {}
        instance.repository_manifest = discovery.get("repository_manifest", {})
        instance.responsibilities = {r["path"]: r["responsibilities"] for r in instance.repository_manifest.get("inventory", []) if "responsibilities" in r}
        instance.processing_roles = {r["path"]: r["processing_roles"] for r in instance.repository_manifest.get("inventory", []) if "processing_roles" in r}
        instance.paths = {row["path"]: row for row in discovery["inventory"] if row["kind"] in SOURCE_KINDS}
        if set(instance.paths) != set(cached_lines):
            raise ValueError("Cached source member set does not match the discovery inventory.")
        instance.members = defaultdict(list)
        instance.ids = {}
        instance._decoded_lines = {}
        for path, row in instance.paths.items():
            if loader:
                instance.ids[digest(path.encode())[:32]] = path
                instance.members[row["member"].casefold()].append(path)
                continue
            lines = tuple(cached_lines[path])
            if (len(lines) != row["line_count"] or not all(isinstance(line, str) for line in lines)
                    or any(has_rejected_controls(line) for line in lines)):
                raise ValueError("Cached source line count does not match the discovery inventory.")
            instance._decoded_lines[path] = (_decoded_status(row, row.get("encoding", ""), lines), lines)
            instance.ids[digest(path.encode())[:32]] = path
            instance.members[row["member"].casefold()].append(path)
        if loader:
            instance._member = loader
        instance.spans = lru_cache(maxsize=128)(instance._spans)
        return instance

    def lines(self, path):
        return self._member(path)[1]

    def source_status(self, path):
        return self._member(path)[0]

    def _member(self, path):
        if path in self._decoded_lines:
            return self._decoded_lines[path]
        row = self.paths[path]
        raw = self.files[path]
        if digest(raw) != row["sha256"]:
            raise ValueError("A source member does not match its inventory fingerprint.")
        body, encoding, _ = decode(path, raw, self.metadata.get(path.casefold(), {}))
        lines = tuple(body.splitlines())
        if has_rejected_controls(body):
            # Discovery already suppresses this input for unknown member types.
            status = "decode_failed" if row["kind"] == "Other" else "evidence_projection_rejected"
            if status == "decode_failed":
                lines = ()
        else:
            status = _decoded_status(row, encoding, lines)
        if len(lines) != row["line_count"]:
            raise ValueError("Decoded source line count does not match the inventory.")
        if status == "evidence_projection_rejected":
            lines = ()
        if len(self._decoded_lines) >= 16:
            self._decoded_lines.pop(next(iter(self._decoded_lines)))
        self._decoded_lines[path] = (status, lines)
        return self._decoded_lines[path]

    def _spans(self, path):
        status, lines = self._member(path)
        if status != "available":
            return ()
        redacted = tuple(redact_lines(lines, structural=self.paths[path]["kind"] in PROGRAMS))
        records = []
        source_id = digest(path.encode())[:32]

        def put(first, last, code, column=None):
            if column is None:
                text = "\n".join(redacted[first - 1:last])
            elif redacted[first - 1] != lines[first - 1]:
                text = redacted[first - 1] if column == 1 else "[data or secret redacted]"
            else:
                text = code
            record = {"id": f"S{source_id}-{len(records) + 1}", "category": "original source",
                      "path": path, "start": first, "end": last, "source": text,
                      "sha256": self.paths[path]["sha256"]}
            if column is not None:
                record.update(column=column, end_column=column + len(code) - 1)
            records.append(record)

        start, group, size = 1, [], 0
        for number, line in enumerate(lines, 1):
            width = len(line.encode()) + 1
            if group and (len(group) >= 12 or size + width > SPAN_BYTES):
                put(start, number - 1, "\n".join(group))
                group, size = [], 0
            if not group:
                start = number
            if width > SPAN_BYTES:
                for offset in range(0, len(line), 399):
                    put(number, number, line[offset:offset + 399], offset + 1)
            else:
                group.append(line)
                size += width
        if group:
            put(start, len(lines), "\n".join(group))
        return tuple(records)

    def resolve(self, key):
        match = EVIDENCE_ID.fullmatch(key)
        if match and match[1] in self.ids:
            records = self.spans(self.ids[match[1]])
            number = int(match[2])
            if 1 <= number <= len(records) and records[number - 1]["id"] == key:
                return records[number - 1]
        return None

    def read(self, member, line):
        if member in self.paths:
            paths = [member]
        else:
            paths = self.members.get(member.casefold(), [])
        if len(paths) != 1:
            return {"status": "ambiguous" if paths else "missing", "candidates": paths[:8]}
        path = paths[0]
        record = next((span for span in self.spans(path) if span["start"] <= line <= span["end"]), None)
        return record or {"status": "unavailable", "path": path}

    def index(self):
        return [path for path, row in self.paths.items() if row["line_count"]]


def _decoded_status(row, encoding, lines):
    if encoding.startswith("Unsupported CCSID "):
        return "unsupported_ccsid"
    if encoding in {"Decode failed", "Binary or unspecified encoding", "Invalid fixed record length"}:
        return "decode_failed"
    if row.get("bytes") == 0:
        return "empty"
    return "available" if any(line.strip() for line in lines) else "blank"


def has_rejected_controls(text):
    return any(ord(char) < 32 and char not in "\t\n\r\f" for char in text)
