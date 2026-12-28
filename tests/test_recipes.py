import asyncio
from datetime import date

import pytest
from conftest import FIXTURES, FakeResponse

from myfitnesspal_mcp import diary, food_search, mfp_client, recipe_creation, recipes
from myfitnesspal_mcp import server as server_module
from myfitnesspal_mcp.store import Store

DAY = date(2026, 7, 8)
API = "https://api.myfitnesspal.com/v2/recipes"


def saved(recipe_id, name, servings=4.0, calories=1000.0):
    return {
        "id": recipe_id,
        "name": name,
        "servings": servings,
        "nutritional_contents": {
            "energy": {"unit": "calories", "value": calories},
            "protein": 80.0,
            "carbohydrates": 100.0,
            "fat": None,
        },
    }


def page(items, link=None):
    headers = {"link": link} if link else {}
    return FakeResponse(json_data={"items": items}, headers=headers)


@pytest.fixture
def recipe_client(client):
    tab = (FIXTURES / "recipes_tab.html").read_text()
    # A longer fragment than "v2/recipes" must be routed first: first match wins.
    client.session.route("GET", "page=1", FakeResponse(text=tab))
    client.session.route("GET", "food/load_recipes", FakeResponse(text=""))
    client.session.route(
        "GET",
        "v2/recipes",
        page([saved("11", "Turkey\xa0Chili"), saved("12", "Turkey Soup ")]),
    )
    client.add_food_details(
        999,
        calories=105.0,
        nutrition={"protein": 1.3, "carbohydrates": 27.0, "fat": 0.4},
        serving_sizes=[
            {"value": 1, "unit": "medium", "nutrition_multiplier": 1.0},
            {"value": 100, "unit": "g", "nutrition_multiplier": 0.85},
        ],
    )
    details = client.session.routes[("GET", "v2/foods/999?")]
    details.json()["item"].update(id="999", version="77")
    client.session.route(
        "POST", "v2/recipes", page([saved("13", "Banana Mash", 2.0, 178.5)])
    )
    return client


def posted(client, fragment):
    return [
        kwargs
        for method, url, kwargs in client.session.calls
        if method == "POST" and fragment in url
    ]


def test_lists_recipes_per_serving(recipe_client):
    chili, soup = recipes.list_recipes(recipe_client)
    assert chili == {
        "recipe_id": "11",
        "name": "Turkey Chili",
        "servings": 4.0,
        "per_serving": {"calories": 250.0, "protein": 20.0, "carbs": 25.0, "fat": None},
        "ingredients": [],
    }
    assert soup["name"] == "Turkey Soup"


def test_ingredient_amounts_are_for_the_whole_recipe():
    rice = {
        "food": {"description": "Jasmine\u00a0 Rice", "brand_name": "Publix"},
        "serving_size": {"value": 0.25, "unit": "cup"},
        "servings": 6.0,
    }
    unmeasured = {"food": {"description": "Salt", "brand_name": None}}
    assert recipes.recipe_ingredients({"ingredients": [rice, unmeasured]}) == [
        {"name": "Jasmine Rice", "brand": "Publix", "amount": 1.5, "unit": "cup"},
        {"name": "Salt", "brand": None, "amount": None, "unit": None},
    ]
    assert recipes.recipe_ingredients({"ingredients": None}) == []


def test_follows_next_links_past_previous_ones(client):
    first, second = f"{API}?page_token=a", f"{API}?page_token=b"
    client.session.route(
        "GET",
        "page_token=a",
        page([saved("2", "B")], f"<{API}>; rel=previous, <{second}>; rel=next"),
    )
    client.session.route(
        "GET", "page_token=b", page([saved("3", "C")], f"<{first}>; rel=previous")
    )
    client.session.route(
        "GET", "v2/recipes", page([saved("1", "A")], f"<{first}>; rel=next")
    )
    assert [r["name"] for r in recipes.list_recipes(client)] == ["A", "B", "C"]


def test_never_sends_the_login_to_another_site(client):
    client.session.route(
        "GET", "v2/recipes", page([saved("1", "A")], "<https://x.test/>; rel=next")
    )
    assert len(recipes.list_recipes(client)) == 1
    assert len(client.session.calls) == 1


