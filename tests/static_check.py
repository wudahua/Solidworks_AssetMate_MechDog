"""Static guard for the registration layer (server.py).

Why this exists: version 0.4.6 shipped six tools that raised NameError on the first call —
`material` / `ledger` / `survey` were never imported, and one wrapper referenced `model_path`
that its signature did not declare. `py_compile` passed every time, because the syntax was
fine and the names simply did not exist.

Why it is narrow on purpose: a general undefined-name checker produced 125 false positives
on this codebase (closure captures, comprehension targets, nested scopes), and a check that
cries wolf gets ignored. This one only inspects what actually broke:

  1. inside every `@mcp.tool()` function, any `name.attribute` reference must resolve to an
     import, a parameter, or a module-level definition
  2. a one-line wrapper that forwards `kw=value` must have `kw` and `value` in scope

Dependency-free: run with the same Python that runs the server, no pyflakes needed.
"""

import ast
import io
import os
import pathlib
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "src", "solidworks_assetmate_mechdog", "server.py")
TOOLS_DIR = os.path.join(ROOT, "src", "solidworks_assetmate_mechdog", "tools")
README = os.path.join(ROOT, "README.md")
PYPROJECT = os.path.join(ROOT, "pyproject.toml")

# Members win32com dispatches as PROPERTYGET although they are methods. Calling them
# directly raises DISP_E_MEMBERNOTFOUND, which reads like "the API does not exist" — this
# cost two days on InsertGtol and hours twice more. They must go through
# sw_session.call_method(). Duplicated from sw_session so this check needs no pywin32.
PROPERTY_TRAPS = frozenset({
    "InsertGtol", "GetAnnotation", "GetAnnotation2", "FirstFeature", "GetNextFeature",
    "GetDefinition", "SetPosition2", "Select3", "SetScale",
})


def _module_scope(tree):
    imports, defined = set(), set()
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                imports.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                    defined.add(sub.id)
    return imports, defined


def _params(func):
    args = func.args
    names = set()
    for group in (args.posonlyargs, args.args, args.kwonlyargs):
        for arg in group:
            names.add(arg.arg)
    if args.vararg:
        names.add(args.vararg.arg)
    if args.kwarg:
        names.add(args.kwarg.arg)
    return names


def _locals(func):
    """Names bound anywhere inside the function (assignments, loops, with, comprehension)."""
    names = set()
    for sub in ast.walk(func):
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
            names.add(sub.id)
        elif isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(sub.name)
        elif isinstance(sub, ast.ExceptHandler) and sub.name:
            names.add(sub.name)
        elif isinstance(sub, (ast.Import, ast.ImportFrom)):
            for alias in sub.names:
                names.add((alias.asname or alias.name).split(".")[0])
    return names


def check(path=SERVER):
    source = open(path, encoding="utf-8").read()
    tree = ast.parse(source, filename=path)
    imports, defined = _module_scope(tree)
    problems = []

    tools = []
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        for dec in node.decorator_list:
            is_tool = ((isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                        and dec.func.attr == "tool")
                       or (isinstance(dec, ast.Attribute) and dec.attr == "tool"))
            if is_tool:
                tools.append(node)

    for func in tools:
        scope = imports | defined | _params(func) | _locals(func)
        for sub in ast.walk(func):
            # name.attribute — the module every tool forwards to
            if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name):
                base = sub.value.id
                if base not in scope:
                    problems.append("%s:%d: %s() uses '%s.%s' but '%s' is not imported "
                                    "or defined"
                                    % (os.path.basename(path), getattr(sub, "lineno", 0),
                                       func.name, base, sub.attr, base))
            # wrapper forwarding a keyword it never received
            if isinstance(sub, ast.Call):
                for keyword in sub.keywords:
                    if keyword.arg is None:
                        continue
                    value = keyword.value
                    if isinstance(value, ast.Name) and value.id not in scope:
                        problems.append("%s:%d: %s() forwards '%s=%s' but '%s' is not in scope"
                                        % (os.path.basename(path), getattr(keyword, "lineno", 0),
                                           func.name, keyword.arg, value.id, value.id))
    return tools, problems


