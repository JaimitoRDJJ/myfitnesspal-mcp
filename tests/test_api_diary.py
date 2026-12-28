import copy
import re
from datetime import date

import pytest

from myfitnesspal_mcp import api_diary, day_values, diary, goals, week_summary
from myfitnesspal_mcp.entry_matching import DiaryLookupError
from myfitnesspal_mcp.food_logging import NothingLogged, UnverifiedAdd
from myfitnesspal_mcp.store import Store

DAY = date(2026, 12, 27)
NEXT = date(2026, 12, 28)


def goal(calories=2200.0, protein=165.0):
    return {
        "energy": {"value": calories, "unit": "calories"},
        "protein": protein,
        "carbohydrates": 248.0,
        "fat": 61.0,
        "sodium": 2300.0,
        "group_id": 0,
    }


def food(name, meal="Dinner", calories=100.0, protein=10.0, fiber=None):
    return {
        "type": "food_entry",
        "meal_name": meal,
        "food": {"id": "f1", "version": "v1", "description": name},
        "serving_size": {"value": 1.0, "unit": "cup", "nutrition_multiplier": 1.0},
        "servings": 2.0,
        "nutritional_contents": {
            "energy": {"value": calories, "unit": "calories"},
            "protein": protein,
            "carbohydrates": 1.0,
            "fat": None,
            "fiber": fiber,
        },
    }


class Api:
    def __init__(self, make_response):
        self.make_response = make_response
        self.days = {}
        self.extra = {}
        self.measurements = []
        self.period = {
            "valid_from": "2026-11-19",
            "valid_to": "2100-01-01",
            "updated_at": "x",
            "default_group_id": 0,
            "default_goal": goal(),
            "daily_goals": [
                {"day_of_week": name, **goal()}
                for name in "monday tuesday wednesday thursday friday saturday "
                "sunday".split()
            ],
        }
        self.posts = []
        self.status = 201
        self.silent = False
        self.fail_reads = False
        self.reads = 0

    def add(self, day, *items):
        logged = self.days.setdefault(day, [])
        for item in items:
            logged.append({**copy.deepcopy(item), "id": f"e{len(logged)}-{day}"})

    def get(self, url, **kwargs):
        if "/users/" in url:
            names = ["Breakfast", "Lunch", "Dinner", "Snacks"]
            data = {"item": {"diary_preferences": {"meal_names": names}}}
        elif "nutrient-goals" in url:
            data = {"items": [copy.deepcopy(self.period)]}
        elif "measurements" in url:
            kind = re.search(r"types=(\w+)", url)[1]
            found = [item for item in self.measurements if item["type"] == kind]
            data = {"items": found, "has_more": False}
        else:
            self.reads += 1
            if self.fail_reads:
                raise OSError("offline")
            day = re.search(r"entry_date=([\d-]+)", url)[1]
            source = self.days if "food_entry" in url else self.extra
            data = {"items": copy.deepcopy(source.get(day, []))}
        return self.make_response(json_data=data)

    def post(self, url, json, **kwargs):
        self.posts.append(json)
        if self.status >= 400:
            return self.make_response(status_code=self.status)
        if "nutrient-goals" in url:
            self.period = {**json["item"], "valid_to": "2100-01-01"}
        elif not self.silent:
            for item in json["items"]:
                contents = food("x")["nutritional_contents"]
                saved = {"nutritional_contents": contents, **item}
                saved["food"] = {"description": "Rice", **item.get("food", {})}
                self.add(item["date"], saved)
        return self.make_response(status_code=200)


@pytest.fixture
def api(client, make_response):
    client.session = Api(make_response)
    return client.session


def test_quick_add_sends_only_given_macros_and_reads_back(client, api):
    amounts = api_diary.validate_quick_add(800, 40, None, None)
    result = api_diary.quick_add(client, DAY, "dinner", amounts)
    assert api.posts[0]["items"][0]["nutritional_contents"] == {
        "energy": {"value": 800, "unit": "calories"},
        "protein": 40,
    }
    assert result["added_entries"] == [
        {
            "meal": "dinner",
            "name": "Quick Add (800 calories)",
            "calories": 800,
            "protein": 40,
            "carbs": None,
            "fat": None,
        }
    ]


