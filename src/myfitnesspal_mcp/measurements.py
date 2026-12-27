from datetime import date
from urllib.parse import urlencode

from .mfp_web import api_headers, api_url, get_json, require_status


def set_weight(client, day: date, value: float) -> dict:
    """Value is in the account's display unit (kg or lbs): the v2 API stores
    and echoes whatever unit the account is configured with."""
    resp = client.session.post(
        api_url(client, "measurements"),
        json={"items": [{"type": "Weight", "value": value, "date": day.isoformat()}]},
        headers=api_headers(
            client, {"Accept": "application/json", "Content-Type": "application/json"}
        ),
    )
    require_status(resp, "/v2/measurements", (200, 201))
    item = resp.json()["items"][0]
    return {"day": item["date"], "weight": item["value"], "unit": item.get("unit")}


def weight_history(client, since: date, until: date) -> dict[date, float]:
    """Read from the API with the Bearer token: the website's measurements page
    signs a session out once MFP stops renewing it, while the API keeps working."""
    weights: dict[date, float] = {}
    offset = 0
    while True:
        params = {
            "type": "Weight",
            "from": since.isoformat(),
            "to": until.isoformat(),
            "offset": offset,
        }
        found = get_json(client, api_url(client, f"measurements?{urlencode(params)}"))
        items = found["items"]
        for item in items:
            if item.get("value") is not None:
                weights.setdefault(date.fromisoformat(item["date"]), item["value"])
        offset += len(items)
        if not items or not found.get("has_more"):
            break
    return {day: value for day, value in weights.items() if since <= day <= until}
