# Seven Nights

A Django meal planner for the UK: set a weekly dinner budget, pick your
supermarket, say what you like (and what you don't), and get seven dinners with
a consolidated, store-priced shopping list.

No accounts and no third-party APIs — just a seeded recipe catalogue, optional
CSV price imports, and a budget-aware selection engine.

## What it does

- **Budget first.** You enter a weekly dinner budget and how many people you're
  cooking for. Every dinner is costed for your household size.
- **Store-aware pricing.** Nine UK supermarkets, each with a price index
  (Aldi ~14% below the baseline, M&S ~28% above, Tesco at baseline). Import a
  retailer CSV and those exact prices take over until they go stale.
- **Preferences that matter.** Omnivore / pescatarian / vegetarian / vegan,
  seven cuisines to lean towards, and free-text dislikes with synonym matching
  ("fish" excludes salmon, prawns and tuna; "spicy" excludes chilli and harissa).
- **A real week.** Seven distinct dinners, varied by cuisine and main protein,
  scaled to your table.
- **One shopping list.** Ingredients aggregated across all seven recipes and
  grouped by supermarket aisle, with quantities and costs.
- **Change your mind.** Swap any single dinner or shuffle the whole week without
  losing your budget or preferences.

## Quick start

```bash
cd seven-nights
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

python manage.py migrate
python manage.py seed_mealplan     # 9 stores, 83 ingredients, 35 dinners
python manage.py runserver
```

Open <http://127.0.0.1:8000/>.

To use the admin (optional):

```bash
python manage.py createsuperuser
# then visit /admin/
```

## How the planning works

The generator lives in `planner/generator.py`:

1. **Filter** the catalogue by diet rank and dislikes. Diet is stored on each
   recipe as the most restrictive diet it satisfies; a vegetarian shopper gets
   vegan + vegetarian recipes.
2. **Cost** every recipe for the household and chosen store: each ingredient is
   priced at that store (a fresh imported quote, else the baseline price × the
   store index), summed, divided by the recipe's servings, then multiplied by
   your household size.
3. **Score** the remaining recipes with a seeded random jitter, plus bonuses for
   preferred cuisines and penalties for repeating a cuisine, a main protein or a
   recipe.
4. **Pick greedily**, but before each choice check that the money left over can
   still cover the cheapest possible dinners for the remaining nights. This is
   what keeps the week inside budget rather than just hoping it works out.
5. If the budget genuinely can't cover seven distinct dinners, it builds the
   cheapest week it can and explains the shortfall in the UI.

The same seed reproduces the same week, which is useful for tests.

Prices are **store-adjusted baseline estimates** until you import retailer
prices. A fresh import from a CSV (see below) replaces the estimate per
ingredient, and saved plans are re-priced automatically. Quotes older than
`PRICE_QUOTE_MAX_AGE_DAYS` (default 30) are treated as stale and fall back to
the estimate. The shopping list uses the exact quantity each recipe needs
(pro-rata), so a real receipt will differ with pack sizes.

## Live prices from CSV

UK supermarkets don't publish a public price API, so prices enter the app
through a CSV export you control. There is no scraping and no third-party
service to sign up for.

```bash
python manage.py import_prices docs/price-import-example.csv --source tesco-export
```

Every row is keyed on `store + ingredient`: re-importing updates the existing
quote, and a row older than the stored quote is skipped so a late delivery can't
overwrite fresher data. After a successful import, every saved plan at the
affected stores is re-priced.

### Columns

Headers are case- and space-insensitive, and a few common aliases are accepted
(`price`, `date`, `product`, `pack_qty`, …).

| Column | Required | Meaning |
| --- | --- | --- |
| `store` | unless `--store` | Store name or slug, e.g. `Tesco` or `tesco`. |
| `ingredient` | yes | Ingredient name, exactly as in the catalogue (case-insensitive). |
| `unit_price` | one of | Price for a single ingredient unit — per g, ml, tin, each… |
| `pack_price` | one of | Price of a whole pack. Use with `pack_size` instead of `unit_price`. |
| `pack_size` | with `pack_price` | Numeric pack size. |
| `pack_unit` | no | Unit of `pack_size` (`g`, `kg`, `ml`, `l`, tins, each…). Defaults to the ingredient's unit. Mass and volume units are converted automatically. |
| `observed_at` | no | ISO date or datetime the price was seen. Defaults to now. |
| `source` | no | Label stored on the quote. Defaults to `--source` or `csv`. |
| `product_name` | no | Optional product label kept for reference. |

### Options

```bash
# Validate without writing anything
python manage.py import_prices prices.csv --dry-run

# Fail the job (non-zero exit) if any row is invalid; valid rows still import
python manage.py import_prices prices.csv --strict

# Default store for files without a store column
python manage.py import_prices prices.csv --store aldi

# Don't re-price saved plans
python manage.py import_prices prices.csv --no-reprice
```

### Keeping it fresh

Schedule the import wherever your export lands — for example a daily cron job:

```cron
15 6 * * * cd /path/to/seven-nights && .venv/bin/python manage.py import_prices /path/to/prices.csv --strict
```

Change how long a quote counts as live with the environment variable
`PRICE_QUOTE_MAX_AGE_DAYS`. Anything older is ignored and the store-adjusted
estimate is used, so the site never shows a price it can't justify. The shopping
list marks which rows are live and reports how many items are still estimated;
you can also inspect and edit quotes under **Price quotes** in `/admin/`.

## Project layout

```
seven-nights/
├── config/                     # Django project settings & URLs
├── docs/
│   ├── database.md             # Mermaid ER diagram of the schema
│   └── price-import-example.csv
├── planner/
│   ├── models.py               # Store, Ingredient, Recipe, Plan, PlanMeal, PriceQuote
│   ├── generator.py            # filtering, scoring, costing, shopping list
│   ├── pricing.py              # live-price lookup, coverage, plan re-pricing
│   ├── forms.py                # the planner form
│   ├── views.py                # plan / swap / shuffle / saved plans
│   ├── admin.py
│   ├── tests.py                # 36 tests
│   ├── management/commands/
│   │   ├── seed_mealplan.py    # the catalogue (35 dinners, 83 ingredients)
│   │   └── import_prices.py    # CSV price import
│   └── templates/planner/
└── static/css/styles.css
```

The tables and their relationships are visualised in
[docs/database.md](docs/database.md) — a Mermaid ER diagram that renders on GitHub.

## Adding or editing dinners

Everything is data-driven. Either use `/admin/`, or edit the `RECIPES` and
`INGREDIENTS` dictionaries in
`planner/management/commands/seed_mealplan.py` and re-run:

```bash
python manage.py seed_mealplan
```

The command is idempotent: it refreshes prices and recipe content but leaves
saved plans alone.

## Tests

```bash
python manage.py test planner
```

Covers diet filtering, dislike synonyms, cost scaling, budget handling, repeat
avoidance, shopping-list totals, the full HTTP flow, swaps and shuffles, plus CSV
price import (unit and pack pricing, stale quotes, errors, dry-run, re-pricing
and the live-price badge).

## Notes

- SQLite in development; swap `DATABASES` in `config/settings.py` for production.
- `SECRET_KEY` and `DEBUG` are development values — change them before deploying.
- Plans are global (no user accounts) for this demo.
