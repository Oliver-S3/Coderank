"""Static guard: the Streamlit app has code paths no headless test clicks.

A button body that only runs on a real click (delete interrupted runs) once
called a coderank_data helper without the `cd.` prefix, which raised NameError
in the browser and nowhere else. This test parses the entry points and fails on
any bare use of a helper that is only reachable through its module alias.
"""
import ast
import importlib
import sys
from pathlib import Path

import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

ENTRY_POINTS = ["app.py", "status_server.py", "tools/render_dashboard.py"]


def _bound_names(tree: ast.AST) -> set[str]:
    """Everything the file binds: defs, imports, assignments, loop/case targets."""
    bound = {n.name for n in ast.walk(tree)
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            bound |= {t.id for t in targets if isinstance(t, ast.Name)}
        elif isinstance(node, (ast.For, ast.comprehension)) and isinstance(
                node.target, ast.Name):
            bound.add(node.target.id)
        elif isinstance(node, ast.withitem) and isinstance(
                node.optional_vars, ast.Name):
            bound.add(node.optional_vars.id)
        elif isinstance(node, ast.NamedExpr):
            bound.add(node.target.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        elif isinstance(node, ast.alias):
            bound.add(node.asname or node.name.split(".")[0])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            bound |= {a.arg for a in args.args + args.posonlyargs
                      + args.kwonlyargs}
            if args.vararg:
                bound.add(args.vararg.arg)
            if args.kwarg:
                bound.add(args.kwarg.arg)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            bound |= {a.asname or a.name.split(".")[0] for a in node.names}
    bound |= set(dir(__builtins__)) | {"__name__", "__file__", "__doc__"}
    return bound


def _imported_modules(tree: ast.AST) -> dict[str, object]:
    modules = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                try:
                    modules[alias.asname or alias.name.split(".")[0]] = \
                        importlib.import_module(alias.name)
                except (ImportError, ValueError):
                    pass
        elif isinstance(node, ast.ImportFrom) and node.module:
            try:
                package = importlib.import_module(node.module)
            except (ImportError, ValueError):
                continue
            for alias in node.names:
                try:
                    modules[alias.asname or alias.name] = getattr(
                        package, alias.name)
                except AttributeError:
                    pass
    return modules


def _own_names(module) -> set[str]:
    """Names a local module defines itself (not things it imported)."""
    path = getattr(module, "__file__", None)
    if not path:
        return set()
    path = Path(path)
    if ROOT not in path.resolve().parents and path.resolve() != ROOT:
        return set()                       # third-party: its namespace is noise
    try:
        tree = ast.parse(path.read_text(), filename=str(path))
    except (OSError, SyntaxError):
        return set()
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return {name for name in names if not name.startswith("_")}


class NoBareModuleHelpers(unittest.TestCase):
    def test_entry_points_prefix_module_aliases(self):
        for relative in ENTRY_POINTS:
            path = ROOT / relative
            tree = ast.parse(path.read_text(), filename=str(path))
            bound = _bound_names(tree)
            loads = {n.id for n in ast.walk(tree)
                     if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
            offenders = sorted(
                name for module in _imported_modules(tree).values()
                for name in loads
                if name not in bound and name in _own_names(module)
            )
            self.assertEqual(offenders, [],
                             f"{relative}: use the module alias, e.g. cd.foo()")


class CacheKeyParameters(unittest.TestCase):
    """Streamlit silently drops args whose names start with `_` from cache keys.

    The record signature must therefore be a normal argument, or a long-lived
    dashboard never notices new records / a changed scoring version.
    """

    def test_cached_functions_do_not_use_underscore_signature(self):
        tree = ast.parse((ROOT / "app.py").read_text())
        found = False
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            if node.name not in {"load_records_cached", "analytics_cached"}:
                continue
            found = True
            self.assertTrue(node.args.args)
            self.assertFalse(
                node.args.args[0].arg.startswith("_"),
                f"{node.name}: cache-key argument must not start with '_'")
        self.assertTrue(found, "cached analytics functions not found")


if __name__ == "__main__":
    unittest.main()
