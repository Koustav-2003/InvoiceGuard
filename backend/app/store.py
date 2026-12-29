"""SQLite queue, immutable source documents, audit history and transactional ERP simulation."""
import hashlib
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .config import ALLOWED, MAX_FILE_BYTES, Settings
from .models import InvoiceFields, ReviewRequest, invoice_key, key
from .rules import decide

PO_ROWS = [
    ("PO-1001", "Northstar Office Supplies", "INR", 100_000_00, 25_000_00),
    ("PO-1002", "Vertex IT Services", "INR", 150_000_00, 25_000_00),
    ("PO-1003", "Apex Logistics", "INR", 20_000_00, 10_000_00),
    ("PO-1004", "BluePeak Cloud", "USD", 3_000_00, 500_00),
]
STATUSES = ("QUEUED", "PROCESSING", "RETRY", "REVIEW", "POSTED", "REJECTED")


class Conflict(Exception):
    pass


class Missing(Exception):
    pass


def now():
    return time.time()


def audit(db, event, message, invoice_id=None, actor="worker", detail=None):
    db.execute("INSERT INTO audit(invoice_id, event, actor, message, details, created_at) VALUES(?,?,?,?,?,?)",
               (invoice_id, event, actor, message[:1200], json.dumps(detail or {}, ensure_ascii=False), now()))


