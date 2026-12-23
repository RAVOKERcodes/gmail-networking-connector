"""Pure-Python extraction: signatures, titles, phones, importance scoring.

No network calls here, so it can be unit-tested without Gmail access.
"""
import base64
import html
import re
from email.utils import getaddresses, parseaddr

FREE_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "hotmail.com",
    "outlook.com", "live.com", "msn.com", "icloud.com", "me.com", "aol.com",
    "proton.me", "protonmail.com", "rediffmail.com", "zoho.com", "gmx.com",
}

# (pattern, seniority). 5 = C-suite/founder, 4 = VP/head/partner, 3 = director.
# Acronyms are matched case-sensitively so "md" or "vp" inside words don't trigger.
TITLE_WORDS = [
    (r"chief\s+\w+(\s+\w+)?\s+officer", 5), (r"co-?founder", 5), (r"founder", 5),
    (r"chair(man|woman|person)?", 5), (r"managing\s+director", 5),
    (r"president", 5), (r"owner", 5), (r"managing\s+partner", 5),
    (r"executive\s+director", 4), (r"(senior\s+|executive\s+|assistant\s+)?vice[\s-]+president", 4),
    (r"head\s+of\s+\w+", 4), (r"general\s+manager", 4), (r"partner", 4),
    (r"country\s+manager", 4), (r"board\s+member", 4),
    (r"(senior\s+|associate\s+)?director", 3), (r"principal", 3),
]
TITLE_ACRONYMS = [
    (r"CEO|CFO|CTO|COO|CMO|CIO|CISO|CPO|CRO|CHRO|CDO|MD", 5),
    (r"SVP|EVP|VP|AVP|GM", 4),
    (r"DGM|AGM", 3),
]
_TITLE_RES = (
    [(re.compile(rf"\b(?:{p})\b", re.I), s) for p, s in TITLE_WORDS]
    + [(re.compile(rf"\b(?:{p})\b"), s) for p, s in TITLE_ACRONYMS]
)
# A line mentioning a title but reading like prose is not a signature line.
_PROSE_HINT = re.compile(r"\b(our|your|the|will|would|please|meeting|with|join|asked|said)\b", re.I)

_REPLY_MARKERS = [
    re.compile(r"^On .{5,200}wrote:\s*$", re.M | re.S),
    re.compile(r"^-{2,}\s*Original Message\s*-{2,}", re.M | re.I),
    re.compile(r"^_{8,}\s*$", re.M),
    re.compile(r"^From:\s.+\n(Sent|Date):\s", re.M),
    re.compile(r"^-{2,}\s*Forwarded message\s*-{2,}", re.M | re.I),
]
_SIGNOFF = re.compile(
    r"^\s*(best|best regards|regards|kind regards|warm regards|thanks|thank you|"
    r"thanks & regards|thanks and regards|sincerely|cheers|br|yours truly)[,.!]?\s*$",
    re.I | re.M,
)
_PHONE = re.compile(r"(?<![\w/])\+?\(?\d[\d\s().-]{7,}\d(?![\w/])")
_LINKEDIN = re.compile(r"(?:https?://)?(?:[a-z]{2,3}\.)?linkedin\.com/in/[A-Za-z0-9_%-]+", re.I)
_URGENT_SUBJECT = re.compile(
    r"\b(urgent|asap|offer|interview|contract|agreement|proposal|partnership|"
    r"introduction|intro|invoice|payment|deadline|opportunity|referral|"
    r"meeting|follow[- ]?up|action required|board|investment|term sheet)\b",
    re.I,
)
_NOREPLY = re.compile(r"(no-?reply|donotreply|notifications?|mailer-daemon|bounce|newsletter|alerts?)@", re.I)


def header(headers, name):
    name = name.lower()
    for h in headers:
        if h.get("name", "").lower() == name:
            return h.get("value", "")
    return ""


def _b64(data):
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


def _html_to_text(raw):
    raw = re.sub(r"(?is)<(script|style).*?</\1>", "", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d)>", "\n", raw)
    raw = re.sub(r"<[^>]+>", "", raw)
    return html.unescape(raw)


def body_text(payload):
    """Return the best plain-text body of a Gmail API message payload, skipping attachments."""
    plain, htm = [], []

    def walk(part):
        if part.get("filename"):
            return
        mime = part.get("mimeType", "")
        data = part.get("body", {}).get("data")
        if data and mime == "text/plain":
            plain.append(_b64(data))
        elif data and mime == "text/html":
            htm.append(_b64(data))
        for sub in part.get("parts", []) or []:
            walk(sub)

    walk(payload)
    if plain:
        return "\n".join(plain)
    return "\n".join(_html_to_text(h) for h in htm)