def check_tools_module(path):
    """Undefined module/module-level names inside a tools/ module.

    Narrower than a general F821 pass on purpose: only `name.attribute` references are
    checked, against module imports + module-level definitions + the function's own
    parameters/locals. That catches the `re` / `glob` class of bug (a module used but
    never imported) without drowning in closure and comprehension false positives.
    """
    source = open(path, encoding="utf-8").read()
    tree = ast.parse(source, filename=path)
    imports, defined = _module_scope(tree)
    module_scope = imports | defined
    problems = []
    for func in [n for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        scope = module_scope | _params(func) | _locals(func)
        for sub in ast.walk(func):
            if isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name):
                base = sub.value.id
                # Only flag names that look like modules we forgot to import: a single
                # lowercase word with dots would be noise, so require it to be a known
                # stdlib/local module prefix or an already-imported sibling.
                if base in scope:
                    continue
                if base in ("re", "os", "sys", "json", "glob", "time", "math", "shutil",
                            "tempfile", "subprocess", "pathlib", "collections"):
                    problems.append("%s:%d: %s() uses '%s.%s' but '%s' is not imported"
                                    % (os.path.basename(path), getattr(sub, "lineno", 0),
                                       func.name, base, sub.attr, base))
    return problems


def _duplicate_defs_in_body(body, scope, path):
    """Collect duplicate def names within one scope (module level or one class)."""
    seen, errors = {}, []
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name in seen:
                errors.append(
                    "%s: duplicate def %s%s (line %s and line %s) — the later one "
                    "silently wins, so the earlier code never runs"
                    % (os.path.basename(path), scope, node.name,
                       seen[node.name], node.lineno))
            else:
                seen[node.name] = node.lineno
        elif isinstance(node, ast.ClassDef):
            errors.extend(_duplicate_defs_in_body(node.body, scope + node.name + ".", path))
    return errors


def check_duplicate_defs(path):
    """Flag a second definition of the same name in the same scope.

    This is not caught by the interpreter, by import, or by most tests — the module simply
    binds the later object and the earlier one vanishes. It cost 40 minutes here once:
    `layout.py` ended up with two `add_bom_table` (new one mid-file, old macro-driven one at
    the end), so the tool kept running the old code while the standalone script — importing
    the same module — looked fine.
    """
    try:
        tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
    except SyntaxError:
        return []  # the compile check reports syntax errors
    return _duplicate_defs_in_body(tree.body, "", path)


def check_stale_roadmap(readme_path, pyproject_path):
    """Flag a README roadmap entry still marked 待做 for a version <= current.

    The README keeps its own short roadmap next to a link to docs/ROADMAP.md. They drifted:
    README said "v0.5 待做" while ROADMAP said v0.5-v0.8 were all released, and the version
    counter had already passed 0.8. Someone reading the README would misjudge progress.
    """
    import re

    problems = []
    try:
        current = re.search(r'^version\s*=\s*"([0-9.]+)"',
                            pathlib.Path(pyproject_path).read_text(encoding="utf-8"),
                            re.MULTILINE)
        if not current:
            return problems
        cur = tuple(int(x) for x in current.group(1).split("."))
        text = pathlib.Path(readme_path).read_text(encoding="utf-8")
    except OSError:
        return problems

    for match in re.finditer(r"v(\d+)\.(\d+)[^\n]{0,40}待做", text):
        ver = (int(match.group(1)), int(match.group(2)))
        if ver <= cur:
            problems.append(
                "%s: roadmap says v%d.%d 待做 but the package is already %d.%d — "
                "either mark it done or move it forward"
                % (os.path.basename(readme_path), ver[0], ver[1], cur[0], cur[1]))
    return problems


