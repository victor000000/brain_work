"""Exact-cell dataset identity for finite ATOM probes.

Field meaning and GROUP argument roles are checked elsewhere. This guard does
not infer a dataset from an identifier prefix or certify native eligibility.
"""


def validate_atom_datasets(conn, fields, region, universe, delay):
    """Require every numeric dependency to resolve to one shared dataset."""
    fields = sorted(set(fields))
    if not fields:
        raise ValueError("ATOM probe requires numeric dataset dependencies")
    placeholders = ",".join("?" for _ in fields)
    rows = conn.execute(
        "SELECT id,dataset_id FROM data_fields WHERE region=? AND universe=? AND delay=? "
        f"AND id IN ({placeholders}) AND type IN ('MATRIX','VECTOR')",
        (region, universe, delay, *fields),
    ).fetchall()
    resolved = {field: set() for field in fields}
    for field, dataset in rows:
        resolved[field].add(dataset)
    unresolved = [
        field
        for field, datasets in resolved.items()
        if len(datasets) != 1 or any(not isinstance(ds, str) or not ds.strip() for ds in datasets)
    ]
    if unresolved:
        raise ValueError("ATOM dataset metadata missing or ambiguous: " + ", ".join(unresolved))
    datasets = {next(iter(values)) for values in resolved.values()}
    if len(datasets) != 1:
        raise ValueError("ATOM probe requires one dataset; found: " + ", ".join(sorted(datasets)))
    return next(iter(datasets))
