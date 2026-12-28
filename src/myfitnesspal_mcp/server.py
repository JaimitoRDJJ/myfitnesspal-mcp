import asyncio
import datetime
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import ToolAnnotations

from . import (
    __version__,
    api_diary,
    day_completion,
    day_values,
    diary,
    exercise,
    food_logging,
    food_search,
    goals,
    measurements,
    mfp_client,
    notes,
    recipe_creation,
    recipes,
    refresh,
    sync,
    water,
    week_summary,
)
from .food_ranking import MacroTargets
from .store import DAY_VALUE_METRICS, MeasurementStore, Store, trend_column


class _Server(MCPServer):
    # mcp 2.x reports any exception that isn't a ToolError as a bare "Error
    # executing tool", but ours are written for the model to act on (see
    # no_matching_entry) and never carry cookies or tokens.
    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context | None = None
    ) -> Any:
        try:
            return await super().call_tool(name, arguments, context)
        except UnexpectedToolError as exc:
            if exc.__cause__ is None:
                raise
            raise ToolError(f"Error executing tool {name}: {exc.__cause__}") from exc


mcp = _Server("myfitnesspal", version=__version__)

READS_MFP = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
READS_LOCAL = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
ADDS_TO_MFP = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True
)
SETS_IN_MFP = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=True
)
CHANGES_MFP = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True
)
SETS_LOCAL = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False
)

_store: Store | None = None
_measurement_store: MeasurementStore | None = None

WAIST_RANGE_IN = (15, 100)


def get_store() -> Store:
    global _store
    if _store is None:
        _store = Store()
    return _store


def get_measurement_store() -> MeasurementStore:
    global _measurement_store
    if _measurement_store is None:
        _measurement_store = MeasurementStore()
    return _measurement_store


def parse_day(value: str | None) -> datetime.date:
    if value is None:
        return datetime.date.today()
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"dates must be YYYY-MM-DD, got {value!r}") from None


def parse_range(
    start: str | None, end: str | None, span_days: int = 30
) -> tuple[datetime.date, datetime.date]:
    end_day = parse_day(end)
    if start is None:
        start_day = end_day - datetime.timedelta(days=span_days)
    else:
        start_day = parse_day(start)
    if start_day > end_day:
        raise ValueError("start must be on or before end")
    return start_day, end_day


async def run_with_refresh(ctx: Context, op: Callable[[], Any]) -> Any:
    try:
        result = await asyncio.to_thread(op)
    except Exception as exc:
        if not mfp_client.is_auth_error(exc):
            raise
        await ctx.info(
            "MyFitnessPal rejected the session — refreshing credentials and retrying."
        )
        try:
            await asyncio.to_thread(refresh.refresh_session)
            result = await asyncio.to_thread(op)
        except Exception as retry_exc:
            await ctx.info("Session refresh failed.")
            message = mfp_client.RECONNECT_HINT
            if str(retry_exc) != mfp_client.RECONNECT_HINT:
                message = f"{message} (retry after refresh failed: {retry_exc})"
            raise RuntimeError(message) from retry_exc
        await ctx.info("Session refreshed; the retried call succeeded.")
    await asyncio.to_thread(mfp_client.persist_cached_session)
    return result


async def with_session(ctx: Context, op: Callable[[Store, Any], Any]) -> Any:
    """Resolves the client inside the retried call so a refreshed session is
    picked up."""
    return await run_with_refresh(ctx, lambda: op(get_store(), mfp_client.get_client()))


async def refresh_after_write(ctx: Context, day: datetime.date) -> dict:
    def refresh_op(store, client):
        sync.refresh_day(store, client, day)

    try:
        await with_session(ctx, refresh_op)
    except Exception as exc:
        return {
            "refresh_warning": (
                f"the diary change was saved, but refreshing the local copy of "
                f"{day.isoformat()} failed ({exc}); don't repeat the change"
            )
        }
    return {}


async def add_with_session(ctx: Context, op: Callable[[Store, Any], Any]) -> dict:
    try:
        return await with_session(ctx, op)
    except food_logging.UnconfirmedAdd as exc:
        await refresh_after_write(ctx, exc.day)
        raise


