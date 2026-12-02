"""Import retailer prices from a CSV export.

Usage:

    python manage.py import_prices prices.csv --source tesco-export
    python manage.py import_prices prices.csv --dry-run --strict

Accepted columns (headers are case/space insensitive):

    store        Store name or slug. Required unless --store is passed.
    ingredient   Ingredient name, exactly as in the catalogue.
    unit_price   Price for one ingredient unit (per g, per ml, per tin…).
    pack_price   Alternative to unit_price: the price of a whole pack.
    pack_size    Pack size, in pack_unit.
    pack_unit    g / kg / ml / l / each / tin / pack / bunch / loaf / clove / bag.
    observed_at  ISO date or datetime. Defaults to import time.
    source       Free-text label for where the price came from.
    product_name Optional product label kept for reference.

Either unit_price, or pack_price + pack_size, is required per row.
"""

import csv
from datetime import datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from planner.models import Ingredient, PriceQuote, Store, fresh_price_cutoff
from planner.pricing import reprice_plans

HEADER_ALIASES = {
    "store_name": "store",
    "shop": "store",
    "ingredient_name": "ingredient",
    "item": "ingredient",
    "price_per_unit": "unit_price",
    "price": "unit_price",
    "date": "observed_at",
    "observed": "observed_at",
    "product": "product_name",
    "pack_qty": "pack_size",
}

UNIT_ALIASES = {
    "gram": "g",
    "grams": "g",
    "kilogram": "kg",
    "kilograms": "kg",
    "kgs": "kg",
    "litre": "l",
    "litres": "l",
    "liter": "l",
    "liters": "l",
    "millilitre": "ml",
    "millilitres": "ml",
    "milliliter": "ml",
    "milliliters": "ml",
    "mls": "ml",
    "piece": "each",
    "pieces": "each",
    "item": "each",
    "items": "each",
    "pcs": "each",
    "packet": "pack",
    "packets": "pack",
    "cloves": "clove",
    "tins": "tin",
    "cans": "tin",
    "can": "tin",
    "bags": "bag",
    "bunches": "bunch",
}

MASS_UNITS = {"g", "kg"}
VOLUME_UNITS = {"ml", "l"}


def normalise_header(name: str) -> str:
    key = (name or "").strip().lower().replace(" ", "_").replace("-", "_")
    return HEADER_ALIASES.get(key, key)


def normalise_unit(unit: str) -> str:
    value = (unit or "").strip().lower().rstrip(".")
    return UNIT_ALIASES.get(value, value)


def convert_quantity(quantity: Decimal, from_unit: str, to_unit: str) -> Decimal:
    """Convert a pack size into the ingredient's unit."""
    from_unit = normalise_unit(from_unit)
    to_unit = normalise_unit(to_unit)
    if from_unit == to_unit:
        return quantity
    if from_unit == "kg" and to_unit == "g":
        return quantity * Decimal("1000")
    if from_unit == "g" and to_unit == "kg":
        return quantity / Decimal("1000")
    if from_unit == "l" and to_unit == "ml":
        return quantity * Decimal("1000")
    if from_unit == "ml" and to_unit == "l":
        return quantity / Decimal("1000")
    raise ValueError(f"can't convert {from_unit} to {to_unit}")


def parse_timestamp(value: str, fallback):
    if not value:
        return fallback
    parsed = parse_datetime(value)
    if parsed is None:
        day = parse_date(value)
        if day is None:
            raise ValueError(f"unrecognised date '{value}'")
        parsed = datetime.combine(day, time.min)
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed)
    return parsed


def decimal_value(value: str, field: str) -> Decimal:
    try:
        number = Decimal(value.replace("£", "").replace(",", "").strip())
    except (InvalidOperation, AttributeError) as exc:
        raise ValueError(f"{field} is not a number: '{value}'") from exc
    if number <= 0:
        raise ValueError(f"{field} must be greater than zero")
    return number


