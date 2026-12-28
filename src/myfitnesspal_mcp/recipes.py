import math
from datetime import date

from lxml import html as lh

from . import food_logging
from .diary import DiarySignedOut
from .entry_matching import DiaryLookupError, collapse_whitespace
from .food_ranking import NUTRIENTS
from .mfp_web import api_headers, api_url, site_url

MAX_PAGES = 50
LISTED_NAMES_LIMIT = 15


class RecipeNotFound(DiaryLookupError):
    pass


def recipe_nutrition(contents: dict | None, divisor: float = 1.0) -> dict:
    """MFP stores a recipe's nutrition for the whole recipe, not per serving."""
    contents = contents or {}
    totals = {
        "calories": (contents.get("energy") or {}).get("value"),
        "protein": contents.get("protein"),
        "carbs": contents.get("carbohydrates"),
        "fat": contents.get("fat"),
    }
    return {
        name: None if totals[name] is None else round(totals[name] / divisor, 1)
        for name in NUTRIENTS
    }


def recipe_view(recipe: dict) -> dict:
    servings = recipe.get("servings") or 1.0
    return {
        "recipe_id": str(recipe.get("id")),
        "name": collapse_whitespace(recipe.get("name") or ""),
        "servings": servings,
        "per_serving": recipe_nutrition(recipe.get("nutritional_contents"), servings),
    }


def recipe_ingredients(recipe: dict) -> list[dict]:
    """What the whole recipe takes. A line MFP sends without a measure keeps its
    name with a null amount rather than hiding the recipe."""
    lines = []
    for line in recipe.get("ingredients") or []:
        food, size = line.get("food") or {}, line.get("serving_size") or {}
        value, servings = size.get("value"), line.get("servings")
        lines.append(
            {
                "name": collapse_whitespace(food.get("description") or ""),
                "brand": collapse_whitespace(food.get("brand_name") or "") or None,
                "amount": None
                if value is None or servings is None
                else round(value * servings, 3),
                "unit": size.get("unit"),
            }
        )
    return lines


def _next_page(client, resp) -> str | None:
    """From page 2 on, MFP lists rel=previous before rel=next."""
    for link in (resp.headers.get("link") or "").split(","):
        address, _, relation = link.partition(";")
        url = address.strip(" <>")
        if "next" in relation and url.startswith(client.BASE_API_URL):
            return url
    return None


def list_recipes(client) -> list[dict]:
    url, seen, recipes = api_url(client, "recipes"), set(), {}
    while url and url not in seen and len(seen) < MAX_PAGES:
        seen.add(url)
        resp = client.session.get(
            url, headers=api_headers(client, {"Accept": "application/json"})
        )
        resp.raise_for_status()
        for recipe in resp.json().get("items") or []:
            view = {**recipe_view(recipe), "ingredients": recipe_ingredients(recipe)}
            recipes.setdefault(view["recipe_id"], view)
        url = _next_page(client, resp)
    return list(recipes.values())


def is_positive(value) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value > 0
    )


def _tab_recipe(row) -> dict | None:
    food_ids = row.xpath(".//input[contains(@name, '[food_id]')]/@value")
    options = row.xpath(".//select[contains(@name, '[weight_id]')]/option[@value]")
    cells = row.xpath("./td")
    if not food_ids or not options or len(cells) < 2:
        return None
    return {
        "food_id": food_ids[0],
        "weight_id": options[0].get("value"),
        "name": collapse_whitespace(cells[1].text_content()),
        "serving": collapse_whitespace(options[0].text_content()),
    }


def loggable_recipes(client) -> list[dict]:
    """The Recipes tab of the website's "Add Food to Diary" page, the only place
    that shows the food_id and weight_id /food/add takes for a recipe."""
    found = {}
    for page in range(1, MAX_PAGES + 1):
        resp = client.session.get(
            site_url(client, "food/load_recipes", params={"meal": "0", "page": page}),
            headers=api_headers(client),
            allow_redirects=False,
        )
        if 300 <= resp.status_code < 400:
            raise DiarySignedOut(
                "MyFitnessPal redirected the recipes tab instead of serving it; the "
                "login session has likely expired"
            )
        resp.raise_for_status()
        if not resp.text.strip():
            break
        rows = lh.fromstring(resp.text).xpath("//tr[contains(@class, 'favorite')]")
        recipes = [recipe for recipe in map(_tab_recipe, rows) if recipe]
        if all(recipe["food_id"] in found for recipe in recipes):
            break
        found.update({recipe["food_id"]: recipe for recipe in recipes})
    return list(found.values())


def _listed(recipes: list[dict]) -> str:
    names = "; ".join(
        f"{recipe['name']!r} (ID {recipe['recipe_id']})"
        for recipe in recipes[:LISTED_NAMES_LIMIT]
    )
    if len(recipes) > LISTED_NAMES_LIMIT:
        names += f"; and {len(recipes) - LISTED_NAMES_LIMIT} more"
    return names or "(no saved recipes)"


def find_recipe(saved: list[dict], wanted: str) -> dict:
    target = collapse_whitespace(wanted).lower()
    if not target:
        raise ValueError("recipe must be a saved recipe's name or ID")
    by_id = [recipe for recipe in saved if recipe["recipe_id"] == target]
    exact = [recipe for recipe in saved if recipe["name"].lower() == target]
    partial = [recipe for recipe in saved if target in recipe["name"].lower()]
    found = by_id or exact or partial
    if len(found) == 1:
        return found[0]
    if found:
        raise RecipeNotFound(
            f"{wanted!r} matches several recipes: {_listed(found)}. Pass one "
            "recipe's ID or full name."
        )
    raise RecipeNotFound(f"no saved recipe matches {wanted!r}. Saved: {_listed(saved)}")


def _diary_food(client, recipe: dict) -> dict:
    same_name = [
        loggable
        for loggable in loggable_recipes(client)
        if loggable["name"].lower() == recipe["name"].lower()
    ]
    if len(same_name) == 1:
        return same_name[0]
    if same_name:
        raise RecipeNotFound(
            f"{len(same_name)} saved recipes are named {recipe['name']!r} and "
            "MyFitnessPal's website doesn't tell them apart, so nothing was logged. "
            "Rename one of them in the MyFitnessPal app, then retry."
        )
    raise RecipeNotFound(
        f"MyFitnessPal lists {recipe['name']!r} but doesn't offer it for logging "
        "yet, so nothing was logged. A recipe just created can take a moment; "
        "retry shortly."
    )


def log_recipe(
    client, recipe: str, day: date, meal: str, *, servings: float = 1.0
) -> dict:
    if not is_positive(servings):
        raise ValueError(f"servings must be a number above 0, not {servings!r}")
    chosen = find_recipe(list_recipes(client), recipe)
    food = _diary_food(client, chosen)
    logged = food_logging.log_exact(client, food, day, meal, quantity=servings)
    return {
        **logged,
        "recipe_id": chosen["recipe_id"],
        "per_serving": chosen["per_serving"],
    }
