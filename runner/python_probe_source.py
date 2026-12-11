"""Static preflight for explicit MATRIX-field Python experiments.

Does not execute source or certify SDK behavior. This bounded pilot grammar
requires direct data.field access so field provenance can be checked without
evaluating arbitrary Python. It is not a security sandbox.
"""

import ast


def _store_names(node):
    """Read bounded typed-store syntax without evaluating NumPy or source code.

    The native Python guide documents instrument/free axes and dtype-matched
    fill values. Untyped stores and computed declarations stay outside this
    grammar. Static validation does not certify remote persistence or sizing.
    """
    if not isinstance(node, ast.List) or len(node.elts) > 8:
        raise ValueError("store must be a bounded list of typed declarations")
    names = set()
    for item in node.elts:
        if not isinstance(item, ast.Dict) or len(item.keys) != 3:
            raise ValueError("nonempty stores require typed name/dims/extend declarations")
        try:
            keys = [ast.literal_eval(key) for key in item.keys]
        except (ValueError, TypeError) as error:
            raise ValueError("store keys must be literals") from error
        if any(not isinstance(key, str) for key in keys) or set(keys) != {"name", "dims", "extend"}:
            raise ValueError("store requires exactly name/dims/extend")
        values = dict(zip(keys, item.values, strict=True))
        try:
            name = ast.literal_eval(values["name"])
            dims = ast.literal_eval(values["dims"])
        except (ValueError, TypeError) as error:
            raise ValueError("store name and dims must be literals") from error
        if not isinstance(name, str) or not name.isidentifier() or name.startswith("_") or name in names:
            raise ValueError("store names must be unique public identifiers")
        if dims not in ("x", "i", "xi"):
            raise ValueError("store supports x, i or xi axes")
        fill = values["extend"]
        if not (
            isinstance(fill, ast.Call)
            and isinstance(fill.func, ast.Attribute)
            and isinstance(fill.func.value, ast.Name)
            and fill.func.value.id == "np"
            and fill.func.attr in {"float32", "float64", "int32", "int64"}
            and len(fill.args) == 1
            and not fill.keywords
        ):
            raise ValueError("store extend requires an explicit supported NumPy scalar")
        value = fill.args[0]
        zero = isinstance(value, ast.Constant) and type(value.value) in (int, float) and value.value == 0
        nan = (
            isinstance(value, ast.Attribute)
            and isinstance(value.value, ast.Name)
            and value.value.id == "np"
            and value.attr == "nan"
            and fill.func.attr.startswith("float")
        )
        if not (zero or nan):
            raise ValueError("store extend must be typed zero or floating NaN")
        names.add(name)
    return names


def python_source_identity(source):
    """Ignore formatting/comments, preserving Python syntax and literal values.

    This is syntax identity, not general semantic equivalence. Unlike stripping
    whitespace it preserves string contents and block nesting.
    """
    return ast.dump(ast.parse(source), annotate_fields=True, include_attributes=False)


def validate_python_source(source, matrix_fields):
    """Return declared fields after checking syntax and explicit field access."""
    if not isinstance(source, str) or not source.strip() or len(source) > 60000:
        raise ValueError("Python source must contain 1 to 60000 characters")
    try:
        tree = ast.parse(source)
        compile(tree, "<python-probe>", "exec")
    except (SyntaxError, ValueError) as error:
        raise ValueError(f"invalid Python source: {error}") from error
    decorated = []
    imported_alpha = False
    for statement in tree.body:
        if isinstance(statement, ast.Import):
            if any(item.name != "numpy" or item.asname != "np" for item in statement.names):
                raise ValueError("pilot imports require numpy as np")
        elif isinstance(statement, ast.ImportFrom):
            if statement.module != "brain.alphas" or statement.level or len(statement.names) != 1:
                raise ValueError("pilot only imports alpha from brain.alphas")
            item = statement.names[0]
            if item.name != "alpha" or item.asname:
                raise ValueError("alpha import must retain its name")
            imported_alpha = True
        elif isinstance(statement, ast.FunctionDef):
            if statement.args.defaults or any(value is not None for value in statement.args.kw_defaults):
                raise ValueError("pilot functions cannot have evaluated defaults")
            if statement.decorator_list:
                decorated.append(statement)
        elif not (
            isinstance(statement, ast.Expr)
            and isinstance(statement.value, ast.Constant)
            and isinstance(statement.value.value, str)
        ):
            raise ValueError("pilot module must contain imports, functions and docstrings only")
    if not imported_alpha or len(decorated) != 1:
        raise ValueError("exactly one imported @alpha entrypoint is required")
    entry = decorated[0]
    if len(entry.decorator_list) != 1:
        raise ValueError("entrypoint must have only the alpha decorator")
    decorator = entry.decorator_list[0]
    if not isinstance(decorator, ast.Call) or not isinstance(decorator.func, ast.Name) or decorator.func.id != "alpha":
        raise ValueError("entrypoint requires literal @alpha(data=[...], store=[...])")
    if decorator.args or len(decorator.keywords) != 2 or {k.arg for k in decorator.keywords} != {"data", "store"}:
        raise ValueError("alpha requires exactly data and store keywords")
    try:
        declarations = {k.arg: k.value for k in decorator.keywords}
        fields = ast.literal_eval(declarations["data"])
    except (ValueError, TypeError) as error:
        raise ValueError("alpha declarations must be literals") from error
    if (
        not isinstance(fields, list)
        or not fields
        or any(not isinstance(f, str) for f in fields)
        or len(set(fields)) != len(fields)
        or not set(fields) <= set(matrix_fields)
    ):
        raise ValueError("Python data must be unique scoped MATRIX value fields")
    store_names = _store_names(declarations["store"])
    args = entry.args
    if (
        args.posonlyargs
        or [a.arg for a in args.args] != ["data", "store"]
        or args.vararg
        or args.kwarg
        or args.kwonlyargs
    ):
        raise ValueError("entrypoint parameters must be data, store")
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    used = set()
    used_store = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)) and parents.get(node) is not tree:
            raise ValueError("nested imports are not supported")
        if isinstance(node, ast.Name) and node.id == "data":
            parent = parents.get(node)
            if not isinstance(parent, ast.Attribute) or parent.value is not node or not isinstance(node.ctx, ast.Load):
                raise ValueError("data access must be explicit data.field without aliasing")
            if not isinstance(parent.ctx, ast.Load):
                raise ValueError("data fields are read-only")
            used.add(parent.attr)
        if isinstance(node, ast.Name) and node.id == "store":
            parent = parents.get(node)
            if not isinstance(parent, ast.Attribute) or parent.value is not node or not isinstance(node.ctx, ast.Load):
                raise ValueError("store access must be explicit store.name without aliasing")
            if parent.attr not in store_names or not isinstance(parent.ctx, (ast.Load, ast.Store)):
                raise ValueError("store access must match a declared persistent variable")
            used_store.add(parent.attr)
    if not used <= set(fields) | {"universe"} or not set(fields) <= used:
        raise ValueError("declared fields must be used and all data accesses declared")
    if used_store != store_names:
        raise ValueError("declared store variables must be used")
    return tuple(fields)
