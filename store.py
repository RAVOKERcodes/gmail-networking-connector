"""Local SQLite store. Everything extracted stays on this machine."""
import json
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts (
    email TEXT PRIMARY KEY,
    name TEXT, title TEXT, seniority INTEGER DEFAULT 0, company_domain TEXT,
    phones TEXT DEFAULT '[]', linkedin TEXT, signature TEXT, notes TEXT DEFAULT '',
    first_seen INTEGER, last_seen INTEGER,
    received_count INTEGER DEFAULT 0, you_emailed_count INTEGER DEFAULT 0,
    last_subject TEXT, last_thread_id TEXT
);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY, thread_id TEXT, date INTEGER, from_email TEXT,
    subject TEXT, sent_by_me INTEGER, score INTEGER, reasons TEXT, flagged INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS replied_threads (thread_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX IF NOT EXISTS idx_msg_score ON messages(score);
CREATE INDEX IF NOT EXISTS idx_msg_thread ON messages(thread_id);
CREATE INDEX IF NOT EXISTS idx_contact_sen ON contacts(seniority);
"""


class Store:
    def __init__(self, path: Path):
        # MCP runs tools in worker threads; WAL lets scan.py write while the connector reads.
        self.db = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    # ---- meta ---------------------------------------------------------
    def get_meta(self, key, default=None):
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))

    # ---- writes -------------------------------------------------------
    def known_ids(self, ids):
        if not ids:
            return set()
        q = ",".join("?" * len(ids))
        return {r[0] for r in self.db.execute(f"SELECT id FROM messages WHERE id IN ({q})", ids)}

    def save(self, a):
        """Persist one analyze() result."""
        self.db.execute(
            "INSERT OR IGNORE INTO messages (id, thread_id, date, from_email, subject, sent_by_me, score, reasons)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (a["id"], a["thread_id"], a["date"], a["from_email"], a["subject"],
             int(a["sent_by_me"]), a["score"], a["reasons"]),
        )
        if a["sent_by_me"]:
            self.db.execute("INSERT OR IGNORE INTO replied_threads VALUES (?)", (a["thread_id"],))
            for r in set(a["recipients"]):
                self.db.execute(
                    "INSERT INTO contacts (email, first_seen, last_seen, you_emailed_count) VALUES (?,?,?,1)"
                    " ON CONFLICT(email) DO UPDATE SET you_emailed_count = you_emailed_count + 1",
                    (r, a["date"], a["date"]),
                )
            return
        c = a["contact"]
        if not c:
            return
        row = self.db.execute("SELECT * FROM contacts WHERE email=?", (c["email"],)).fetchone()
        if row is None:
            self.db.execute(
                "INSERT INTO contacts (email, name, title, seniority, company_domain, phones, linkedin, signature,"
                " first_seen, last_seen, received_count, last_subject, last_thread_id)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,1,?,?)",
                (c["email"], c["name"], c["title"], c["seniority"], c["company_domain"],
                 json.dumps(c["phones"]), c["linkedin"], c["signature"],
                 a["date"], a["date"], a["subject"], a["thread_id"]),
            )
            return
        newer = a["date"] >= (row["last_seen"] or 0)
        phones = json.loads(row["phones"] or "[]")
        phones += [p for p in c["phones"] if p not in phones]
        # Prefer the title from the most recent email (people get promoted); otherwise keep what we had.
        take_title = c["title"] and (newer or not row["title"])
        self.db.execute(
            "UPDATE contacts SET name=COALESCE(NULLIF(?, ''), name),"
            " title=?, seniority=?, company_domain=COALESCE(NULLIF(?, ''), company_domain),"
            " phones=?, linkedin=COALESCE(NULLIF(?, ''), linkedin), signature=?,"
            " first_seen=MIN(COALESCE(first_seen, ?), ?), last_seen=MAX(COALESCE(last_seen, 0), ?),"
            " received_count=received_count+1, last_subject=?, last_thread_id=? WHERE email=?",
            (c["name"],
             c["title"] if take_title else row["title"],
             c["seniority"] if take_title else row["seniority"],
             c["company_domain"], json.dumps(phones[:5]), c["linkedin"],
             c["signature"] if take_title or not row["signature"] else row["signature"],
             a["date"], a["date"], a["date"],
             a["subject"] if newer else row["last_subject"],
             a["thread_id"] if newer else row["last_thread_id"],
             c["email"]),
        )

    def commit(self):
        self.db.commit()

    # ---- reads --------------------------------------------------------
    def contacts(self, min_seniority=3, text="", company="", limit=50, offset=0):
        sql = "SELECT * FROM contacts WHERE seniority >= ?"
        args = [min_seniority]
        if text:
            sql += " AND (name LIKE ? OR email LIKE ? OR title LIKE ? OR notes LIKE ?)"
            args += [f"%{text}%"] * 4
        if company:
            sql += " AND (company_domain LIKE ? OR signature LIKE ?)"
            args += [f"%{company}%"] * 2
        sql += " ORDER BY seniority DESC, (received_count + 2*you_emailed_count) DESC LIMIT ? OFFSET ?"
        args += [limit, offset]
        return [self._contact(r) for r in self.db.execute(sql, args)]

    def contact(self, email):
        r = self.db.execute("SELECT * FROM contacts WHERE email=?", (email.lower(),)).fetchone()
        return self._contact(r) if r else None

    def messages_from(self, email, limit=10):
        return [dict(r) for r in self.db.execute(
            "SELECT id, thread_id, date, subject, score FROM messages WHERE from_email=? ORDER BY date DESC LIMIT ?",
            (email.lower(), limit))]

    def important(self, min_score=5, limit=50, unflagged_only=True, since_days=0):
        sql = (
            "SELECT m.*, (m.thread_id IN (SELECT thread_id FROM replied_threads)) AS you_replied"
            " FROM messages m WHERE m.sent_by_me=0"
        )
        args = []
        if unflagged_only:
            sql += " AND m.flagged=0"
        if since_days:
            sql += " AND m.date >= ?"
            args.append(int(time.time()) - since_days * 86400)
        # A thread you replied to is worth +2.
        sql = f"SELECT * FROM ({sql}) WHERE score + 2*you_replied >= ? ORDER BY score + 2*you_replied DESC, date DESC LIMIT ?"
        args += [min_score, limit]
        return [dict(r) for r in self.db.execute(sql, args)]

    def mark_flagged(self, ids):
        self.db.executemany("UPDATE messages SET flagged=1 WHERE id=?", [(i,) for i in ids])
        self.db.commit()

    def set_contact_fields(self, email, **fields):
        allowed = {"name", "title", "seniority", "notes", "linkedin"}
        sets = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not sets:
            return False
        cur = self.db.execute(
            f"UPDATE contacts SET {', '.join(f'{k}=?' for k in sets)} WHERE email=?",
            [*sets.values(), email.lower()])
        self.db.commit()
        return cur.rowcount > 0

    def stats(self):
        one = lambda q: self.db.execute(q).fetchone()[0]
        return {
            "messages_scanned": one("SELECT COUNT(*) FROM messages"),
            "contacts_total": one("SELECT COUNT(*) FROM contacts"),
            "senior_contacts": one("SELECT COUNT(*) FROM contacts WHERE seniority >= 3"),
            "c_level_contacts": one("SELECT COUNT(*) FROM contacts WHERE seniority = 5"),
            "important_candidates": one("SELECT COUNT(*) FROM messages WHERE sent_by_me=0 AND score >= 5"),
            "flagged": one("SELECT COUNT(*) FROM messages WHERE flagged=1"),
            "last_scan": self.get_meta("last_scan_at", "never"),
        }

    @staticmethod
    def _contact(r):
        d = dict(r)
        d["phones"] = json.loads(d.get("phones") or "[]")
        if d.get("last_thread_id"):
            d["reference_link"] = f"https://mail.google.com/mail/u/0/#all/{d['last_thread_id']}"
        return d
