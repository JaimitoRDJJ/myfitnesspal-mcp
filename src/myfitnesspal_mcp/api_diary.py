"""The v2 diary API. It takes the Bearer token, so unlike the website's /api
routes it keeps working through remember_me once the website session lapses."""

import math
from datetime import date
from urllib.parse import urlencode

from .entry_matching import DiaryLookupError, collapse_whitespace, normalize_meal
from .food_logging import NothingLogged, UnverifiedAdd
from .mfp_web import api_url, get_json, json_headers, require_status

FOOD_TYPES = ("food_entry", "quick_add")
ACTIVITY_TYPES = ("exercise_entry", "steps_aggregate")
QUICK_ADD = "quick_add"
QUICK_ADD_FOOD_NAME = "Quick Add - MyFitnessPal Premium"
MACRO_FIELDS = {"protein": "protein", "carbs": "carbohydrates", "fat": "fat"}
MAX_CALORIES = 10000
MAX_GRAMS = 1000
SERVING_FIELDS = ("value", "unit", "nutrition_multiplier")


class RefusedByMfp(DiaryLookupError):
    pass


def diary_items(client, day: date, types: tuple[str, ...]) -> list[dict]:
    """Food entries are left out unless their type is asked for."""
    query = urlencode({"entry_date": day.isoformat(), "types": ",".join(types)})
    return get_json(client, api_url(client, f"diary?{query}"))["items"]


def food_items(client, day: date) -> list[dict]:
    return diary_items(client, day, FOOD_TYPES)


def total(items: list[dict], field: str) -> float | None:
    """None when no food says anything about this nutrient."""
    values = [nutrient(item, field) for item in items]
    known = [value for value in values if value is not None]
    return round(sum(known), 1) if known else None


def nutrient(item: dict, field: str) -> float | None:
    contents = item.get("nutritional_contents") or {}
    if field == "calories":
        return (contents.get("energy") or {}).get("value")
    return contents.get(MACRO_FIELDS.get(field, field))


def is_quick_add(item: dict) -> bool:
    """A calories-only Quick Add reads back as a food_entry of a stand-in food."""
    return (
        item["type"] == QUICK_ADD
        or (item.get("food") or {}).get("description") == QUICK_ADD_FOOD_NAME
    )


def entry_name(item: dict) -> str:
    if is_quick_add(item):
        return f"Quick Add ({nutrient(item, 'calories'):g} calories)"
    name = collapse_whitespace(item["food"]["description"])
    serving = item.get("serving_size") or {}
    if not serving.get("unit"):
        return name
    amount = (item.get("servings") or 1) * (serving.get("value") or 1)
    return f"{name}, {round(amount, 2):g} {serving['unit']}"


def entry_view(item: dict) -> dict:
    return {
        "meal": normalize_meal(item["meal_name"]),
        "name": entry_name(item),
        **{name: total([item], name) for name in ("calories", *MACRO_FIELDS)},
    }


def meal_names(client) -> list[str]:
    fields = ("diary_preferences",)
    url = api_url(client, f"users/{client.user_id}", fields=fields)
    return get_json(client, url)["item"]["diary_preferences"]["meal_names"]


def resolve_meal_name(names: list[str], meal: str) -> str:
    for name in names:
        if normalize_meal(name) == normalize_meal(meal):
            return name
    raise DiaryLookupError(
        f"no MyFitnessPal meal named {meal!r}. Configured meals: {', '.join(names)}"
    )


def quick_add_item(day: date, meal: str, contents: dict) -> dict:
    return {
        "type": QUICK_ADD,
        "date": day.isoformat(),
        "meal_name": meal,
        "nutritional_contents": contents,
    }


def copy_item(item: dict, day: date, meal: str) -> dict:
    if is_quick_add(item):
        contents = item["nutritional_contents"]
        kept = {
            field: contents[field]
            for field in MACRO_FIELDS.values()
            if contents.get(field) is not None
        }
        energy = {name: contents["energy"][name] for name in ("value", "unit")}
        return quick_add_item(day, meal, {"energy": energy, **kept})
    return {
        "type": "food_entry",
        "date": day.isoformat(),
        "meal_name": meal,
        "food": {name: item["food"][name] for name in ("id", "version")},
        "serving_size": {name: item["serving_size"][name] for name in SERVING_FIELDS},
        "servings": item["servings"],
    }


