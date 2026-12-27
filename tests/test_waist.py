import pytest

from myfitnesspal_mcp import config, server
from myfitnesspal_mcp.store import MeasurementStore


@pytest.fixture
def waist_store(tmp_path, monkeypatch):
    store = MeasurementStore(tmp_path / "measurements.db")
    monkeypatch.setattr(server, "_measurement_store", store)
    return store


def test_log_then_get(waist_store):
    logged = server.fitness_log_measurement(waist_in=34.0, date="2026-07-04")
    assert logged == {
        "ok": True,
        "date": "2026-07-04",
        "waist_in": 34.0,
        "note": None,
    }
    result = server.fitness_get_measurements("2026-07-01", "2026-07-31")
    assert result["measurements"] == [
        {"date": "2026-07-04", "waist_in": 34.0, "note": None}
    ]


def test_logging_again_replaces_the_value_and_keeps_the_note(waist_store):
    waist_store.conn.execute(
        "INSERT INTO measurement VALUES ('2026-07-04', 34.0, 'evening')"
    )
    logged = server.fitness_log_measurement(waist_in=33.5, date="2026-07-04")
    assert (logged["waist_in"], logged["note"]) == (33.5, "evening")
    assert len(waist_store.measurements("2026-07-01", "2026-07-31")) == 1


def test_get_leaves_out_other_days_and_sorts(waist_store):
    for day in ("2026-07-20", "2026-07-10", "2026-06-30"):
        waist_store.set_waist(day, 33.5)
    result = server.fitness_get_measurements("2026-07-01", "2026-07-31")
    assert [m["date"] for m in result["measurements"]] == ["2026-07-10", "2026-07-20"]


@pytest.mark.parametrize("waist_in", [0, 395, float("nan")])
def test_impossible_waist_is_refused(waist_store, waist_in):
    with pytest.raises(ValueError, match="between 15 and 100 inches"):
        server.fitness_log_measurement(waist_in=waist_in, date="2026-07-04")
    assert waist_store.measurements("2026-01-01", "2026-12-31") == []


def test_bad_date_is_refused(waist_store):
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        server.fitness_log_measurement(waist_in=34.0, date="July 4")


def test_database_sits_in_its_own_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("MFP_MCP_DATA_DIR", str(tmp_path))
    assert (
        config.measurements_database_path()
        == tmp_path / "measurements" / "measurements.db"
    )