@mcp.tool(title="Get day summary", annotations=READS_MFP)
async def fitness_get_day(date: str | None = None, ctx: Context = None) -> dict:
    """Nutrition summary, diary entries, the MyFitnessPal daily note, and the
    local feel note for a day.

    `goals` are the day's MyFitnessPal targets (calories, protein, carbs, fat)
    and `remaining` is goal minus what is logged (negative: over the goal);
    null where MyFitnessPal has no goal. These goals include what exercise
    added that day; fitness_get_goals has the base goals.

    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        sync.poll(store, client)
        sync.refresh_day(store, client, day)
        return store.day_record(day.isoformat())

    return await with_session(ctx, op)


@mcp.tool(title="Search foods", annotations=READS_MFP)
async def fitness_search_food(
    query: str, limit: int = 5, with_macros: bool = True, ctx: Context = None
) -> dict:
    """Search MyFitnessPal's food database and return candidate matches.

    Each candidate has name, brand, calories, macros, serving, and the
    food_id + weight_id to pass to fitness_log_food to log exactly that item.
    """

    def op(store, client):
        return {
            "query": query,
            "results": food_search.search_food(
                client, query, limit, with_macros, remember=store.remember_foods
            ),
        }

    return await with_session(ctx, op)


@mcp.tool(title="Draft food entry", annotations=READS_MFP)
async def fitness_draft_food(
    query: str,
    quantity: float = 1.0,
    meal: str = food_logging.DEFAULT_MEAL,
    date: str | None = None,
    min_calories: float | None = None,
    max_calories: float | None = None,
    min_protein: float | None = None,
    max_protein: float | None = None,
    min_carbs: float | None = None,
    max_carbs: float | None = None,
    min_fat: float | None = None,
    max_fat: float | None = None,
    limit: int = 10,
    ctx: Context = None,
) -> dict:
    """Draft a food entry: numbered options to choose from before logging.

    Each option lists every serving size with its calories/protein/carbs/fat
    for the whole entry (serving × quantity) and a suggested_serving. The
    min_/max_ targets (grams; calories in kcal) also apply to the whole
    entry: options that fit come first, near misses follow, flagged
    fits_targets=false. A food you've confirmed before for this query is
    pinned to the top. The order is fixed once drafted.

    Log a choice with fitness_log_food(draft_id=..., option=N, serving=M);
    call this again with different targets to refine. Drafts last 24 hours.
    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)
    targets = MacroTargets(
        min_calories=min_calories,
        max_calories=max_calories,
        min_protein=min_protein,
        max_protein=max_protein,
        min_carbs=min_carbs,
        max_carbs=max_carbs,
        min_fat=min_fat,
        max_fat=max_fat,
    )

    def op(store, client):
        return food_logging.draft_food(
            client,
            store,
            query,
            day,
            meal=meal,
            quantity=quantity,
            targets=targets,
            limit=limit,
        )

    return await with_session(ctx, op)