def strip_quoted(text):
    """Drop the quoted reply chain so we only look at what the sender wrote."""
    cut = len(text)
    for rx in _REPLY_MARKERS:
        m = rx.search(text)
        if m:
            cut = min(cut, m.start())
    lines = [ln for ln in text[:cut].splitlines() if not ln.lstrip().startswith(">")]
    return "\n".join(lines)


def signature_block(text):
    """Best guess at the signature: lines after the last sign-off, else the last ~12 lines."""
    own = strip_quoted(text)
    matches = list(_SIGNOFF.finditer(own))
    if matches:
        tail = own[matches[-1].end():]
    else:
        tail = own
    lines = [ln.strip() for ln in tail.splitlines() if ln.strip()]
    lines = [ln for ln in lines if ln not in ("--", "-- ")]
    return lines[:12] if matches else lines[-12:]


def find_title(sig_lines):
    """Return (title_line, seniority) for the most senior title-looking line in the signature."""
    best = ("", 0)
    for ln in sig_lines:
        if len(ln) > 90 or _PROSE_HINT.search(ln) and len(ln.split()) > 6:
            continue
        for rx, level in _TITLE_RES:
            if rx.search(ln) and level > best[1]:
                best = (ln, level)
    return best


def find_phones(sig_lines):
    phones = []
    for ln in sig_lines:
        for m in _PHONE.finditer(ln):
            raw = m.group().strip()
            digits = re.sub(r"\D", "", raw)
            if not 10 <= len(digits) <= 15:
                continue
            if re.fullmatch(r"(19|20)\d{2}[-./]\d{1,2}[-./]\d{1,2}", raw):  # a date
                continue
            norm = ("+" if raw.startswith("+") else "") + digits
            if norm not in phones:
                phones.append(norm)
    return phones


def find_linkedin(text):
    m = _LINKEDIN.search(text)
    if not m:
        return ""
    url = m.group()
    return url if url.startswith("http") else "https://" + url


def company_domain(email_addr):
    domain = email_addr.rsplit("@", 1)[-1].lower()
    return "" if domain in FREE_DOMAINS else domain


def is_bulk(headers, from_email):
    if header(headers, "List-Unsubscribe") or header(headers, "List-Id"):
        return True
    if header(headers, "Precedence").lower() in ("bulk", "list", "junk"):
        return True
    return bool(_NOREPLY.search(from_email))


def analyze(msg, my_email):
    """Turn a Gmail API message (format=full) into a dict for storage."""
    payload = msg.get("payload", {})
    headers = payload.get("headers", [])
    from_name, from_email = parseaddr(header(headers, "From"))
    from_email = from_email.lower()
    to = [a.lower() for _, a in getaddresses([header(headers, "To")]) if a]
    cc = [a.lower() for _, a in getaddresses([header(headers, "Cc")]) if a]
    subject = header(headers, "Subject")
    labels = msg.get("labelIds", []) or []
    sent_by_me = from_email == my_email or "SENT" in labels
    bulk = is_bulk(headers, from_email)

    contact = None
    if not sent_by_me and not bulk and from_email:
        sig = signature_block(body_text(payload))
        title, seniority = find_title(sig)
        contact = {
            "email": from_email,
            "name": from_name.strip().strip('"'),
            "title": title,
            "seniority": seniority,
            "company_domain": company_domain(from_email),
            "phones": find_phones(sig),
            "linkedin": find_linkedin("\n".join(sig)),
            "signature": "\n".join(sig)[:600],
        }

    score, reasons = 0, []
    if not sent_by_me:
        if bulk:
            score -= 5
            reasons.append("bulk/newsletter")
        if contact and contact["seniority"] >= 4:
            score += 3
            reasons.append(f"senior sender ({contact['title']})")
        elif contact and contact["seniority"] == 3:
            score += 2
            reasons.append(f"director-level sender ({contact['title']})")
        if "IMPORTANT" in labels:
            score += 2
            reasons.append("Gmail marked important")
        if my_email in to and not bulk:
            score += 2
            reasons.append("sent directly to you")
        if _URGENT_SUBJECT.search(subject or ""):
            score += 2
            reasons.append("subject keyword")

    return {
        "id": msg["id"],
        "thread_id": msg.get("threadId", ""),
        "date": int(msg.get("internalDate", 0)) // 1000,
        "from_email": from_email,
        "subject": subject[:300],
        "sent_by_me": sent_by_me,
        "recipients": to + cc,
        "score": score,
        "reasons": "; ".join(reasons),
        "contact": contact,
    }
