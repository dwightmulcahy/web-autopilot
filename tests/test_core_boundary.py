"""web_autopilot.core imports only the standard library, its declared dependencies and its own modules."""
import ast
import pathlib
import sys

import pytest

CORE = pathlib.Path(__file__).parents[1] / "src" / "web_autopilot" / "core"
THIRD_PARTY = {"playwright"}


def imports(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from ((a.name, 0) for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            yield node.module or "", node.level
        elif isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) in (
                "__import__", "import_module"):
            yield "<dynamic>", 0


def allowed(module, level):
    top = module.split(".")[0]
    return level == 1 or top in sys.stdlib_module_names or top in THIRD_PARTY


@pytest.mark.parametrize("path", sorted(CORE.glob("*.py")), ids=lambda p: p.name)
def test_core_imports(path):
    bad = [m for m, level in imports(path) if not allowed(m, level)]
    assert not bad, f"{path.name} imports {bad}"


def test_the_check_catches_violations(tmp_path):
    for source in ("import web_autopilot.db", "from .. import db", "import requests", "importlib.import_module('x')"):
        (tmp_path / "x.py").write_text(source)
        assert not all(allowed(m, level) for m, level in imports(tmp_path / "x.py")), source