class Command(BaseCommand):
    help = "Import or refresh ingredient prices from a retailer CSV export."

    def add_arguments(self, parser):
        parser.add_argument("csv_path", help="Path to the CSV file.")
        parser.add_argument(
            "--store",
            help="Default store name or slug for rows without a store column.",
        )
        parser.add_argument(
            "--source",
            default="csv",
            help="Label recorded against imported quotes (default: csv).",
        )
        parser.add_argument(
            "--date",
            dest="observed_at",
            help="Fallback observation date/time when rows don't have one (ISO 8601).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Validate and report without writing anything.",
        )
        parser.add_argument(
            "--strict",
            action="store_true",
            help="Exit with an error if any row is invalid.",
        )
        parser.add_argument(
            "--no-reprice",
            action="store_false",
            dest="reprice",
            help="Don't recalculate saved plans after importing.",
        )
        parser.set_defaults(reprice=True)

    def handle(self, *args, **options):
        path = Path(options["csv_path"])
        if not path.exists():
            raise CommandError(f"No such file: {path}")

        try:
            fallback_time = (
                parse_timestamp(options["observed_at"], timezone.now())
                if options["observed_at"]
                else timezone.now()
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc

        stores = list(Store.objects.all())
        stores_by_slug = {store.slug.lower(): store for store in stores}
        stores_by_name = {store.name.lower(): store for store in stores}
        default_store = None
        if options["store"]:
            key = options["store"].strip().lower()
            default_store = stores_by_slug.get(key) or stores_by_name.get(key)
            if default_store is None:
                raise CommandError(f"Unknown store '{options['store']}'")

        ingredients_by_name = {
            ingredient.name.strip().lower(): ingredient
            for ingredient in Ingredient.objects.all()
        }

        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            if reader.fieldnames is None:
                raise CommandError("The CSV file has no header row.")
            headers = [normalise_header(name) for name in reader.fieldnames]
            for required in ("ingredient",):
                if required not in headers:
                    raise CommandError(
                        f"CSV needs an 'ingredient' column. Found: {', '.join(headers)}"
                    )
            if "unit_price" not in headers and "pack_price" not in headers:
                raise CommandError(
                    "CSV needs either a 'unit_price' column, or "
                    "'pack_price' and 'pack_size' columns."
                )
            if "store" not in headers and default_store is None:
                raise CommandError(
                    "CSV needs a 'store' column, or pass --store NAME."
                )

            created = updated = skipped = errors_count = 0
            error_lines: list[str] = []
            skip_lines: list[str] = []
            affected_store_ids: set[int] = set()

            for line_number, raw_row in enumerate(reader, start=2):
                row = {
                    normalise_header(key): (value or "").strip()
                    for key, value in raw_row.items()
                    if key is not None
                }
                if not any(row.values()):
                    continue

                try:
                    ingredient_name = row.get("ingredient", "")
                    ingredient = ingredients_by_name.get(ingredient_name.lower())
                    if ingredient is None:
                        raise ValueError(f"unknown ingredient '{ingredient_name}'")

                    store = default_store
                    if row.get("store"):
                        store_key = row["store"].lower()
                        store = stores_by_slug.get(store_key) or stores_by_name.get(store_key)
                    if store is None:
                        raise ValueError(f"unknown store '{row.get('store', '')}'")

                    if row.get("unit_price"):
                        unit_price = decimal_value(row["unit_price"], "unit_price")
                    else:
                        if not row.get("pack_price") or not row.get("pack_size"):
                            raise ValueError(
                                "needs unit_price, or pack_price + pack_size"
                            )
                        pack_price = decimal_value(row["pack_price"], "pack_price")
                        pack_size = decimal_value(row["pack_size"], "pack_size")
                        pack_unit = row.get("pack_unit") or ingredient.unit
                        size_in_units = convert_quantity(
                            pack_size, pack_unit, ingredient.unit
                        )
                        unit_price = pack_price / size_in_units

                    unit_price = unit_price.quantize(Decimal("0.00001"))
                    if unit_price <= 0:
                        raise ValueError("unit price works out to zero")

                    observed_at = parse_timestamp(
                        row.get("observed_at", ""), fallback_time
                    )
                    source = row.get("source") or options["source"]
                    product_name = row.get("product_name", "")[:200]

                    existing = PriceQuote.objects.filter(
                        store=store, ingredient=ingredient
                    ).first()
                    if existing and observed_at < existing.observed_at:
                        skipped += 1
                        skip_lines.append(
                            f"line {line_number}: {ingredient.name} at {store.name} "
                            f"is older than the stored quote — kept the newer one"
                        )
                        continue

                    if not options["dry_run"]:
                        _, was_created = PriceQuote.objects.update_or_create(
                            store=store,
                            ingredient=ingredient,
                            defaults={
                                "unit_price": unit_price,
                                "observed_at": observed_at,
                                "source": source,
                                "product_name": product_name,
                            },
                        )
                        if was_created:
                            created += 1
                        else:
                            updated += 1
                    elif existing:
                        updated += 1
                    else:
                        created += 1

                    affected_store_ids.add(store.pk)
                except (ValueError, KeyError) as exc:
                    errors_count += 1
                    error_lines.append(f"line {line_number}: {exc}")

        if created == 0 and updated == 0 and errors_count == 0 and skipped == 0:
            self.stdout.write(self.style.WARNING("No price rows found in the CSV."))
            return

        prefix = "Would import" if options["dry_run"] else "Imported"
        summary = (
            f"{prefix} {created + updated} price rows "
            f"({created} new, {updated} updated) from {path}."
        )
        if created + updated == 0:
            self.stdout.write(self.style.WARNING("Nothing new to import."))
        elif options["dry_run"]:
            self.stdout.write(self.style.WARNING(f"DRY RUN — {summary}"))
        else:
            self.stdout.write(self.style.SUCCESS(summary))

        if skipped:
            self.stdout.write(
                f"Skipped {skipped} older row(s); newer quotes were kept."
            )
            for line in skip_lines[:10]:
                self.stdout.write(f"  {line}")

        if errors_count:
            self.stdout.write(
                self.style.ERROR(f"{errors_count} row(s) could not be imported:")
            )
            for line in error_lines[:25]:
                self.stdout.write(f"  {line}")
            if errors_count > 25:
                self.stdout.write(f"  … and {errors_count - 25} more")

        if options["reprice"] and not options["dry_run"] and (created or updated):
            stores_to_reprice = Store.objects.filter(pk__in=affected_store_ids)
            plan_count = reprice_plans(stores_to_reprice)
            self.stdout.write(
                f"Repriced {plan_count} saved plan(s) using the new quotes."
            )

        self.stdout.write(
            f"Quotes observed before "
            f"{fresh_price_cutoff():%d %b %Y} count as stale; estimates take over."
        )

        if options["strict"] and errors_count:
            raise CommandError(
                f"{errors_count} row(s) failed; nothing else was rolled back."
            )
