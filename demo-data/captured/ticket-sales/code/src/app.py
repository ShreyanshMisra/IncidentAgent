from fastapi import FastAPI, HTTPException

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