def add_items(client, day: date, items: list[dict]) -> list[dict]:
    """Adds everything in one request and reads the day back. Not idempotent."""
    before = {item["id"] for item in food_items(client, day)}
    resp = client.session.post(
        api_url(client, "diary"), json={"items": items}, headers=json_headers(client)
    )
    if resp.status_code in (400, 402, 422):
        raise RefusedByMfp(
            f"MyFitnessPal refused the entry (HTTP {resp.status_code}). Nothing was "
            "logged."
        )
    require_status(resp, "/v2/diary", (200, 201))
    try:
        after = food_items(client, day)
    except Exception as exc:
        raise UnverifiedAdd(
            f"MyFitnessPal accepted the change on {day.isoformat()}, but the diary "
            f"could not be read back ({type(exc).__name__}). Look at the day with "
            "fitness_get_day before trying again, or it may be added twice.",
            day,
        ) from exc
    added = [entry_view(item) for item in after if item["id"] not in before]
    if not added:
        raise NothingLogged(
            f"MyFitnessPal accepted the request but added no entry on "
            f"{day.isoformat()}. Check with fitness_get_day before trying again.",
            day,
        )
    return added


def validate_quick_add(calories, protein, carbs, fat) -> dict[str, float]:
    if not (math.isfinite(calories) and 0 < calories <= MAX_CALORIES):
        raise ValueError(
            f"calories must be above 0 and at most {MAX_CALORIES}, got {calories}"
        )
    amounts = {"calories": calories}
    for name, grams in (("protein", protein), ("carbs", carbs), ("fat", fat)):
        if grams is None:
            continue
        if not (math.isfinite(grams) and 0 <= grams <= MAX_GRAMS):
            raise ValueError(f"{name} must be 0 to {MAX_GRAMS} grams, got {grams}")
        amounts[name] = grams
    return amounts


def quick_add(client, day: date, meal: str, amounts: dict[str, float]) -> dict:
    name = resolve_meal_name(meal_names(client), meal)
    contents: dict = {"energy": {"value": amounts["calories"], "unit": "calories"}}
    for macro, field in MACRO_FIELDS.items():
        if macro in amounts:
            contents[field] = amounts[macro]
    added = add_items(client, day, [quick_add_item(day, name, contents)])
    return {"date": day.isoformat(), "meal": name, "added_entries": added}


def copy_meal(
    client, from_day: date, from_meal: str, to_day: date, to_meal: str
) -> dict:
    names = meal_names(client)
    source = resolve_meal_name(names, from_meal)
    target = resolve_meal_name(names, to_meal)
    if (from_day, source) == (to_day, target):
        raise ValueError(
            "from and to are the same meal on the same day; that would log "
            "everything in it twice"
        )
    found = [
        item for item in food_items(client, from_day) if item["meal_name"] == source
    ]
    if not found:
        raise DiaryLookupError(
            f"nothing is logged for {source} on {from_day.isoformat()}, so nothing "
            "was copied"
        )
    added = add_items(
        client, to_day, [copy_item(item, to_day, target) for item in found]
    )
    result = {
        "from": {"date": from_day.isoformat(), "meal": source},
        "date": to_day.isoformat(),
        "meal": target,
        "source_entries": len(found),
        "added_entries": added,
    }
    expected = total(found, "calories") or 0
    actual = round(sum(entry["calories"] or 0 for entry in added), 1)
    if len(added) != len(found) or abs(actual - expected) > 1:
        result["warning"] = (
            f"the copy differs from the original: {len(added)} of {len(found)} "
            f"entries, {actual:g} of {expected:g} calories. Check fitness_get_day."
        )
    return result


def activity(client, day: date) -> dict:
    items = diary_items(client, day, ACTIVITY_TYPES)
    counted = [item for item in items if item["type"] == "steps_aggregate"]
    primary = [item for item in counted if item.get("primary")] or counted
    return {
        "date": day.isoformat(),
        "steps": (primary[0].get("steps") or None) if primary else None,
        "exercise_calories": exercise_calories(items),
    }


def exercise_calories(items: list[dict]) -> float | None:
    burned = [
        item["energy"]["value"]
        for item in items
        if item["type"] == "exercise_entry" and item.get("energy")
    ]
    return round(sum(burned), 1) if burned else None