@pytest.mark.parametrize("wanted", ["11", "turkey chili", "Chili"])
def test_logs_one_entry_by_name_or_id(recipe_client, wanted):
    result = recipes.log_recipe(recipe_client, wanted, DAY, "lunch", servings=1.5)
    (add,) = posted(recipe_client, "food/add")
    assert add["data"]["food_entry[food_id]"] == "901"
    assert add["data"]["food_entry[weight_id]"] == "9011"
    assert add["data"]["food_entry[quantity]"] == "1.5"
    assert add["data"]["food_entry[meal_id]"] == "1"
    assert add["data"]["food_entry[date]"] == "2026-07-08"
    assert result["logged"] == "Turkey Chili"
    assert result["recipe_id"] == "11"
    assert len(result["added_entries"]) == 1


@pytest.mark.parametrize(
    ("wanted", "message"),
    [("turkey", "several recipes.*ID 11.*ID 12"), ("Pizza", "no saved recipe")],
)
def test_logs_nothing_when_the_recipe_is_unclear(recipe_client, wanted, message):
    with pytest.raises(recipes.RecipeNotFound, match=message):
        recipes.log_recipe(recipe_client, wanted, DAY, "lunch")
    assert not posted(recipe_client, "food/add")


def test_logs_nothing_when_two_recipes_share_a_name(recipe_client):
    tab = (FIXTURES / "recipes_tab.html").read_text().replace("Soup", "Chili")
    recipe_client.session.route("GET", "page=1", FakeResponse(text=tab))
    with pytest.raises(recipes.RecipeNotFound, match="2 saved recipes are named"):
        recipes.log_recipe(recipe_client, "11", DAY, "lunch")
    assert not posted(recipe_client, "food/add")


@pytest.mark.parametrize("servings", [0, -1, float("nan"), True])
def test_refuses_impossible_servings_before_any_request(recipe_client, servings):
    with pytest.raises(ValueError, match="above 0"):
        recipes.log_recipe(recipe_client, "11", DAY, "lunch", servings=servings)
    assert recipe_client.session.calls == []


def test_a_redirected_tab_means_signed_out(recipe_client):
    recipe_client.session.route("GET", "page=1", FakeResponse(status_code=302))
    with pytest.raises(diary.DiarySignedOut) as excinfo:
        recipes.loggable_recipes(recipe_client)
    assert mfp_client.is_auth_error(excinfo.value)


def create(client, store, ingredients, name="Banana Mash", servings=2):
    return recipe_creation.create_recipe(client, store, name, servings, ingredients)


BANANA_LINE = {
    "food": {"id": "999", "version": "77"},
    "serving_size": {"value": 100, "unit": "g", "nutrition_multiplier": 0.85},
    "servings": 2,
}


def test_creates_from_searched_ids(recipe_client, store):
    food_search.search_food(recipe_client, "banana", remember=store.remember_foods)
    result = create(
        recipe_client, store, [{"food_id": "111", "weight_id": "20", "quantity": 2}]
    )
    (sent,) = posted(recipe_client, "v2/recipes")
    assert sent["json"] == {
        "items": [
            {
                "name": "Banana Mash",
                "servings": 2,
                "public": False,
                "ingredients": [BANANA_LINE],
            }
        ]
    }
    assert result["recipe_id"] == "13"
    assert result["per_serving"]["calories"] == 89.2
    assert result["ingredients"][0]["calories"] == 178.5


def test_creates_from_an_exact_query_and_amount(recipe_client, store):
    create(recipe_client, store, [{"query": "Banana", "amount": "200 g"}])
    (sent,) = posted(recipe_client, "v2/recipes")
    assert sent["json"]["items"][0]["ingredients"] == [BANANA_LINE]


def test_a_vague_query_creates_nothing_and_offers_ready_options(recipe_client, store):
    result = create(recipe_client, store, [{"query": "ripe fruit", "amount": "200 g"}])
    assert not posted(recipe_client, "v2/recipes")
    assert result["created"] is None and result["needs_choice"]
    (choice,) = result["choices"]
    assert choice["ingredient"] == 1
    option = choice["options"][0]
    assert (option["food_id"], option["weight_id"], option["quantity"]) == (
        "111",
        "20",
        2.0,
    )
    picked = {key: option[key] for key in ("food_id", "weight_id", "quantity")}
    assert create(recipe_client, store, [picked])["created"] == "Banana Mash"


