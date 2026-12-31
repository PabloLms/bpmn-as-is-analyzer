"""Reviewable, scoped knowledge. A transaction commits all approved fragments or none."""
import hashlib
import json
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

DATABASE = "index/context.sqlite"
IDENTIFIER = r"^[a-z0-9][a-z0-9._-]{0,119}$"


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def checksum(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def normalize_api(value):
    match = re.fullmatch(r"([a-zA-Z]+)\s+(/[^?#\s]*)", value.strip())
    if not match:
        raise ValueError("Expected METHOD /path without query or fragment")
    method, path = match.groups()
    return method.upper() + " " + (path.rstrip("/") or "/")


class Fragment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)
    id: str = Field(min_length=1, max_length=512)
    kind: str = Field(pattern=IDENTIFIER)
    title: str = Field(min_length=1)
    content: str = Field(min_length=1)
    service: str | None = Field(None, pattern=IDENTIFIER)
    api: str | None = None
    flow: str | None = Field(None, pattern=IDENTIFIER)
    owner: str | None = None
    aliases: tuple[str, ...] = ()
    references: tuple[str, ...] = Field(min_length=1)
    symbol: str | None = None
    artifact: str | None = None
    trace: str | None = None
    evidence_status: Literal["OBSERVED", "CODE_CONFIRMED", "USER_CONFIRMED", "INFERRED", "UNKNOWN"] = "UNKNOWN"

    @model_validator(mode="after")
    def validate_scope(self):
        if not (self.service or self.flow) or (self.api and not self.service):
            raise ValueError("Provide a service for each API and a scope for every fragment")
        if self.api and self.api != normalize_api(self.api):
            raise ValueError("API must be normalized")
        if not all(ref.strip() for ref in self.references):
            raise ValueError("Empty evidence reference")
        if self.kind == "service" and (self.flow or self.api or self.id != f"service:{self.service}"):
            raise ValueError("Invalid service profile")
        if self.kind == "api" and (self.flow or not self.api or self.id != f"api:{self.service}:{self.api}"):
            raise ValueError("Invalid API profile")
        if self.kind == "flow" and (self.service or not self.flow or self.id != f"flow:{self.flow}"):
            raise ValueError("Invalid flow profile")
        return self


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: Literal[1] = 1
    environment: str = Field(pattern=IDENTIFIER)
    base_revision: int = Field(ge=0)
    fragments: tuple[Fragment, ...] = ()
    remove: tuple[str, ...] = ()

    @model_validator(mode="after")
    def unique(self):
        ids = [f.id for f in self.fragments] + list(self.remove)
        if not ids or len(set(ids)) != len(ids):
            raise ValueError("Duplicate or conflicting ID")
        return self


SCHEMA = """
CREATE TABLE IF NOT EXISTS releases(
 environment TEXT, revision INTEGER, digest TEXT, reviewer TEXT, published TEXT,
 PRIMARY KEY(environment,revision));
CREATE TABLE IF NOT EXISTS approvals(
 digest TEXT PRIMARY KEY, reviewer TEXT NOT NULL, approved TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS fragments(
 environment TEXT, id TEXT, revision INTEGER, version INTEGER, kind TEXT,
 service TEXT, api TEXT, flow TEXT, body TEXT,
 PRIMARY KEY(environment,id,revision));
CREATE INDEX IF NOT EXISTS by_flow ON fragments(environment,flow,revision);
CREATE INDEX IF NOT EXISTS by_api ON fragments(environment,service,api,revision);
"""


@contextmanager
def connect(root, *, write=False):
    path = root / DATABASE
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Repository index escapes knowledge root")
    if not write and not path.is_file():
        yield None
        return
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    uri = path.resolve().as_uri() + ("?mode=rwc" if write else "?mode=ro")
    try:
        with closing(sqlite3.connect(uri, uri=True)) as db, db:
            db.row_factory = sqlite3.Row
            if write:
                db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
    except sqlite3.Error as exc:
        raise ValueError(f"Knowledge repository: {exc}") from exc


def head(db, environment):
    if db is None:
        return 0
    return db.execute("SELECT coalesce(max(revision),0) FROM releases WHERE environment=?", (environment,)).fetchone()[0]


def stage(root: Path, path: Path, environment, fragments, *, remove=()):
    if path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Keep staging outside the published repository")
    with connect(root) as db:
        candidate = Proposal(environment=environment, base_revision=head(db, environment),
                             fragments=fragments, remove=remove)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        stream.write(candidate.model_dump_json(indent=2) + "\n")
    return candidate


