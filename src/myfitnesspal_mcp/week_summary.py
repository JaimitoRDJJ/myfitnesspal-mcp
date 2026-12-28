from datetime import date, timedelta

from . import api_diary, goals, measurements
from .entry_matching import normalize_meal

WEEK = 7


def _average(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 1) if values else None


def _days_ending(end: date) -> list[date]:
    return [end - timedelta(days=offset) for offset in reversed(range(WEEK))]


def _base_goals_by_day(client, days: list[date]) -> dict[date, dict]:
    period, found = None, {}
    for day in days:
        shown = day.isoformat()
        if not period or not period["valid_from"] <= shown <= period["valid_to"]:
            period = goals.goal_period(client, day)
        found[day] = goals.base_goals(period, day)
    return found


def _day_view(day: date, items: list[dict]) -> dict:
    meals = {normalize_meal(item["meal_name"]) for item in items}
    return {
        "date": day.isoformat(),
        "calories": api_diary.total(items, "calories"),
        "protein": api_diary.total(items, "protein"),
        "entries": len(items),
        "dinner_logged": "dinner" in meals,
    }


def _versus_goal(name: str, logged: list[dict], base: dict[date, dict]) -> dict:
    average = _average([day[name] for day in logged if day[name] is not None])
    goal = _average([base[date.fromisoformat(day["date"])][name] for day in logged])
    difference = None if average is None else round(average - goal, 1)
    return {"average": average, "base_goal": goal, "difference": difference}


def week_summary(client, end: date, today: date) -> dict:
    """Always read from MyFitnessPal: a cached day can predate its last entry."""
    if end > today:
        raise ValueError(f"end_date can't be after today ({today.isoformat()})")
    days = _days_ending(end)
    views = [_day_view(day, api_diary.food_items(client, day)) for day in days]
    logged = [view for view in views if view["entries"]]
    # A check-in before dinner would count today as a day of eating very little.
    unfinished = end == today and not views[-1]["dinner_logged"]
    averaged = [view for view in logged if not unfinished or view is not views[-1]]
    base = _base_goals_by_day(client, days)
    start = days[0]
    weights = measurements.weight_history(client, start - timedelta(days=WEEK), end)
    this_week = {day: value for day, value in sorted(weights.items()) if day >= start}
    last_week = [value for day, value in weights.items() if day < start]
    waists = measurements.waist_history(client, start, end)
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "end_date_still_in_progress": end == today,
        "left_out_of_averages": end.isoformat() if unfinished else None,
        "days_logged": len(logged),
        "days_without_entries": [v["date"] for v in views if not v["entries"]],
        "calories": _versus_goal("calories", averaged, base),
        "protein": _versus_goal("protein", averaged, base),
        "weight": {
            "entries": [
                {"date": day.isoformat(), "weight": value}
                for day, value in this_week.items()
            ],
            "average": _average(list(this_week.values())),
            "previous_7_days_average": _average(last_week),
        },
        "waist": [
            {"date": day.isoformat(), "waist_in": value}
            for day, value in waists.items()
        ],
        "days": views,
    }