@mcp.tool(title="Log food", annotations=ADDS_TO_MFP)
async def fitness_log_food(
    query: str | None = None,
    meal: str | None = None,
    quantity: float | None = None,
    date: str | None = None,
    draft_id: str | None = None,
    option: int | None = None,
    serving: int | None = None,
    pin: bool = True,
    food_id: str | None = None,
    weight_id: str | None = None,
    ctx: Context = None,
) -> dict:
    """Log a food to the real MyFitnessPal diary.

    Preferred: pick from a fitness_draft_food draft with draft_id + option
    (+ serving, default the option's suggested_serving). meal, quantity, and
    date default to the draft's. pin=True remembers the choice so logging
    the same query later reuses this food and serving.

    With only `query`: logs a pinned food, or the single exact-name match;
    otherwise nothing is logged and a draft is returned (needs_choice=true)
    to pick from. With food_id + weight_id (from fitness_search_food): logs
    exactly that item, `query` being its display name.

    A logged result lists `added_entries` (meal, name): what MyFitnessPal
    actually put in the diary. MyFitnessPal accepts any food_id, so if the
    names are not the food you meant, delete them. An error saying no entry
    was added means nothing was logged. An error saying the diary could not
    be read back means the food may be logged: check with fitness_get_day
    before logging it again.

    meal: breakfast|lunch|dinner|snacks (default breakfast) or any meal name
    on the account. quantity: number of servings (default 1).
    date: YYYY-MM-DD (default today).
    """
    explicit_day = parse_day(date) if date else None
    day = explicit_day or parse_day(None)
    chosen_meal = meal or food_logging.DEFAULT_MEAL
    chosen_quantity = 1.0 if quantity is None else quantity

    def op(store, client):
        if draft_id is not None:
            if option is None:
                raise ValueError("option is required with draft_id")
            return food_logging.log_from_draft(
                client,
                store,
                draft_id,
                option,
                serving=serving,
                quantity=quantity,
                meal=meal,
                day=explicit_day,
                pin=pin,
            )
        if food_id is not None and weight_id is not None:
            food = {
                "food_id": food_id,
                "weight_id": weight_id,
                "name": query or food_id,
            }
            logged = food_logging.log_exact(
                client, food, day, chosen_meal, quantity=chosen_quantity
            )
            return {**logged, "source": "ids"}
        if query:
            return food_logging.log_by_query(
                client, store, query, day, meal=chosen_meal, quantity=chosen_quantity
            )
        raise ValueError("pass draft_id + option, food_id + weight_id, or query")

    result = await add_with_session(ctx, op)
    if not result.get("logged"):
        return {"ok": True, **result}
    refresh_warning = await refresh_after_write(
        ctx, datetime.date.fromisoformat(result["date"])
    )
    return {
        "ok": True,
        **result,
        **refresh_warning,
        "day": get_store().day_record(result["date"]),
    }


@mcp.tool(title="List saved recipes", annotations=READS_MFP)
async def fitness_list_recipes(ctx: Context = None) -> dict:
    """List the recipes saved in the MyFitnessPal account.

    Each has recipe_id, name, servings (how many the whole recipe makes),
    per_serving calories, protein, carbs and fat, and ingredients: name, brand,
    amount and unit for the whole recipe. Recipes don't show up in
    fitness_search_food; log one with fitness_log_recipe.
    """

    def op(store, client):
        return {"recipes": recipes.list_recipes(client)}

    return await with_session(ctx, op)


@mcp.tool(title="Create recipe", annotations=ADDS_TO_MFP)
async def fitness_create_recipe(
    name: str, servings: float, ingredients: list[dict], ctx: Context = None
) -> dict:
    """Create a private recipe in the MyFitnessPal account. It shows up in the
    app's saved recipes; log it afterwards with fitness_log_recipe.

    servings: how many servings the whole recipe makes. ingredients: one
    object per ingredient for the whole recipe, each either
    - {food_id, weight_id, quantity}: ids from one fitness_search_food result,
      quantity being how many of that serving go in (default 1), or
    - {query, amount}: a food name and a number with a unit, e.g.
      {"query": "canola oil", "amount": "2 tsp"}.

    A query is used directly only when it is a remembered food or matches
    exactly one name. Otherwise nothing is created and needs_choice=true
    comes back with `choices`: for each such ingredient, options whose
    food_id, weight_id and quantity already equal the amount asked for, with
    their calories and macros. Pick a plausible one (compare raw with cooked,
    and the calories) and call this again with it in place of the query.

    A created recipe returns recipe_id, servings, per_serving calories,
    protein, carbs and fat as MyFitnessPal computed them, and the ingredients
    used. A name that already exists is refused. An error saying the answer
    could not be read means it may exist: check fitness_list_recipes first.
    """

    def op(store, client):
        return recipe_creation.create_recipe(client, store, name, servings, ingredients)

    return {"ok": True, **await with_session(ctx, op)}


