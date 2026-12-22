from .entry_matching import DiaryLookupError, collapse_whitespace
from .mfp_web import api_headers, api_url, require_status
from .recipe_ingredients import Ingredient, check_ingredient, resolve
from .recipes import is_positive, list_recipes, recipe_view


class RecipeExists(DiaryLookupError):
    pass


class UnreadableRecipe(DiaryLookupError):
    pass


def _refuse_duplicate(client, name: str) -> None:
    """MFP saves a second recipe under the same name, and logging then can't
    tell the two apart."""
    for recipe in list_recipes(client):
        if recipe["name"].lower() == name.lower():
            raise RecipeExists(
                f"a recipe named {recipe['name']!r} already exists (ID "
                f"{recipe['recipe_id']}), so nothing was created. Use another name, "
                "or log it with fitness_log_recipe."
            )


def _post_recipe(client, name: str, servings: float, lines: list[dict]) -> dict:
    recipe = {
        "name": name,
        "servings": servings,
        "public": False,
        "ingredients": lines,
    }
    resp = client.session.post(
        api_url(client, "recipes"),
        json={"items": [recipe]},
        headers=api_headers(
            client, {"Accept": "application/json", "Content-Type": "application/json"}
        ),
    )
    require_status(resp, "/v2/recipes", (200, 201))
    try:
        return recipe_view(resp.json()["items"][0])
    except Exception as exc:
        raise UnreadableRecipe(
            f"MyFitnessPal accepted the recipe {name!r}, but its answer could not be "
            f"read ({type(exc).__name__}). Check fitness_list_recipes before "
            "creating it again."
        ) from exc


def create_recipe(
    client, store, name: str, servings: float, ingredients: list[dict]
) -> dict:
    title = collapse_whitespace(name or "")
    if not title:
        raise ValueError("name is required")
    if not is_positive(servings):
        raise ValueError(f"servings must be a number above 0, not {servings!r}")
    if not ingredients:
        raise ValueError("a recipe needs at least one ingredient")
    for position, ingredient in enumerate(ingredients, start=1):
        check_ingredient(ingredient, position)
    _refuse_duplicate(client, title)
    resolved = [resolve(client, store, ingredient) for ingredient in ingredients]
    choices = [
        {"ingredient": position, **found}
        for position, found in enumerate(resolved, start=1)
        if not isinstance(found, Ingredient)
    ]
    if choices:
        return {
            "created": None,
            "needs_choice": True,
            "next_step": (
                "nothing was created; call fitness_create_recipe again, replacing "
                "each ingredient listed in choices with the food_id, weight_id and "
                "quantity of one of its options"
            ),
            "choices": choices,
        }
    made = _post_recipe(
        client, title, servings, [ingredient.recipe_line() for ingredient in resolved]
    )
    return {
        "created": made["name"],
        **made,
        "ingredients": [ingredient.view() for ingredient in resolved],
    }