def check_wrapper_signatures(server_path):
    """Verify every `_json(module.func(...))` call passes kwargs the implementation accepts.

    `server.py` wrappers are thin forwarders, so their signatures must track the functions
    they call. When `layout.add_bom_table` was rewritten to the two-step
    (Indented -> TopLevelOnly) form, `bom_type` / `anchor_type` disappeared from the
    implementation but the wrapper kept forwarding them — every call failed with
    "unexpected keyword argument 'bom_type'" while `check_capabilities` still said
    "verified". Duplicate-def detection cannot see this: the names all resolve, the call is
    syntactically fine, it just cannot ever work.
    """
    import importlib
    import inspect

    problems = []
    try:
        tree = ast.parse(open(server_path, encoding="utf-8").read(), filename=server_path)
    except SyntaxError:
        return problems

    src_dir = os.path.dirname(os.path.dirname(os.path.abspath(server_path)))
    if src_dir not in sys.path:
        sys.path.insert(0, src_dir)

    wrappers = {}
    wrapper_params = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        own = {a.arg for a in node.args.args} | {a.arg for a in node.args.kwonlyargs}
        for inner in ast.walk(node):
            if not isinstance(inner, ast.Call):
                continue
            func = inner.func
            # looking for module.func(...) with a module attribute on the left
            if not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)):
                continue
            module_name, func_name = func.value.id, func.attr
            passed = [kw.arg for kw in inner.keywords if kw.arg]
            if passed:
                wrappers.setdefault((module_name, func_name), set()).update(passed)
                # The wrapper's OWN parameters decide what an MCP client can pass. Collecting
                # only the forwarded kwargs (the original approach) can see "the wrapper
                # forwards something the target rejects" but never "the target accepts
                # something the wrapper never offers" — which is the direction that actually
                # bit this project three times.
                wrapper_params.setdefault((module_name, func_name), (node.name, own))

    for (module_name, func_name), kwargs in sorted(wrappers.items()):
        try:
            module = importlib.import_module(
                "solidworks_assetmate_mechdog.tools.%s" % module_name)
            target = getattr(module, func_name)
            sig = inspect.signature(target)
        except Exception:
            continue  # module not importable without SolidWorks; skip rather than guess
        accepts_kwargs = any(p.kind is inspect.Parameter.VAR_KEYWORD
                             for p in sig.parameters.values())
        if accepts_kwargs:
            continue
        allowed = set(sig.parameters)
        extra = sorted(kwargs - allowed)
        if extra:
            problems.append(
                "%s: wrapper forwards %s to %s.%s(), which accepts only %s "
                "— every call will fail with 'unexpected keyword argument'"
                % (os.path.basename(server_path), ", ".join(extra),
                   module_name, func_name, ", ".join(sorted(allowed))))

        # ---- reverse direction: parameters the implementation takes but MCP never offers ----
        #
        # v0.8.130 added `projection` to create_drawing and v0.8.138 added
        # `close_when_done` to produce_drawing; neither reached the MCP wrapper, so
        # `tools/call` silently dropped them (FastMCP uses extra=ignore). Report
        # 2026-11-05 measured 14 such parameters across 8 wrappers, and this is the THIRD
        # time the same class shipped (0.8.2 add_bom_table, 0.8.4 view_positions, now these).
        #
        # `save` and `known_values` are deliberately not exposed: the pipeline batches saves
        # itself and `known_values` is an internal dedupe hint. Everything else must be
        # reachable, or a user-facing capability simply does not exist over MCP.
        INTERNAL_ONLY = {"save", "known_values", "config"}
        entry = wrapper_params.get((module_name, func_name))
        if entry and not accepts_kwargs:
            wrapper_name, own = entry
            hidden = sorted(set(sig.parameters) - own - INTERNAL_ONLY)
            if hidden:
                problems.append(
                    "%s: %s() takes %s but the MCP tool %s() never exposes them "
                    "— tools/call drops them silently, so the capability does not exist"
                    % (os.path.basename(server_path), func_name, ", ".join(hidden),
                       wrapper_name))
    return problems


def check_readme(tool_names):
    """README must agree with the code: tool counts and every tool name present.

    Two consecutive releases shipped without touching README — the headline feature of
    each release was missing from the docs, and the capability table still told readers a
    working feature was impossible. A doc that drifts is worse than no doc, so this runs
    with the same static check that catches broken imports.
    """
    readme_path = os.path.join(ROOT, "README.md")
    if not os.path.exists(readme_path):
        return ["README.md not found"]
    text = open(readme_path, encoding="utf-8").read()
    problems = []

    # Declared totals in the three section headers, e.g. "### 二、工程图（18）"
    import re

    declared = [int(n) for n in re.findall(r"^###\s*[一二三四五六七八九十]+、[^\n（]*（(\d+)）",
                                            text, re.MULTILINE)]
    if declared:
        total = sum(declared)
        if total != len(tool_names):
            problems.append("README section headers sum to %d tools but the code registers %d"
                            % (total, len(tool_names)))
    else:
        problems.append("README has no section headers declaring a tool count")

    missing = [name for name in tool_names if ("`%s`" % name) not in text]
    if missing:
        problems.append("README never mentions: %s" % ", ".join(missing))
    return problems