@mcp.tool(title="Log recipe", annotations=ADDS_TO_MFP)
async def fitness_log_recipe(
    recipe: str,
    servings: float = 1.0,
    meal: str = food_logging.DEFAULT_MEAL,
    date: str | None = None,
    ctx: Context = None,
) -> dict:
    """Log a saved MyFitnessPal recipe to the real diary as one entry.

    recipe: its name (a unique part works) or recipe_id, from
    fitness_list_recipes. servings: how many servings were eaten (default 1).
    meal: breakfast|lunch|dinner|snacks (default breakfast) or any meal name
    on the account. date: YYYY-MM-DD (default today).

    `added_entries` lists what MyFitnessPal actually put in the diary. An
    error saying no entry was added means nothing was logged. An error saying
    the diary could not be read back means it may be logged: check with
    fitness_get_day before logging it again.
    """
    day = parse_day(date)

    def op(store, client):
        return recipes.log_recipe(client, recipe, day, meal, servings=servings)

    result = await add_with_session(ctx, op)
    return {
        "ok": True,
        **result,
        **await refresh_after_write(ctx, day),
        "day": get_store().day_record(day.isoformat()),
    }


@mcp.tool(title="List remembered foods", annotations=READS_LOCAL)
def fitness_list_food_pins() -> dict:
    """List remembered food choices (query → food and serving) that
    fitness_log_food reuses. Stored locally only."""
    return {"pins": get_store().pins()}


@mcp.tool(title="Forget remembered food", annotations=SETS_LOCAL)
def fitness_clear_food_pin(query: str | None = None, clear_all: bool = False) -> dict:
    """Forget a remembered food choice for `query`, or every choice with
    clear_all=True, so the next log of that query drafts options again."""
    store = get_store()
    if clear_all:
        return {"cleared": store.clear_pins()}
    if not query:
        raise ValueError("pass query, or clear_all=True")
    return {"cleared": int(store.clear_pin(query))}


@mcp.tool(title="Delete food entry", annotations=CHANGES_MFP)
async def fitness_delete_food(
    query: str, meal: str | None = None, date: str | None = None, ctx: Context = None
) -> dict:
    """Remove a food from the MyFitnessPal diary by name match.

    query: text matched against logged entry names (e.g. "banana"). If this
    matches nothing, the error lists what's actually logged that day/meal — use
    that to retry with a better query. If it matches more than one entry (and
    none is an exact name match), the error lists the candidates; narrow `query`
    to pick one. Identical duplicates (same name, including its quantity, in
    the same meal) are interchangeable, so one of them is removed; call again
    to remove another.
    meal: optional breakfast|lunch|dinner|snacks or any meal name on the
    account, to disambiguate duplicates. date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        return diary.delete_food(client, day, query, meal)

    result = await with_session(ctx, op)
    return {"ok": True, **result, **await refresh_after_write(ctx, day)}


@mcp.tool(title="Replace food entry", annotations=CHANGES_MFP)
async def fitness_modify_food(
    query: str,
    new_query: str | None = None,
    meal: str = food_logging.DEFAULT_MEAL,
    quantity: float | None = None,
    date: str | None = None,
    draft_id: str | None = None,
    option: int | None = None,
    serving: int | None = None,
    ctx: Context = None,
) -> dict:
    """Replace a MyFitnessPal diary entry: deletes the match, then adds a food.

    query: the existing entry to replace (name match) within `meal`. If this
    matches nothing, the error lists what's actually logged that day/meal — use
    that to retry with a better query. If it matches more than one entry (and
    none is an exact name match), the error lists the candidates; narrow `query`
    to pick one. Of several identical duplicates, one is replaced.
    new_query: the food to add instead; omit to re-add `query` (e.g. to change
    quantity). The replacement is chosen like fitness_log_food's: a pinned
    food or a single exact-name match is used directly; otherwise nothing is
    changed and a draft comes back (needs_choice=true) — call again with the
    same query plus draft_id + option (and optionally serving).
    meal: breakfast|lunch|dinner|snacks or any meal name on the account,
    used for both the delete and the add. quantity: servings (default 1, or
    the draft's). date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        return food_logging.modify_food(
            client,
            store,
            day,
            meal,
            query=query,
            new_query=new_query,
            quantity=quantity,
            draft_id=draft_id,
            option=option,
            serving=serving,
        )

    result = await add_with_session(ctx, op)
    if result.get("needs_choice"):
        return {"ok": True, **result}
    return {"ok": True, **result, **await refresh_after_write(ctx, day)}


