import os
from dotenv import load_dotenv
from imap_tools import MailBox

load_dotenv()


def login():
    return MailBox("imap.gmail.com").login(os.getenv("GMAIL_ADDRESS"), os.getenv("GMAIL_APP_PASSWORD"))