def check_property_traps(path, traps):
    """Fail on direct calls to members win32com dispatches as properties.

    `doc.InsertGtol()`, `note.GetAnnotation()`, `feat.FirstFeature()` all raise
    DISP_E_MEMBERNOTFOUND — which reads like "the API does not exist" and sent this project
    down a two-day dead end once, and cost hours twice more. They must go through
    `sw_session.call_method(obj, "Name", ...)`.

    Exempt: sw_session.py itself (where the helper lives) and any call already inside a
    helper wrapper.
    """
    if os.path.basename(path) == "sw_session.py":
        return []
    try:
        tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
    except SyntaxError:
        return []
    problems = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute):
            continue
        if func.attr not in traps:
            continue
        # `call_method(obj, "FirstFeature")` passes the name as a string, not an attribute,
        # so it never reaches here. A bare `obj.FirstFeature()` does.
        problems.append(
            "%s:%d: `%s()` must go through sw_session.call_method(obj, \"%s\") — "
            "win32com dispatches it as a property and it raises MEMBERNOTFOUND"
            % (os.path.basename(path), getattr(node, "lineno", 0), func.attr, func.attr))
    return problems


def check_bare_names(path):
    """Names a module refers to but never binds.

    The attribute check above only validates `name.attribute`; a module-level constant that
    nothing references is invisible to it. `_EDGE_CACHE` was swallowed by a careless merge,
    the module still imported fine, and every edge-coordinate read then answered "0 items" —
    reports caught it, static_check did not.
    """
    import builtins

    tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
    imports, defined = _module_scope(tree)
    allow = set(dir(builtins)) | {"__name__", "__file__", "__doc__", "__class__",
                                  "__all__", "__package__", "__loader__", "__spec__"}
    module_names = imports | defined | allow
    problems = []
    for func in tree.body:
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        available = module_names | _params(func) | _locals(func)
        # Nested functions and lambdas bring their own parameters; walking the outer body
        # without them produced 99 false positives on the first run.
        for sub in ast.walk(func):
            if isinstance(sub, ast.arg):
                available.add(sub.arg)
            elif isinstance(sub, ast.Global):
                available.update(sub.names)
        for node in ast.walk(func):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                if node.id not in available:
                    problems.append("%s:%d: %r is never defined in this module"
                                    % (os.path.basename(path), node.lineno, node.id))
    return problems


MUTATING_METHODS = {"append", "extend", "insert", "add", "update", "setdefault",
                     "pop", "remove", "discard", "clear", "sort", "reverse", "appendleft"}


def _placeholder_count(fmt):
    """How many arguments a %-format string consumes. `%%` is a literal, not a slot."""
    count, i = 0, 0
    while i < len(fmt):
        if fmt[i] != "%":
            i += 1
            continue
        if i + 1 < len(fmt) and fmt[i + 1] == "%":
            i += 2
            continue
        i += 1
        while i < len(fmt) and fmt[i] in "-+ #0":
            i += 1
        while i < len(fmt) and (fmt[i].isdigit() or fmt[i] == "."):
            i += 1
        if i < len(fmt):
            count += 1
            i += 1
    return count


def check_format_arity(path):
    """`"%r" % (a, b)` — a TypeError raised while BUILDING an error message.

    Two shipped copies on 2026-12-14 (report §3.2): the balloon and weld-symbol smoke cases
    each formatted one `%r` with `(error, message)`, so the real receipt
    (`balloon_error`, "No module named ...") was replaced by
    `TypeError: not all arguments converted during string formatting`. The failure was in the
    ASSERTION MESSAGE, which is the worst place: it hides the bug it is reporting.

    Only literal formats with a tuple RHS are checked; anything dynamic is left alone.
    """
    problems = []
    tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
    for node in ast.walk(tree):
        if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod)):
            continue
        left, right = node.left, node.right
        if not (isinstance(left, ast.Constant) and isinstance(left.value, str)):
            continue
        if not isinstance(right, ast.Tuple) or any(
                isinstance(elt, ast.Starred) for elt in right.elts):
            continue
        if "%(" in left.value:
            continue
        expected = _placeholder_count(left.value)
        if expected and expected != len(right.elts):
            problems.append(
                "%s:%d: format string has %d placeholder(s) but the tuple has %d value(s)"
                % (os.path.basename(path), node.lineno, expected, len(right.elts)))
    return problems