@mcp.tool(title="Complete diary day", annotations=SETS_IN_MFP)
async def fitness_complete_day(
    complete: bool | None = None, date: str | None = None, ctx: Context = None
) -> dict:
    """Report whether a MyFitnessPal diary day is marked complete, or mark it
    complete (the Food tab's "Complete This Entry") or reopen it.

    complete: omit (default) to only report the state; true to mark the day
    complete; false to reopen it ("Make Additional Entries").
    date: YYYY-MM-DD (default: today). `complete` is null when the diary page
    has no completion section. On a complete day, `message` is MyFitnessPal's
    text under the button: its five-week weight projection, or a warning that
    the day is under the calorie minimum; otherwise it is null.
    """
    day = parse_day(date)

    def op(store, client):
        if complete is None:
            return day_completion.day_state(client, day)
        return day_completion.set_day_complete(client, day, complete)

    return {"ok": True, **await with_session(ctx, op)}


@mcp.tool(title="Log weight", annotations=SETS_IN_MFP)
async def fitness_log_weight(
    weight: float, date: str | None = None, ctx: Context = None
) -> dict:
    """Log a weight measurement to MyFitnessPal.

    weight: in your MyFitnessPal account's display unit (kg or lbs).
    Logging twice for the same date updates that day's measurement.
    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        result = measurements.set_weight(client, day, weight)
        store.upsert_nutrition(day.isoformat(), weight=result["weight"])
        return {"ok": True, **result}

    return await with_session(ctx, op)


@mcp.tool(title="Log water", annotations=CHANGES_MFP)
async def fitness_log_water(
    amount: float,
    unit: str = "cup",
    replace: bool = False,
    date: str | None = None,
    ctx: Context = None,
) -> dict:
    """Log water to the real MyFitnessPal water tracker.

    amount: quantity to add to the day's total. unit: cup | fl_oz | ml | l
    (common spellings like "cups", "oz", "fl oz", "milliliters", "litres" are
    accepted). replace: set the day's total to `amount` instead of adding —
    use it to correct a mislogged total (amount=0 clears the day).
    Returns previous_ml; to undo a mistake, call again with
    amount=previous_ml, unit="ml", replace=True.
    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        result = water.log_water(client, day, amount, unit, replace=replace)
        store.upsert_nutrition(day.isoformat(), water_ml=result["water_ml"])
        return {"ok": True, **result}

    return await with_session(ctx, op)


@mcp.tool(title="Get exercise diary", annotations=READS_MFP)
async def fitness_get_exercise(date: str | None = None, ctx: Context = None) -> dict:
    """Read the MyFitnessPal exercise diary (cardio + strength) for a day.

    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        return exercise.get_exercise(client, day)

    return await with_session(ctx, op)


@mcp.tool(title="List exercise entries", annotations=READS_MFP)
async def fitness_get_exercise_entries(
    date: str | None = None, ctx: Context = None
) -> dict:
    """List a day's cardio and strength exercise-diary entries.

    Each entry has its section, name, and that section's columns (cardio:
    minutes, calories_burned; strength: sets, reps_set, weight_set). entry_id
    is informational only — fitness_delete_exercise deletes by name match.
    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        doc, _ = exercise.exercise_page(client, day)
        return {"day": day.isoformat(), "entries": exercise.exercise_entries(doc)}

    return await with_session(ctx, op)


