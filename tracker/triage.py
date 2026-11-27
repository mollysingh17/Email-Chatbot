import os
import re
from dotenv import load_dotenv

load_dotenv()
MY_ADDRESS = (os.getenv("GMAIL_ADDRESS") or "").lower()

JOB_WORDS = re.compile(
    r"(your application|applied|applying|candida|interview|assessment|"
    r"coding challenge|hackerrank|codesignal|next step|offer letter|"
    r"pleased to offer|extend an offer|recruit|hiring team|hiring manager|"
    r"unfortunately|move forward|moving forward)",
    re.IGNORECASE,
)

HIRING_SOFTWARE = ("greenhouse", "lever.co", "ashbyhq", "myworkday", "workday",
                   "smartrecruiters", "icims", "jobvite", "taleo", "bamboohr",
                   "ycombinator", "workatastartup", "wellfound")

SKIP_SUBJECTS = re.compile(
    r"(security code|verification code|verify your email|account created)",
    re.IGNORECASE,
)


def might_be_application_update(email):
    sender = email["sender"].lower()
    if MY_ADDRESS and MY_ADDRESS in sender:
        return False
    if SKIP_SUBJECTS.search(email["subject"]):
        return False
    if any(domain in sender for domain in HIRING_SOFTWARE):
        return True
    return bool(JOB_WORDS.search(email["subject"] + " " + email["body"]))