def check_local_binding_order(path):
    """A local mutated (`.append` / `x[k] = v`) before it is ever bound.

    Three releases shipped this exact bug, each as a runtime `UnboundLocalError` that the
    outer `except Exception` turned into a vague tool error:

        v0.8.199  _title_scale_synced  -> None, then .append()
        v0.8.372  title block          -> same shape
        v0.8.383  add_dimension_tolerance: `warnings.append(...)` near the top,
                  `warnings = []` 123 lines later. A reviewer on 2026-12-14 hit it the moment
                  `SetPrecision3` threw -> `tolerance_failed cannot access local variable`.

    `check_bare_names` only looks at MODULE-level names (deliberately; a general checker
    produced 125 false positives), so a local bound in the wrong ORDER is invisible to it.

    Narrow on purpose: only MUTATION-shaped uses are checked (`NAME.append(...)`,
    `NAME[k] = v`). Flagging plain reads needs flow analysis and drowns the check in noise.
    """
    tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
    module_imports, module_defined = _module_scope(tree)
    module_names = module_imports | module_defined
    problems = []

    def nodes_of_scope(func):
        """Every node in this function's OWN scope (nested defs/lambdas excluded)."""
        stack = list(ast.iter_child_nodes(func))
        while stack:
            node = stack.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda,
                                 ast.ClassDef,
                                 # comprehensions bind their OWN loop variable (Python 3
                                 # scope), so `[item.pop() for item in xs]` must not be read
                                 # as mutating the outer `item`. 46 false positives on
                                 # drawing.py traced to exactly this.
                                 ast.ListComp, ast.SetComp, ast.DictComp,
                                 ast.GeneratorExp)):
                continue
            yield node
            stack.extend(ast.iter_child_nodes(node))

    def check_scope(func, label):
        params = _params(func)
        declared_global, declared_nonlocal = set(), set()
        assigns, mutations = {}, []
        for node in nodes_of_scope(func):
            if isinstance(node, ast.Global):
                declared_global.update(node.names)
            elif isinstance(node, ast.Nonlocal):
                declared_nonlocal.update(node.names)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                # MIN, not setdefault: the walk order is a LIFO stack, so the first hit is
                # arbitrary. `setdefault` recorded the LAST assignment of two and produced
                # 46 false positives on `grouped`/`item` in add_hole_callouts.
                assigns[node.id] = min(assigns.get(node.id, 10 ** 9), node.lineno)
            elif isinstance(node, ast.ExceptHandler) and node.name:
                assigns[node.name] = min(assigns.get(node.name, 10 ** 9), node.lineno)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and isinstance(node.func.value, ast.Name) \
                    and node.func.attr in MUTATING_METHODS:
                mutations.append((node.lineno, node.func.value.id))
            elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store) \
                    and isinstance(node.value, ast.Name):
                mutations.append((node.lineno, node.value.id))
        for line, name in mutations:
            if (name in params or name in module_names
                    or name in declared_global or name in declared_nonlocal):
                continue
            bound_at = assigns.get(name)
            if bound_at is not None and bound_at > line:
                problems.append(
                    "%s:%d: %s mutates %r at line %d but binds it first at line %d "
                    "(UnboundLocalError on that path)"
                    % (os.path.basename(path), line, label, name, line, bound_at))

    def visit(func, prefix=""):
        check_scope(func, prefix + func.name)
        for node in ast.walk(func):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node is not func:
                # only direct-ish nesting matters; ast.walk reaches every descendant, and
                # check_scope on the parent already excluded nested bodies
                visit(node, prefix + func.name + ".")

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            visit(node)
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    visit(sub, node.name + ".")
    return sorted(set(problems))