@mcp.tool(title="Delete exercise entry", annotations=CHANGES_MFP)
async def fitness_delete_exercise(
    query: str,
    date: str | None = None,
    all_matches: bool = False,
    ctx: Context = None,
) -> dict:
    """Remove exercise-diary entries by name match (case-insensitive).

    query: text matched against logged exercise names. By default deletes
    exactly one entry, like fitness_delete_food: an exact name match wins;
    otherwise several matches raise an error listing the candidates, and no
    match raises an error listing what's actually logged. Of several identical
    rows (same name and columns), one is removed.
    all_matches: delete every entry whose name contains `query` — for
    cleaning up syncs that log one workout as several same-named rows
    (e.g. Garmin's "Aerobics, general"). Check fitness_get_exercise_entries
    first; a short query can match many entries.
    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        return exercise.delete_exercise(client, day, query, all_matches=all_matches)

    return await with_session(ctx, op)


@mcp.tool(title="Get daily note", annotations=READS_MFP)
async def fitness_get_note(date: str | None = None, ctx: Context = None) -> dict:
    """Read the MyFitnessPal daily diary note (the free-text 'Notes' box at the
    bottom of the day) straight from your account.

    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        body = notes.get_note(client, day)
        store.set_note(day.isoformat(), body)
        return {"day": day.isoformat(), "note": body}

    return await with_session(ctx, op)


@mcp.tool(title="Write daily note", annotations=CHANGES_MFP)
async def fitness_log_note(
    text: str, date: str | None = None, append: bool = False, ctx: Context = None
) -> dict:
    """Write the MyFitnessPal daily diary note (the free-text 'Notes' box at the
    bottom of the day). This is your real MFP note, synced to your account —
    distinct from the local-only fitness_log_feel.

    text: the note body. append: add to the existing note on a new line instead
    of replacing it. date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        result = notes.push_note(client, day, text, append=append)
        store.set_note(day.isoformat(), result["note"])
        return {"ok": True, **result}

    return await with_session(ctx, op)


@mcp.tool(title="Save feel note", annotations=SETS_LOCAL)
def fitness_log_feel(
    note: str | None = None, rating: int | None = None, date: str | None = None
) -> dict:
    """Save a 'how I feel today' note. Stored locally only — never sent to
    MyFitnessPal.

    rating: optional 1-5. date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)
    return get_store().set_feel(day.isoformat(), note, rating)


