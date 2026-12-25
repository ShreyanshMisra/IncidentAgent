"""Build the sample service's git repository, with its real commit history.

    python make_repo.py OUTPUT_DIR
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

APP = '''from fastapi import FastAPI, HTTPException

from .db import find_event, find_venue
from .pricing import live_price

app = FastAPI()


@app.get("/venues/{venue_id}")
def venue(venue_id: int):
    row = find_venue(venue_id)
    if row is None:
        raise HTTPException(status_code=404)
    return {"id": venue_id, "name": row.name}


@app.get("/events/{event_id}")
def event(event_id: int):
    row = find_event(event_id)
    if row is None:
        raise HTTPException(status_code=404)
    return {"id": event_id, "title": row.title, "price": live_price(event_id)}
'''
DB = '''import os

from sqlalchemy import create_engine, text

engine = create_engine(os.environ["DATABASE_URL"], pool_size=20, max_overflow=20)


def find_venue(venue_id):
    with engine.connect() as conn:
        return conn.execute(text("SELECT name FROM venues WHERE id = :id"), {"id": venue_id}).first()


def find_event(event_id):
    with engine.connect() as conn:
        return conn.execute(text("SELECT title FROM events WHERE id = :id"), {"id": event_id}).first()
'''
PRICING = '''import os

import httpx

TIMEOUT_S = 1.0
client = httpx.Client(base_url=os.environ["PRICING_URL"], timeout=TIMEOUT_S)

# Tries before giving up on a price.
ATTEMPTS = 1


def live_price(event_id):
    """The current price, or None when pricing can't say. The page still loads without it."""
    for _ in range(ATTEMPTS):
        try:
            response = client.get(f"/prices/{event_id}")
            response.raise_for_status()
            return response.json()["amount"]
        except httpx.HTTPError:
            continue
    return None
'''
README = "# ticket-sales\n\nEvents, venues and live prices.\n"

BASE = {
    "README.md": README, "requirements.txt": "fastapi\nhttpx\nsqlalchemy\n",
    "src/__init__.py": "", "src/app.py": APP, "src/db.py": DB, "src/pricing.py": PRICING,
}
# (minutes before the recording, author, message, [(file, old, new)])
COMMITS = [
    (1510, "Priya Nair", "Retry pricing so a blip doesn't hide the price",
     [("src/pricing.py", "ATTEMPTS = 1", "ATTEMPTS = 3")]),
    (205, "Tom Reyes", "Show the venue's city",
     [("src/app.py", '"name": row.name}', '"name": row.name, "city": row.city}'),
      ("src/db.py", "SELECT name FROM", "SELECT name, city FROM")]),
    (96, "Lena Fischer", "Explain missing prices in the README",
     [("README.md", "live prices.\n", "live prices. A price is null when pricing is unavailable.\n")]),
    (41, "Sam Oduya", "Give slow pricing calls time to answer",
     [("src/pricing.py", "TIMEOUT_S = 1.0", "TIMEOUT_S = 4.0")]),
]


def build(out: Path, now: datetime) -> dict[str, str]:
    """Returns {commit message: sha}."""
    def git(*args: str, **env: str) -> str:
        return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=out, check=True, text=True,
                              capture_output=True, env={**os.environ, **env}).stdout.strip()

    def commit(minutes: int, author: str, message: str) -> None:
        when = (now - timedelta(minutes=minutes)).isoformat()
        email = f"{author.lower().replace(' ', '.')}@acme.example"
        git("add", "-A")
        git("commit", "-q", "-m", message, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when,
            GIT_AUTHOR_NAME=author, GIT_AUTHOR_EMAIL=email, GIT_COMMITTER_NAME=author, GIT_COMMITTER_EMAIL=email)

    out.mkdir(parents=True)
    git("init", "-q", "-b", "main")
    for path, body in BASE.items():
        (out / path).parent.mkdir(parents=True, exist_ok=True)
        (out / path).write_text(body)
    commit(4000, "Priya Nair", "Ticket sales API")
    git("tag", "last-week")
    for minutes, author, message, edits in COMMITS:
        for path, old, new in edits:
            text = (out / path).read_text()
            assert text.count(old) == 1, (path, old)
            (out / path).write_text(text.replace(old, new))
        commit(minutes, author, message)
    return dict(reversed(line.split(" ", 1)) for line in git("log", "--format=%h %s").splitlines())


if __name__ == "__main__":
    print(build(Path(sys.argv[1]), datetime.now(UTC)))