def check_param_descriptions(server_path):
    """Every @mcp.tool() parameter must carry a description in the generated schema.

    Why: `inputSchema.properties[*].description` was empty for all 287 parameters. The
    only explanation of a parameter was the tool's prose docstring, so a new argument that
    was not mentioned there was — to a model reading `tools/list` — indistinguishable from
    an argument that does not exist. A report found three such cases in one release
    (`sheet_start`, `cut_line_ratio`, `hatch_missing`) and called it a structural gap
    rather than an oversight.

    The fix is `Annotated[T, Field(description=...)]`; this check keeps it that way.
    It parses the file instead of importing it, so it runs without mcp/pydantic installed.
    """
    problems = []
    try:
        tree = ast.parse(io.open(server_path, encoding="utf-8").read())
    except SyntaxError as exc:
        return ["server.py does not parse: %s" % exc]

    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        if not any(
            isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "tool"
            for d in node.decorator_list
        ):
            continue
        for arg in (node.args.posonlyargs + node.args.args + node.args.kwonlyargs):
            if arg.arg in ("self", "cls"):
                continue
            ann = arg.annotation
            described = False
            if (
                isinstance(ann, ast.Subscript)
                and isinstance(ann.value, ast.Name)
                and ann.value.id == "Annotated"
            ):
                inner = ann.slice
                # py3.8 wraps the slice in ast.Index; 3.9+ exposes it directly.
                if isinstance(inner, ast.Tuple):
                    for part in inner.elts[1:]:
                        if not isinstance(part, ast.Call):
                            continue
                        if getattr(part.func, "id", "") != "Field":
                            continue
                        for kw in part.keywords:
                            if kw.arg == "description" and isinstance(kw.value, ast.Constant):
                                if str(kw.value.value or "").strip():
                                    described = True
            if not described:
                problems.append(
                    "server.py:%d: %s(%s) has no Annotated[..., Field(description=...)]"
                    % (node.lineno, node.name, arg.arg))
    return problems


