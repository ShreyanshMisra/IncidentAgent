import os

from sqlalchemy import create_engine, text

engine = create_engine(os.environ["DATABASE_URL"], pool_size=20, max_overflow=20)


def find_venue(venue_id):
    with engine.connect() as conn:
        return conn.execute(text("SELECT name FROM venues WHERE id = :id"), {"id": venue_id}).first()


def find_event(event_id):
    with engine.connect() as conn:
        return conn.execute(text("SELECT title FROM events WHERE id = :id"), {"id": event_id}).first()
