import json
import os
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import anthropic
from dotenv import load_dotenv

from fresh_jobs.choose.picks import final_picks
from fresh_jobs.choose.sorter import PROFILE
from fresh_jobs.store import DATA, SETTINGS, connect, save_judgment
from shared import runs

load_dotenv()

MODEL = os.getenv("FRESH_JOBS_MODEL", "claude-haiku-5-5")
WORKERS = 12
MAX_YEARS = 2
PAY_FLOOR = 200000
GOOD_WORK = {"backend_fullstack", "general_software", "embedded", "ai_ml", "data_infra", "forward_deployed", "quant_dev"}
DEV = "--dev" in sys.argv
REDO_REASONS = sys.argv[sys.argv.index("--redo-reason") + 1].split(",") if "--redo-reason" in sys.argv else []
EFFORT = sys.argv[sys.argv.index("--effort") + 1] if "--effort" in sys.argv else "low"
SAMPLE = int(sys.argv[sys.argv.index("--sample") + 1]) if "--sample" in sys.argv else 0
BATCH = "--batch" in sys.argv
BATCH_FILE = DATA / "batch.json"
OUTPUT_FILE = DATA / "judged.txt"
BACKGROUND_FILE = SETTINGS / "background.txt"
BACKGROUND = BACKGROUND_FILE.read_text(encoding="utf-8").strip() if BACKGROUND_FILE.exists() else ""