@pytest.mark.parametrize("bad", [0, -5, float("nan"), 10001])
def test_quick_add_refuses_impossible_calories(bad):
    with pytest.raises(ValueError, match="calories"):
        api_diary.validate_quick_add(bad, None, None, None)


def test_unknown_meal_lists_the_meals_and_logs_nothing(client, api):
    with pytest.raises(DiaryLookupError, match="Breakfast, Lunch, Dinner, Snacks"):
        api_diary.quick_add(client, DAY, "brunch", {"calories": 100})
    assert api.posts == []


def test_refused_silent_and_unreadable_adds_are_told_apart(client, api):
    api.status = 400
    with pytest.raises(api_diary.RefusedByMfp, match="Nothing was logged"):
        api_diary.quick_add(client, DAY, "dinner", {"calories": 100})
    api.status, api.silent = 201, True
    with pytest.raises(NothingLogged):
        api_diary.quick_add(client, DAY, "dinner", {"calories": 100})


def test_failed_read_back_warns_against_repeating(client, api, monkeypatch):
    original = api.post

    def post(url, json, **kwargs):
        api.fail_reads = True
        return original(url, json, **kwargs)

    monkeypatch.setattr(api, "post", post)
    with pytest.raises(UnverifiedAdd, match="added twice"):
        api_diary.quick_add(client, DAY, "dinner", {"calories": 100})


def test_copy_meal_copies_only_that_meal_with_its_servings(client, api):
    stand_in = food(api_diary.QUICK_ADD_FOOD_NAME, calories=300.0)
    api.add("2026-12-27", food("Rice"), stand_in, food("Egg", meal="Breakfast"))
    result = api_diary.copy_meal(client, DAY, "dinner", NEXT, "lunch")
    sent = api.posts[0]["items"]
    assert [item["type"] for item in sent] == ["food_entry", "quick_add"]
    assert sent[0]["servings"] == 2.0
    assert {item["meal_name"] for item in sent} == {"Lunch"}
    assert {item["date"] for item in sent} == {"2026-12-28"}
    names = [entry["name"] for entry in result["added_entries"]]
    assert names == ["Rice, 2 cup", "Quick Add (300 calories)"]
    assert "warning" not in result


def test_copy_meal_refuses_an_empty_or_identical_meal(client, api):
    with pytest.raises(DiaryLookupError, match="nothing was copied"):
        api_diary.copy_meal(client, DAY, "dinner", NEXT, "dinner")
    with pytest.raises(ValueError, match="twice"):
        api_diary.copy_meal(client, DAY, "dinner", DAY, "Dinner")
    assert api.posts == []


def test_activity_is_null_without_data(client, api):
    api.extra["2026-12-27"] = [
        {"type": "steps_aggregate", "steps": 9, "primary": False},
        {"type": "steps_aggregate", "steps": 4143, "primary": True},
        {"type": "exercise_entry", "energy": {"value": 66.0}},
    ]
    assert api_diary.activity(client, DAY) == {
        "date": "2026-12-27",
        "steps": 4143,
        "exercise_calories": 66.0,
    }
    assert api_diary.activity(client, NEXT) == {
        "date": "2026-12-28",
        "steps": None,
        "exercise_calories": None,
    }


NEW_GOALS = {"calories": 2100.0, "protein": 170.0, "carbs": 220.0, "fat": 60.0}


def test_set_goals_previews_without_changing(client, api):
    result = goals.set_goals(client, NEXT, NEW_GOALS, confirm=False)
    assert (result["changed"], result["current"]["calories"]) == (False, 2200.0)
    assert result["new"] == NEW_GOALS
    assert api.posts == []


def test_set_goals_changes_every_weekday_and_reads_back(client, api):
    result = goals.set_goals(client, NEXT, NEW_GOALS, confirm=True)
    assert result["changed"] is True
    assert result["goals_now"] == NEW_GOALS
    assert result["previous"]["calories"] == 2200.0
    sent = api.posts[0]["item"]
    assert sent["valid_from"] == "2026-12-28"
    assert {day["protein"] for day in sent["daily_goals"]} == {170.0}
    assert sent["default_goal"]["sodium"] == 2300.0