@mcp.tool(title="Log waist measurement", annotations=SETS_IN_MFP)
async def fitness_log_measurement(
    waist_in: float, date: str | None = None, ctx: Context = None
) -> dict:
    """Log a waist measurement to MyFitnessPal's "Waist" body measurement. Body
    weight goes through fitness_log_weight instead.

    waist_in: waist in inches (convert from cm first: cm / 2.54).
    Logging twice for the same date replaces that day's measurement and keeps
    its note. Returns the value MyFitnessPal shows afterwards, and
    previous_waist_in: what it replaced (null if nothing was logged).
    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)
    low, high = WAIST_RANGE_IN
    if not low <= waist_in <= high:
        raise ValueError(
            f"waist_in must be between {low} and {high} inches, got {waist_in:g}"
        )

    def op(store, client):
        saved = measurements.set_waist(client, day, waist_in)
        shown = day.isoformat()
        note = get_measurement_store().notes(shown, shown).get(shown)
        return {"ok": True, "date": shown, "note": note, **saved}

    return await with_session(ctx, op)


@mcp.tool(title="Get waist measurements", annotations=READS_MFP)
async def fitness_get_measurements(
    start: str | None = None, end: str | None = None, ctx: Context = None
) -> dict:
    """Waist measurements from MyFitnessPal over a date range, oldest first.
    For body weight use fitness_get_trends with metric="weight".

    start/end: YYYY-MM-DD (default: last 30 days).
    Returns {start, end, measurements: [{date, waist_in, note}, ...]}. Notes
    are stored locally, not in MyFitnessPal.
    """
    start_day, end_day = parse_range(start, end)

    def op(store, client):
        first, last = start_day.isoformat(), end_day.isoformat()
        written = get_measurement_store().notes(first, last)
        waists = measurements.waist_history(client, start_day, end_day)
        return {
            "start": first,
            "end": last,
            "measurements": [
                {
                    "date": day.isoformat(),
                    "waist_in": value,
                    "note": written.get(day.isoformat()),
                }
                for day, value in waists.items()
            ],
        }

    return await with_session(ctx, op)


@mcp.tool(title="Quick Add calories", annotations=ADDS_TO_MFP)
async def fitness_quick_add(
    date: str,
    meal: str,
    calories: float,
    protein: float | None = None,
    carbs: float | None = None,
    fat: float | None = None,
    description: str | None = None,
    ctx: Context = None,
) -> dict:
    """Add a MyFitnessPal Quick Add entry (calories, plus macros if known) for a
    meal without a food to look up, like a home-cooked family plate.

    date: YYYY-MM-DD. meal: breakfast|lunch|dinner|snacks or any meal name on
    the account. protein, carbs, fat: grams; leave out what isn't known.
    description: MyFitnessPal Quick Adds can't hold any text, so it is only
    repeated in the result (description_saved=false); use fitness_log_note to
    keep it with the day.

    `added_entries` is what MyFitnessPal actually added, and `day` has the new
    totals. Each call adds another entry. Undo with fitness_delete_food using
    the entry's name.
    """
    day = parse_day(date)
    amounts = api_diary.validate_quick_add(calories, protein, carbs, fat)

    def op(store, client):
        return api_diary.quick_add(client, day, meal, amounts)

    result = await add_with_session(ctx, op)
    if description:
        result = {**result, "description": description, "description_saved": False}
    return {
        "ok": True,
        **result,
        **await refresh_after_write(ctx, day),
        "day": get_store().day_record(day.isoformat()),
    }


@mcp.tool(title="Copy meal", annotations=ADDS_TO_MFP)
async def fitness_copy_meal(
    from_date: str, from_meal: str, to_date: str, to_meal: str, ctx: Context = None
) -> dict:
    """Copy every entry of one meal to another day and meal, with the same
    servings. What is already logged there stays.

    from_date/to_date: YYYY-MM-DD. from_meal/to_meal: breakfast|lunch|dinner|
    snacks or any meal name on the account.
    `added_entries` is what MyFitnessPal actually added, and `day` has the new
    totals; `warning` appears if the copy doesn't match the original. Calling
    it again copies everything again.
    """
    from_day, to_day = parse_day(from_date), parse_day(to_date)

    def op(store, client):
        return api_diary.copy_meal(client, from_day, from_meal, to_day, to_meal)

    result = await add_with_session(ctx, op)
    return {
        "ok": True,
        **result,
        **await refresh_after_write(ctx, to_day),
        "day": get_store().day_record(to_day.isoformat()),
    }


@mcp.tool(title="Get goals", annotations=READS_MFP)
async def fitness_get_goals(date: str | None = None, ctx: Context = None) -> dict:
    """The account's real daily goals, apart from what exercise added.

    `base` is the goals as set (calories, protein, carbs, fat in grams).
    `exercise_calories` is what MyFitnessPal added that day for steps and
    exercise (null: nothing synced), and `adjusted` is the base plus that, the
    numbers fitness_get_day shows. Compare averages with `base`.
    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        return goals.day_goals(client, day)

    return await with_session(ctx, op)


@mcp.tool(title="Set goals", annotations=SETS_IN_MFP)
async def fitness_set_goals(
    calories: float,
    protein: float,
    carbs: float,
    fat: float,
    confirm: bool = False,
    ctx: Context = None,
) -> dict:
    """Change the account's daily calorie and macro goals, from today on.

    With confirm=false (default) nothing changes: it returns `current` and
    `new` to show the user. Pass confirm=true only after the user agreed to
    those numbers. protein, carbs, fat: grams.
    After a change, `goals_now` is read back from MyFitnessPal and `previous`
    has the numbers to restore; `rounded` appears if MyFitnessPal saved
    something else than requested. Past days keep their goals, and goals for
    other nutrients stay as they are.
    """
    wanted = goals.validate(calories, protein, carbs, fat)

    def op(store, client):
        return goals.set_goals(client, parse_day(None), wanted, confirm=confirm)

    result = await with_session(ctx, op)
    if result["changed"]:
        result = {**result, **await refresh_after_write(ctx, parse_day(None))}
    return {"ok": True, **result}


