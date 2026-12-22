# Recipe tools: progress log

Branch `feature/recipes`, started from tag `v-pre-recipes` (upstream v0.6.0,
commit `6c41fd6`), which is byte-for-byte the code the live server runs.

## What was investigated (2026-12-22, read-only, real account)

How the existing food tools work: the server signs in with the saved website
cookie, gets a Bearer token, and sends the same requests as the website. Food
search reads the old `/food/search` page, logging posts to `/food/add`, and
every add is checked by reading the diary back.

Recipes:

| Step | Request | Checked |
| --- | --- | --- |
| List | `GET api.myfitnesspal.com/v2/recipes`, 10 a page, next page in the `Link` header | Live |
| Loggable ids | `GET /food/load_recipes?meal=0&page=N` (the website's "Add Food" Recipes tab): legacy `food_id` and `weight_id` | Live |
| Log | `POST /food/add` with those ids, like any food | Live |
| Create | `POST api.myfitnesspal.com/v2/recipes` | Live |

- `nutritional_contents` of a recipe is the total for the whole recipe, so
  per-serving values are that divided by `servings` (checked against the sum
  of one recipe's ingredients).
- The list and the tab share no id. They are joined on the recipe name.
- A recipe ingredient needs the food's v2 id. The `food_id` from
  `fitness_search_food` is a legacy id, and no lookup from one to the other
  was found.
- The `Link` header lists `previous` before `next` from page 2 on.
- Credit: the create request and the Recipes tab were first worked out in
  upstream pull requests #73 and #74 (open, unmerged, MIT).

## Decisions

- Search results' v2 ids are remembered in the local cache (new table
  `food_ref`), so `food_id` + `weight_id` is enough for an ingredient.
  `fitness_search_food` returns exactly what it did before.
- An ingredient given as query + amount follows `fitness_log_food`'s rule: a
  remembered food or a single exact name match is used; otherwise nothing is
  created and choices come back.
- Creating a recipe with a name that already exists is refused.
- No delete tool. Test recipes are removed by hand in the app.

- No `CHANGELOG.md` entry on this branch: the fork's `main` already holds one
  newer upstream change (#70) at the same spot, and leaving it out keeps the
  pull request free of conflicts.

## Status

- [x] Investigation
- [x] Tools and offline tests: 344 pass on this branch, and 432 with the
  fork's `main` merged in
- [x] Test instance (`mfp-recipes-test`, its own data folder, no open port).
  The 19 existing tools have identical definitions. Called live there without
  errors: get_day, search_food, draft_food, list_food_pins, get_exercise,
  get_note, get_trends, complete_day (report only). The tools that write
  (log, delete, modify, weight, water, notes) were not called live, only
  covered by the offline tests, to leave the account alone.
- [x] Live test recipe "Smoky Paprika Chicken & Rice" created: 3 servings,
  704.5 kcal, 67.1 g protein, 74.0 g carbs, 12.2 g fat each.
  `fitness_list_recipes` shows it, and creating it again is refused.
- [ ] Owner sees it in the MyFitnessPal app
- [x] One serving logged to the past date the owner picked: exactly one
  entry was added, and the day's totals rose by one serving
- [x] Pull request 1 on the fork, the only one; later changes go straight in
- [x] Live since 2026-12-22 (commit b038f4d), tested through the gate: 22 tools.
  The test diary entry was removed afterwards with the live delete tool

## How to test

Offline: `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .`.
Live: run a second container from this branch with a copy of the login in its
own data folder, never the live one.

## Deploy (after approval)

The live server is built from `~/homelab/myfitnesspal`.

1. In `Dockerfile`, add this line above `ENV HOME=`, with the approved commit:
   `ADD https://github.com/JaimitoRDJJ/myfitnesspal-mcp.git#<commit>:src/myfitnesspal_mcp /usr/local/lib/python3.13/site-packages/myfitnesspal_mcp`
2. In `compose.yaml`, change `homelab/myfitnesspal:0.6.0` to
   `homelab/myfitnesspal:0.6.0-recipes`.
3. `cd ~/homelab/myfitnesspal && docker compose build myfitnesspal`
   (the live server keeps running).
4. `docker compose up -d --no-deps myfitnesspal` (a few seconds of downtime).
5. `./mfp check`, then reconnect the connector in Claude to see 22 tools.

Use the commit on `feature/recipes`, not `main`: `main` also holds #70, which
changes existing tools. Steps 1 and 3 were rehearsed under a test image name.

## Roll back to v-pre-recipes

1. Undo both edits: `cd ~/homelab && git checkout <commit before deploy> --
   myfitnesspal/Dockerfile myfitnesspal/compose.yaml`
2. `cd myfitnesspal && docker compose up -d --no-deps myfitnesspal`. It reuses
   the old `0.6.0` image, which is the same code as `v-pre-recipes`.
3. `./mfp check`. The login and data stay; the extra `food_ref` table is
   ignored by the old version.
