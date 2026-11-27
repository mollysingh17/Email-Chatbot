import os
import re
import html
import json
import ollama

MODEL = os.getenv("TRACKER_MODEL", "llama3.2:3b")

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


def normalize(text):
    return re.sub(r"\s+", " ", text or "").strip().lower()


def clean_text(text):
    text = html.unescape(text or "")
    text = re.sub(r"\{[^{}]*\}", " ", text)
    text = re.sub(r"<?https?://\S+", " ", text)
    return re.sub(r"\s+", " ", text).strip()[:3000]


def classify(email):
    body = clean_text(email["body"])
    prompt = (INSTRUCTIONS
              + "\nFrom: " + email["sender"]
              + "\nSubject: " + email["subject"]
              + "\n\n" + body)
    response = ollama.chat(
        model=MODEL,
        messages=[{"role": "user", "content": prompt}],
        format=SCHEMA,
        options={"temperature": 0},
    )
    result = json.loads(response.message.content)
    source = normalize(email["subject"] + " " + body)
    evidence = normalize(result["evidence"])
    result["evidence_found"] = bool(evidence) and evidence in source
    return result