@mcp.tool(title="Get steps and exercise calories", annotations=READS_MFP)
async def fitness_get_activity(start: str, end: str, ctx: Context = None) -> dict:
    """Steps synced to MyFitnessPal and the exercise calories it added, per day.

    start/end: YYYY-MM-DD, at most 92 days.
    Returns {start, end, days: [{date, steps, exercise_calories}, ...]}. null
    means MyFitnessPal has no data for that day, not zero.
    """
    start_day, end_day = parse_range(start, end)
    if (end_day - start_day).days >= day_values.MAX_DAYS:
        raise ValueError(f"at most {day_values.MAX_DAYS} days at a time")

    def op(store, client):
        count = (end_day - start_day).days + 1
        days = [start_day + datetime.timedelta(days=n) for n in range(count)]
        return {
            "start": start_day.isoformat(),
            "end": end_day.isoformat(),
            "days": [api_diary.activity(client, day) for day in days],
        }

    return await with_session(ctx, op)


@mcp.tool(title="Get week summary", annotations=READS_MFP)
async def fitness_get_week_summary(end_date: str, ctx: Context = None) -> dict:
    """Everything for a weekly check-in: the 7 days ending on end_date.

    end_date: YYYY-MM-DD, today or earlier.
    Returns days_logged and days_without_entries; average calories and protein
    over the logged days only, against the base goals (without exercise);
    weight entries, their average and the previous 7 days' average; waist
    entries; and per day the calories, protein and whether a Dinner entry
    exists (dinner_logged=false can mean an unlogged family meal).
    end_date_still_in_progress=true means the last day may not be complete. If
    that day has no Dinner entry yet, the calorie and protein averages leave it
    out (left_out_of_averages has its date); everything else includes it.
    """
    end_day = parse_day(end_date)

    def op(store, client):
        return week_summary.week_summary(client, end_day, parse_day(None))

    return await with_session(ctx, op)


@mcp.tool(title="Get metric trend", annotations=READS_MFP)
async def fitness_get_trends(
    metric: str, start: str | None = None, end: str | None = None, ctx: Context = None
) -> dict:
    """A single metric over a date range, for charts/analysis.

    metric: weight | calories_in | protein | carbs | fat | fiber | sodium |
    sugar | water. fiber and sugar are in grams, sodium in mg, water in mL.
    Those three nutrients count only foods whose MyFitnessPal listing has them,
    so a total can be low. The last four cover at most 92 days.
    start/end: YYYY-MM-DD (default: last 30 days).
    Returns {metric, points: [{day, value}, ...]} with nulls omitted.
    """
    if metric not in DAY_VALUE_METRICS:
        trend_column(metric)
    start_day, end_day = parse_range(start, end)

    def op(store, client):
        if metric in DAY_VALUE_METRICS:
            points = day_values.trend(
                store, client, metric, start_day, end_day, parse_day(None)
            )
            return {"metric": metric, "points": points}
        sync.poll(store, client)
        sync.refresh_unsettled(store, client, start_day, end_day)
        return {
            "metric": metric,
            "points": store.trend(metric, start_day.isoformat(), end_day.isoformat()),
        }

    return await with_session(ctx, op)


@mcp.tool(title="Export date range", annotations=READS_MFP)
async def fitness_bulk_export(
    start: str | None = None,
    end: str | None = None,
    sync_first: bool = False,
    ctx: Context = None,
) -> dict:
    """Export a whole date range at once for analysis: per-day nutrition
    totals, goals and remaining, food entries with macros, the MyFitnessPal
    daily note, and local feel notes. Read-only.

    start/end: YYYY-MM-DD (default: last 30 days ending today).
    sync_first: gap-fill from MyFitnessPal before exporting. Off by default so
    large historical exports stay fast on cached data.
    """
    start_day, end_day = parse_range(start, end)

    def op():
        store = get_store()
        if sync_first:
            sync.backfill(store, mfp_client.get_client(), start_day, end_day)
        days = store.export_range(start_day.isoformat(), end_day.isoformat())
        return {
            "start": start_day.isoformat(),
            "end": end_day.isoformat(),
            "count": len(days),
            "days": days,
        }

    return await run_with_refresh(ctx, op)
