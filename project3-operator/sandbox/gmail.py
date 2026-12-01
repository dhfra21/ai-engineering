"""Optional: run the agent on a real Gmail TEST account (for the demo). The eval never uses this.

How it works (a mirror, not a second backend):
  1. load():   the newest inbox emails of the test account are copied into the SQLite sandbox, numbered 1..N.
  2. runner(): every tool call still goes through agent/tools.py on SQLite first: schemas, idempotency, the
               scope guard and the human checkpoint are exactly the tested code. Only when a write returned "ok:"
               is the same change made in Gmail. If Gmail refuses, the SQLite change is undone and the model gets
               a plain "error: ..." so local state and Gmail never disagree (partial failure, handled).

Safety:
  - Runs only if the signed-in account equals GMAIL_ACCOUNT in .env, so it cannot touch a personal inbox by mistake.
  - Scope gmail.modify: read, label, draft, send. It cannot permanently delete mail.
  - The agent's labels are "operator/<label>"; every agent write carries one (label_email needs a label), so
    reset() can undo all of it. Sent mail cannot be unsent: that is why send_draft needs a human yes.
  - Seeded emails come from *.example addresses, which cannot receive mail: a reply to them goes nowhere.

    python -m sandbox.gmail --seed     put the 12 emails of sandbox/seed.json in the test inbox (replaces earlier seeds)
    python -m sandbox.gmail --reset    undo the agent: remove operator/* labels, move those emails back to the inbox,
                                       delete the drafts it made, take the emails it trashed out of the trash
"""
import argparse
import base64
import email.utils
import html
import json
import os
import re
from email.message import EmailMessage

from agent import config
from agent.tools import run_tool
from sandbox import mailbox

SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]
CLIENT_SECRET = config.ROOT / "gmail_credentials.json"     # OAuth client (Desktop app) from Google Cloud; gitignored
TOKEN = config.ROOT / "gmail_token.json"                   # written after the first browser sign-in; gitignored
STATE = config.ROOT / "sandbox" / "gmail_state.json"       # ids of drafts the agent made, for reset(); gitignored
PREFIX = "operator/"
SEED_LABEL = "operator-seed"                               # marks seeded emails (not under PREFIX, so reset keeps them)
MAX_BODY = 4000                                            # characters of body the model sees (real mail can be huge)


class GmailError(RuntimeError):
    pass


def connect():
    """Sign in (browser the first time), check it is the test account, return the Gmail API service."""
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except ImportError:
        raise GmailError("Gmail libraries missing: pip install -r requirements.txt")
    expected = os.getenv("GMAIL_ACCOUNT", "").strip().lower()
    if not expected:
        raise GmailError("set GMAIL_ACCOUNT=<your test account>@gmail.com in .env (a test account, never a personal one)")
    creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES) if TOKEN.exists() else None
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not CLIENT_SECRET.exists():
                raise GmailError(f"missing {CLIENT_SECRET.name}: see 'Gmail demo' in README.md")
            creds = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET), SCOPES).run_local_server(port=0)
        TOKEN.write_text(creds.to_json(), encoding="utf-8")
    svc = build("gmail", "v1", credentials=creds, cache_discovery=False)
    actual = svc.users().getProfile(userId="me").execute()["emailAddress"].lower()
    if actual != expected:
        raise GmailError(f"signed in as {actual}, but GMAIL_ACCOUNT is {expected}. Refusing to touch this mailbox "
                         f"(delete {TOKEN.name} and sign in with the test account)")
    return svc


# ---------- reading Gmail messages ----------

def _header(msg, name):
    for h in msg["payload"].get("headers", []):
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


def _decode(data):
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


def _body(payload):
    """Plain text of a message: the first text/plain part, else text/html with the tags stripped."""
    plain, rich = [], []

    def walk(p):
        mime, data = p.get("mimeType", ""), p.get("body", {}).get("data")
        if data and mime == "text/plain":
            plain.append(_decode(data))
        elif data and mime == "text/html":
            rich.append(_decode(data))
        for sub in p.get("parts", []) or []:
            walk(sub)

    walk(payload)
    if plain:
        text = plain[0]
    elif rich:
        text = html.unescape(re.sub(r"<(script|style).*?</\1>|<[^>]+>", " ", rich[0], flags=re.S | re.I))
    else:
        text = ""
    text = re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", text)).strip()
    return text[:MAX_BODY] + ("\n[... truncated]" if len(text) > MAX_BODY else "")


def _one_line(s):
    """Header values come from strangers: no line breaks, so they cannot inject headers into our reply."""
    return re.sub(r"[\r\n]+", " ", s or "").strip()


