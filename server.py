"""MCP connector: lets Claude query your extracted network and flag important Gmail messages.

Heavy lifting (scanning millions of messages) happens in scan.py; these tools read the local
database, so Claude only sees the rows it asks for.
"""
import logging
import sys
from datetime import datetime
from pathlib import Path

try:
    from mcp.server import MCPServer  # mcp >= 2
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

import gmail  # noqa: E402
from scan import DEFAULT_QUERY, export_csv  # noqa: E402
from store import Store  # noqa: E402

logging.basicConfig(level=logging.INFO, stream=sys.stderr)
mcp = MCPServer("gmail-networking")
store = Store(BASE / "networking.db")
_svc = None


def svc():
    global _svc
    if _svc is None:
        _svc = gmail.get_service(BASE)
    return _svc


def _day(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d") if ts else ""


@mcp.tool()
def scan_status() -> dict:
    """How much of the mailbox has been scanned and how many senior contacts / important emails were found."""
    return store.stats()


@mcp.tool()
def scan_recent(query: str = "newer_than:7d", max_messages: int = 300) -> dict:
    """Scan a small slice of Gmail now (Gmail search syntax). For the full mailbox, tell the user
    to run `python scan.py scan` in a terminal instead; it takes hours and is resumable."""
    q = f"{DEFAULT_QUERY} {query}".strip()
    return gmail.scan(svc(), store, q, min(max_messages, 1000))


@mcp.tool()
def search_contacts(text: str = "", company: str = "", min_seniority: int = 3,
                    limit: int = 50, offset: int = 0) -> list[dict]:
    """Find people from the mailbox. seniority: 5 = C-suite/founder/MD/president, 4 = VP/head/partner/GM,
    3 = director, 0 = no title found. `text` matches name/email/title/notes; `company` matches domain or signature.
    Each result has a reference_link to the most recent email thread with that person."""
    rows = store.contacts(min_seniority, text, company, min(limit, 200), offset)
    for r in rows:
        r.pop("signature", None)
        r["first_seen"], r["last_seen"] = _day(r["first_seen"]), _day(r["last_seen"])
    return rows


@mcp.tool()
def get_contact(email: str) -> dict:
    """Full record for one person, including their raw signature block and recent emails from them."""
    c = store.contact(email)
    if not c:
        return {"error": f"No contact {email}"}
    c["first_seen"], c["last_seen"] = _day(c["first_seen"]), _day(c["last_seen"])
    c["recent_emails"] = [
        {**m, "date": _day(m["date"]), "link": f"https://mail.google.com/mail/u/0/#all/{m['thread_id']}"}
        for m in store.messages_from(email)
    ]
    return c


@mcp.tool()
def read_email(message_id: str) -> dict:
    """Read one email's headers, body (quoted replies removed) and signature guess, e.g. to verify or
    correct a contact's title."""
    return gmail.message_text(svc(), message_id)


@mcp.tool()
def update_contact(email: str, name: str | None = None, title: str | None = None,
                   seniority: int | None = None, notes: str | None = None,
                   linkedin: str | None = None) -> dict:
    """Correct or annotate a contact (e.g. after reading their email). Only fields you pass change."""
    ok = store.set_contact_fields(email, name=name, title=title, seniority=seniority,
                                  notes=notes, linkedin=linkedin)
    return {"updated": ok}


@mcp.tool()
def list_important(min_score: int = 5, since_days: int = 0, limit: int = 50,
                   include_already_flagged: bool = False) -> list[dict]:
    """Emails scored as important (senior sender, sent directly to you, Gmail-important, key subject words,
    threads you replied to; newsletters penalised). Shows the reasons for each score."""
    rows = store.important(min_score, min(limit, 500), not include_already_flagged, since_days)
    return [{
        "id": r["id"], "date": _day(r["date"]), "from": r["from_email"], "subject": r["subject"],
        "score": r["score"] + 2 * r["you_replied"],
        "reasons": r["reasons"] + ("; you replied in thread" if r["you_replied"] else ""),
        "link": f"https://mail.google.com/mail/u/0/#all/{r['thread_id']}",
    } for r in rows]


@mcp.tool()
def flag_important(message_ids: list[str] | None = None, min_score: int = 5,
                   label: str = "Networking/Important", star: bool = False,
                   dry_run: bool = True, max_messages: int = 500) -> dict:
    """Add a Gmail label (and optionally a star) to important emails. Pass message_ids to flag specific
    emails, otherwise every unflagged email scoring >= min_score is used. Defaults to dry_run=True:
    show the user what would be flagged and only call again with dry_run=False after they agree.
    Only adds labels; never deletes, archives or moves mail."""
    ids = message_ids or [r["id"] for r in store.important(min_score, max_messages, True)]
    if dry_run:
        return {"dry_run": True, "would_flag": len(ids), "label": label, "star": star, "sample_ids": ids[:20]}
    if ids:
        gmail.apply_label(svc(), ids, label, star)
        store.mark_flagged(ids)
    return {"flagged": len(ids), "label": label, "star": star}


@mcp.tool()
def export_contacts(path: str = "", min_seniority: int = 3) -> dict:
    """Write senior contacts (name, email, title, phones, LinkedIn, reference link) to a CSV file."""
    out = Path(path) if path else BASE / "senior_contacts.csv"
    return {"rows": export_csv(store, out, min_seniority), "path": str(out)}


if __name__ == "__main__":
    mcp.run()
