import copy
import math
from datetime import date

from . import api_diary, diary
from .mfp_web import api_url, get_json, json_headers, require_status

MACRO_CALORIES = {"protein": 4, "carbs": 4, "fat": 9}
FIELDS = {"protein": "protein", "carbs": "carbohydrates", "fat": "fat"}
MAX_CALORIES = 10000
MAX_GRAMS = 1000
MISMATCH_CALORIES = 50


def goal_period(client, day: date) -> dict:
    """MFP keeps goals per period; changing them starts a new one."""
    url = api_url(client, f"nutrient-goals?date={day.isoformat()}")
    items = get_json(client, url)["items"]
    if not items:
        raise RuntimeError(f"MyFitnessPal has no goals for {day.isoformat()}")
    return items[0]


def _view(goal: dict) -> dict:
    return {
        "calories": goal["energy"]["value"],
        **{name: goal[field] for name, field in FIELDS.items()},
    }


def base_goals(period: dict, day: date) -> dict:
    weekday = day.strftime("%A").lower()
    for goal in period["daily_goals"]:
        if goal["day_of_week"] == weekday:
            return _view(goal)
    return _view(period["default_goal"])


def day_goals(client, day: date) -> dict:
    items = api_diary.diary_items(client, day, api_diary.ACTIVITY_TYPES)
    shown = diary.read_day(client, day)["goals"]
    return {
        "date": day.isoformat(),
        "base": base_goals(goal_period(client, day), day),
        "exercise_calories": api_diary.exercise_calories(items),
        "adjusted": {
            "calories": shown.get("calories"),
            **{name: shown.get(field) for name, field in FIELDS.items()},
        },
    }


def validate(calories: float, protein: float, carbs: float, fat: float) -> dict:
    wanted = {"calories": calories, "protein": protein, "carbs": carbs, "fat": fat}
    for name, value in wanted.items():
        high = MAX_CALORIES if name == "calories" else MAX_GRAMS
        if not (math.isfinite(value) and 0 < value <= high):
            raise ValueError(f"{name} must be above 0 and at most {high}, got {value}")
    return {name: float(value) for name, value in wanted.items()}


def _mismatch(wanted: dict) -> str | None:
    from_macros = sum(wanted[name] * each for name, each in MACRO_CALORIES.items())
    if abs(from_macros - wanted["calories"]) <= MISMATCH_CALORIES:
        return None
    return (
        f"these macros add up to {from_macros:g} calories, not "
        f"{wanted['calories']:g}. MyFitnessPal saves both as given."
    )


def _put(goal: dict, wanted: dict) -> None:
    goal["energy"] = {"value": wanted["calories"], "unit": "calories"}
    for name, field in FIELDS.items():
        goal[field] = wanted[name]
    goal["meal_goals"] = []
    goal.pop("group_id", None)


def set_goals(client, today: date, wanted: dict, *, confirm: bool) -> dict:
    period = goal_period(client, today)
    if period["default_goal"]["energy"]["unit"] != "calories":
        raise ValueError("goals can only be changed on an account that uses calories")
    current = base_goals(period, today)
    result = {"current": current, "new": wanted}
    warning = _mismatch(wanted)
    if len({tuple(_view(goal).values()) for goal in period["daily_goals"]}) > 1:
        differs = "goals differ by weekday now; this sets the same goals for every day"
        warning = f"{warning} Also, {differs}." if warning else differs
    if warning:
        result["warning"] = warning
    if not confirm:
        return {"changed": False, "preview": True, **result}

    changed = copy.deepcopy(period)
    for key in ("valid_to", "default_group_id", "updated_at"):
        changed.pop(key, None)
    changed["valid_from"] = today.isoformat()
    for goal in (changed["default_goal"], *changed["daily_goals"]):
        _put(goal, wanted)
    resp = client.session.post(
        api_url(client, "nutrient-goals"),
        json={"item": changed},
        headers=json_headers(client),
    )
    require_status(resp, "/v2/nutrient-goals", (200, 201))
    saved = base_goals(goal_period(client, today), today)
    result = {
        "changed": saved != current,
        "previous": current,
        "requested": wanted,
        "goals_now": saved,
        **({"warning": warning} if warning else {}),
    }
    if saved != wanted:
        result["rounded"] = "MyFitnessPal saved different numbers than requested"
    return result