INSTRUCTIONS = PROFILE + (f"\n\nHer background:\n{BACKGROUND}" if BACKGROUND else "") + """

You get one job posting: company, title, and the description. Company blurbs, pay, benefits, legal text, and preferred or nice-to-have sections have already been removed. Fill in the facts below from what the description actually says, not from the title alone.

Where requirements live: postings put requirements under many different headings, for example "Requirements", "Qualifications", "Basic Qualifications", "What you'll need", "What we're looking for", "About you", "Who you are", "You might thrive in this role if you", "You may be a good fit if". Treat every one of these as required. Only lines or sections clearly marked optional are optional: "preferred", "nice to have", "bonus", "a plus", "we'd love", "extra credit".

min_years: the fewest years of work experience the posting requires from someone with only a bachelor's degree.
- Read every required section, including ones with friendly headings like "You might thrive in this role if you".
- A range means its lower end: "2-4 years" is 2, "1 to 3 years" is 1.
- "Bachelor's and N years" means N. "Bachelor's, or N years of experience in place of a degree" means 0 for that line only, because the degree alone is enough. Other required lines that ask for years still count.
- "Bachelor's and 3 years, or master's and 1 year" means 3, the bachelor's path.
- Years asked for one skill or tool ("3+ years of Python") count too. If required lines give different numbers, use the biggest.
- "0-2 years", "new grad", "recent graduate", or no number at all means 0.
- Ignore numbers in optional sections and in sentences about the company or the team.

level: the lowest level this posting will hire at.
- entry: new grad, junior, associate, level I or II, early career, or 0 to 2 years of experience.
- experienced: the posting explicitly expects someone past early career. Only these count: the role itself is called senior, staff, principal, or lead; mentoring or leading other engineers is part of the job; setting the technical direction of a team; a founding or early hire; a "proven", "strong", or "extensive" track record; deep or expert knowledge of a field; a research record or publications.
- These do NOT make a role experienced: a record of strong work that can be shown through academic work, research projects, or internships (that wording invites students and new grads), owning features or a system, taking part in or leading code reviews, "experience with X" or "experience building X in production", general problem-solving skills, and template lines a company puts on every posting (for example "we need an experienced engineer like you").
- Title words like new grad, junior, associate, entry, early career, graduate, I, or II are strong signs of entry, and they win over general praise in the text.
- "Proven" or "strong" only counts when it describes a track record of results, for example "proven track record of shipping large systems" or "strong experience leading projects". Phrases about attitude or learning, such as "proven ability to learn" or "strong desire to grow", do not count.
- Marketing words in the body ("talented", "world-class", "rockstar") and a stray "Sr." in a company blurb are not level signs.
- When one posting covers several levels ("Associate or Experienced", "Level 2 or 3", "Engineer I/II"), answer for the lowest one.
- When stated years and the wording disagree, trust the years.

degree: the lowest degree the posting requires.
- bachelors_or_less: a bachelor's degree, any degree, or no degree mentioned. Also when a master's or PhD is only preferred, or is one option next to a bachelor's path.
- masters: a master's degree is required and no bachelor's-only path is offered.
- phd: a PhD is required and no bachelor's or master's path is offered.

clearance_quote: copy, word for word and in full, the one line that says whether the candidate must already hold a security clearance or can get one after being hired. This is usually a line in the requirements list, or a status field like "Security Clearance Status". Do not pick a field that only names the clearance type or level (for example "Clearance Type: Secret") when another line says whether it is needed already. Skip lines under optional sections. Use "" if no clearance is mentioned.

internship: true if this is an internship or co-op, false otherwise.

work: the main kind of work, judged from the day-to-day duties, not the title.
- First decide whether building software is a main part of the job: designing, writing, or changing code, models, data pipelines, or infrastructure automation. If the duties never mention any of these, do not pick backend_fullstack, general_software, embedded, ai_ml, data_infra, forward_deployed, or quant_dev. Words like "automation", "systems", "controls", "technical solutions", or "application design" do not mean software by themselves.
- If the posting has almost no duties but the title is a software job, such as software engineer or developer, treat it as building software.
- backend_fullstack: backend, full stack, APIs, web or cloud applications.
- general_software: general software development where the posting doesn't say more (design, code, test, integrate software).
- embedded: embedded, real-time, avionics, firmware, device or defense system software development. Diagnostic, driver, firmware, or other low-level system software that the job designs and writes is embedded, even when it is used for bring-up, manufacturing, or failure analysis. Software for test stations, test equipment, or instrument control is test, not embedded.
- ai_ml: AI or ML engineering, applied AI, agents, data science that builds models.
- data_infra: data engineering, data pipelines, platform or infrastructure engineering, DevOps, SRE. Also computer systems work: GPU or compute cluster architecture, bring-up, and performance, and distributed systems, when the job also builds tools, automation, or software for them.
- forward_deployed: forward deployed or customer-embedded software engineering.
- quant_dev: quant developer or trading systems software.
- test: testing, validation, QA, or software whose main job is testing other products, such as test equipment or test automation. Software that runs a manufacturing or production line (data collection, calibration, monitoring, hardware control) is software, not test.
- systems_analysis: systems engineering in the requirements sense: requirements, trade studies, interface specifications, mission or performance analysis, trajectory design, and system-level design where little of the job is writing code. Work on computer systems (servers, GPU clusters, datacenters, distributed systems) is not systems_analysis.
- When the main output is production software, flight software, or software tools, it is software even on an analysis or GNC team: building analysis tools and pipelines, or implementing tracking, state estimation, guidance, or simulation algorithms as C++ or Python code counts as general_software.
- When code is mainly a tool for design and analysis, it is systems_analysis: control, dynamics, trajectory, or GNC design and analysis done mainly in MATLAB or Simulink, or a role whose required qualifications ask for control systems, orbital mechanics, or classical dynamics experience.
- hardware: hardware, RF, electrical, mechanical, lab work. Also controls and industrial automation engineering for plants, factories, power, or water: control panels, PLC, DCS, SCADA, or HMI setup, commissioning, and site or factory acceptance tests, even when it includes configuring or programming that equipment.
- cybersecurity: security itself is the main subject of the job. This covers security engineering, detection and response, threat hunting, penetration testing, vulnerability or malware analysis, security operations, and writing software or tools meant for cyber defense or cyber offense. It does not cover normal software work that touches security: login, identity, access, privacy, or fraud features of a product, writing secure code, or needing a security clearance. Those jobs keep their own kind of work.
- frontend_mobile: mostly frontend UI or mobile apps.
- it_or_support: IT, networks, system administration, help desk, support, configuration management, and datacenter, facility, or hardware fleet operations with on-call incident response, even when it includes scripting or automation. Also jobs that are mostly resolving trouble tickets, production support, or installing and configuring existing applications, even when the title says software engineer and some coding is listed. A software job that builds new features and also fixes bugs or shares on-call duty is not it_or_support.
- business: business or data analysis, reporting, consulting, sales, marketing, communications, project or program work, and compliance, audit, or governance programs.
- When the required experience is in a non-software field (marketing, communications, sales, compliance, audit, or governance), it is business, even when the job builds automations, agents, or integrations for that team.
"""

