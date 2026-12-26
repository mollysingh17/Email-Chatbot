import hashlib
import json
import os
import sqlite3
import subprocess
import threading
import time
import traceback
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).parent / "data" / "runs.db"
PARENT = "PARENT_RUN"
PRICES = {"claude-haiku-5-5": {"input": 0.10, "output": 0.50, "long_input": 0.50, "long_output": 2.50}}
LONG_PROMPT = 100_000
CACHE_READ = 0.1
CACHE_WRITE = 1.25

_lock = threading.RLock()
_here = ContextVar("step", default=None)
_run = None


def connect(path=None):
    path = Path(path or DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, check_same_thread=False, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("PRAGMA synchronous = NORMAL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            parent_run INTEGER,
            project TEXT,
            command TEXT,
            options TEXT,
            code_version TEXT,
            started_at TEXT,
            seconds REAL,
            status TEXT,
            error TEXT,
            details TEXT,
            counts TEXT
        );
        CREATE TABLE IF NOT EXISTS steps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER,
            parent_step INTEGER,
            kind TEXT,
            name TEXT,
            item TEXT,
            started_at TEXT,
            seconds REAL,
            status TEXT,
            error TEXT,
            details TEXT,
            counts TEXT,
            model TEXT,
            effort TEXT,
            prompt_version TEXT,
            request_id TEXT,
            input_tokens INTEGER,
            output_tokens INTEGER,
            cache_read_tokens INTEGER,
            cache_write_tokens INTEGER,
            cost REAL
        );
        CREATE INDEX IF NOT EXISTS steps_by_run ON steps (run_id);
        CREATE TABLE IF NOT EXISTS answers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER,
            made_at TEXT,
            stage TEXT,
            item TEXT,
            name TEXT,
            verdict TEXT,
            reason TEXT,
            facts TEXT,
            model TEXT
        );
        CREATE INDEX IF NOT EXISTS answers_by_item ON answers (item, stage);
        CREATE TABLE IF NOT EXISTS prompts (
            prompt_version TEXT PRIMARY KEY,
            first_used TEXT,
            wording TEXT
        );
    """)
    return db


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def code_version():
    def git(*words):
        return subprocess.run(["git", *words], cwd=Path(__file__).parent, capture_output=True, text=True, timeout=10).stdout.strip()
    try:
        return git("rev-parse", "--short", "HEAD") + ("+changes" if git("status", "--porcelain", "--untracked-files=no") else "")
    except (OSError, subprocess.SubprocessError):
        return ""


def explain(error):
    return f"{type(error).__name__}: {error}"[:500]


def trace(error):
    return "".join(traceback.format_exception(error))[-4000:]


def token_cost(model, tokens_in, tokens_out, cache_read=0, cache_write=0, share=1):
    price = PRICES.get(model)
    if not price:
        return None
    long = "long_" if tokens_in + cache_read + cache_write > LONG_PROMPT else ""
    paid_in = tokens_in + cache_read * CACHE_READ + cache_write * CACHE_WRITE
    return share * (paid_in * price[long + "input"] + tokens_out * price[long + "output"]) / 1_000_000


class Record:
    table = "steps"

    def __init__(self, db, row):
        self.db = db
        self.status = "ok"
        self.error = None
        self.details = None
        self.counts = {}
        self.extra = {}
        self.clock = time.perf_counter()
        self.id = self.write(
            f"INSERT INTO {self.table} ({', '.join(row)}, started_at, status) VALUES ({', '.join('?' * len(row))}, ?, 'running')",
            [*row.values(), now()])

    def write(self, sql, values):
        if self.db is None:
            return None
        with _lock:
            try:
                saved = self.db.execute(sql, values).lastrowid
                self.db.commit()
                return saved
            except sqlite3.Error as error:
                print(f"  (tracking could not save: {explain(error)})", flush=True)
                self.db = None

    def note(self, **values):
        with _lock:
            self.counts.update(values)

    def count(self, **values):
        with _lock:
            for name, value in values.items():
                self.counts[name] = self.counts.get(name, 0) + value

    def fail(self, error, status="failed"):
        self.status = status
        self.error = explain(error)
        self.details = trace(error)

    def finish(self):
        counts = {name: round(value, 3) if isinstance(value, float) else value for name, value in self.counts.items()}
        row = {"seconds": round(time.perf_counter() - self.clock, 3), "status": self.status, "error": self.error,
               "details": self.details, "counts": json.dumps(counts), **self.extra}
        self.write(f"UPDATE {self.table} SET {', '.join(f'{name} = ?' for name in row)} WHERE id = ?", [*row.values(), self.id])

    def answer(self, message, params, retries=0, share=1):
        usage = message.usage
        settings = params.get("output_config") or {}
        prompt = json.dumps([params.get("system"), settings.get("format")], sort_keys=True)
        read, written = usage.cache_read_input_tokens or 0, usage.cache_creation_input_tokens or 0
        self.extra = {
            "model": params["model"], "effort": settings.get("effort"),
            "prompt_version": hashlib.sha256(prompt.encode()).hexdigest()[:8],
            "request_id": getattr(message, "_request_id", None),
            "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
            "cache_read_tokens": read, "cache_write_tokens": written,
            "cost": token_cost(params["model"], usage.input_tokens, usage.output_tokens, read, written, share),
        }
        if retries:
            self.note(retries=retries)


class Run(Record):
    table = "runs"
    step = None


@contextmanager
def run(project, command, options=()):
    global _run
    try:
        db = connect()
    except (sqlite3.Error, OSError) as error:
        print(f"  (tracking is off for this run: {explain(error)})", flush=True)
        db = None
    current = Run(db, {"parent_run": os.environ.get(PARENT), "project": project, "command": command,
                       "options": " ".join(options), "code_version": code_version()})
    before, _run = _run, current
    outer = os.environ.get(PARENT)
    if current.id:
        os.environ[PARENT] = str(current.id)
    try:
        yield current
    except BaseException as error:
        current.fail(error, "stopped" if isinstance(error, KeyboardInterrupt) else "failed")
        raise
    finally:
        current.finish()
        _run = before
        os.environ.pop(PARENT, None)
        if outer:
            os.environ[PARENT] = outer
        if current.db:
            current.db.close()
            print(f"\nSaved as run {current.id}. To see it: python -m shared.show_runs {current.id}", flush=True)


def here():
    return _here.get() or (_run and (_run.step or _run))


@contextmanager
def step(name, item="", kind="step"):
    parent = here()
    db = _run.db if _run else None
    current = Record(db, {"run_id": _run.id if _run else None, "parent_step": parent.id if parent is not _run else None,
                          "kind": kind, "name": name, "item": item})
    token = _here.set(current)
    in_main = _run and threading.current_thread() is threading.main_thread()
    if in_main:
        outer, _run.step = _run.step, current
    try:
        yield current
    except BaseException as error:
        current.fail(error, "stopped" if isinstance(error, KeyboardInterrupt) else "failed")
        raise
    finally:
        current.finish()
        _here.reset(token)
        if in_main and _run:
            _run.step = outer


def note(**values):
    if here():
        here().note(**values)


def count(**values):
    if here():
        here().count(**values)


def save_prompt(prompt_version, wording):
    if _run:
        _run.write("INSERT OR IGNORE INTO prompts (prompt_version, first_used, wording) VALUES (?, ?, ?)", [prompt_version, now(), wording])


def save_answer(stage, item, name, verdict, reason, facts, model):
    if _run:
        _run.write("INSERT INTO answers (run_id, made_at, stage, item, name, verdict, reason, facts, model) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   [_run.id, now(), stage, item, name, verdict, reason, facts, model])


def save_old_answers(rows):
    if not _run or _run.db is None:
        return
    with _lock:
        try:
            _run.db.executemany("""INSERT INTO answers (made_at, stage, item, name, verdict, reason, facts, model)
                                   SELECT ?, ?, ?, ?, ?, ?, ?, ?
                                   WHERE NOT EXISTS (SELECT 1 FROM answers WHERE item = ? AND stage = ?)""",
                                ((*row, row[2], row[1]) for row in rows))
            _run.db.commit()
        except sqlite3.Error as error:
            print(f"  (tracking could not save the old answers: {explain(error)})", flush=True)


def ask(client, name, item, read, wording=None, **params):
    with step(name, item, kind="ai") as current:
        raw = client.messages.with_raw_response.create(**params)
        message = raw.parse()
        current.answer(message, params, raw.retries_taken)
        if wording:
            save_prompt(current.extra["prompt_version"], wording)
        return read(message), message.usage