def test_set_goals_warns_when_macros_do_not_add_up():
    assert goals._mismatch(NEW_GOALS) is None
    assert "3300" in goals._mismatch(
        {"calories": 2200.0, "protein": 300.0, "carbs": 300.0, "fat": 100.0}
    )


def test_week_summary_averages_logged_days_only(client, api):
    api.add("2026-12-26", food("Rice", calories=2000.0, protein=150.0))
    api.add("2026-12-27", food("Egg", "Breakfast", calories=1000.0, protein=100.0))
    api.measurements = [
        {"type": "Weight", "date": "2026-12-26", "value": 191.0},
        {"type": "Weight", "date": "2026-12-18", "value": 189.0},
        {"type": "Waist", "date": "2026-12-26", "value": 39.5},
    ]
    week = week_summary.week_summary(client, DAY, NEXT)
    assert (week["start"], week["days_logged"]) == ("2026-12-21", 2)
    assert len(week["days_without_entries"]) == 5
    assert week["calories"] == {
        "average": 1500.0,
        "base_goal": 2200.0,
        "difference": -700.0,
    }
    assert week["weight"]["entries"] == [{"date": "2026-12-26", "weight": 191.0}]
    assert week["weight"]["previous_7_days_average"] == 189.0
    assert week["waist"] == [{"date": "2026-12-26", "waist_in": 39.5}]
    assert [day["dinner_logged"] for day in week["days"][-2:]] == [True, False]
    assert week["days"][0]["calories"] is None


def test_week_summary_with_nothing_logged(client, api):
    week = week_summary.week_summary(client, DAY, DAY)
    assert week["calories"] == {
        "average": None,
        "base_goal": None,
        "difference": None,
    }
    with pytest.raises(ValueError, match="after today"):
        week_summary.week_summary(client, NEXT, DAY)


def test_nutrient_trend_omits_unknown_and_rereads_recent_days(client, api, tmp_path):
    store = Store(tmp_path / "cache.db")
    api.add("2026-12-20", food("Beans", fiber=8.0), food("Oil"))
    api.add("2026-12-27", food("Oil"))

    def read():
        return day_values.trend(store, client, "fiber", date(2026, 12, 20), NEXT, NEXT)

    assert read() == [{"day": "2026-12-20", "value": 8.0}]
    first = api.reads
    api.add("2026-12-27", food("Beans", fiber=5.0))
    assert read()[-1] == {"day": "2026-12-27", "value": 5.0}
    assert (first, api.reads - first) == (9, 2)


def test_quick_add_rows_can_be_told_apart_and_deleted():
    from lxml import html

    def row(entry_id, calories):
        return (
            f"<tr><td>Quick Add, 1 serving(s)</td><td>{calories}</td>"
            f'<td class="delete"><a href="/food/remove/{entry_id}">x</a></td></tr>'
        )

    page = html.fromstring(
        '<table><tr class="meal_header"><td>Dinner</td><td>Calories</td></tr>'
        f'{row(1, 800)}{row(2, 100)}<tr class="bottom"></tr></table>'
    )
    assert [(e["entry_id"], e["name"]) for e in diary.diary_entries(page)] == [
        ("1", "Quick Add (800 calories)"),
        ("2", "Quick Add (100 calories)"),
    ]


def test_week_summary_counts_today_only_once_dinner_is_logged(client, api):
    api.add("2026-12-26", food("Rice", calories=2000.0))
    api.add("2026-12-27", food("Egg", "Breakfast", calories=500.0))
    before = week_summary.week_summary(client, DAY, DAY)
    assert before["left_out_of_averages"] == "2026-12-27"
    assert before["calories"]["average"] == 2000.0
    assert before["days_logged"] == 2
    assert before["days"][-1]["calories"] == 500.0

    api.add("2026-12-27", food("Stew", calories=1000.0))
    after = week_summary.week_summary(client, DAY, DAY)
    assert after["left_out_of_averages"] is None
    assert after["calories"]["average"] == 1750.0
