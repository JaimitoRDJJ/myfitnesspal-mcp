from datetime import date
from urllib.parse import urlencode

from .mfp_web import api_headers, api_url, get_json, json_headers, require_status

WEIGHT = "Weight"
WAIST = "Waist"
ROUNDING = 0.1


def _post_measurement(client, kind: str, day: date, value: float) -> dict:
    resp = client.session.post(
        api_url(client, "measurements"),
        json={"items": [{"type": kind, "value": value, "date": day.isoformat()}]},
        headers=json_headers(client),
    )
    require_status(resp, "/v2/measurements", (200, 201))
    return resp.json()["items"][0]


def _history(client, kind: str, since: date, until: date) -> list[dict]:
    """Read from the API with the Bearer token: the website's measurements page
    signs a session out once MFP stops renewing it, while the API keeps working.

    The filter is `types`. MFP ignores any other spelling and answers with
    weights, so the type is checked here too."""
    found: list[dict] = []
    offset = 0
    while True:
        params = {
            "types": kind,
            "from": since.isoformat(),
            "to": until.isoformat(),
            "offset": offset,
        }
        page = get_json(client, api_url(client, f"measurements?{urlencode(params)}"))
        items = page["items"]
        found += [
            item
            for item in items
            if item["type"] == kind
            and item.get("value") is not None
            and since <= date.fromisoformat(item["date"]) <= until
        ]
        offset += len(items)
        if not items or not page.get("has_more"):
            return found


def _by_day(items: list[dict]) -> dict[date, float]:
    values: dict[date, float] = {}
    for item in items:
        values.setdefault(date.fromisoformat(item["date"]), item["value"])
    return values


def weight_history(client, since: date, until: date) -> dict[date, float]:
    return _by_day(_history(client, WEIGHT, since, until))


def waist_history(client, since: date, until: date) -> dict[date, float]:
    return dict(sorted(_by_day(_history(client, WAIST, since, until)).items()))


def _delete_measurement(client, item: dict) -> None:
    resp = client.session.delete(
        api_url(client, f"measurements/{item['id']}"), headers=api_headers(client)
    )
    require_status(resp, "/v2/measurements delete", (200, 204))


def _set_measurement(client, kind: str, day: date, value: float) -> dict:
    """MFP answers a second value for the same day with 200 and keeps the first
    (verified 2026-12-28), so the old one is deleted before the new one is
    added, and put back if that fails."""
    logged = _history(client, kind, day, day)
    previous = logged[0]["value"] if logged else None
    if previous == value:
        return {"saved": logged[0], "previous": previous}
    for item in logged:
        _delete_measurement(client, item)
    try:
        saved = _post_measurement(client, kind, day, value)
    except Exception:
        if previous is not None:
            _post_measurement(client, kind, day, previous)
        raise
    if abs(saved["value"] - value) > ROUNDING:
        raise RuntimeError(
            f"MyFitnessPal shows {kind.lower()} {saved['value']} on "
            f"{day.isoformat()} after saving {value:g}"
        )
    return {"saved": saved, "previous": previous}


def set_weight(client, day: date, value: float) -> dict:
    """Value is in the account's display unit (kg or lbs): the v2 API stores
    and echoes whatever unit the account is configured with."""
    item = _set_measurement(client, WEIGHT, day, value)["saved"]
    return {"day": item["date"], "weight": item["value"], "unit": item.get("unit")}


def set_waist(client, day: date, value: float) -> dict:
    result = _set_measurement(client, WAIST, day, value)
    return {
        "waist_in": result["saved"]["value"],
        "previous_waist_in": result["previous"],
    }