def test_unknown_ids_need_a_search_or_a_name(recipe_client, store):
    ids = {"food_id": "111", "weight_id": "10"}
    with pytest.raises(recipe_creation.DiaryLookupError, match="fitness_search_food"):
        create(recipe_client, store, [ids])
    assert create(recipe_client, store, [{**ids, "query": "banana"}])["created"]


def test_refuses_a_weight_id_of_another_food(recipe_client, store):
    with pytest.raises(recipe_creation.DiaryLookupError, match="isn't a serving"):
        create(
            recipe_client,
            store,
            [{"food_id": "111", "weight_id": "30", "query": "banana"}],
        )
    assert not posted(recipe_client, "v2/recipes")


def test_refuses_servings_that_dont_line_up(recipe_client, store):
    details = recipe_client.session.routes[("GET", "v2/foods/999?")]
    details.json()["item"]["serving_sizes"].pop()
    with pytest.raises(recipe_creation.DiaryLookupError, match="don't line up"):
        create(
            recipe_client,
            store,
            [{"food_id": "111", "weight_id": "10", "query": "banana"}],
        )


def test_refuses_an_amount_no_food_can_measure(recipe_client, store):
    with pytest.raises(recipe_creation.DiaryLookupError, match="measured as '2 cups'"):
        create(recipe_client, store, [{"query": "banana", "amount": "2 cups"}])


def test_refuses_a_name_already_saved(recipe_client, store):
    with pytest.raises(recipe_creation.RecipeExists, match="ID 11"):
        create(
            recipe_client,
            store,
            [{"query": "banana", "amount": "200 g"}],
            name="turkey  chili",
        )
    assert not posted(recipe_client, "v2/recipes")


@pytest.mark.parametrize(
    "ingredient",
    [
        "banana",
        {},
        {"query": "banana"},
        {"query": "banana", "amount": "200"},
        {"query": "banana", "quantity": 2},
        {"food_id": "111"},
        {"food_id": "111", "weight_id": "10", "quantity": 0},
        {"food_id": "111", "weight_id": "10", "amount": "200 g"},
    ],
)
def test_bad_ingredients_fail_before_any_request(recipe_client, store, ingredient):
    with pytest.raises(ValueError, match="ingredient 1"):
        create(recipe_client, store, [ingredient])
    assert recipe_client.session.calls == []


def test_an_unreadable_answer_is_never_retried(recipe_client, store):
    recipe_client.session.route("POST", "v2/recipes", FakeResponse(json_data={}))
    with pytest.raises(recipe_creation.UnreadableRecipe) as excinfo:
        create(recipe_client, store, [{"query": "banana", "amount": "200 g"}])
    assert not mfp_client.is_auth_error(excinfo.value)


def test_search_output_is_the_same_with_the_id_cache(recipe_client, store):
    plain = food_search.search_food(recipe_client, "banana")
    assert plain == food_search.search_food(
        recipe_client, "banana", remember=store.remember_foods
    )
    assert store.food_listing("111")["weight_ids"] == ["10", "20"]
    assert store.food_listing("222") is None


def test_a_broken_id_cache_doesnt_break_search(recipe_client, store):
    store.conn.execute("DROP TABLE food_ref")
    assert food_search.search_food(
        recipe_client, "banana", remember=store.remember_foods
    )


def test_log_recipe_tool(recipe_client, tmp_path, monkeypatch):
    class Context:
        async def info(self, message):
            pass

    monkeypatch.setattr(server_module, "_store", Store(tmp_path / "s.db"))
    monkeypatch.setattr(mfp_client, "get_client", lambda: recipe_client)
    monkeypatch.setattr(mfp_client, "persist_cached_session", lambda: None)
    result = asyncio.run(
        server_module.fitness_log_recipe(
            "Turkey Chili", 1, "lunch", "2026-07-08", ctx=Context()
        )
    )
    assert result["ok"] and len(result["added_entries"]) == 1
    assert result["day"]["day"] == "2026-07-08"