class Store:
    def __init__(self, settings: Settings):
        self.settings = settings

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.settings.db, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        db.execute("PRAGMA foreign_keys=ON")
        try:
            if write:
                # Serialize budget checks and postings across API and worker processes.
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()
        except BaseException:
            if write:
                db.rollback()
            raise
        finally:
            db.close()

    def initialize(self):
        self.settings.data_dir.mkdir(parents=True, exist_ok=True)
        self.settings.inbox.mkdir(exist_ok=True)
        self.settings.archive.mkdir(exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS purchase_orders(
                    po_number TEXT PRIMARY KEY, vendor TEXT NOT NULL, currency TEXT NOT NULL,
                    budget_minor INTEGER NOT NULL CHECK(budget_minor > 0),
                    auto_limit_minor INTEGER NOT NULL CHECK(auto_limit_minor >= 0));
                CREATE TABLE IF NOT EXISTS invoices(
                    id INTEGER PRIMARY KEY, filename TEXT NOT NULL, source BLOB NOT NULL,
                    sha256 TEXT NOT NULL UNIQUE, origin TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('QUEUED','PROCESSING','RETRY','REVIEW','POSTED','REJECTED')),
                    attempts INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0,
                    claim_token TEXT, lease_until REAL, fields TEXT NOT NULL DEFAULT '{}',
                    method TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
                    extraction_issue TEXT NOT NULL DEFAULT '',
                    hard TEXT NOT NULL DEFAULT '[]', review TEXT NOT NULL DEFAULT '[]',
                    vendor_key TEXT, invoice_key TEXT, error TEXT NOT NULL DEFAULT '',
                    reviewer TEXT, review_note TEXT, verified INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS queue_idx ON invoices(status, next_attempt, id);
                CREATE INDEX IF NOT EXISTS invoice_identity ON invoices(vendor_key, invoice_key);
                CREATE TABLE IF NOT EXISTS ledger(
                    id INTEGER PRIMARY KEY, invoice_id INTEGER NOT NULL UNIQUE REFERENCES invoices(id),
                    po_number TEXT NOT NULL REFERENCES purchase_orders(po_number),
                    vendor TEXT NOT NULL, vendor_key TEXT NOT NULL,
                    invoice_number TEXT NOT NULL, invoice_key TEXT NOT NULL,
                    amount_minor INTEGER NOT NULL CHECK(amount_minor > 0), currency TEXT NOT NULL,
                    posted_by TEXT NOT NULL, posted_at REAL NOT NULL,
                    UNIQUE(vendor_key, invoice_key));
                CREATE TABLE IF NOT EXISTS audit(
                    id INTEGER PRIMARY KEY, invoice_id INTEGER REFERENCES invoices(id),
                    event TEXT NOT NULL, actor TEXT NOT NULL, message TEXT NOT NULL,
                    details TEXT NOT NULL, created_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS worker(
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    heartbeat REAL, last_scan REAL, phase TEXT NOT NULL, message TEXT NOT NULL,
                    worker_id TEXT);
            """)
        with self.connect(write=True) as db:
            db.executemany("INSERT OR IGNORE INTO purchase_orders VALUES(?,?,?,?,?)", PO_ROWS)
            db.execute("INSERT OR IGNORE INTO worker(singleton,phase,message) VALUES(1,'offline','Worker has not started.')")

    def ingest(self, name, data, origin):
        # Windows path separators are also sanitized when the API is running on Linux.
        name = Path(name.replace("\\", "/")).name
        if Path(name).suffix.lower() not in ALLOWED or not 0 < len(data) <= MAX_FILE_BYTES:
            raise ValueError("Provide a non-empty PDF, TXT or JSON file up to 10 MB.")
        digest = hashlib.sha256(data).hexdigest()
        with self.connect(write=True) as db:
            prior = db.execute("SELECT id,status FROM invoices WHERE sha256=?", (digest,)).fetchone()
            if prior:
                audit(db, "DUPLICATE_FILE", f"Identical content received again as {name}.", prior["id"], origin)
                return {"id": prior["id"], "status": prior["status"], "duplicate_file": True}
            stamp = now()
            cur = db.execute("""INSERT INTO invoices(filename,source,sha256,origin,status,created_at,updated_at)
                               VALUES(?,?,?,?,'QUEUED',?,?)""", (name[:240], data, digest, origin, stamp, stamp))
            audit(db, "INGESTED", f"Source stored from {origin}.", cur.lastrowid, origin, {"sha256": digest})
            return {"id": cur.lastrowid, "status": "QUEUED", "duplicate_file": False}

    def recover_and_claim(self):
        stamp = now()
        with self.connect(write=True) as db:
            expired = db.execute("SELECT id,attempts FROM invoices WHERE status='PROCESSING' AND lease_until<=?", (stamp,)).fetchall()
            for row in expired:
                terminal = row["attempts"] >= self.settings.max_attempts
                status = "REVIEW" if terminal else "RETRY"
                db.execute("""UPDATE invoices SET status=?, claim_token=NULL,lease_until=NULL,next_attempt=?,
                           error=?,hard=?,updated_at=? WHERE id=?""",
                           (status, stamp, "Worker interrupted; claim lease expired.",
                            '["ATTEMPTS_EXHAUSTED"]' if terminal else '[]', stamp, row["id"]))
                audit(db, "RECOVERED", f"Expired claim moved to {status}.", row["id"])
            row = db.execute("""SELECT id FROM invoices WHERE status IN ('QUEUED','RETRY') AND next_attempt<=?
                              ORDER BY id LIMIT 1""", (stamp,)).fetchone()
            if not row:
                return None
            token = uuid.uuid4().hex
            db.execute("""UPDATE invoices SET status='PROCESSING', attempts=attempts+1,claim_token=?,
                          lease_until=?,updated_at=? WHERE id=?""", (token, stamp + self.settings.lease, stamp, row["id"]))
            claimed = dict(db.execute("SELECT * FROM invoices WHERE id=?", (row["id"],)).fetchone())
            audit(db, "CLAIMED", f"Processing attempt {claimed['attempts']}.", row["id"])
            return claimed

    @staticmethod
    def _claim(db, id_, token):
        row = db.execute("SELECT * FROM invoices WHERE id=?", (id_,)).fetchone()
        if not row or row["status"] != "PROCESSING" or row["claim_token"] != token or row["lease_until"] <= now():
            raise Conflict("Processing claim expired or changed.")
        return row

    def fail(self, id_, token, error):
        with self.connect(write=True) as db:
            row = self._claim(db, id_, token)
            exhausted = row["attempts"] >= self.settings.max_attempts
            status = "REVIEW" if exhausted else "RETRY"
            delay = self.settings.retry_base * 2 ** (row["attempts"] - 1)
            db.execute("""UPDATE invoices SET status=?, next_attempt=?, claim_token=NULL,lease_until=NULL,
                       error=?,hard=?,updated_at=? WHERE id=?""",
                       (status, now() + delay if not exhausted else 0, error[:1000],
                        '["ATTEMPTS_EXHAUSTED"]' if exhausted else '[]', now(), id_))
            audit(db, "RETRIES_EXHAUSTED" if exhausted else "RETRY_SCHEDULED", error, id_,
                  detail={"attempt": row["attempts"], "delay_seconds": 0 if exhausted else delay})

    @staticmethod
    def _identity(fields):
        vendor, number = fields.get("vendor"), fields.get("invoice_number")
        if isinstance(vendor, str) and isinstance(number, str) and vendor.strip() and number.strip():
            return key(vendor), invoice_key(number)
        return None, None

    def _decision(self, db, id_, fields, method, issue):
        po_value = fields.get("po_number")
        row = db.execute("SELECT * FROM purchase_orders WHERE po_number=?",
                         (po_value.strip() if isinstance(po_value,str) else "",)).fetchone()
        po = dict(row) if row else None
        spent = db.execute("SELECT COALESCE(SUM(amount_minor),0) FROM ledger WHERE po_number=?",
                           (po["po_number"],)).fetchone()[0] if po else 0
        vendor, number = self._identity(fields)
        # Posted entries always block. Earlier unresolved, valid-looking records
        # also block a later record until the earlier one is rejected or posted.
        duplicate = bool(db.execute("SELECT 1 FROM ledger WHERE vendor_key=? AND invoice_key=?",
                                    (vendor, number)).fetchone())
        duplicate = duplicate or bool(db.execute("""SELECT 1 FROM invoices
                WHERE vendor_key=? AND invoice_key=? AND id<? AND status='REVIEW'
                AND hard='[]' LIMIT 1""", (vendor, number, id_)).fetchone())
        return decide(fields, method, issue, po, spent, duplicate)

    def assess(self, id_, extraction):
        with self.connect() as db:
            return self._decision(db, id_, extraction.fields, extraction.method, extraction.issue)

    def _post(self, db, id_, fields, actor):
        inv = InvoiceFields.model_validate(fields)
        vendor, number = self._identity(fields)
        db.execute("""INSERT INTO ledger(invoice_id,po_number,vendor,vendor_key,invoice_number,invoice_key,
                     amount_minor,currency,posted_by,posted_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                   (id_, inv.po_number, inv.vendor, vendor, inv.invoice_number, number,
                    inv.cents, inv.currency, actor, now()))
        db.execute("UPDATE invoices SET status='POSTED',updated_at=?,hard='[]' WHERE id=?", (now(), id_))
        audit(db, "LEDGER_POSTED", "Posted to simulated ERP ledger.", id_, actor,
              {"po": inv.po_number, "amount_minor": inv.cents, "currency": inv.currency})

    def finalize(self, id_, token, extraction, route):
        with self.connect(write=True) as db:
            self._claim(db, id_, token)
            fresh = self._decision(db, id_, extraction.fields, extraction.method, extraction.issue)
            vendor, number = self._identity(extraction.fields)
            db.execute("""UPDATE invoices SET fields=?,method=?,model=?,extraction_issue=?,hard=?,review=?,
                         vendor_key=?,invoice_key=?,status='REVIEW',claim_token=NULL,lease_until=NULL,
                         error=?,updated_at=? WHERE id=?""",
                       (json.dumps(extraction.fields, ensure_ascii=False), extraction.method, extraction.model,
                        extraction.issue, json.dumps(fresh.hard), json.dumps(fresh.review),
                        vendor, number, extraction.issue, now(), id_))
            audit(db, "EXTRACTED", f"Extraction method: {extraction.method}.", id_,
                  detail={"fields": extraction.fields, "model": extraction.model, "issue": extraction.issue})
            if route == "post" and fresh.auto_post:
                self._post(db, id_, extraction.fields, "agent")
                return "POSTED"
            audit(db, "REVIEW_REQUIRED", "Invoice held for human review.", id_,
                  detail={"hard": fresh.hard, "review": fresh.review})
            return "REVIEW"

    def review_action(self, id_, request: ReviewRequest, action):
        blocked = None
        with self.connect(write=True) as db:
            row = db.execute("SELECT * FROM invoices WHERE id=?", (id_,)).fetchone()
            if not row:
                raise Missing("Invoice not found.")
            if row["status"] != "REVIEW":
                raise Conflict(f"Invoice is already {row['status']}.")
            if action == "reject":
                db.execute("""UPDATE invoices SET status='REJECTED',reviewer=?,review_note=?,updated_at=? WHERE id=?""",
                           (request.reviewer, request.note, now(), id_))
                audit(db, "REJECTED", request.note, id_, request.reviewer)
                return "REJECTED"
            fields = json.loads(row["fields"])
            fresh = self._decision(db, id_, fields, row["method"], row["extraction_issue"])
            if row["method"] == "gemini" and not request.verified:
                blocked = "Gemini fields must be verified against the source document."
            if row["attempts"] >= self.settings.max_attempts and not row["method"]:
                fresh.hard.append("ATTEMPTS_EXHAUSTED")
            if fresh.hard:
                blocked = "Hard validation failed: " + ", ".join(fresh.hard)
            db.execute("UPDATE invoices SET hard=?,review=?,updated_at=? WHERE id=?",
                       (json.dumps(fresh.hard), json.dumps(fresh.review), now(), id_))
            if blocked:
                audit(db, "APPROVAL_BLOCKED", blocked, id_, request.reviewer)
            else:
                db.execute("UPDATE invoices SET reviewer=?,review_note=?,verified=? WHERE id=?",
                           (request.reviewer, request.note, int(request.verified), id_))
                audit(db, "APPROVED", request.note, id_, request.reviewer, {"source_verified": request.verified})
                self._post(db, id_, fields, "human:" + request.reviewer)
        if blocked:
            raise Conflict(blocked)
        return "POSTED"

    def worker_status(self, worker_id, phase=None, message=None, scanned=False):
        with self.connect(write=True) as db:
            db.execute("""UPDATE worker SET heartbeat=?,worker_id=?,phase=COALESCE(?,phase),
                       message=COALESCE(?,message),last_scan=CASE WHEN ? THEN ? ELSE last_scan END
                       WHERE singleton=1""", (now(), worker_id, phase, message, scanned, now()))

    def log_error(self, message, detail=None):
        with self.connect(write=True) as db:
            audit(db, "WORKER_ERROR", message, detail=detail)

    @staticmethod
    def _public(row):
        item = dict(row)
        for field in ("source", "claim_token", "lease_until"):
            item.pop(field, None)
        for field in ("fields", "hard", "review"):
            item[field] = json.loads(item[field])
        return item

    def invoices(self):
        with self.connect() as db:
            return [self._public(r) for r in db.execute("""SELECT id,filename,sha256,origin,status,attempts,next_attempt,
                fields,method,model,extraction_issue,hard,review,error,reviewer,review_note,verified,created_at,updated_at
                FROM invoices ORDER BY id DESC""")]

    def source(self, id_):
        with self.connect() as db:
            row = db.execute("SELECT filename,source FROM invoices WHERE id=?", (id_,)).fetchone()
            if not row:
                raise Missing("Invoice not found.")
            return row["filename"], row["source"]

    def orders(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute("""SELECT p.*,COALESCE(SUM(l.amount_minor),0) AS spent_minor,
                p.budget_minor-COALESCE(SUM(l.amount_minor),0) AS remaining_minor
                FROM purchase_orders p LEFT JOIN ledger l ON p.po_number=l.po_number GROUP BY p.po_number ORDER BY p.po_number""")]

    def ledger(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM ledger ORDER BY id DESC")]

    def history(self, limit=500, id_=None):
        with self.connect() as db:
            if id_ is not None:
                rows = db.execute("SELECT * FROM audit WHERE invoice_id=? ORDER BY id DESC LIMIT ?", (id_, limit))
            else:
                rows = db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))
            return [{**dict(r), "details": json.loads(r["details"])} for r in rows]

    def status(self):
        with self.connect() as db:
            row = dict(db.execute("SELECT * FROM worker WHERE singleton=1").fetchone())
            row["online"] = row["phase"] != "stopped" and bool(row["heartbeat"] and now() - row["heartbeat"] < 20)
            row["scan_interval"] = self.settings.interval
            row["gemini_configured"] = bool(self.settings.gemini_key)
            row["gemini_model"] = self.settings.gemini_model
            return row