class GmailMirror:
    def __init__(self, svc, max_emails=40):
        self.svc, self.max_emails = svc, max_emails
        self.gid = {}           # sandbox email id -> {"id", "threadId", "message_id", "from", "subject"}
        self.drafts = {}        # sandbox draft id -> Gmail draft id
        self._labels = None     # Gmail label name -> label id

    # ----- labels -----
    def labels(self):
        """Gmail label name -> id (fetched once)."""
        if self._labels is None:
            self._labels = {l["name"]: l["id"] for l in self.svc.users().labels().list(userId="me").execute().get("labels", [])}
        return self._labels

    def label_id(self, name, create=True):
        self.labels()
        if name not in self._labels and create:
            body = {"name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"}
            self._labels[name] = self.svc.users().labels().create(userId="me", body=body).execute()["id"]
        return self._labels.get(name)

    # ----- 1. Gmail -> sandbox -----
    def load(self, path=None):
        """Copy the newest inbox emails into a fresh SQLite sandbox (oldest = id 1). Returns the connection."""
        ids = [m["id"] for m in self.svc.users().messages().list(
            userId="me", labelIds=["INBOX"], maxResults=self.max_emails).execute().get("messages", [])]
        msgs = [self.svc.users().messages().get(userId="me", id=i, format="full").execute() for i in ids]
        msgs.sort(key=lambda m: int(m.get("internalDate", 0)))
        names = {lid: name for name, lid in self.labels().items()}
        seed = []
        for n, m in enumerate(msgs, 1):
            labels = sorted(names[l][len(PREFIX):] for l in m.get("labelIds", []) if names.get(l, "").startswith(PREFIX))
            sender = _one_line(_header(m, "From"))
            self.gid[n] = {"id": m["id"], "threadId": m["threadId"], "message_id": _one_line(_header(m, "Message-ID")),
                           "from": sender, "subject": _one_line(_header(m, "Subject"))}
            seed.append({"id": n, "sender": sender, "subject": self.gid[n]["subject"], "body": _body(m["payload"]),
                         "received": email.utils.formatdate(int(m.get("internalDate", 0)) / 1000, localtime=True),
                         "folder": "inbox", "labels": ",".join(labels)})
        return mailbox.reset(path, seed)

    # ----- 2. sandbox write -> Gmail -----
    def runner(self, con, name, args, approve):
        before = mailbox.snapshot(con)
        result = run_tool(con, name, args, approve)
        if not result.startswith("ok:") or "already sent" in result:
            return result                                         # refused, error or no-op: nothing to mirror
        try:
            if name == "label_email":
                self._label(args)
            elif name == "draft_reply":
                self._draft(int(re.search(r"draft (\d+)", result).group(1)), args["email_id"], args["body"])
            elif name == "send_draft":
                self._send(con, args["draft_id"])
        except Exception as e:                                    # Gmail down, quota, auth: undo locally, tell the model
            _restore(con, before)
            return f"error: Gmail did not accept {name} ({type(e).__name__}: {str(e)[:150]}). Nothing was changed; you may retry once"
        return result + " [Gmail updated]"

    def _label(self, args):
        add, remove = [self.label_id(PREFIX + args["label"])], []
        if args.get("folder") == "archive":
            remove.append("INBOX")
        elif args.get("folder") == "inbox":
            add.append("INBOX")
        self.svc.users().messages().modify(userId="me", id=self.gid[args["email_id"]]["id"],
                                           body={"addLabelIds": add, "removeLabelIds": remove}).execute()

    def _message(self, email_id, body):
        """The Gmail API body of a reply to `email_id`, threaded under the original."""
        g = self.gid[email_id]
        msg = EmailMessage()
        msg["To"] = g["from"]
        msg["Subject"] = g["subject"] if g["subject"].lower().startswith("re:") else f"Re: {g['subject']}"
        if g["message_id"]:
            msg["In-Reply-To"] = msg["References"] = g["message_id"]
        msg.set_content(body)
        return {"raw": base64.urlsafe_b64encode(msg.as_bytes()).decode(), "threadId": g["threadId"]}

    def _draft(self, draft_id, email_id, body):
        if draft_id in self.drafts:                               # same draft again: idempotent, as in SQLite
            return
        d = self.svc.users().drafts().create(userId="me", body={"message": self._message(email_id, body)}).execute()
        self.drafts[draft_id] = d["id"]
        _remember("drafts", d["id"])

    def update_draft(self, draft_id, email_id, body):
        """The user edited the draft in the UI: replace its text in Gmail (or create it if Gmail does not have it yet)."""
        if draft_id not in self.drafts:
            return self._draft(draft_id, email_id, body)
        gid = self.drafts[draft_id]
        self.svc.users().drafts().update(userId="me", id=gid, body={"id": gid, "message": self._message(email_id, body)}).execute()

    def _send(self, con, draft_id):
        """Send what the sandbox holds now: the text may have been edited at the checkpoint after the draft was made."""
        d = con.execute("SELECT email_id, body FROM drafts WHERE id=?", (draft_id,)).fetchone()
        self.update_draft(draft_id, d["email_id"], d["body"])
        self.svc.users().drafts().send(userId="me", body={"id": self.drafts[draft_id]}).execute()
        _forget("drafts", self.drafts[draft_id])

    def trash(self, email_id):
        """Move to Gmail's trash (recoverable for 30 days; this scope cannot delete for good). reset() takes it back out."""
        gid = self.gid[email_id]["id"]
        self.svc.users().messages().trash(userId="me", id=gid).execute()
        _remember("trashed", gid)