DEV_INSTRUCTIONS = """
years_quote: copy, word for word, the line that gives min_years. Use "" if no years are stated.

level_quote: copy, word for word, the words that decided the level. Use "" if nothing stood out.

reason: one short sentence that explains the facts, for example "Backend Java role, needs 2 years, clearance obtainable after hire"."""

FACTS = {
    "min_years": {"type": "integer"},
    "level": {"type": "string", "enum": ["entry", "experienced"]},
    "degree": {"type": "string", "enum": ["bachelors_or_less", "masters", "phd"]},
    "clearance_quote": {"type": "string"},
    "internship": {"type": "boolean"},
    "work": {
        "type": "string",
        "enum": ["backend_fullstack", "general_software", "embedded", "ai_ml", "data_infra", "forward_deployed",
                 "quant_dev", "test", "systems_analysis", "hardware", "cybersecurity", "frontend_mobile", "it_or_support", "business"],
    },
}
DEV_FACTS = {
    "years_quote": {"type": "string"},
    "level_quote": {"type": "string"},
    "reason": {"type": "string"},
}
PROPERTIES = {**FACTS, **DEV_FACTS} if DEV else FACTS
SCHEMA = {
    "type": "object",
    "properties": PROPERTIES,
    "required": list(PROPERTIES),
    "additionalProperties": False,
}
SYSTEM = INSTRUCTIONS + DEV_INSTRUCTIONS if DEV else INSTRUCTIONS

BOILERPLATE = re.compile(
    r"^(?!.*description\s*:?$)(about (?!(the |this )?(role|team|job|position|you|opportunity|work)\b)[\w&.,' -]{2,40}"
    r"|who we are|who are we\??|how we('|’)re different|what makes .{2,30} special\??|why\b.*|life at .{2,30}|our (values|culture|mission|story|benefits|commitment)\b.*|belonging at .*"
    r"|(compensation|pay|salary|total rewards|benefits|perks|equity)\b.*|.*\b(pay|salary|compensation) (range|grade)\b.*|.*\bsalary\b.*|\$.*|level \d+ ?: ?\$.*"
    r"|(what )?we (can )?offer.*|some of our competitive benefits.*|.*offer package:?|your greatest work is ahead!?"
    r"|preferred\b.*|.*qualifications we prefer.*|we prefer|nice[- ](if|to)[- ](you )?ha(ve|ves)\b.*|bonus\b.*|ways to stand out.*|what sets you apart|extra credit|(\w+ )?desired\b.*"
    r"|equal (employment )?opportunity.*|eeo.*|commitment to non-?discrimination|identity statement|diversity.*|inclusion.*"
    r"|candidate ai usage policy|a note on ai|.*accommodations?\b.*|(applicant |data )?privacy.*|.*recruitment scams.*|fraudulent employment offers"
    r"|learn more (&|and) apply now.*|come work with us!?|unleash your potential|posting statement|our identity verification process"
    r"|drug free workplace|conflict of interest|right to work statement|.*e ?[–-] ?verify.*|export control requirement|itar requirements|safety sensitive|u\.s\. citizen, u\.s\. person.*"
    r"|relocation.*|work model|logistics|original posting|skills assessment|codevue coding challenge|visa sponsorship|visa|transcripts"
    r"|company|date posted|country|locations?|work locations?|available locations|additional work locations|shift|scheduled weekly hours|type of requisition"
    r"|travel( required)?|contingent upon award program|vetting|compliance|additional information|flexible working|referral instructions|other notices|#.*)\s*:?$",
    re.I,
)
EEO = re.compile(r"compensation range|on target earnings|equal opportunity employer|without regard to (race|age|sex)|regardless of (race|age|sex)|protected veteran|reasonable accommodation|fair chance (act|ordinance)|e-verify|pay transparency", re.I)


