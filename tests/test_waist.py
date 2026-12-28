import asyncio
import datetime

import pytest

from myfitnesspal_mcp import config, measurements, server
from myfitnesspal_mcp.store import MeasurementStore


class WaistApi:
    """Like MyFitnessPal: a second value for the same day is accepted and ignored,
    and an unknown filter is answered with weights."""

    def __init__(self, make_response):
        self.make_response = make_response
        self.items = {}
        self.fail_values = set()

    def get(self, url, **kwargs):
        items = [{"type": "Weight", "date": "2026-07-04", "value": 190.0}]
        if "types=Waist" in url:
            items += [
                {"id": day, "type": "Waist", "date": day, "value": value}
                for day, value in self.items.items()
            ]
        return self.make_response(json_data={"items": items, "has_more": False})

    def post(self, url, json, **kwargs):
        item = json["items"][0]
        if item["value"] in self.fail_values:
            return self.make_response(status_code=500)
        self.items.setdefault(item["date"], item["value"])
        saved = {**item, "value": self.items[item["date"]]}
        return self.make_response(json_data={"items": [saved]})

    def delete(self, url, **kwargs):
        del self.items[url.rsplit("/", 1)[1]]
        return self.make_response(status_code=204)


@pytest.fixture
def api(client, make_response, tmp_path, monkeypatch):
    client.session = WaistApi(make_response)
    store = MeasurementStore(tmp_path / "measurements.db")
    monkeypatch.setattr(server, "_measurement_store", store)
    monkeypatch.setattr(server, "get_store", lambda: None)
    monkeypatch.setattr(server.mfp_client, "get_client", lambda: client)
    return client.session


def log(**kwargs):
    return asyncio.run(server.fitness_log_measurement(**kwargs, ctx=None))


def read(start="2026-07-01", end="2026-07-31"):
    return asyncio.run(server.fitness_get_measurements(start, end, ctx=None))


def test_log_then_get_keeps_the_shape(api):
    assert log(waist_in=34.0, date="2026-07-04") == {
        "ok": True,
        "date": "2026-07-04",
        "waist_in": 34.0,
        "note": None,
        "previous_waist_in": None,
    }
    assert read() == {
        "start": "2026-07-01",
        "end": "2026-07-31",
        "measurements": [{"date": "2026-07-04", "waist_in": 34.0, "note": None}],
    }


def test_logging_again_replaces_the_value_and_keeps_the_note(api):
    server.get_measurement_store().conn.execute(
        "INSERT INTO measurement VALUES ('2026-07-04', 30.0, 'evening')"
    )
    api.items["2026-07-04"] = 34.0
    logged = log(waist_in=33.5, date="2026-07-04")
    assert (logged["waist_in"], logged["previous_waist_in"]) == (33.5, 34.0)
    assert read()["measurements"] == [
        {"date": "2026-07-04", "waist_in": 33.5, "note": "evening"}
    ]


def test_old_value_is_put_back_when_the_new_one_fails(api, client):
    api.items["2026-07-04"] = 34.0
    api.fail_values.add(33.5)
    with pytest.raises(RuntimeError, match="HTTP 500"):
        measurements.set_waist(client, datetime.date(2026, 7, 4), 33.5)
    assert api.items == {"2026-07-04": 34.0}


def test_get_leaves_out_other_days_and_sorts(api):
    api.items = {"2026-07-20": 33.5, "2026-07-10": 33.5, "2026-06-30": 33.5}
    dates = [entry["date"] for entry in read()["measurements"]]
    assert dates == ["2026-07-10", "2026-07-20"]


@pytest.mark.parametrize("waist_in", [0, 395, float("nan")])
def test_impossible_waist_is_refused(api, waist_in):
    with pytest.raises(ValueError, match="between 15 and 100 inches"):
        log(waist_in=waist_in, date="2026-07-04")
    assert api.items == {}


def test_bad_date_is_refused(api):
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        log(waist_in=34.0, date="July 4")


def test_database_sits_in_its_own_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("MFP_MCP_DATA_DIR", str(tmp_path))
    expected = tmp_path / "measurements" / "measurements.db"
    assert config.measurements_database_path() == expected
