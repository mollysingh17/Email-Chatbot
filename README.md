# Email Assistant Chatbot
A set of tools that help me manage my Gmail. Each tool lives in its own folder and shares the same Gmail login.
Runs locally on Ollama models

## Tools

* [Cleanup Bot](#cleanup-bot) (`cleanup_bot/`): finds emails by sender or subject and moves them to Trash after I confirm
* [Job Tracker](#job-tracker) (`tracker/`): reads my job application emails and keeps my Notion job tracker up to date

## How it works
The model only turns emails or what I type into structured labels. Everything else (searching Gmail, matching, deciding, writing) is plain Python, so the model never takes an action on its own.

## Setup

1. Install [Ollama](https://ollama.com/) and pull the models:

```
ollama pull llama3.2:3b
ollama pull qwen2.5:7b
```

2. Install dependencies:

```
pip install -r requirements.txt
```

3. Enable 2-Step Verification on your Google account and create an [app password](https://myaccount.google.com/apppasswords)
4. Create a `.env` file:

```
GMAIL_ADDRESS=you@gmail.com
GMAIL_APP_PASSWORD=your16characterpassword
```

Some tools need extra setup, listed in their section.

---

## Cleanup Bot
Name a sender or subject, review what it found, confirm, and the emails move to Trash. Runs on Llama 3.2.

* Sender search: type a sender name to match by sender name or address
* Subject search: type `subject: xyz` to match subject lines
* Date filters: e.g. "first 100 emails from xyz" or "everything from xyz before 2025"
* Confirmation: lists every email it found and waits for a `yes`
* Protected emails: receipts, invoices, passwords, and verification codes are skipped by default
* Safety cap: 100 emails max per confirmation
* Quit with `no`, `quit`, or `exit`

```
python cleanup_bot/chat.py
```

---

## Job Tracker
Reads my job application emails and updates my Notion tracker. Rejections get applied on their own, everything else waits for me to approve. Runs on Qwen 2.5 7B.

* Auto rejections: clear rejections update the row by themselves
* Round aware: a row at `Round 1` that gets rejected becomes `Rejected after Round 1`
* Review queue: next rounds, offers, new applications and anything unclear wait for my approval
* Evidence: every suggestion shows the exact quote from the email it's based on
* Remembers: already handled emails are skipped, so running it again is fast and never acts twice
* Change log: every status change is saved so mistakes can be undone
* Dry run: `--dry-run` shows what it would do without changing anything
* Never deletes or marks emails as read

It only updates on its own when everything agrees: it's a rejection, the quote really is in the email, the company clearly matches one row, and that row isn't already Rejected or Offer. Next rounds always go to review because companies send a lot of emails per round.

**Extra setup**

1. Create a Notion integration and share your tracker database with it (database `...` menu → Connections)
2. Add to `.env`:

```
NOTION_TOKEN=your-notion-secret
NOTION_DATABASE_ID=your-database-id
```

3. Pick the model, then open a new terminal: `setx TRACKER_MODEL qwen2.5:7b`

The tracker needs `Company Name`, `Role / Position`, `Date Applied` and a `Status` select with: Prospect, Applied, OA, Round 1-3, Final Round, Offer, Rejected, Rejected after OA, Rejected after Round 1-3, Rejected after Final Round, No Response.

**Run**

```
python -m tracker.run --days 30 --dry-run
python -m tracker.run --days 30
python -m tracker.review
```

**Testing**

```
python -m scripts.run_eval
python -m pytest
```

On 53 hand-labeled emails from my inbox, Qwen 2.5 7B got 50/53 right and missed zero rejections. Llama 3.2 3B scored about the same but missed real rejections.

---

## Next Steps

* Search All Mail, not just the Inbox (both tools)
* Cleanup Bot: automatic unsubscribe using the `List-Unsubscribe` header
* Cleanup Bot: casual replies at the confirmation step (e.g. "delete the protected ones too, except the Navy Federal one")
* Job Tracker: count interviews instead of emails so I don't have to approve every round
* Job Tracker: an agent loop that can search my tracker and inbox for emails it can't match
* Try a hosted model (like Claude Haiku) on the same evals
* More tools