def changes(db, proposal):
    if head(db, proposal.environment) != proposal.base_revision:
        raise ValueError("Stale proposal. Stage against the current revision")
    old = {}
    if db is not None:
        for row in db.execute("""SELECT id,version,body FROM fragments WHERE environment=?
                                 AND (id,revision) IN (SELECT id,max(revision) FROM fragments
                                 WHERE environment=? GROUP BY id)""", (proposal.environment, proposal.environment)):
            old[row["id"]] = row
    live = {key for key, row in old.items() if row["body"] is not None}
    if not set(proposal.remove) <= live:
        raise ValueError("Unknown removal")
    patch = {item.id: item for item in proposal.fragments}
    patch.update(dict.fromkeys(proposal.remove))
    # Membership and ownership are versioned with the fragment, including removals.
    available = (live | set(patch)) - set(proposal.remove)
    names = {}
    for key in sorted(available):
        item = patch.get(key) or Fragment.model_validate_json(old[key]["body"])
        if item.kind in ("service", "flow"):
            for term in (item.service or item.flow, *item.aliases):
                if not re.fullmatch(IDENTIFIER, term):
                    raise ValueError("Invalid profile alias")
                if names.setdefault((item.kind, term), key) != key:
                    raise ValueError("Ambiguous profile alias")
        required = set()
        if item.service:
            required.add(f"service:{item.service}")
        if item.flow:
            required.add(f"flow:{item.flow}")
        if item.api:
            required.add(f"api:{item.service}:{item.api}")
        missing = required - available
        if missing:
            raise ValueError(f"Missing profiles for {key}: {sorted(missing)}")
    result = []
    for key, item in sorted(patch.items()):
        prior = old.get(key)
        body = canonical(item.model_dump()) if item else None
        if prior and prior["body"] == body:
            continue
        if prior and prior["body"] and item:
            original = Fragment.model_validate_json(prior["body"])
            if (original.kind, original.service, original.api, original.flow) != (item.kind, item.service, item.api, item.flow):
                raise ValueError("Changing scope requires a new ID")
        result.append((key, prior["version"] + 1 if prior else 1, body))
    if not result:
        raise ValueError("No changes to publish")
    return result


def read_candidate(root, path):
    if path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Proposals belong outside the published repository")
    return Proposal.model_validate_json(path.read_bytes())


def review(root, path):
    candidate = read_candidate(root, path)
    with connect(root) as db:
        delta = changes(db, candidate)
        previous = {}
        if db:
            for key, _, _ in delta:
                row = db.execute("""SELECT body FROM fragments WHERE environment=? AND id=?
                                    ORDER BY revision DESC LIMIT 1""", (candidate.environment, key)).fetchone()
                if row and row["body"]:
                    previous[key] = json.loads(row["body"])
    return {"digest": checksum(candidate.model_dump()), "candidate": candidate.model_dump(mode="json"),
            "previous": previous,
            "versions": {key: version for key, version, _ in delta}}


def approve(root, path, digest, reviewer):
    if not reviewer.strip():
        raise ValueError("Explicit reviewer required")
    candidate = read_candidate(root, path)
    if checksum(candidate.model_dump()) != digest:
        raise ValueError("Reviewed content has changed")
    with connect(root, write=True) as db:
        changes(db, candidate)
        db.execute("INSERT INTO approvals VALUES (?,?,?)", (digest, reviewer.strip(), datetime.now(timezone.utc).isoformat()))


def publish(root, path):
    candidate = read_candidate(root, path)
    digest = checksum(candidate.model_dump())
    with connect(root, write=True) as db:
        approval = db.execute("SELECT reviewer FROM approvals WHERE digest=?", (digest,)).fetchone()
        if not approval:
            raise ValueError("Approval required for this exact proposal")
        delta = changes(db, candidate)
        revision = candidate.base_revision + 1
        for key, version, body in delta:
            fields = json.loads(body) if body else {}
            db.execute("INSERT INTO fragments VALUES (?,?,?,?,?,?,?,?,?)",
                       (candidate.environment, key, revision, version, fields.get("kind"),
                        fields.get("service"), fields.get("api"), fields.get("flow"), body))
        db.execute("INSERT INTO releases VALUES (?,?,?,?,?)",
                   (candidate.environment, revision, digest, approval["reviewer"], datetime.now(timezone.utc).isoformat()))
    return {"environment": candidate.environment, "revision": revision, "digest": digest,
            "versions": {key: version for key, version, _ in delta}}


