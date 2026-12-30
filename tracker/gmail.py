import os
import re
import html
import datetime
from urllib.parse import parse_qs, unquote, urlsplit
from dotenv import load_dotenv
from imap_tools import MailBox, AND

load_dotenv()

HIDDEN = re.compile(r"<(style|script|head)\b.*?</\1>|<!--.*?-->", re.S | re.I)
LINE_END = re.compile(r"<br\b[^>]*>|</(?:p|div|td|th|tr|li|h[1-6])>", re.I)
TAG = re.compile(r"<[^<>]+>")
LINK = re.compile(r"<?https?://\S+")
ANCHOR = re.compile(r"""<a\b[^>]*?href=["'](https?://[^"']+)["'][^>]*>(.*?)</a>""", re.S | re.I)
LINKEDIN_JOB = re.compile(r"/jobs/view/(?:[^/]*-)?(\d+)")
INVISIBLE = re.compile("[\u00ad\u034f\u200b-\u200f\u2060\ufeff]")
GREETING = re.compile(r"^(?:hi|hey|hello|dear) [^\s,!]+[,!]?|^this email was intended for.*", re.I | re.M)


def login():
    return MailBox("imap.gmail.com").login(os.getenv("GMAIL_ADDRESS"), os.getenv("GMAIL_APP_PASSWORD"))


def clean_body(msg):
    body = msg.text or re.sub(r"<[^>]+>", " ", msg.html or "")
    return re.sub(r"\s+", " ", body).strip()[:10000]


def job_link(url):
    parts = urlsplit(html.unescape(url))
    if parts.netloc.endswith(".awstrack.me"):
        parts = urlsplit(unquote(parts.path.removeprefix("/L0/").split("/")[0]))
    site = parts.netloc.lower().removeprefix("www.")
    asked = parse_qs(parts.query)
    if site == "linkedin.com" and (job := LINKEDIN_JOB.search(parts.path)):
        return f"https://www.linkedin.com/jobs/view/{job[1]}"
    if site == "glassdoor.com" and asked.get("jobListingId", [""])[0].isdigit():
        return f"https://www.glassdoor.com/job-listing/j?jl={asked['jobListingId'][0]}"
    if site == "wellfound.com" and asked.get("job_listing_slug"):
        return f"https://wellfound.com/jobs?job_listing_slug={asked['job_listing_slug'][0]}"
    if site.startswith("builtin") and "/job" in parts.path:
        return f"https://{parts.netloc}{parts.path}"
    return ""


def readable(msg):
    links = []

    def mark(url):
        link = job_link(url)
        if link and link not in links:
            links.append(link)
        return f" [link {links.index(link) + 1}] " if link else " "

    text = msg.text
    if msg.html and (not text or "{" in text):
        text = TAG.sub(" ", LINE_END.sub("\n", ANCHOR.sub(lambda found: found[2] + mark(found[1]), HIDDEN.sub(" ", msg.html))))
    text = INVISIBLE.sub("", LINK.sub(lambda found: mark(found[0].strip("<>")), html.unescape(text or "")))
    lines = [" ".join(line.split()) for line in text.splitlines()]
    text = GREETING.sub("", "\n".join(line for line in lines if line))
    for person in msg.to_values:
        for private in filter(None, [person.email, person.name, *(word for word in person.name.split() if len(word) > 2)]):
            text = re.sub(rf"(?<!\w){re.escape(private)}(?!\w)", "", text, flags=re.I)
    return text.strip(), links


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
                "message": msg,
            })
    return emails