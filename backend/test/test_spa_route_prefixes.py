"""Every React Router route must be served by the SPA catch-all.

The catch-all in ``src/api/app.py`` returns index.html only for an allowlist of
first path segments; a route missing from it works when reached from the menu
but returns 404 on a reload or a direct link.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP_TSX = ROOT / "frontend" / "src" / "App.tsx"
APP_PY = ROOT / "backend" / "src" / "api" / "app.py"


def test_every_frontend_route_has_a_spa_prefix():
    if not APP_TSX.exists():
        pytest.skip("frontend sources not present")
    routes = set(re.findall(r'<Route path="/([^"/:]*)', APP_TSX.read_text()))
    src = APP_PY.read_text()
    block = src[src.index("_SPA_ROUTE_PREFIXES = frozenset") :]
    prefixes = set(re.findall(r'"([^"]*)"', block[: block.index(")")]))
    assert routes, "no routes parsed from App.tsx"
    assert routes <= prefixes, f"missing from _SPA_ROUTE_PREFIXES: {sorted(routes - prefixes)}"