def resolve(root, *, environment="local", service=None, api=None, flow=None, revision=None,
            symbol=None, artifact=None, trace=None, fragment_id=None, kinds=(),
            limit=50, max_chars=20000, offset=0, relations=("owner", "endpoint")):
    """Select metadata first. Only read bodies in the selected scope at the pinned revision."""
    for name in (service, flow, environment):
        if name is not None and not re.fullmatch(IDENTIFIER, name):
            raise ValueError("Invalid scope identifier")
    if not any((service, flow, symbol, artifact, trace, fragment_id)) or (api and not service):
        raise ValueError("A target is required. Specify the owning service for an API")
    if set(relations) - {"owner", "endpoint"}:
        raise ValueError("Unknown relation type")
    if min(limit, max_chars) <= 0 or offset < 0:
        raise ValueError("Invalid pagination")
    if api:
        api = normalize_api(api)
    with connect(root) as db:
        latest = head(db, environment)
        revision = latest if revision is None else revision
        if not 0 <= revision <= latest:
            raise ValueError("Unknown revision")
        rows = {}
        if revision:
            # Resolve an exact, unambiguous profile alias within the selected environment.
            for kind, term in (("service", service), ("flow", flow)):
                if not term:
                    continue
                matches = db.execute(f"""SELECT f.{kind} FROM fragments f
                    WHERE environment=? AND kind=? AND revision<=? AND body IS NOT NULL
                    AND NOT EXISTS (SELECT 1 FROM fragments n WHERE n.environment=f.environment
                        AND n.id=f.id AND n.revision>f.revision AND n.revision<=?)
                    AND (f.{kind}=? OR EXISTS (SELECT 1 FROM json_each(f.body,'$.aliases') WHERE value=?))""",
                    (environment, kind, revision, revision, term, term)).fetchall()
                if len(matches) > 1:
                    raise ValueError("Ambiguous profile alias")
                if matches and kind == "service":
                    service = matches[0][0]
                elif matches:
                    flow = matches[0][0]
            sql = """SELECT f.* FROM fragments f WHERE environment=? AND revision<=?
                     AND NOT EXISTS (SELECT 1 FROM fragments n WHERE n.environment=f.environment
                         AND n.id=f.id AND n.revision>f.revision AND n.revision<=?)
                     AND body IS NOT NULL"""
            params = [environment, revision, revision]
            for key, value in (("flow", flow), ("service", service), ("api", api), ("id", fragment_id)):
                if value:
                    sql += f" AND f.{key}=?"
                    params.append(value)
            if not flow and (service or api) and not fragment_id:
                sql += " AND f.flow IS NULL"
            if service and not flow and not api and not fragment_id:
                sql += " AND f.api IS NULL"
            for key, value in (("symbol", symbol), ("artifact", artifact), ("trace", trace)):
                if value:
                    sql += f" AND json_extract(body,'$.{key}')=?"
                    params.append(value)
            for row in db.execute(sql, params):
                rows[row["id"]] = (0, row)
            # Follow only direct ownership and endpoint references. Never reverse-expand
            # a service into its other APIs or their flows.
            profiles = set()
            for _, row in rows.values():
                if row["service"] and "owner" in relations:
                    profiles.add(f"service:{row['service']}")
                if row["api"] and "endpoint" in relations:
                    profiles.add(f"api:{row['service']}:{row['api']}")
            for key in sorted(profiles - rows.keys()):
                profile = db.execute("""SELECT * FROM fragments WHERE environment=? AND id=? AND revision<=?
                                        ORDER BY revision DESC LIMIT 1""", (environment, key, revision)).fetchone()
                if profile and profile["body"]:
                    rows[key] = (1, profile)
    ranked = sorted(((rank, row) for rank, row in rows.values() if not kinds or row["kind"] in kinds),
                    key=lambda pair: (pair[0], pair[1]["kind"] not in ("service", "api", "flow"), pair[1]["id"]))
    if offset > len(ranked):
        raise ValueError("Offset beyond selection")
    docs = []
    used = 0
    for rank, row in ranked[offset:offset + limit]:
        fragment = json.loads(row["body"])
        document = dict(fragment, entity_id=row["id"], rank=rank, version=row["version"], revision=row["revision"])
        size = len(canonical(document))
        if used + size > max_chars:
            if not docs:
                raise ValueError(f"Increase max_chars to at least {size} for {row['id']}")
            break
        docs.append(document)
        used += size
    end = offset + len(docs)
    return {"environment": environment, "revision": revision, "documents": docs, "total": len(ranked),
            "entity_ids": [d["id"] for d in docs], "consulted_documents": [d["id"] for d in docs],
            "characters": used, "bytes": sum(len(canonical(d).encode()) for d in docs),
            "truncated": end < len(ranked), "omitted": len(ranked) - end,
            "offset": offset, "next_offset": end if end < len(ranked) else None}
