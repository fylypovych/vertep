"""Monitoring module UI works inside the module iframe CSP without any CDN.

The module UI is served with core.module.gateway.UI_CSP (sandbox, default-src 'none', only inline
scripts/styles). Tailwind and Chart.js used to come from CDNs and were blocked; they are now built
into ui/index.html by scripts/build-monitoring-ui.mjs from ui-src/.
"""
import hashlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from core.module.gateway import UI_CSP

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "modules" / "monitoring"
PAGE = MODULE / "ui" / "index.html"


def test_the_page_loads_nothing_from_outside_and_matches_the_signed_digest():
    html = PAGE.read_text(encoding="utf-8")
    assert not re.search(r"<(script|link|img|iframe)\b[^>]*\b(src|href)\s*=\s*[\"']?(https?:)?//", html, re.I)
    manifest = yaml.safe_load((MODULE / "manifest.yaml").read_text(encoding="utf-8"))
    assert manifest["ui"]["files"]["index.html"] == hashlib.sha256(PAGE.read_bytes()).hexdigest()
    assert "Chart.js v4.5.1" in html and (MODULE / "ui-src" / "vendor" / "CHART_JS_LICENSE.md").is_file()


def test_the_built_page_is_reproducible_from_ui_src():
    node = shutil.which("node")
    if not node or not (ROOT / "web-v2" / "node_modules" / "@tailwindcss" / "node").is_dir():
        pytest.skip("needs node and web-v2/node_modules")
    result = subprocess.run([node, "scripts/build-monitoring-ui.mjs", "--check"], cwd=ROOT,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr


def test_styles_and_charts_work_under_the_module_iframe_csp():
    playwright = pytest.importorskip("playwright.sync_api")
    url = "http://module.test/api/modules/ui/monitoring/0.0.4.16/index.html"
    with playwright.sync_playwright() as runner:
        browser = runner.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            violations: list[str] = []
            page.on("console", lambda message: violations.append(message.text)
                    if "Content Security Policy" in message.text else None)
            # Only the page itself exists: any other request (a CDN) would fail.
            page.route("**/*", lambda route: route.fulfill(
                status=200, body=PAGE.read_bytes(), content_type="text/html; charset=utf-8",
                headers={"Content-Security-Policy": UI_CSP}) if route.request.url == url else route.abort())
            page.goto(url)
            assert page.evaluate("typeof Chart") == "function"
            # Tailwind utilities are present: the stats grid is a grid, hidden elements are hidden.
            assert page.evaluate("getComputedStyle(document.getElementById('statsCards')).display") == "grid"
            assert page.evaluate("""() => {
                const canvas = document.createElement('canvas');
                document.body.appendChild(canvas);
                const chart = new Chart(canvas, {type: 'line', data: {labels: ['a', 'b'],
                    datasets: [{label: 'x', data: [1, 2]}]}, options: {animation: false}});
                const drawn = chart.data.datasets[0].data.length === 2 && canvas.width > 0;
                chart.destroy();
                return drawn;
            }""")
            assert not [text for text in violations if "script-src" in text or "style-src" in text], violations
        finally:
            browser.close()


def test_unfiltered_logs_url_from_built_page_reaches_logs_endpoint(monkeypatch):
    node = shutil.which("node")
    if not node:
        pytest.skip("needs node")
    html = PAGE.read_text(encoding="utf-8")
    start = html.index("        async function loadLogs()")
    end = html.index("\n        }", start + 1) + len("\n        }")
    actual_load_logs = html[start:end]
    local_fetch = """
const API = '/api/modules/monitoring/v1';
const document = {getElementById: () => ({value: '', innerHTML: ''})};
const fetchJSON = async (target) => {
    const url = new URL(target, 'http://localhost');
    if (url.pathname !== '/api/modules/monitoring/v1/logs' ||
        url.searchParams.get('limit') !== '200') throw new Error('Bad log request URL: ' + target);
    console.log(target);
    return [];
};
"""
    result = subprocess.run([node, "-e", local_fetch + actual_load_logs +
                             "\nloadLogs().catch(error => {console.error(error); process.exitCode = 1;})"],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    target = result.stdout.strip()
    from http.client import HTTPConnection
    from http.server import ThreadingHTTPServer
    from threading import Thread
    from types import SimpleNamespace
    monkeypatch.syspath_prepend(str(MODULE))
    import monitoring_module
    monkeypatch.setattr(monitoring_module.MonitoringHandler, "_guard", lambda *_args: "test-user")
    received = []
    def get_logs(**filters):
        received.append(filters)
        return []
    monkeypatch.setattr(monitoring_module, "MODULE", SimpleNamespace(get_logs=get_logs))
    with ThreadingHTTPServer(("127.0.0.1", 0), monitoring_module.MonitoringHandler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        connection = HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        try:
            # The module gateway maps its public prefix to the module API prefix.
            connection.request("GET", target.replace("/api/modules/monitoring/v1", "/api/v1", 1))
            response = connection.getresponse()
            assert response.status == 200 and response.read() == b"[]"
        finally:
            connection.close()
            server.shutdown()
            thread.join(timeout=5)
    assert received == [{"level": None, "component": None, "since": None, "limit": 200}]


def test_glass_module_material_snapshots_match_canonical_tokens():
    import sys
    result = subprocess.run(
        [sys.executable, "scripts/sync-glass-module-ui.py", "--check"],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_glass_chart_recolors_existing_samples_without_recreating_chart():
    playwright = pytest.importorskip("playwright.sync_api")
    host = "http://module.test/"
    url = host + "monitoring.html"
    with playwright.sync_playwright() as runner:
        browser = runner.chromium.launch(headless=True)
        try:
            page = browser.new_page(reduced_motion="reduce")
            failures = []
            page.on("pageerror", lambda error: failures.append(str(error)))
            page.route(host, lambda route: route.fulfill(
                content_type="text/html", body='<iframe src="/monitoring.html" sandbox="allow-scripts"></iframe>'))
            page.route(url, lambda route: route.fulfill(
                body=PAGE.read_bytes(), content_type="text/html", headers={"Content-Security-Policy": UI_CSP}))
            page.goto(host)
            frame = page.frames[1]
            frame.wait_for_function("typeof showMetricChart === 'function'")
            frame.evaluate("""() => showMetricChart('cpu', [
                {timestamp: '2026-01-01T00:01:00Z', value: 15},
                {timestamp: '2026-01-01T00:00:00Z', value: 10}
            ])""")
            def snapshot():
                return frame.evaluate("""() => {
                    const chart = Chart.getChart(document.getElementById('chartCanvas'));
                    return {id: chart.id, samples: chart.data.datasets[0].data,
                        labels: chart.data.labels, color: chart.data.datasets[0].borderColor};
                }""")
            original = snapshot()
            for layout, palette, expected in [
                ("glass", "void", "#6de1a6"), ("glass", "light", "#064e35"),
                ("mc", "light", "#10b981"), ("mc", "void", "#10b981"),
            ]:
                bg = "210 30% 4%" if palette == "void" else "0 0% 100%"
                tokens = dict.fromkeys(["background", "foreground", "card", "muted", "muted-foreground",
                                        "border", "primary", "primary-foreground", "ring"], bg)
                page.evaluate("""message => document.querySelector('iframe').contentWindow.postMessage(message, '*')""",
                              {"type": "vertep-module-theme", "tokens": tokens, "layout": layout, "palette": palette})
                frame.wait_for_function(
                    """color => Chart.getChart(document.getElementById('chartCanvas')).data.datasets[0].borderColor === color""",
                    arg=expected,
                )
                assert snapshot() == {**original, "color": expected}
            assert not failures, failures
        finally:
            browser.close()


def test_aurora_semantic_ink_contrast_on_each_wallpaper_stop():
    """Conservative AA check on the unfiltered light field (cards add contrast).
    Actual forms, badges and other visual states also have browser coverage.
    """
    css = (ROOT / "web-v2/src/styles.css").read_text()

    def luminance(code):
        channels = [int(code[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        linear = [(v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4)
                  for v in channels]
        return sum(v * w for v, w in zip(linear, (.2126, .7152, .0722)))

    for palette in ("light", "void"):
        section = css.split(f"/* glass-tokens:{palette}:start */")[1].split(
            f"/* glass-tokens:{palette}:end */")[0]
        wallpaper = section.split("--glass-wallpaper:")[1].split(";")[0]
        backgrounds = re.findall(r"#([0-9a-f]{6})", wallpaper)
        inks = re.findall(r"--glass-chart-(?:violet|cyan|mint|amber|rose|text): #([0-9a-f]{6})", section)
        assert len(inks) == 6 and len(backgrounds) >= 4
        for ink in inks:
            for bg in backgrounds:
                low, high = sorted([luminance(ink), luminance(bg)])
                assert (high + .05) / (low + .05) >= 4.5, (palette, ink, bg)


def test_glass_sync_validates_separate_publisher_role_and_signed_package(tmp_path):
    """The role's empty ui.files is intentional; the app package owns the digest."""
    import sys

    fixtures = [
        "scripts/sync-glass-module-ui.py",
        "config/components.json",
        "web-v2/src/styles.css",
        "web-v2/src/glass-module-material.css",
        "modules/monitoring/ui-src/index.html",
        "modules/character_engine/extension/index.html",
        "modules/publisher/app/manifest.yaml",
    ]
    for name in ("brands", "characters", "publisher", "storyboard", "web-ui"):
        fixtures.extend([f"modules/{name}/manifest.yaml", f"modules/{name}/ui/index.html"])
    for filename in fixtures:
        target = tmp_path / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / filename, target)

    def sync(*args):
        return subprocess.run([sys.executable, "scripts/sync-glass-module-ui.py", *args],
                              cwd=tmp_path, capture_output=True, text=True, timeout=30)

    package = tmp_path / "modules/publisher/app/manifest.yaml"
    role = tmp_path / "modules/publisher/manifest.yaml"
    original = package.read_text()
    digest = hashlib.sha256((tmp_path / "modules/publisher/ui/index.html").read_bytes()).hexdigest()
    assert yaml.safe_load(original)["ui"]["files"]["index.html"] == digest
    assert yaml.safe_load(role.read_text())["ui"]["files"] == {}
    assert sync("--check").returncode == 0

    # A stale signed digest must be caught and regenerated; the role is not
    # incorrectly given a digest and no module version is bumped implicitly.
    package.write_text(original.replace(digest, "0" * 64))
    bad = sync("--check")
    assert bad.returncode != 0 and "publisher/app/manifest.yaml" in bad.stderr
    assert sync().returncode == 0
    assert package.read_text() == original
    assert sync("--check").returncode == 0

    # Inconsistent role/app versions and absent package digests are errors,
    # including in write mode, which must not partially rewrite other snapshots.
    version = yaml.safe_load(original)["version"]
    package.write_text(original.replace(f'version: "{version}"', 'version: "0.0.0.0"', 1))
    bad = sync()
    assert bad.returncode != 0 and "differs from package" in bad.stderr
    package.write_text(original.replace(f'    index.html: "{digest}"', "    other.html: " + '"' + digest + '"'))
    bad = sync("--check")
    assert bad.returncode != 0 and "signed UI/index.html digest" in bad.stderr
