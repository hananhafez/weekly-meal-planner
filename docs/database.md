# Database relations

Entity-relationship diagram for the `planner` app. GitHub and most Markdown
viewers render the Mermaid block below; it also works pasted into
[mermaid.live](https://mermaid.live).

```mermaid
erDiagram
    STORE       ||--o{ PLAN              : "prices plans"
    PLAN        ||--o{ PLAN_MEAL         : "schedules up to 7"
    RECIPE      ||--o{ PLAN_MEAL         : "is served as"
    RECIPE      ||--|{ RECIPE_INGREDIENT : "is made from"
    INGREDIENT  ||--o{ RECIPE_INGREDIENT : "is used in"
    STORE       ||--o{ PRICE_QUOTE       : "quotes at"
    INGREDIENT  ||--o{ PRICE_QUOTE       : "is quoted as"

    STORE {
        bigint   id           PK
        varchar  name         UK
        varchar  slug         UK
        decimal  price_index
        varchar  colour
        varchar  tagline
        smallint sort_order
    }

    INGREDIENT {
        bigint  id            PK
        varchar name          UK
        varchar category
        varchar unit
        decimal price_per_unit
    }

    RECIPE {
        bigint   id            PK
        varchar  name          UK
        varchar  slug          UK
        varchar  emoji
        varchar  cuisine
        varchar  diet
        varchar  description
        text     steps
        smallint prep_minutes
        smallint cook_minutes
        smallint kcal
        smallint protein_g
        smallint base_servings
        varchar  tags
    }

    RECIPE_INGREDIENT {
        bigint  id       PK
        bigint  recipe_id    FK
        bigint  ingredient_id FK
        decimal quantity
        varchar note
    }

    PLAN {
        bigint   id            PK
        datetime created_at
        bigint   store_id      FK
        decimal  budget
        smallint household_size
        varchar  diet
        varchar  cuisines
        varchar  dislikes
        bigint   seed
        decimal  total_cost
    }

    PLAN_MEAL {
        bigint  id        PK
        bigint  plan_id   FK
        smallint day
        bigint  recipe_id FK
        decimal cost
    }

    PRICE_QUOTE {
        bigint   id            PK
        bigint   store_id      FK
        bigint   ingredient_id FK
        decimal  unit_price
        datetime observed_at
        varchar  source
        varchar  product_name
        datetime imported_at
    }
```

## Reading the diagram

| Relationship | Django definition | Meaning |
| --- | --- | --- |
| `STORE → PLAN` | `Plan.store` FK, `on_delete=PROTECT` | A plan is priced at one store; a store can back many plans. Stores cannot be deleted while plans reference them. |
| `PLAN → PLAN_MEAL` | `PlanMeal.plan` FK, `on_delete=CASCADE`, unique `(plan, day)` | One row per night (Monday = 0 … Sunday = 6), maximum seven. Deleting a plan deletes its meals. |
| `RECIPE → PLAN_MEAL` | `PlanMeal.recipe` FK, `on_delete=PROTECT` | A recipe can appear in many weeks; a used recipe cannot be deleted from the catalogue. |
| `RECIPE → RECIPE_INGREDIENT` | `RecipeIngredient.recipe` FK, `on_delete=CASCADE` | Through-model for `Recipe.ingredients`. |
| `INGREDIENT → RECIPE_INGREDIENT` | `RecipeIngredient.ingredient` FK, `on_delete=PROTECT` | Unique `(recipe, ingredient)`. Ingredients are shared across recipes and priced per `unit`. |
| `STORE → PRICE_QUOTE` | `PriceQuote.store` FK, `on_delete=CASCADE` | An imported price at one store. Deleting a store removes its quotes. |
| `INGREDIENT → PRICE_QUOTE` | `PriceQuote.ingredient` FK, `on_delete=CASCADE` | Unique `(store, ingredient)` — one current quote per pair, replaced on re-import. |

`RECIPE` and `INGREDIENT` also have a many-to-many relationship exposed by
Django as `Recipe.ingredients` / `Ingredient.recipes`, implemented by the
`RECIPE_INGREDIENT` join table above.

## Cost flow

```text
Ingredient.effective_price(store):
    PRICE_QUOTE.unit_price, when a quote at that store is fresh
    otherwise INGREDIENT.price_per_unit × STORE.price_index
        → × RECIPE_INGREDIENT.quantity
        → Recipe.ingredient_cost() / base_servings
        → × PLAN.household_size
        → PLAN_MEAL.cost
        → sum(PLAN_MEAL.cost) = PLAN.total_cost
```

A quote is fresh while `observed_at` is within `PRICE_QUOTE_MAX_AGE_DAYS`
(default 30). After a CSV import, `planner/pricing.py` re-prices every saved
plan at the affected stores so `PLAN_MEAL.cost` and `PLAN.total_cost` stay in
step.

The shopping list re-aggregates the same join table across all seven meals,
grouped by `INGREDIENT.category`, and reports which rows used a fresh quote.

## Regenerating

The schema comes from `planner/models.py` via the migrations in
`planner/migrations/` (`0001_initial.py`, `0002_pricequote.py`, …). After
changing a model:

```bash
python manage.py makemigrations planner
python manage.py migrate
```

Then update the attributes above if the fields changed.
