#!/usr/bin/env python3
"""Issue #673: reproducible MC vs Glass runtime performance benchmark.

Serves the built Angular bundle from web-v2/dist/web-v2/browser on localhost
with a fixed deterministic API fixture, then measures FCP, scroll frame times,
layout/style recalculations (CDP Performance domain), and theme toggle latency
across MC/Glass x Light/Void in headless Chromium (1280x900).

Usage:
    python scripts/bench_ui_layouts.py [--runs 3] [--json out.json]
"""
from __future__ import annotations

import argparse
import functools
import http.server
import json
import mimetypes
import socketserver
import statistics
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
DIST_DIR = ROOT / "web-v2" / "dist" / "vertep-admin-v2" / "browser"
SESSION = {"authenticated": True, "username": "operator", "user": "operator", "role": "admin"}
JOBS = [
    {
        "job_id": f"job-{i:03d}",
        "topic": f"Benchmark production item {i}",
        "character_id": "char-1",
        "brand_id": "brand-1",
        "priority": (i % 10) + 1,
        "status": ["ASSET_GENERATION", "QUEUED", "READY", "VIDEO_PENDING_APPROVAL"][i % 4],
        "created_at": f"2026-12-20T10:{i % 60:02d}:00Z",
        "stages": {
            "SCRIPT": {"name": "SCRIPT", "status": "READY", "attempts": []},
            "ASSETS": {"name": "ASSETS", "status": "READY" if i % 2 == 0 else "RUNNING", "attempts": []},
            "VIDEO": {"name": "VIDEO", "status": "PENDING", "attempts": []},
        },
        "scenes": [],
        "artifacts": [],
        "events": [],
        "published_to": [],
        "publication_results": {},
    }
    for i in range(40)
]
ALERTS = [
    {
        "id": f"alert-{i}",
        "severity": "error" if i == 0 else "warning",
        "type": "node_offline" if i == 0 else "latency",
        "message": f"Benchmark alert {i}",
        "node_name": f"worker-{i}",
    }
    for i in range(3)
]


class SpaHandler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        target = Path(self.directory) / path.lstrip("/")
        if path != "/" and not target.exists():
            self.path = "/index.html"
        return super().do_GET()

    def log_message(self, format, *args):
        pass


def start_server(directory: Path):
    mimetypes.add_type("application/javascript", ".js")
    handler = functools.partial(SpaHandler, directory=str(directory))
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, f"http://127.0.0.1:{port}"


def fulfill_api(route):
    url = route.request.url.split("?", 1)[0]
    if url.endswith("/api/session"):
        return route.fulfill(json=SESSION)
    if url.endswith("/api/setup"):
        return route.fulfill(json={"configured": True})
    if url.endswith("/api/status"):
        return route.fulfill(json={
            "system": {"state": "NORMAL", "reason": "Штатний режим"},
            "resources": {"cpu": 34, "ram": 48, "disk": 62},
        })
    if url.endswith("/api/modules/navigation"):
        return route.fulfill(json={"items": []})
    if url.endswith("/api/alerts"):
        return route.fulfill(json=ALERTS)
    if url.endswith("/api/jobs"):
        if "page=" in route.request.url:
            return route.fulfill(json={
                "items": JOBS[:10], "total": len(JOBS), "page": 1,
                "per_page": 10, "pages": 4, "has_more": True,
            })
        return route.fulfill(json=JOBS)
    return route.fulfill(json=[])


def cdp_map(cdp) -> dict[str, float]:
    res = cdp.send("Performance.getMetrics")
    return {m["name"]: m["value"] for m in res["metrics"]}


def measure_scroll(page, steps: int = 24) -> dict[str, float]:
    deltas = page.evaluate(
        """async (steps) => {
            const deltas = [];
            let last = performance.now();
            const main = document.querySelector('.mc-main');  // the shell scrolls this, not the window
            const maxY = main.scrollHeight - main.clientHeight;
            if (maxY <= 0) throw new Error('Nothing to scroll: the benchmark would measure an idle page');
            for (let i = 1; i <= steps; i++) {
                main.scrollTop = (maxY * i) / steps;
                await new Promise(r => requestAnimationFrame(r));
                const now = performance.now();
                deltas.push(now - last);
                last = now;
            }
            main.scrollTop = 0;
            await new Promise(r => requestAnimationFrame(r));
            return deltas;
        }""",
        steps,
    )
    ordered = sorted(deltas)
    p95_idx = min(len(ordered) - 1, int(len(ordered) * 0.95))
    return {
        "frame_avg_ms": round(statistics.mean(deltas), 2),
        "frame_p95_ms": round(ordered[p95_idx], 2),
        "frame_max_ms": round(max(deltas), 2),
        "frames_gt_16_7ms": sum(1 for d in deltas if d > 16.7),
        "frames_gt_50ms": sum(1 for d in deltas if d > 50.0),
    }


