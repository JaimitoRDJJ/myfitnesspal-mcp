from datetime import date, timedelta

from . import api_diary, water
from .store import NUTRIENT_METRICS, Store

MAX_DAYS = 92


def _read(client, metric: str, day: date) -> dict[str, float | None]:
    if metric == "water":
        # MFP answers 0 for a day nobody logged water on.
        return {"water": water.get_water_ml(client, day) or None}
    items = api_diary.food_items(client, day)
    return {name: api_diary.total(items, name) for name in NUTRIENT_METRICS}


def trend(
    store: Store, client, metric: str, start: date, end: date, today: date
) -> list[dict]:
    if (end - start).days >= MAX_DAYS:
        raise ValueError(f"{metric} covers at most {MAX_DAYS} days at a time")
    settled = store.settled_days(metric, start.isoformat(), end.isoformat())
    day = start
    while day <= min(end, today):
        if day.isoformat() not in settled:
            values = _read(client, metric, day)
            store.set_day_values(day.isoformat(), values, today.isoformat())
        day += timedelta(days=1)
    return store.day_values(metric, start.isoformat(), end.isoformat())