def main():
    if not os.path.exists(SERVER):
        print("server.py not found at %s" % SERVER)
        return 1
    tools, problems = check()
    for name in sorted(os.listdir(TOOLS_DIR)) if os.path.isdir(TOOLS_DIR) else []:
        if name.endswith(".py"):
            module_path = os.path.join(TOOLS_DIR, name)
            problems.extend(check_tools_module(module_path))
            problems.extend(check_property_traps(module_path, PROPERTY_TRAPS))
            problems.extend(check_duplicate_defs(module_path))
            problems.extend(check_bare_names(module_path))
            problems.extend(check_local_binding_order(module_path))
            problems.extend(check_format_arity(module_path))
    problems.extend(check_property_traps(SERVER, PROPERTY_TRAPS))
    problems.extend(check_duplicate_defs(SERVER))
    problems.extend(check_bare_names(SERVER))
    problems.extend(check_format_arity(SERVER))
    problems.extend(check_readme([t.name for t in tools]))
    problems.extend(check_stale_roadmap(README, PYPROJECT))
    problems.extend(check_wrapper_signatures(SERVER))
    problems.extend(check_param_descriptions(SERVER))

    # ── the tag must AGREE, not merely be printed (report 2026-11-09, core problem A) ─────
    # v0.8.274 added a `tag_compare` line here — after the `return 1` below, and with no
    # comparison in it. A controlled experiment proved the gap: setting `_build_meta.json`
    # to `v0.8.999` left `static_check` returning 0 and printing "compared against
    # v0.8.999" followed by "static check OK". A log line that says "compared" without
    # comparing is worse than no line, because the OK banner inherits its authority.
    #
    # `static_check` is the only gate that blocks a release, so the comparison belongs
    # BEFORE the early return, and a mismatch has to become a problem.
    try:
        import json as _json

        _declared = None
        try:
            with open(PYPROJECT, encoding="utf-8") as _fh:
                import re as _re
                _m0 = _re.search(r'^version\s*=\s*"([^"]+)"', _fh.read(), _re.M)
            _declared = _m0.group(1) if _m0 else None
        except Exception:
            _declared = None

        # Order matters: an annotated tag in the repository is EVIDENCE; the packaged copy
        # is a number `bump_version.py` wrote from the same variable it wrote the version
        # from (report 2026-11-09 core problem B, again 2026-11-16 v0.8.348 §5: three rounds
        # of "tag_compare ... [source: packaged (SELF-DECLARED)]"). Ask git first, and when
        # there is no work tree say UNVERIFIED instead of printing `==`.
        _ver = None
        _src = None
        for _env in ("GITHUB_REF_NAME", "CI_COMMIT_TAG", "GIT_TAG"):
            _c = (os.environ.get(_env) or "").strip().lstrip("v")
            if _c:
                _ver, _src = _c, "env:%s" % _env
                break

        _git_repo = False
        _git_tag = None
        _git_dirty = False
        try:
            import subprocess as _sp

            _inside = _sp.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=ROOT,
                              capture_output=True, text=True, timeout=10)
            _git_repo = (_inside.returncode == 0
                         and "true" in (_inside.stdout or "").lower())
            if _git_repo:
                _probe = _sp.run(["git", "describe", "--tags", "--exact-match", "HEAD"],
                                 cwd=ROOT, capture_output=True, text=True, timeout=10)
                if _probe.returncode == 0:
                    _git_tag = (_probe.stdout or "").strip()
                # A tag describes the COMMITTED state. Comparing a dirty tree against it is
                # the same "target == target" mistake one level up: measured during the
                # 0.8.349 release, `bump_version` had changed pyproject while HEAD still sat
                # on v0.8.348, and the gate reported MISMATCH on a perfectly normal
                # mid-release tree. Tracked files only — build artefacts are not source.
                _st = _sp.run(["git", "status", "--porcelain", "--untracked-files=no"],
                              cwd=ROOT, capture_output=True, text=True, timeout=10)
                _git_dirty = bool((_st.stdout or "").strip())
        except Exception:
            _git_repo, _git_tag, _git_dirty = False, None, False

        if _ver is None and _git_tag and not _git_dirty:
            _ver, _src = _git_tag.lstrip("v"), "git:HEAD@%s" % _git_tag
        elif _ver is None and _git_repo:
            # Mid-release: either uncommitted work, or a commit between two tags.
            print("tag_compare: SKIPPED (mid-release state: %s)"
                  % ("working tree has uncommitted changes" if _git_dirty
                     else "HEAD is not on a tag"))
        elif _ver is None:
            # No work tree (tarball / wheel install). The packaged tag is a COPY, so
            # comparing it with pyproject would be `target == target`. Still worth one real
            # check: two files inside the same install must not disagree with each other.
            _mp = os.path.join(ROOT, "src", "solidworks_assetmate_mechdog",
                               "_build_meta.json")
            _meta_tag = _meta_ver = None
            try:
                with open(_mp, encoding="utf-8") as _fh:
                    _m = _json.load(_fh)
                _meta_tag = str(_m.get("tag") or "").strip().lstrip("v") or None
                _meta_ver = str(_m.get("version") or "").strip() or None
            except Exception:
                pass
            if _declared is None:
                problems.append(
                    "tag_compare: pyproject has no version line to compare against")
            elif _meta_ver and _meta_ver != _declared:
                problems.append(
                    "tag_compare: packaged _build_meta.json says %s, pyproject says %s — "
                    "the install disagrees with itself" % (_meta_ver, _declared))
            elif _meta_tag and _meta_tag != _declared:
                problems.append(
                    "tag_compare: packaged tag v%s, pyproject says %s — the install "
                    "disagrees with itself" % (_meta_tag, _declared))
            else:
                print("tag_compare: UNVERIFIED — no git work tree; packaged copy reports "
                      "v%s [source: packaged (SELF-DECLARED, not an external tag)]"
                      % (_meta_ver or _meta_tag or _declared or "?"))

        if _ver is not None and _declared is None:
            problems.append("tag_compare: pyproject has no version line to compare against")
        elif _ver is not None and _ver != _declared:
            problems.append(
                "tag_compare: tag v%s (from %s) != pyproject version %s"
                % (_ver, _src, _declared))
            print("tag_compare: MISMATCH v%s (%s) vs %s" % (_ver, _src, _declared))
        elif _ver is not None:
            print("tag_compare: v%s == pyproject %s  [source: %s]" % (_ver, _declared, _src))
    except Exception as _exc:
        problems.append("tag_compare: crashed (%s)" % str(_exc)[:80])

    if problems:
        print("static check FAILED (%d issue(s), %d tools scanned):" % (len(problems), len(tools)))
        for item in problems:
            print("  " + item)
        return 1
    print("static check OK (%d tools, every module reference resolves, README in sync, "
          "every parameter documented)"
          % len(tools))
    return 0


if __name__ == "__main__":
    sys.exit(main())
