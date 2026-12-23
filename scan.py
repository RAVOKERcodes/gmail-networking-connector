"""Command-line companion for long jobs (a multi-TB mailbox takes hours; run this, not a Claude tool call).

    python scan.py auth                          # one-time Google sign-in
    python scan.py scan                          # whole mailbox, resumable (Ctrl+C and rerun anytime)
    python scan.py scan --query "newer_than:30d" # just recent mail
    python scan.py export contacts.csv           # senior contacts -> CSV
    python scan.py stats
"""
import argparse
import csv
import json
import logging
from pathlib import Path

from gmail import get_service, scan
from store import Store

BASE = Path(__file__).resolve().parent
# Skips promotions/social/forums, which are almost never from real people you'd network with.
DEFAULT_QUERY = "-category:promotions -category:social -category:forums -in:chats"


def export_csv(store, path, min_seniority=3):
    rows = store.contacts(min_seniority=min_seniority, limit=10_000_000)
    cols = ["name", "email", "title", "seniority", "company_domain", "phones", "linkedin",
            "received_count", "you_emailed_count", "last_subject", "reference_link", "notes"]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            r["phones"] = ", ".join(r["phones"])
            w.writerow(r)
    return len(rows)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("auth")
    s = sub.add_parser("scan")
    s.add_argument("--query", default=DEFAULT_QUERY, help="Gmail search syntax")
    s.add_argument("--max", type=int, default=0, help="stop after N new messages (0 = no limit)")
    e = sub.add_parser("export")
    e.add_argument("path")
    e.add_argument("--min-seniority", type=int, default=3)
    sub.add_parser("stats")
    a = p.parse_args()

    store = Store(BASE / "networking.db")
    if a.cmd == "auth":
        svc = get_service(BASE, interactive=True)
        print("Authorized as", svc.users().getProfile(userId="me").execute()["emailAddress"])
    elif a.cmd == "scan":
        svc = get_service(BASE)
        res = scan(svc, store, a.query, a.max,
                   progress=lambda seen, new: logging.info("listed ~%d, processed %d new", seen, new))
        print(json.dumps({**res, **store.stats()}, indent=2))
    elif a.cmd == "export":
        print(f"Wrote {export_csv(store, a.path, a.min_seniority)} contacts to {a.path}")
    elif a.cmd == "stats":
        print(json.dumps(store.stats(), indent=2))


if __name__ == "__main__":
    main()
