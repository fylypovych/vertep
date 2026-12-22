"""Contract for the optional, operator-supplied Grafana navigation endpoint."""

import pytest

from core.api.observability import grafana_link


@pytest.mark.parametrize("configured", [
    "",
    "http://monitor:3000/",
    "//monitor.example/grafana/",
    "https://",
    "https://mon itor.example/",
    "https://user:pass@monitor.example/",
    "https://monitor.example:99999/",
    "https://monitor.example/grafana/?token=no",
    "https://monitor.example/grafana/#fragment",
    "https://monitor.example/\\wrong",
])
def test_grafana_rejects_non_https_or_ambiguous_urls(monkeypatch, configured):
    monkeypatch.setenv("GRAFANA_PUBLIC_URL", configured)
    assert grafana_link() == {"url": None}


def test_grafana_preserves_configured_port_and_subpath(monkeypatch):
    address = "https://monitor.example:8444/observability/grafana/"
    monkeypatch.setenv("GRAFANA_PUBLIC_URL", address)
    assert grafana_link() == {"url": address}


def test_grafana_link_preserves_dashboard_route(monkeypatch):
    address = "https://monitor.example/grafana/d/vertep-fleet/fleet"
    monkeypatch.setenv("GRAFANA_PUBLIC_URL", address)
    assert grafana_link() == {"url": address}
