"""A local tool-use policy and durable journal for synthetic support tickets."""

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3


APPROVAL_TTL = 300
ATTEMPT_LIMIT = 2
FIXTURE_ACTOR = "fixture-supervisor"


def canonical(data) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(data) -> str:
    return sha256(canonical(data).encode()).hexdigest()


def identifier(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", value):
        raise ValueError("invalid tool identifier")
    return value


@dataclass(frozen=True)
class ResolveIntent:
    ticket_id: str
    note: str

    @classmethod
    def from_model(cls, obj: dict):
        if not isinstance(obj, dict) or set(obj) != {"tool", "ticket_id", "note"}:
            raise ValueError("expected a resolve_ticket tool request")
        if obj["tool"] != "resolve_ticket":
            raise ValueError("unknown or forbidden tool")
        note = obj["note"]
        if not isinstance(note, str) or not 1 <= len(note.strip()) <= 200:
            raise ValueError("note must contain 1–200 characters")
        return cls(identifier(obj["ticket_id"]), note.strip())


@dataclass(frozen=True)
class Ticket:
    ticket_id: str
    subject: str
    status: str
    revision: int


@dataclass(frozen=True)
class Prepared:
    operation_id: str
    ticket_id: str
    expected_revision: int
    note: str
    tool: str = "resolve_ticket"

    @property
    def sha256(self):
        return digest(asdict(self))


class Agent:
    """Each call opens a fresh connection: the database is the source of truth."""

    def __init__(self, db: Path, *, injected_failures: int = 0):
        if type(injected_failures) is not int or not 0 <= injected_failures <= ATTEMPT_LIMIT:
            raise ValueError("injected failures must fit the demo budget")
        self.db = db
        self.injected_failures = injected_failures
        with self._tx() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS tickets(
                    ticket_id TEXT PRIMARY KEY, subject TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('open','resolved')),
                    revision INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS operations(
                    operation_id TEXT PRIMARY KEY, payload TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    approved_by TEXT, expires_at INTEGER, attempts INTEGER NOT NULL DEFAULT 0,
                    result TEXT
                );
                CREATE TABLE IF NOT EXISTS effects(
                    operation_id TEXT PRIMARY KEY, ticket_id TEXT NOT NULL, note TEXT NOT NULL,
                    FOREIGN KEY(operation_id) REFERENCES operations(operation_id),
                    FOREIGN KEY(ticket_id) REFERENCES tickets(ticket_id)
                );
                CREATE TABLE IF NOT EXISTS journal(
                    sequence INTEGER PRIMARY KEY, event TEXT NOT NULL,
                    operation_id TEXT, info TEXT NOT NULL
                );
            """)

    @contextmanager
    def _tx(self):
        conn = sqlite3.connect(self.db, timeout=5, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _log(conn, event, operation_id=None, **info):
        conn.execute("INSERT INTO journal(event,operation_id,info) VALUES(?,?,?)",
                     (event, operation_id, canonical(info)))

    def seed_ticket(self, ticket_id, subject):
        """Trusted demo setup, never exposed to the model planner."""
        identifier(ticket_id)
        with self._tx() as conn:
            conn.execute("INSERT INTO tickets VALUES(?,?,'open',1)", (ticket_id, subject))

    @staticmethod
    def _ticket(conn, ticket_id):
        row = conn.execute("SELECT * FROM tickets WHERE ticket_id=?", (ticket_id,)).fetchone()
        return Ticket(**dict(row)) if row else None

    @staticmethod
    def _operation(conn, operation_id):
        return conn.execute("SELECT * FROM operations WHERE operation_id=?", (operation_id,)).fetchone()

    def _deny(self, conn, operation_id, reason):
        self._log(conn, "refused", operation_id, reason=reason)
        return {"status": "refused", "reason": reason}

    def read_ticket(self, ticket_id):
        with self._tx() as conn:
            ticket = self._ticket(conn, identifier(ticket_id))
            self._log(conn, "ticket_read", ticket_id=ticket_id, found=ticket is not None)
            return asdict(ticket) if ticket else None

    def prepare(self, operation_id, planner_output):
        identifier(operation_id)
        with self._tx() as conn:
            try:
                intent = ResolveIntent.from_model(planner_output)
            except ValueError:
                return self._deny(conn, operation_id, "invalid_tool_request")
            previous = self._operation(conn, operation_id)
            if previous:
                payload = json.loads(previous["payload"])
                if payload["ticket_id"] != intent.ticket_id or payload["note"] != intent.note:
                    return self._deny(conn, operation_id, "operation_id_already_bound")
                return {"status": "prepared", "fingerprint": previous["fingerprint"], "payload": payload}
            ticket = self._ticket(conn, intent.ticket_id)
            if not ticket or ticket.status != "open":
                return self._deny(conn, operation_id, "ticket_not_open")
            command = Prepared(operation_id, intent.ticket_id, ticket.revision, intent.note)
            payload, fingerprint = asdict(command), command.sha256
            conn.execute("INSERT INTO operations(operation_id,payload,fingerprint) VALUES(?,?,?)",
                         (operation_id, canonical(payload), fingerprint))
            self._log(conn, "prepared", operation_id, **payload_without_id(payload), fingerprint=fingerprint)
            return {"status": "prepared", "fingerprint": fingerprint, "payload": payload}

    def approve(self, operation_id, fingerprint, *, actor, now):
        """Trusted fixture supervisor entry point; not a method the planner can choose."""
        identifier(operation_id)
        with self._tx() as conn:
            op = self._operation(conn, operation_id)
            if actor != FIXTURE_ACTOR:
                return self._deny(conn, operation_id, "untrusted_approver")
            if not op or fingerprint != op["fingerprint"]:
                return self._deny(conn, operation_id, "fingerprint_mismatch")
            if op["approved_by"] is None:
                conn.execute("UPDATE operations SET approved_by=?, expires_at=? WHERE operation_id=?",
                             (actor, now + APPROVAL_TTL, operation_id))
                self._log(conn, "approved", operation_id, actor=actor, expires_at=now + APPROVAL_TTL,
                          fingerprint=fingerprint)
            else:
                self._log(conn, "existing_approval", operation_id, expires_at=op["expires_at"])
            return {"status": "approved"}

    def execute(self, operation_id, fingerprint, *, now):
        identifier(operation_id)
        with self._tx() as conn:
            op = self._operation(conn, operation_id)
            if not op or fingerprint != op["fingerprint"]:
                return self._deny(conn, operation_id, "fingerprint_mismatch")
            if op["result"] is not None:
                # An acknowledgment may have been lost. Return the stored result, not a new effect.
                self._log(conn, "replayed", operation_id, source="durable_result")
                return {"status": "replayed", "effect": json.loads(op["result"])}
            if not op["approved_by"]:
                return self._deny(conn, operation_id, "approval_required")
            if now >= op["expires_at"]:
                return self._deny(conn, operation_id, "approval_expired")
            if op["attempts"] >= ATTEMPT_LIMIT:
                return self._deny(conn, operation_id, "attempt_budget_exhausted")
            payload = json.loads(op["payload"])
            ticket = self._ticket(conn, payload["ticket_id"])
            if not ticket or ticket.status != "open" or ticket.revision != payload["expected_revision"]:
                return self._deny(conn, operation_id, "stale_ticket")
            number = op["attempts"] + 1
            conn.execute("UPDATE operations SET attempts=? WHERE operation_id=?", (number, operation_id))
            self._log(conn, "attempt", operation_id, number=number, budget=ATTEMPT_LIMIT)
            conn.execute("SAVEPOINT effect")
            conn.execute("UPDATE tickets SET status='resolved', revision=revision+1 WHERE ticket_id=?",
                         (ticket.ticket_id,))
            conn.execute("INSERT INTO effects VALUES(?,?,?)", (operation_id, ticket.ticket_id, payload["note"]))
            if number <= self.injected_failures:
                # Fault occurs after tentative writes. Roll back both, but keep the attempt and reason.
                conn.execute("ROLLBACK TO effect")
                conn.execute("RELEASE effect")
                self._log(conn, "transient_failure", operation_id, writes_rolled_back=True,
                          attempts_remaining=ATTEMPT_LIMIT - number)
                return {"status": "retryable", "attempts_remaining": ATTEMPT_LIMIT - number}
            result = {"ticket_id": ticket.ticket_id, "status": "resolved", "revision": ticket.revision + 1}
            conn.execute("UPDATE operations SET result=? WHERE operation_id=?",
                         (canonical(result), operation_id))
            self._log(conn, "effect_committed", operation_id, **result)
            conn.execute("RELEASE effect")
            return {"status": "committed", "effect": result}

    def snapshot(self):
        with self._tx() as conn:
            return {
                "tickets": [dict(row) for row in conn.execute("SELECT * FROM tickets ORDER BY ticket_id")],
                "effects": [dict(row) for row in conn.execute("SELECT * FROM effects ORDER BY operation_id")],
                "journal": [
                    {"sequence": row["sequence"], "event": row["event"], "operation_id": row["operation_id"],
                     "detail": json.loads(row["info"])}
                    for row in conn.execute("SELECT * FROM journal ORDER BY sequence")
                ],
            }


def payload_without_id(payload):
    return {key: value for key, value in payload.items() if key != "operation_id"}