def run_benchmark(runs: int) -> dict:
    if not (DIST_DIR / "index.html").is_file():
        raise SystemExit(f"Build not found at {DIST_DIR}. Run npm run build in web-v2 first.")
    httpd, base_url = start_server(DIST_DIR)
    results: dict[str, list[dict]] = {}
    combos = [("mc", "light"), ("mc", "void"), ("glass", "light"), ("glass", "void")]
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            for layout, palette in combos:
                key = f"{layout}/{palette}"
                results[key] = []
                for _ in range(runs):
                    context = browser.new_context(viewport={"width": 1280, "height": 900})
                    page = context.new_page()
                    page.route("**/api/**", fulfill_api)
                    cdp = context.new_cdp_session(page)
                    cdp.send("Performance.enable")
                    page.goto(base_url + "/mc", wait_until="networkidle")
                    page.get_by_test_id("dashboard").wait_for(state="visible")
                    page.get_by_test_id("mc-theme-toggle").click()
                    page.get_by_test_id(f"mc-layout-{layout}").click()
                    page.get_by_test_id("mc-theme-toggle").click()
                    page.get_by_test_id(f"mc-theme-{palette}").click()
                    page.wait_for_function(
                        f"() => document.documentElement.getAttribute('data-vertep-ui-layout') === '{layout}'"
                        f" && document.documentElement.getAttribute('data-vertep-mc-theme') === '{palette}'"
                    )
                    page.wait_for_timeout(150)

                    fcp = page.evaluate("""() => {
                        const entry = performance.getEntriesByName('first-contentful-paint')[0];
                        return entry ? Math.round(entry.startTime * 100) / 100 : null;
                    }""")
                    before = cdp_map(cdp)
                    scroll_dash = measure_scroll(page)
                    after = cdp_map(cdp)

                    target_layout = "glass" if layout == "mc" else "mc"
                    page.get_by_test_id("mc-theme-toggle").click()
                    page.get_by_test_id(f"mc-layout-{target_layout}").wait_for(state="visible")
                    toggle_ms = page.evaluate(
                        """async (testid) => {
                            const btn = document.querySelector(`[data-testid="${testid}"]`);
                            const t0 = performance.now();
                            btn.click();
                            await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
                            return Math.round((performance.now() - t0) * 100) / 100;
                        }""",
                        f"mc-layout-{target_layout}",
                    )
                    results[key].append({
                        "fcp_ms": fcp,
                        "scroll": scroll_dash,
                        "layout_count_delta": int(after.get("LayoutCount", 0) - before.get("LayoutCount", 0)),
                        "recalc_style_delta": int(after.get("RecalcStyleCount", 0) - before.get("RecalcStyleCount", 0)),
                        "toggle_ms": toggle_ms,
                        "js_heap_mb": round(after.get("JSHeapUsedSize", 0) / (1024 * 1024), 2),
                        "dom_nodes": int(after.get("Nodes", 0)),
                    })
                    context.close()
            browser.close()
    finally:
        httpd.shutdown()

    summary = {}
    for key, samples in results.items():
        summary[key] = {
            "runs": len(samples),
            "fcp_ms_median": statistics.median([s["fcp_ms"] for s in samples if s["fcp_ms"] is not None]),
            "frame_avg_ms_median": statistics.median([s["scroll"]["frame_avg_ms"] for s in samples]),
            "frame_p95_ms_median": statistics.median([s["scroll"]["frame_p95_ms"] for s in samples]),
            "frame_max_ms_median": statistics.median([s["scroll"]["frame_max_ms"] for s in samples]),
            "frames_gt_16_7ms_median": statistics.median([s["scroll"]["frames_gt_16_7ms"] for s in samples]),
            "layout_count_delta_median": statistics.median([s["layout_count_delta"] for s in samples]),
            "recalc_style_delta_median": statistics.median([s["recalc_style_delta"] for s in samples]),
            "toggle_ms_median": statistics.median([s["toggle_ms"] for s in samples]),
            "js_heap_mb_median": statistics.median([s["js_heap_mb"] for s in samples]),
            "dom_nodes_median": statistics.median([s["dom_nodes"] for s in samples]),
        }
    return {"summary": summary, "raw": results}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--json", type=Path, default=None)
    args = parser.parse_args()
    data = run_benchmark(args.runs)
    if args.json:
        args.json.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("| Комбінація | FCP (ms) | Frame avg (ms) | Frame p95 (ms) | >16.7ms | Layout Δ | Style Δ | Toggle (ms) | Heap (MB) | Nodes |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for key, row in data["summary"].items():
        print(
            f"| `{key}` | {row['fcp_ms_median']:.1f} | {row['frame_avg_ms_median']:.2f} | "
            f"{row['frame_p95_ms_median']:.2f} | {row['frames_gt_16_7ms_median']:.0f} | "
            f"{row['layout_count_delta_median']:.0f} | {row['recalc_style_delta_median']:.0f} | "
            f"{row['toggle_ms_median']:.1f} | {row['js_heap_mb_median']:.2f} | {row['dom_nodes_median']:.0f} |"
        )


if __name__ == "__main__":
    main()
