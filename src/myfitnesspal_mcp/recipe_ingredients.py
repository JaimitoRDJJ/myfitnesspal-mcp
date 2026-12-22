from dataclasses import dataclass

from . import food_search
from .entry_matching import DiaryLookupError
from .food_ranking import entry_nutrition, normalize_query
from .ingredient_amounts import parse_amount, serving_for_amount
from .recipes import is_positive

SEARCH_LIMIT = 10
OPTIONS_LIMIT = 5


class UnusableIngredient(DiaryLookupError):
    pass


@dataclass(frozen=True)
class Ingredient:
    """A food in the amount a recipe uses: `quantity` times its serving size."""

    listing: dict
    details: dict
    serving_index: int
    quantity: float

    @property
    def serving_size(self) -> dict:
        size = self.details["serving_sizes"][self.serving_index]
        return {key: size[key] for key in ("value", "unit", "nutrition_multiplier")}

    def recipe_line(self) -> dict:
        return {
            "food": {"id": self.details["id"], "version": self.details["version"]},
            "serving_size": self.serving_size,
            "servings": self.quantity,
        }

    def view(self) -> dict:
        return {
            "name": self.listing["name"],
            "brand": self.listing.get("brand"),
            "food_id": self.listing["food_id"],
            "weight_id": self.listing["weight_ids"][self.serving_index],
            "quantity": self.quantity,
            "serving": food_search.serving_label(self.serving_size),
            **entry_nutrition(
                self.details["nutrition"],
                self.serving_size["nutrition_multiplier"],
                self.quantity,
            ),
        }


def check_ingredient(ingredient, position: int) -> None:
    where = f"ingredient {position}"
    if not isinstance(ingredient, dict):
        raise ValueError(f"{where} must be an object, not {ingredient!r}")
    if ingredient.get("food_id") and ingredient.get("weight_id"):
        quantity = ingredient.get("quantity", 1)
        if not is_positive(quantity):
            raise ValueError(
                f"{where}: quantity must be a number above 0, not {quantity!r}"
            )
        if ingredient.get("amount") is not None:
            raise ValueError(
                f"{where}: with food_id + weight_id pass quantity (how many of that "
                "serving), not amount"
            )
        return
    if not str(ingredient.get("query") or "").strip() or ingredient.get("food_id"):
        raise ValueError(
            f"{where} needs food_id + weight_id + quantity (from "
            "fitness_search_food), or query + amount"
        )
    if ingredient.get("quantity") is not None:
        raise ValueError(
            f"{where}: with query pass amount (like '825 g'), not quantity"
        )
    try:
        parse_amount(ingredient.get("amount"))
    except ValueError as exc:
        raise ValueError(f"{where}: {exc}") from None


def _known_listing(client, store, food_id: str, query: str | None) -> dict | None:
    """Recipes take a food's v2 id, and MFP has no lookup from the food_id the
    diary uses, so it comes from a search result that showed both."""
    known = store.food_listing(food_id)
    if known or not query:
        return known
    results = food_search.search_results(client, query)
    store.remember_foods(results)
    return store.food_listing(food_id)


def _from_ids(client, store, ingredient: dict) -> Ingredient:
    food_id, weight_id = str(ingredient["food_id"]), str(ingredient["weight_id"])
    listing = _known_listing(client, store, food_id, ingredient.get("query"))
    if listing is None:
        raise UnusableIngredient(
            f"food_id {food_id} isn't from a recent fitness_search_food call. Search "
            "for the food again and retry, or add its name as `query` beside the ids."
        )
    details = food_search.recipe_food(client, listing["external_id"])
    weight_ids = listing["weight_ids"]
    if weight_id not in weight_ids:
        raise UnusableIngredient(
            f"weight_id {weight_id} isn't a serving of {listing['name']!r}. Pass the "
            "food_id and weight_id of one fitness_search_food result."
        )
    if len(weight_ids) != len(details["serving_sizes"]):
        raise UnusableIngredient(
            f"MyFitnessPal's serving sizes for {listing['name']!r} don't line up with "
            "its weight_ids, so the amount would be a guess. Pick another food."
        )
    return Ingredient(
        listing, details, weight_ids.index(weight_id), ingredient.get("quantity", 1)
    )


def _measured(client, listing: dict, amount: str) -> Ingredient | None:
    details = food_search.recipe_food(client, listing["external_id"])
    if len(listing["weight_ids"]) != len(details["serving_sizes"]):
        return None
    fit = serving_for_amount(*parse_amount(amount), details["serving_sizes"])
    if fit is None:
        return None
    return Ingredient(listing, details, *fit)


def _unambiguous(store, query: str, results: list[dict]) -> dict | None:
    pin = store.pin(query)
    if pin:
        return store.food_listing(pin["food_id"])
    exact = {
        result["food_id"]: result
        for result in results
        if normalize_query(result["name"]) == normalize_query(query)
    }
    return next(iter(exact.values())) if len(exact) == 1 else None


def _from_query(client, store, ingredient: dict) -> Ingredient | dict:
    """An Ingredient, or the options to pick from when the query isn't decisive."""
    query, amount = ingredient["query"], ingredient["amount"]
    results = food_search.search_results(client, query)
    store.remember_foods(results)
    usable = [result for result in results if result["external_id"]][:SEARCH_LIMIT]
    chosen = _unambiguous(store, query, usable)
    if chosen:
        measured = _measured(client, chosen, amount)
        if measured:
            return measured
    options = []
    for result in usable:
        measured = _measured(client, result, amount)
        if measured:
            options.append(measured.view())
        if len(options) == OPTIONS_LIMIT:
            break
    if not options:
        raise UnusableIngredient(
            f"no MyFitnessPal food found for {query!r} that can be measured as "
            f"{amount!r}. Try a more general query, or an amount in another unit "
            "(grams work for most foods)."
        )
    return {"query": query, "amount": amount, "options": options}


def resolve(client, store, ingredient: dict) -> Ingredient | dict:
    if ingredient.get("food_id"):
        return _from_ids(client, store, ingredient)
    return _from_query(client, store, ingredient)