def is_heading(line, previous_blank):
    text = line.strip()
    if not text or text.startswith(("-", "•")) or len(text) > 70:
        return False
    return text.endswith(":") or (previous_blank and len(text.split()) <= 8 and not text.endswith((".", ",", ";")))


def trim(description):
    kept = []
    skipping = False
    previous_blank = True
    for line in description.splitlines():
        if is_heading(line, previous_blank):
            skipping = bool(BOILERPLATE.match(line.strip()))
        if not skipping and not EEO.search(line):
            kept.append(line)
        previous_blank = not line.strip()
    text = re.sub(r"(?m)^[ \t]*([-•])[ \t]*\n\s*", "- ", "\n".join(kept))
    return re.sub(r"\n\s*\n+", "\n", text).strip()


AMOUNT = r"\$\s?(\d{2,3}(?:,\d{3})(?:\.\d{2})?|\d{2,3}(?:\.\d+)?\s?[kK])"
PAY_RANGE = re.compile(AMOUNT + r"\s*(?:-|–|—|to)\s*(?:USD\s*)?" + AMOUNT)


def dollars(text):
    text = text.replace(",", "").replace(" ", "")
    if text[-1] in "kK":
        return int(float(text[:-1]) * 1000)
    return int(float(text))


def pay_too_high(description):
    lows = [dollars(m.group(1)) for m in PAY_RANGE.finditer(description)]
    lows = [low for low in lows if low >= 20000]
    if lows and min(lows) >= PAY_FLOOR:
        return f"pay starts at ${min(lows) // 1000}k"
    return None


YEARS = re.compile(r"(?<!\d)(?<!\.)(?<!\$)(\d{1,2})(?!\d)\s*\+?\s*(?:(?:-|–|to)\s*\d{1,2}\s*\+?\s*)?(?:or more\s+)?years?\b[^.\n]{0,80}\bexperience", re.I)
NOT_HARD = re.compile(r"in lieu|instead of|equivalent|without a (bachelor|degree)|\bor\b[^.\n]{0,30}\d+\s*\+?\s*years|master|ph\.?d|doctor"
                      r"|preferred|ideally|nice to|bonus|\bplus\b|\bour\b|\bwe\b|brings|history", re.I)


LEVEL_LINE = re.compile(r"^\W*(level|grade|band)\s*[0-9IVX]+\b", re.I)


def stated_years(description):
    most = 0
    levels = []
    for line in trim(description).splitlines():
        if NOT_HARD.search(line):
            continue
        found = [int(m.group(1)) for m in YEARS.finditer(line)]
        if found and LEVEL_LINE.match(line):
            levels.append(min(found))
        elif found:
            most = max(most, min(found))
    if levels:
        most = max(most, min(levels))
    return most


def years_too_many(description):
    most = stated_years(description)
    return f"needs {most} years (code)" if most > MAX_YEARS else None


def code_drop(description):
    return pay_too_high(description) or years_too_many(description)


_client = None


def client():
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
    return _client


