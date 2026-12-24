# Job Search Agent
Three tools that help me run my job search: one finds new jobs, one keeps track of my applications, and one cleans up my Gmail.
Runs on Claude Haiku and Ollama

## Tools

* [Job Search Engine](#job-search-engine) (`fresh_jobs/`): reads thousands of company job boards and shows me only the new jobs that fit
* [Job Tracker](#job-tracker) (`tracker/`): reads my job application emails and keeps my Notion job tracker up to date
* [Cleanup Bot](#cleanup-bot) (`cleanup_bot/`): finds emails by sender or subject and moves them to Trash after I confirm

## How it works
The model only turns text (a job posting, an email, what I type) into structured labels. Everything else (searching, matching, deciding, writing) is plain Python, so the model never takes an action on its own.

## Setup

1. Install dependencies:

```
pip install -r requirements.txt
```

2. Create a `.env` file:

```
ANTHROPIC_API_KEY=your-key
GMAIL_ADDRESS=you@gmail.com
GMAIL_APP_PASSWORD=your16characterpassword
```

The job search engine only needs the Anthropic key. The Gmail tools need 2-Step Verification turned on and an [app password](https://myaccount.google.com/apppasswords).

Some tools need extra setup, listed in their section.

---

## Job Search Engine
Reads job boards straight from the companies instead of LinkedIn, filters out what doesn't fit me, and shows what's left on a local web page.

![Job list page](docs/job-page.jpg)

* Finds companies: collects them from Simplify, Y Combinator and VC portfolio sites, then finds each one's job board
* Reads four job board systems: Greenhouse, Lever, Ashby and Workday
* Free rules first: date, title and location rules drop about 96% of jobs before any AI is used
* AI only where it's needed: Claude Haiku sorts unclear titles, then reads the descriptions that are left
* Code makes the call: Haiku pulls out facts like years, clearance and type of work, and Python decides keep or drop
* Labels reposts: shows when a "new" job was really first posted
* Merges copies: the same job in five cities shows up once
* Web page: search, save, mark as applied (adds it to Notion) or not interested
* Cheap: a run over 600,000 postings from 2,400 job boards cost about $0.83 in AI

![Architecture](docs/architecture.png)

**Run**

```
python -m fresh_jobs discover
python -m fresh_jobs sync
python -m fresh_jobs sort
python -m fresh_jobs describe
python -m fresh_jobs judge
python -m fresh_jobs web
```

1. `discover`: finds new job boards and rechecks old ones (`discover check` only rechecks)
2. `sync`: reads every board and saves the jobs
3. `sort`: Haiku sorts the titles the rules weren't sure about
4. `describe`: gets the full descriptions
5. `judge`: Haiku reads them and code picks the keepers (`--batch` is half price but slower)
6. `web`: opens the job page. `new --since 7d` prints the same list in the terminal

`sort`, `describe`, `judge` and `new` look at the last 7 days unless I add `--since`, like `--since 2w`.

**Folders**

* `find/`: finds companies and reads their job boards
* `choose/`: the rules, the AI steps and the final picks
* `show/`: the terminal list and the web page
* `settings/`: my filter rules (`filters.toml`) and the companies I always check (`watchlist.csv`)
* `data/`: the SQLite database, created on the first sync and never pushed

---

## Job Tracker
Reads my job application emails and updates my Notion tracker. Rejections get applied on their own, everything else waits for me to approve. Runs on Claude Haiku, or any Ollama model.

* Auto rejections: clear rejections update the row by themselves
* Round aware: a row at `Round 1` that gets rejected becomes `Rejected after Round 1`
* Review queue: next rounds, offers, new applications and anything unclear wait for my approval
* Evidence: every suggestion shows the exact quote from the email it's based on
* Remembers: already handled emails are skipped, so running it again is fast and never acts twice
* Change log: every status change is saved so mistakes can be undone
* Dry run: `--dry-run` shows what it would do without changing anything
* Runs on its own: a daily scheduled run plus a weekly summary email of what changed and what needs me
* Never deletes or marks emails as read

It only updates on its own when everything agrees: it's a rejection, the quote really is in the email, the company clearly matches one row, and that row isn't already Rejected or Offer. Next rounds always go to review because companies send a lot of emails per round.

**Extra setup**

1. Create a Notion integration and share your tracker database with it (database `...` menu → Connections)
2. Add to `.env`:

```
NOTION_TOKEN=your-notion-secret
NOTION_DATABASE_ID=your-database-id
```

3. To use Ollama instead of Haiku, add `TRACKER_MODEL=qwen2.5:7b` to `.env`

The tracker needs `Company Name`, `Role / Position`, `Date Applied` and a `Status` select with: Prospect, Applied, OA, Round 1-3, Final Round, Offer, Rejected, Rejected after OA, Rejected after Round 1-3, Rejected after Final Round, No Response.

**Run**

```
python -m tracker run --days 30 --dry-run
python -m tracker run --days 30
python -m tracker review
python -m tracker summary --print
```

**Schedule it (Windows)**

`tracker.bat` runs any command and logs it to `logs/tracker.log`. I schedule `tracker.bat run` daily and `tracker.bat summary` weekly:

```
Register-ScheduledTask -TaskName "Email Agent Job Tracker" -Action (New-ScheduledTaskAction -Execute "C:\malv\Email-Chatbot\tracker.bat" -Argument "run") -Trigger (New-ScheduledTaskTrigger -Daily -At 9am) -Settings (New-ScheduledTaskSettingsSet -StartWhenAvailable)
Register-ScheduledTask -TaskName "Email Agent Weekly Summary" -Action (New-ScheduledTaskAction -Execute "C:\malv\Email-Chatbot\tracker.bat" -Argument "summary") -Trigger (New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At 10am) -Settings (New-ScheduledTaskSettingsSet -StartWhenAvailable)
```

**Testing**

```
python -m tracker eval
```

On 53 hand-labeled emails from my inbox, Claude Haiku got 52/53 right and Qwen 2.5 7B got 50/53, both with zero missed rejections. Llama 3.2 3B scored about the same but missed real rejections.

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

Needs [Ollama](https://ollama.com/):

```
ollama pull llama3.2:3b
python cleanup_bot/chat.py
```

---

## Next Steps

* Job Search Engine: read more job board systems (iCIMS, SmartRecruiters, Workable)
* Job Search Engine: hide jobs I already applied to
* Job Tracker: count interviews instead of emails so I don't have to approve every round
* Job Tracker and Cleanup Bot: search All Mail, not just the Inbox
* Cleanup Bot: automatic unsubscribe using the `List-Unsubscribe` header
