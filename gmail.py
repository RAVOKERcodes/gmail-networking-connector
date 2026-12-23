"""Gmail API access: OAuth, rate-limited batch fetching, labeling."""
import logging
import time
from datetime import datetime
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from extractor import analyze

# gmail.modify = read + add/remove labels. It cannot permanently delete mail.
SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]
BATCH = 25  # Gmail recommends <=50 per batch; smaller avoids 429s on big mailboxes.
log = logging.getLogger("gmail-networking")


def get_service(base: Path, interactive=False):
    token, secrets = base / "token.json", base / "credentials.json"
    creds = Credentials.from_authorized_user_file(str(token), SCOPES) if token.exists() else None
    if creds and creds.valid:
        pass
    elif creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        token.write_text(creds.to_json())
    elif interactive:
        if not secrets.exists():
            raise SystemExit(f"Missing {secrets}. See README step 1.")
        creds = InstalledAppFlow.from_client_secrets_file(str(secrets), SCOPES).run_local_server(port=0)
        token.write_text(creds.to_json())
    else:
        raise RuntimeError("Not authorized yet. Run `python scan.py auth` once in a terminal.")
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def my_address(svc):
    return svc.users().getProfile(userId="me").execute()["emailAddress"].lower()


def _fetch_batch(svc, ids):
    """Fetch full messages, retrying the ones that hit rate limits."""
    out, pending, delay = {}, list(ids), 1.0
    while pending:
        failed = []

        def cb(req_id, resp, exc):
            if exc is None:
                out[req_id] = resp
            elif isinstance(exc, HttpError) and exc.resp.status in (403, 429, 500, 503):
                failed.append(req_id)
            else:
                log.warning("skip %s: %s", req_id, exc)

        batch = svc.new_batch_http_request(callback=cb)
        for mid in pending:
            batch.add(svc.users().messages().get(userId="me", id=mid, format="full"), request_id=mid)
        batch.execute()
        pending = failed
        if pending:
            time.sleep(delay)
            delay = min(delay * 2, 60)
    return [out[i] for i in ids if i in out]


def scan(svc, store, query="", max_messages=0, progress=None):
    """Incrementally scan messages matching a Gmail search query. Resumable across runs."""
    me = my_address(svc)
    key = f"page_token:{query}"
    token = store.get_meta(key) or None
    done = new = 0
    while True:
        resp = svc.users().messages().list(
            userId="me", q=query or None, pageToken=token, maxResults=500,
            includeSpamTrash=False).execute()
        ids = [m["id"] for m in resp.get("messages", [])]
        todo = [i for i in ids if i not in store.known_ids(ids)]
        if max_messages:
            todo = todo[: max(0, max_messages - new)]
        for i in range(0, len(todo), BATCH):
            for msg in _fetch_batch(svc, todo[i:i + BATCH]):
                store.save(analyze(msg, me))
                new += 1
            store.commit()
            if progress:
                progress(done + i + BATCH, new)
        done += len(ids)
        token = resp.get("nextPageToken") or None
        if max_messages and new >= max_messages:
            # Don't advance the saved cursor past messages we haven't processed.
            break
        store.set_meta(key, token or "")
        store.commit()
        if not token:
            store.set_meta(key, "")  # finished: next run starts from the newest mail again
            break
    store.set_meta("last_scan_at", datetime.now().isoformat(timespec="seconds"))
    store.commit()
    return {"listed": done, "newly_processed": new}


def label_id(svc, name):
    for lab in svc.users().labels().list(userId="me").execute().get("labels", []):
        if lab["name"] == name:
            return lab["id"]
    return svc.users().labels().create(userId="me", body={
        "name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"}).execute()["id"]


def apply_label(svc, ids, label, star=False):
    add = [label_id(svc, label)] + (["STARRED"] if star else [])
    for i in range(0, len(ids), 1000):
        svc.users().messages().batchModify(userId="me", body={"ids": ids[i:i + 1000], "addLabelIds": add}).execute()


def message_text(svc, msg_id):
    from extractor import body_text, header, signature_block, strip_quoted
    msg = svc.users().messages().get(userId="me", id=msg_id, format="full").execute()
    h = msg["payload"].get("headers", [])
    body = strip_quoted(body_text(msg["payload"]))
    return {
        "from": header(h, "From"), "to": header(h, "To"), "cc": header(h, "Cc"),
        "date": header(h, "Date"), "subject": header(h, "Subject"),
        "body": body[:6000], "signature_guess": signature_block(body),
        "link": f"https://mail.google.com/mail/u/0/#all/{msg['threadId']}",
    }
