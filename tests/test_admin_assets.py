"""The Admin shell must reference assets its own route can serve.

Admin serves browser files only at ``/assets/<name>`` and resolves them inside
``static/admin`` by basename (``exo/web/admin_dashboard.py``). A ``/static/...``
path returns 404 with no error the page shows, so the panel renders as bare
markup — which is how the fleet usage card first shipped. These checks keep
that class of silent breakage out of the shell.
"""
from pathlib import Path
import re

import pytest

ADMIN = Path(__file__).resolve().parent.parent / "static" / "admin"


def referenced_assets():
    html = (ADMIN / "index.html").read_text(encoding="utf-8")
    references = re.findall(r'<script[^>]+src="([^"]+)"', html)
    references += re.findall(r'<link[^>]+href="([^"]+)"', html)
    return [ref for ref in references
            if not ref.startswith(("http://", "https://", "//", "data:"))]


def test_every_shell_asset_is_on_the_admin_assets_route():
    references = referenced_assets()
    assert references, "index.html references no local assets"
    for reference in references:
        path = reference.split("?")[0]
        assert path.startswith("/assets/"), (
            f"{reference} is not served by Admin's /assets/ route; it would 404")
        assert (ADMIN / Path(path).name).is_file(), (
            f"{reference} has no matching file in static/admin")


def test_every_shell_asset_is_cache_busted():
    """A changed stylesheet or module must not be served from a stale cache."""
    for reference in referenced_assets():
        assert "?v=" in reference, f"{reference} has no ?v= cache-buster"


@pytest.mark.parametrize("name", ["fleet-usage.js", "admin-activity.css"])
def test_fleet_usage_surfaces_are_wired_into_the_shell(name):
    html = (ADMIN / "index.html").read_text(encoding="utf-8")
    assert f"/assets/{name}?v=" in html
    assert 'id="fleet-usage"' in html


def test_fleet_usage_module_uses_the_admin_component_language():
    """The card is styled by admin.css/admin-activity.css classes, not bare tags."""
    source = (ADMIN / "fleet-usage.js").read_text(encoding="utf-8")
    for class_name in ("usage-period", "data-table", "fleet-total", "card-head sub"):
        assert class_name in source, f"fleet usage card no longer uses {class_name!r}"
    assert "btn-mini" not in source and 'class="hint"' not in source


def test_fleet_usage_tabs_are_ordinary_admin_buttons():
    html = (ADMIN / "index.html").read_text(encoding="utf-8")
    card = html.split('id="fleet-usage"', 1)[1].split("<details", 1)[0]
    assert card.count('class="btn btn-ghost') >= 3
    assert "btn-mini" not in card