def request_params(job, effort=EFFORT):
    posting = f"Company: {job['company']}\nTitle: {job['title']}\n\n{trim(job['description'])}"
    return {
        "model": MODEL,
        "max_tokens": 4000,
        "system": [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
        "messages": [{"role": "user", "content": posting}],
        "output_config": {"effort": effort, "format": {"type": "json_schema", "schema": SCHEMA}},
    }


def read_facts(message):
    if message.stop_reason != "end_turn":
        raise RuntimeError(f"Claude stopped early ({message.stop_reason})")
    text = next(b.text for b in message.content if b.type == "text")
    return json.loads(text)


def ask_claude(job, effort=EFFORT):
    return runs.ask(client(), "judge job", f"{job['ats']}: {job['job_id']}", read_facts, **request_params(job, effort))


INTERN_WORD = re.compile(r"\bintern|\bco-?op\b|summer", re.I)
GRAD_WORD = re.compile(r"new (college )?grad|recent grad|early career|graduate program|university grad", re.I)
ENTRY_WORD = re.compile(r"(?i:\bjunior\b|\bjr\b|\bassociate\b|\bentry\b|new (college )?grad)|\b(I|II|1|2)\b")
SOFT_DROPS = ("internship", "experienced role")


def contradicts_title(title, reason):
    if reason == "internship":
        return bool(GRAD_WORD.search(title)) and not INTERN_WORD.search(title)
    if reason.startswith("experienced role"):
        return bool(ENTRY_WORD.search(title))
    return False


def needs_second_look(facts, job):
    verdict, reason = decide(facts, job["description"])
    if verdict != "drop" or not reason.startswith(SOFT_DROPS):
        return None
    return reason if contradicts_title(job["title"], reason) else None


def judge_job(job):
    facts, usage = ask_claude(job)
    first_reason = needs_second_look(facts, job)
    if not first_reason:
        return facts, [usage]
    second, second_usage = ask_claude(job, "medium")
    second["first_reason"] = first_reason
    return second, [usage, second_usage]


NUMBER_WORDS = {"zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
                "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10"}


STATUS_LINE = re.compile(r"Security Clearance Status\s*:?\s*([^\n]+)", re.I)
NO_CLEARANCE = re.compile(r"not required|not require|no clearance|(^|:)\s*none\b|^n/?a$", re.I)
TYPE_ONLY = re.compile(r"^\W*(security )?clearance type\s*:", re.I)
CLEARANCE_WORD = re.compile(r"clearance|secret|\bts\b|\bsci\b|polygraph|\bpoly\b|public trust|suitability|background investigation|sf-?85", re.I)
LEVEL_WORD = re.compile(r"secret|\bts\b|\bsci\b|polygraph|\bpoly\b", re.I)
CLAUSES = re.compile(r"(?-i:(?<=[a-z0-9)]))\.(?=\s)|[;,(:]|\bwith\b|\bas well as\b|\band\b(?!\s+(be\s+|is\s+)?(maintain|able|hold))", re.I)
OPTIONAL = re.compile(r"preferred|desired|a plus|nice to have|bonus|considered active|\bmay (provide|be|have)\b", re.I)
GET_LATER = re.compile(r"obtain|eligib(?!ility requirements)|interim|post[- ]?start|post[- ]?hire|after (day|hire|hiring)|clearable|acquire|achieve|sponsor", re.I)
OR_LATER = re.compile(r"\bor\b.*(" + GET_LATER.pattern + ")", re.I)
HOLD_NOW = re.compile(r"\bactive\b|existing|current|possess|transferable|\bhold|\bha(s|ve)\b(?!\s+(the\s+)?(ability|capability))"
                      r"|time of (application|hire)|on day (1|one)\b|to be considered|for consideration|upon application"
                      r"|to start|pre[- ]?start|in[- ]scope|mandatory", re.I)


def clearance_line(facts, description):
    match = STATUS_LINE.search(description)
    if match and match.group(1).strip():
        return match.group(1).strip()
    return facts.get("clearance_quote", "").strip()


def clause_level(clause, later):
    hold = HOLD_NOW.search(clause)
    get = GET_LATER.search(clause)
    if get and (OR_LATER.search(clause) or not hold or get.start() < hold.start()):
        return "later"
    if hold and CLEARANCE_WORD.search(clause):
        return "hold"
    if LEVEL_WORD.search(clause) and not later:
        return "hold"
    return None


def clearance_level(line):
    if not line or NO_CLEARANCE.search(line):
        return "none"
    if re.search(r"after day (1|one)\b", line, re.I):
        return "get_after_hire"
    if TYPE_ONLY.search(line) and not HOLD_NOW.search(line):
        return "get_after_hire"
    later = False
    for clause in CLAUSES.split(line):
        if not clause or OPTIONAL.search(clause):
            continue
        level = clause_level(clause, later)
        if level == "hold":
            return "must_hold_on_day_1"
        if level == "later":
            later = True
    return "get_after_hire" if later or CLEARANCE_WORD.search(line) else "none"


def squash(text):
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", text.lower()).split())


def proof_problems(facts, description):
    text = squash(description)
    problems = []
    years_quote = squash(facts["years_quote"])
    if facts["min_years"] > 0:
        if not years_quote or years_quote not in text:
            problems.append("years quote not in posting")
        elif str(facts["min_years"]) not in [NUMBER_WORDS.get(word, word) for word in years_quote.split()]:
            problems.append("years quote has a different number")
    clearance_quote = squash(facts["clearance_quote"])
    if clearance_quote and clearance_quote not in text:
        problems.append("clearance quote not in posting")
    return problems


def decide(facts, description):
    early = code_drop(description)
    if early:
        return "drop", early
    problems = proof_problems(facts, description) if "years_quote" in facts else []
    if problems:
        return "keep", "CHECK: " + ", ".join(problems)
    if facts["internship"]:
        return "drop", "internship"
    if facts["min_years"] > MAX_YEARS:
        return "drop", f"needs {facts['min_years']} years"
    if facts.get("degree", "bachelors_or_less") != "bachelors_or_less":
        return "drop", "needs a master's or PhD"
    if facts.get("level") == "experienced":
        years = max(facts["min_years"], stated_years(description))
        if years == 0:
            return "drop", "experienced role, no years given"
        if years >= 2:
            return "drop", "experienced role, 2 years"
    if clearance_level(clearance_line(facts, description)) == "must_hold_on_day_1":
        return "drop", "needs an active clearance already"
    if facts["work"] not in GOOD_WORK:
        return "drop", f"mostly {facts['work'].replace('_', ' ')} work"
    return "keep", "passes"


def safe_ask(job):
    try:
        return judge_job(job)
    except Exception as e:
        return e, None


def group_copies(todo):
    groups = {}
    for job in todo:
        key = (job["company"], job["title"], trim(job["description"]))
        groups.setdefault(key, []).append(job)
    return list(groups.values())


def save_group(db, group, facts, model):
    kept = 0
    for job in group:
        verdict, reason = decide(facts, job["description"])
        save_judgment(db, job, verdict, reason, json.dumps(facts), model)
        kept += verdict == "keep"
    return kept, len(group) - kept


def submit_batch(groups):
    requests = [{"custom_id": f"job-{i}", "params": request_params(group[0])} for i, group in enumerate(groups)]
    batch = client().messages.batches.create(requests=requests)
    with open(BATCH_FILE, "w", encoding="utf-8") as f:
        json.dump({"id": batch.id, "groups": [[[job["ats"], job["job_id"]] for job in group] for group in groups]}, f)
    print(f"Sent batch {batch.id} with {len(groups)} postings (saved in {BATCH_FILE.name})")


def collect_batch(db, picks):
    with open(BATCH_FILE, encoding="utf-8") as f:
        saved = json.load(f)
    by_key = {(j["ats"], j["job_id"]): j for j in picks}
    groups = [[by_key[tuple(key)] for key in group if tuple(key) in by_key] for group in saved["groups"]]
    while True:
        batch = client().messages.batches.retrieve(saved["id"])
        counts = batch.request_counts
        if batch.processing_status == "ended":
            break
        print(f"  waiting: {counts.succeeded + counts.errored} of {len(groups)} done")
        time.sleep(30)
    kept = dropped = failed = tokens_in = tokens_out = cache_read = cache_write = 0
    for result in client().messages.batches.results(saved["id"]):
        group = groups[int(result.custom_id.split("-")[1])]
        if not group:
            continue
        try:
            if result.result.type != "succeeded":
                raise RuntimeError(result.result.type)
            message = result.result.message
            with runs.step("judge job (batch)", f"{group[0]['ats']}: {group[0]['job_id']}", kind="ai") as step:
                step.answer(message, request_params(group[0]), share=0.5)
                facts = read_facts(message)
        except Exception as e:
            failed += len(group)
            print(f"  failed: {group[0]['company']}: {group[0]['title']} ({e})")
            continue
        usage = message.usage
        tokens_in += usage.input_tokens
        tokens_out += usage.output_tokens
        cache_read += usage.cache_read_input_tokens or 0
        cache_write += usage.cache_creation_input_tokens or 0
        k, d = save_group(db, group, facts, MODEL)
        kept += k
        dropped += d
    db.commit()
    BATCH_FILE.unlink()
    runs.note(judge_kept=kept, judge_dropped=dropped, judge_failed=failed)
    print(f"Kept {kept}, dropped {dropped}" + (f", {failed} failed (the next run tries them again)" if failed else ""))
    print(f"Tokens: {tokens_in} in, {cache_read} read from cache, {cache_write} written to cache, {tokens_out} out")
    cost = (tokens_in * 0.10 + cache_read * 0.01 + cache_write * 0.125 + tokens_out * 0.50) / 2 / 1_000_000
    print(f"Cost: about ${cost:.2f} (batch price)")
    return {job["job_id"] for group in groups for job in group}


def write_report(db, only=None):
    picks, _ = final_picks(db)
    judged = [j for j in picks if j["desc_verdict"] and (only is None or j["job_id"] in only)]
    judged.sort(key=lambda j: (j["desc_verdict"] != "keep", j["desc_reason"], j["company"], j["title"]))
    counts = Counter((j["desc_verdict"], j["desc_reason"]) for j in judged)
    kept = sum(1 for j in judged if j["desc_verdict"] == "keep")
    with open(OUTPUT_FILE, "w", encoding="utf-8-sig") as f:
        f.write(f"KEEP {kept}   DROP {len(judged) - kept}\n\n")
        for (verdict, reason), count in counts.most_common():
            f.write(f"  {count:4}  {verdict.upper():5} {reason}\n")
        f.write("\nverdict  reason                     yrs  level        clearance          work              area        job\n")
        for job in judged:
            facts = json.loads(job["desc_facts"])
            f.write(f"{job['desc_verdict'].upper():8} {job['desc_reason'][:26]:26} {facts.get('min_years', ''):3}  {facts.get('level', ''):12} "
                    f"{clearance_level(clearance_line(facts, job['description'])):18} {facts.get('work', ''):17} {job['check']['area'][:11]:11} "
                    f"{job['company']}: {job['title']}\n")
            if facts.get("years_quote"):
                f.write(f"{'':9}years: \"{facts['years_quote'][:140]}\"\n")
            if facts.get("level_quote"):
                f.write(f"{'':9}level: \"{facts['level_quote'][:140]}\"\n")
            if facts.get("first_reason"):
                f.write(f"{'':9}second look: first answer was \"{facts['first_reason']}\"\n")
            line = clearance_line(facts, job["description"])
            if line:
                f.write(f"{'':9}clearance: \"{line[:140]}\"\n")
    return len(judged)


def judge():
    db = connect()
    if "--redo" in sys.argv:
        db.execute("UPDATE jobs SET desc_verdict = NULL, desc_reason = NULL, desc_facts = NULL, "
                   "desc_model = NULL, desc_at = NULL")
        db.commit()
        print("Cleared all old description verdicts")
    picks, _ = final_picks(db)
    if BATCH_FILE.exists():
        print(f"Found an unfinished batch in {BATCH_FILE.name}, collecting it first")
        ids = collect_batch(db, picks)
        print(f"Wrote {write_report(db, ids)} judged jobs to {OUTPUT_FILE.name}")
        return
    if "--recheck" in sys.argv:
        judged = [j for j in picks if j["desc_facts"]]
        for job in judged:
            verdict, reason = decide(json.loads(job["desc_facts"]), job["description"])
            save_judgment(db, job, verdict, reason, job["desc_facts"], job["desc_model"])
        db.commit()
        print(f"Rechecked {len(judged)} jobs with the current rules, no AI calls")
        print(f"Wrote {write_report(db)} judged jobs to {OUTPUT_FILE.name}")
        return
    if REDO_REASONS:
        todo = [j for j in picks if j["description"] and j["desc_reason"] and any(r in j["desc_reason"] for r in REDO_REASONS)]
        print(f"Re-judging {len(todo)} jobs whose reason contains: {', '.join(REDO_REASONS)}")
    elif SAMPLE:
        described = sorted((j for j in picks if j["description"]), key=lambda j: (j["company"], j["title"], j["job_id"]))
        step = max(1, len(described) // SAMPLE)
        todo = described[::step][:SAMPLE]
        print(f"Sample mode: re-judging {len(todo)} jobs spread across all companies")
    else:
        todo = [j for j in picks if j["description"] and not j["desc_verdict"]]
    skipped = 0
    for job in todo:
        reason = code_drop(job["description"])
        if reason:
            save_judgment(db, job, "drop", reason, "{}", "rule")
            skipped += 1
    db.commit()
    sample_ids = {j["job_id"] for j in todo} if SAMPLE or REDO_REASONS else None
    todo = [j for j in todo if not code_drop(j["description"])]
    runs.note(dropped_before_ai=skipped, judged_jobs=len(todo))
    print(f"Dropped {skipped} jobs in code (pay starts at ${PAY_FLOOR // 1000}k+ or clearly needs 3+ years), no AI needed")
    groups = group_copies(todo)
    print(f"{len(todo)} jobs to judge ({len(groups)} unique postings, copies share one answer) with {MODEL}, effort {EFFORT}"
          + (" (dev mode: quotes and reasons)" if DEV else ""))
    if not todo:
        print(f"Wrote {write_report(db, sample_ids)} judged jobs to {OUTPUT_FILE.name}")
        return
    if BATCH:
        submit_batch(groups)
        ids = collect_batch(db, picks)
        print(f"Wrote {write_report(db, ids if sample_ids is not None else None)} judged jobs to {OUTPUT_FILE.name}")
        return
    kept = dropped = failed = tokens_in = tokens_out = cache_read = cache_write = second_looks = rescued = 0
    with ThreadPoolExecutor(WORKERS) as pool:
        for done, (group, (facts, usages)) in enumerate(zip(groups, pool.map(safe_ask, [g[0] for g in groups])), start=1):
            if done % 10 == 0:
                print(f"  {done} of {len(groups)} done")
            if isinstance(facts, Exception):
                failed += len(group)
                print(f"  failed: {group[0]['company']}: {group[0]['title']} ({type(facts).__name__})")
                continue
            for usage in usages:
                tokens_in += usage.input_tokens
                tokens_out += usage.output_tokens
                cache_read += usage.cache_read_input_tokens or 0
                cache_write += usage.cache_creation_input_tokens or 0
            k, d = save_group(db, group, facts, MODEL)
            db.commit()
            kept += k
            dropped += d
            if facts.get("first_reason"):
                second_looks += 1
                rescued += decide(facts, group[0]["description"])[0] == "keep"
    print(f"Kept {kept}, dropped {dropped}" + (f", {failed} failed (the next run tries them again)" if failed else ""))
    runs.note(judge_kept=kept, judge_dropped=dropped, judge_failed=failed, second_looks=second_looks, rescued=rescued)
    print(f"Second looks: {second_looks} postings asked again at medium effort, {rescued} changed to keep")
    print(f"Tokens: {tokens_in} in, {cache_read} read from cache, {cache_write} written to cache, {tokens_out} out")
    cost = (tokens_in * 0.10 + cache_read * 0.01 + cache_write * 0.125 + tokens_out * 0.50) / 1_000_000
    print(f"Cost: about ${cost:.2f}")
    print(f"Wrote {write_report(db, sample_ids)} judged jobs to {OUTPUT_FILE.name}")