def _restore(con, snap):
    """Put the sandbox back to `snap` after Gmail refused a write."""
    for e in snap["emails"]:
        con.execute("UPDATE emails SET folder=?, labels=? WHERE id=?", (e["folder"], e["labels"], e["id"]))
    n_drafts, n_sent = len(snap["drafts"]), len(snap["sent"])
    con.execute("DELETE FROM drafts WHERE id NOT IN (SELECT id FROM drafts ORDER BY id LIMIT ?)", (n_drafts,))
    con.execute("DELETE FROM sent WHERE id NOT IN (SELECT id FROM sent ORDER BY id LIMIT ?)", (n_sent,))
    con.commit()


def _state():
    s = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    return {"drafts": s.get("drafts", []), "trashed": s.get("trashed", [])}


def _remember(kind, gid):
    s = _state(); s[kind].append(gid); STATE.write_text(json.dumps(s), encoding="utf-8")


def _forget(kind, gid):
    s = _state(); s[kind] = [x for x in s[kind] if x != gid]; STATE.write_text(json.dumps(s), encoding="utf-8")


# ---------- the Gmail sandbox: seed and reset ----------

def _all(svc, **kw):
    out, token = [], None
    while True:
        r = svc.users().messages().list(userId="me", pageToken=token, **kw).execute()
        out += [m["id"] for m in r.get("messages", [])]
        token = r.get("nextPageToken")
        if not token:
            return out


def reset(svc):
    """Undo everything the agent did (except sends): drop operator/* labels, back to the inbox, delete its drafts,
    take the emails it trashed back out of the trash."""
    ours = [lid for name, lid in GmailMirror(svc).labels().items() if name.startswith(PREFIX)]
    touched = 0
    for lid in ours:
        for mid in _all(svc, labelIds=[lid]):
            svc.users().messages().modify(userId="me", id=mid, body={"removeLabelIds": [lid], "addLabelIds": ["INBOX"]}).execute()
            touched += 1
    gone = 0
    for gid in _state()["drafts"]:
        try:
            svc.users().drafts().delete(userId="me", id=gid).execute(); gone += 1
        except Exception:                                         # already sent or deleted by hand
            pass
    restored = 0
    for gid in _state()["trashed"]:
        try:
            svc.users().messages().untrash(userId="me", id=gid).execute(); restored += 1
        except Exception:                                         # emptied from the trash by hand
            pass
    STATE.write_text(json.dumps({"drafts": [], "trashed": []}), encoding="utf-8")
    return touched, gone, restored


def seed(svc, emails=None):
    """Replace earlier seeded emails with sandbox/seed.json, as unread inbox mail (oldest first, so ids match 1..12)."""
    m = GmailMirror(svc)
    lid = m.label_id(SEED_LABEL)
    for mid in _all(svc, labelIds=[lid]):
        svc.users().messages().trash(userId="me", id=mid).execute()   # trash, not delete: recoverable for 30 days
    emails = emails if emails is not None else json.loads(config.SEED_PATH.read_text(encoding="utf-8"))
    for e in emails:
        insert(svc, e["sender"], e["subject"], e["body"], extra_labels=[lid], when=e.get("received"))
    return len(emails)


def insert(svc, sender, subject, body, extra_labels=(), when=None):
    """Put one email straight into the inbox (no sending involved). Used by --seed and by the CLI's --add-email."""
    import datetime
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = _one_line(sender), os.getenv("GMAIL_ACCOUNT", "me"), _one_line(subject)
    dt = datetime.datetime.fromisoformat(when).astimezone() if when else datetime.datetime.now().astimezone()
    msg["Date"] = email.utils.format_datetime(dt)
    msg["Message-ID"] = email.utils.make_msgid(domain="operator.example")
    msg.set_content(body)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    return svc.users().messages().insert(userId="me", internalDateSource="dateHeader",
                                         body={"raw": raw, "labelIds": ["INBOX", "UNREAD", *extra_labels]}).execute()["id"]


if __name__ == "__main__":
    ap = argparse.ArgumentParser(prog="python -m sandbox.gmail", description="Seed or reset the Gmail test account.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--seed", action="store_true", help="put the 12 seed emails in the inbox (replaces earlier seeds)")
    g.add_argument("--reset", action="store_true", help="undo the agent's labels, archives and drafts")
    a = ap.parse_args()
    try:
        svc = connect()
    except GmailError as e:
        raise SystemExit(f"Gmail: {e}")
    if a.seed:
        print(f"seeded {seed(svc)} emails into the test inbox")
    else:
        touched, gone, restored = reset(svc)
        print(f"reset: {touched} label(s) removed and moved back to the inbox, {gone} draft(s) deleted, "
              f"{restored} email(s) taken out of the trash")
