"""Optional restrictions on new simulation POSTs for an active research campaign."""

import os

from core.regions import REGION_CONFIGS
from core.scope import ALLOWED_CATEGORIES, known_out_of_scope_fields
from runner.probe_validation import validate_atom_sources

_PYRAMIDS = {
    f"{region}/D{delay}/{category}".upper(): (region, delay, category)
    for region, _, delay in REGION_CONFIGS
    for category in ALLOWED_CATEGORIES
}


def configured_pyramids():
    value = os.environ.get("BRAIN_EXPLORER_PYRAMIDS")
    if value is None:
        return None
    try:
        return frozenset(_PYRAMIDS[cell.strip().upper()] for cell in value.split(","))
    except KeyError:
        raise ValueError("BRAIN_EXPLORER_PYRAMIDS requires comma-separated REGION/Dn/category cells") from None


def field_categories(conn, fields, region, universe, delay):
    """Resolve every numeric input in the destination catalog, excluding GROUP partitions."""
    if not fields:
        raise ValueError("missing numeric field dependencies")
    placeholders = ",".join("?" for _ in fields)
    rows = conn.execute(
        "SELECT DISTINCT id, category_id FROM data_fields WHERE region=? AND universe=? AND delay=? "
        f"AND type IN ('MATRIX','VECTOR') AND id IN ({placeholders})",
        (region, universe, delay, *sorted(fields)),
    ).fetchall()
    by_field = {field: set() for field in fields}
    for field, category in rows:
        by_field[field].add(category.split("-", 1)[0] if category else None)
    if any(len(cats) != 1 or None in cats for cats in by_field.values()):
        raise ValueError("missing or ambiguous numeric field category in the destination cell")
    return set.union(*by_field.values())


def routed_categories(conn, expressions, settings, pyramids):
    """Verify the actual payload's region, delay and numeric categories before admission."""
    if not isinstance(settings, dict) or not isinstance(expressions, (list, tuple)) or not expressions:
        raise ValueError("missing simulation payload")
    if any(not isinstance(expression, str) or not expression.strip() for expression in expressions):
        raise ValueError("missing simulation source")
    region, universe, delay = (settings.get(key) for key in ("region", "universe", "delay"))
    allowed = {category for r, d, category in pyramids if (r, d) == (region, delay)}
    if not allowed or type(delay) is not int or (region, universe, delay) not in REGION_CONFIGS:
        raise ValueError("destination outside configured explorer pyramids")
    fields = validate_atom_sources(conn, expressions, settings.get("language"), region, universe, delay)
    if known_out_of_scope_fields(fields):
        raise ValueError("out-of-scope numeric inputs")
    categories = field_categories(conn, fields, region, universe, delay)
    if not categories <= allowed:
        raise ValueError("numeric category outside configured explorer pyramids")
    return categories


def can_route(conn, expressions, settings, pyramids):
    try:
        routed_categories(conn, expressions, settings, pyramids)
    except (ValueError, KeyError, TypeError):
        return False
    return True
