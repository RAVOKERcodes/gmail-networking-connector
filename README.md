# Gmail Networking Connector (MCP server for Claude)

Scans your Gmail, pulls out **senior people** (name, email, title, phone, LinkedIn, company, and a
link to the thread where you know them from), and **labels important emails**. Everything is stored
in a local SQLite file (`networking.db`), so nothing leaves your machine except Gmail API calls to Google.

## How it works

```
scan.py (terminal, hours, resumable) ──► networking.db ◄── server.py (Claude connector, fast queries)
          │                                                     │
          └──────────── Gmail API (read + add labels) ──────────┘
```

* A multi-TB mailbox is mostly attachments. Those are **never downloaded**; only headers and text bodies are.
* Promotions/Social/Forums tabs and newsletters (List-Unsubscribe, no-reply senders) are skipped.
* Titles are found in the sender's signature (after "Regards", "Best", ...), not in quoted replies.
  Seniority: **5** C-suite / Founder / MD / President, **4** VP / Head of / Partner / GM, **3** Director.
* Importance score: senior sender +3, director-level sender +2, Gmail "important" +2, sent directly to you +2,
  subject keywords (offer, interview, contract, intro, invoice, deadline, ...) +2, a thread you replied in +2,
  newsletter −5. Score ≥ 5 counts as important by default.

## Setup (about 10 minutes, one time)

**1. Google credentials**
1. Go to <https://console.cloud.google.com/>, create a project.
2. *APIs & Services → Library* → enable **Gmail API**.
3. *APIs & Services → OAuth consent screen* → External → fill the app name, add **your own Gmail as a test user**.
4. *Credentials → Create credentials → OAuth client ID → Desktop app* → download the JSON,
   save it in this folder as **`credentials.json`**.

**2. Install and sign in**
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python scan.py auth        # opens a browser for Google sign-in
```
While the Google app stays in "Testing" mode, Google expires the sign-in after 7 days; just run `auth` again.

**3. Scan the mailbox** (run in a terminal; Ctrl+C anytime, rerun to resume)
```bash
.venv/bin/python scan.py scan --max 2000      # quick trial first
.venv/bin/python scan.py scan                 # everything (≈ 1M messages per 6–10 h)
.venv/bin/python scan.py scan --query "newer_than:30d"   # later: keep it up to date
```

**4. Add the connector to Claude** (use the full path to this folder)

Claude Code:
```bash
claude mcp add gmail-networking -- /FULL/PATH/.venv/bin/python /FULL/PATH/server.py
```
Claude Desktop: add to `claude_desktop_config.json`, then restart the app:
```json
{
  "mcpServers": {
    "gmail-networking": {
      "command": "/FULL/PATH/.venv/bin/python",
      "args": ["/FULL/PATH/server.py"]
    }
  }
}
```

## What you can ask Claude

* "List all C-level contacts from fintech companies, with phones and LinkedIn."
* "Who at globex.io have I emailed with? Open the latest thread with their CTO."
* "Show important emails from the last 30 days and why they were flagged."
* "Label those as Networking/Important and star them." (Claude does a dry run first and asks you.)
* "Read Priya's last email and correct her title." / "Add a note: met at Web Summit 2025."
* "Export senior contacts to CSV."

## Tools exposed

| Tool | Does |
|---|---|
| `scan_status` | Progress and counts |
| `scan_recent` | Scan a small slice now (≤1000 msgs). Full scans: use `scan.py` |
| `search_contacts` | Filter by text, company, seniority |
| `get_contact` | One person + their recent emails with links |
| `read_email` | Read one email to verify details |
| `update_contact` | Fix title/seniority, add notes |
| `list_important` | Scored emails with reasons |
| `flag_important` | Add a Gmail label (+ optional star). Dry run by default; never deletes or archives |
| `export_contacts` | CSV export |

## Privacy and safety

* Scope is `gmail.modify`: read + labels. It **cannot permanently delete** mail, and the code never moves or trashes anything.
* `credentials.json`, `token.json` and `networking.db` are private. Don't share or commit them.
* The contacts are people who wrote to you. Use them for genuine networking, and follow anti-spam
  rules (e.g. CAN-SPAM, GDPR, India's DPDP Act) if you ever contact them in bulk.
