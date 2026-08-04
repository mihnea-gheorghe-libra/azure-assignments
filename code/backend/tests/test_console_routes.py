"""The console's API routes, and the two proxies that have to know about them.

The console never calls the backend cross-origin. In development `vite.config.js`
forwards a list of paths; in production `nginx.conf.template` forwards the same
list. Both files carry a comment telling you to keep them in step — and adding
`/guardrails` drifted them anyway, which is what a comment is worth as a control.

So the list is checked instead. Every path `api.js` calls must be forwarded by
both proxies and must exist on the FastAPI app. A new endpoint that the console
uses now fails here, at the commit that added it, rather than as a 404 in the one
lane nobody tested.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.main import app
from conftest import REPO_ROOT

FRONTEND = REPO_ROOT / "code" / "frontend"
API_JS = FRONTEND / "src" / "api.js"
VITE_CONFIG = FRONTEND / "vite.config.js"
NGINX_TEMPLATE = FRONTEND / "nginx.conf.template"

# request('/path'), request(`/path/${x}`) and the bare fetch() calls in api.js.
CALLED_PATH = re.compile(r"""(?:request|fetch)\(\s*[`'"](/[a-z0-9-]+)""", re.I)


def _top_level(path: str) -> str:
    return "/" + path.strip("/").split("/")[0]


@pytest.fixture(scope="module")
def console_paths() -> set[str]:
    paths = {_top_level(m.group(1)) for m in CALLED_PATH.finditer(
        API_JS.read_text(encoding="utf-8"))}
    assert paths, "no API calls found in api.js — has the file moved?"
    return paths


def test_the_dev_proxy_forwards_every_route_the_console_calls(console_paths):
    listed = set(re.findall(r"'(/[a-z0-9-]+)'",
                            re.search(r"const ROUTES = \[(.*?)\]",
                                      VITE_CONFIG.read_text(encoding="utf-8"), re.S).group(1)))
    assert console_paths <= listed, (
        f"not forwarded by vite.config.js in development: {sorted(console_paths - listed)}")


def test_the_production_proxy_forwards_every_route_the_console_calls(console_paths):
    alternation = re.search(r"location ~ \^/\(([^)]+)\)",
                            NGINX_TEMPLATE.read_text(encoding="utf-8")).group(1)
    listed = {f"/{name}" for name in alternation.split("|")}
    assert console_paths <= listed, (
        f"not forwarded by nginx.conf.template in production: {sorted(console_paths - listed)}")


def test_every_route_the_console_calls_exists_on_the_api(console_paths):
    served = {_top_level(r.path) for r in app.routes if getattr(r, "path", "").startswith("/")}
    assert console_paths <= served, (
        f"the console calls endpoints the API does not serve: {sorted(console_paths - served)}")


def test_the_two_proxy_lists_agree_with_each_other():
    """They are maintained separately and must not diverge in either direction."""
    dev = set(re.findall(r"'(/[a-z0-9-]+)'",
                         re.search(r"const ROUTES = \[(.*?)\]",
                                   VITE_CONFIG.read_text(encoding="utf-8"), re.S).group(1)))
    alternation = re.search(r"location ~ \^/\(([^)]+)\)",
                            NGINX_TEMPLATE.read_text(encoding="utf-8")).group(1)
    prod = {f"/{name}" for name in alternation.split("|")}
    assert dev == prod, (f"development forwards {sorted(dev - prod)} that production does not; "
                         f"production forwards {sorted(prod - dev)} that development does not")
