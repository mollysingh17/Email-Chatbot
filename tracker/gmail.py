import os
import re
import datetime
from dotenv import load_dotenv
from imap_tools import MailBox, AND

load_dotenv()


def login():
    return MailBox("imap.gmail.com").login(os.getenv("GMAIL_ADDRESS"), os.getenv("GMAIL_APP_PASSWORD"))


def clean_body(msg):
    body = msg.text or re.sub(r"<[^>]+>", " ", msg.html or "")
    return re.sub(r"\s+", " ", body).strip()[:10000]


def fetch_recent_emails(days=7, limit=None):
    since = datetime.date.today() - datetime.timedelta(days=days)
    emails = []
    with login() as mailbox:
        for msg in mailbox.fetch(AND(date_gte=since), mark_seen=False, reverse=True, limit=limit, bulk=True):
            emails.append({
                "message_id": msg.headers.get("message-id", ("",))[0].strip(),
                "date": msg.date,
                "sender": msg.from_,
                "subject": msg.subject,
                "body": clean_body(msg),
            })
    return emails