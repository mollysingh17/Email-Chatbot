import os
import re
import html
import json
from dotenv import load_dotenv

load_dotenv()

MODEL = os.getenv("TRACKER_MODEL", "claude-haiku-5-5")

CATEGORIES = ["application_received", "rejection", "next_round", "assessment",
              "offer", "job_alert", "not_job"]

SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": CATEGORIES},
        "company": {"type": "string"},
        "role": {"type": "string"},
        "evidence": {"type": "string"},
        "confidence": {"type": "number"},
    },
    "required": ["category", "company", "role", "evidence", "confidence"],
    "additionalProperties": False,
}

INSTRUCTIONS = """You read one email and decide whether it is an update about a job application the reader already submitted.

Pick exactly one category:
- application_received: confirms the reader applied, e.g. "thanks for applying", "we received your application"
- rejection: the company will not move forward with the reader
- next_round: invites the reader to an interview, phone screen, or next step
- assessment: asks the reader to complete an online assessment, coding test, or take-home
- offer: offers the reader the job
- job_alert: advertises or recommends jobs the reader has not applied to (LinkedIn, Glassdoor, Built In, job newsletters)
- not_job: anything else

company: the hiring company's name, or "" for job_alert and not_job.
role: the job title if the email mentions it, otherwise "".
evidence: copy the one sentence from the email that best supports the category, word for word.
confidence: a number from 0 to 1 for how sure you are.
"""


def uses_claude():
    return MODEL.startswith("claude")


def normalize(text):
    return re.sub(r"\s+", " ", text or "").strip().lower()


def clean_text(text):
    text = html.unescape(text or "")
    text = re.sub(r"\{[^{}]*\}", " ", text)
    text = re.sub(r"<?https?://\S+", " ", text)
    return re.sub(r"\s+", " ", text).strip()[:3000]


def ask_ollama(email_text):
    import ollama
    response = ollama.chat(
        model=MODEL,
        messages=[{"role": "user", "content": INSTRUCTIONS + "\n" + email_text}],
        format=SCHEMA,
        options={"temperature": 0},
    )
    return json.loads(response.message.content)


_client = None


def ask_claude(email_text):
    global _client
    import anthropic
    if _client is None:
        _client = anthropic.Anthropic()
    response = _client.messages.create(
        model=MODEL,
        max_tokens=2000,
        system=INSTRUCTIONS,
        messages=[{"role": "user", "content": email_text}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
    )
    if response.stop_reason != "end_turn":
        raise RuntimeError(f"Claude stopped early ({response.stop_reason})")
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)


def classify(email):
    body = clean_text(email["body"])
    email_text = ("From: " + email["sender"]
                  + "\nSubject: " + email["subject"]
                  + "\n\n" + body)
    result = ask_claude(email_text) if uses_claude() else ask_ollama(email_text)
    source = normalize(email["subject"] + " " + body)
    evidence = normalize(result["evidence"])
    result["evidence_found"] = bool(evidence) and evidence in source
    return result