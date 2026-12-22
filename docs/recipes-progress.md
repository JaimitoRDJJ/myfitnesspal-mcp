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
| Log | `POST /food/add` with those ids, like any food | Not yet |
| Create | `POST api.myfitnesspal.com/v2/recipes` | Not yet |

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

## Status

- [x] Investigation
- [ ] Tools and offline tests
- [ ] Test instance, existing tools still work
- [ ] Live test recipe "Smoky Paprika Chicken & Rice"
- [ ] Pull request on the fork

## Open questions

- Which past date to use for the test diary entry (owner picks).
