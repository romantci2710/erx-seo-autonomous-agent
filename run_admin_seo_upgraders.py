# -*- coding: utf-8 -*-
"""
Execute erx_seo_master_upgrader.js on https://erx.vn/administrator inside the user's
authenticated Chrome instance via Chrome's official remote debugging interface
(chrome://inspect/#remote-debugging -> DevToolsActivePort).
"""
from __future__ import annotations

import json
import os
import traceback
from pathlib import Path
from typing import Any

from playwright.sync_api import BrowserContext, Page, sync_playwright

BASE_DIR = Path(__file__).resolve().parent
ERX_JS_PATH = BASE_DIR / "pm_assets" / "erx_seo_master_upgrader.js"
REPORT_PATH = BASE_DIR / "reports" / "admin_seo_upgrader_run.json"


def read_devtools_ws_url() -> str:
    dap = Path(os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\User Data\DevToolsActivePort"))
    if not dap.exists():
        raise RuntimeError(f"DevToolsActivePort not found at {dap}. Enable chrome://inspect/#remote-debugging first.")
    lines = [line.strip() for line in dap.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(lines) < 2:
        raise RuntimeError(f"Malformed DevToolsActivePort at {dap}")
    return f"ws://127.0.0.1:{lines[0]}{lines[1]}"


def find_target_page(contexts: list[BrowserContext], host_substr: str) -> Page | None:
    for ctx in contexts:
        for pg in ctx.pages:
            if host_substr in (pg.url or "").lower():
                return pg
    return None


def run_erx_upgrade(page: Page, article_ids: list[str] | None = None) -> dict[str, Any]:
    if "/administrator" not in page.url.lower():
        page.goto("https://erx.vn/administrator", wait_until="domcontentloaded", timeout=45000)
    page.wait_for_load_state("domcontentloaded", timeout=30000)

    check = page.evaluate(
        """async () => {
            const url = location.href;
            const hasPasswordInput = !!document.querySelector('input[type="password"]');
            const probe = await fetch('/administrator/globalconfiguration/site?from=3&divid=100', { credentials: 'include' });
            const text = await probe.text();
            const probeHasForm = text.includes('META.SCRIPT_HEADER');
            const alreadyUpgradedHeader = text.includes('articleSeo');
            return { url, hasPasswordInput, probeStatus: probe.status, probeUrl: probe.url, probeHasForm, alreadyUpgradedHeader };
        }"""
    )
    if check.get("hasPasswordInput") or not check.get("probeHasForm"):
        return {"ok": False, "error": "Not logged in to https://erx.vn/administrator on this Chrome profile", "check": check}

    js_code = ERX_JS_PATH.read_text(encoding="utf-8")
    page.evaluate("() => {\n" + js_code + "\nreturn true;\n}")
    if article_ids:
        result = page.evaluate(
            """async (ids) => {
                const subset = {};
                const missing = [];
                for (const id of ids) {
                    if (window.ERX_ARTICLE_SEO_UPGRADES[id]) {
                        subset[id] = window.ERX_ARTICLE_SEO_UPGRADES[id];
                    } else {
                        missing.push(id);
                    }
                }
                window.ERX_ARTICLE_SEO_UPGRADES = subset;
                const articles = await window.erxUpgradeArticlesSeo();
                const sitemap = await window.erxUploadMasterSitemap();
                const header = await window.erxUpgradeHeaderAndRestoreHome();
                return { mode: "targeted_articles", requested: ids.length, missing, articles, sitemap, header };
            }""",
            article_ids,
        )
    elif check.get("alreadyUpgradedHeader"):
        # Full upgrade already applied; skip re-posting older articles unless explicit --erx-ids are given
        result = page.evaluate(
            "async () => ({ mode: 'header_and_sitemap_refresh', "
            "sitemap: await window.erxUploadMasterSitemap(), "
            "header: await window.erxUpgradeHeaderAndRestoreHome() })"
        )
    else:
        result = page.evaluate("async () => await window.erxRunAllSeoUpgrades()")
    return {"ok": True, "check": check, "result": result}


def main() -> int:
    import sys

    erx_ids: list[str] | None = None
    for idx, arg in enumerate(sys.argv):
        if arg.startswith("--erx-ids="):
            erx_ids = [x.strip() for x in arg.split("=", 1)[1].split(",") if x.strip()]
        elif arg == "--erx-ids" and idx + 1 < len(sys.argv):
            erx_ids = [x.strip() for x in sys.argv[idx + 1].split(",") if x.strip()]

    ws_url = read_devtools_ws_url()
    print(f"Connecting over CDP to {ws_url} (waiting up to 5 min for Chrome 'Allow' click)...", flush=True)
    summary: dict[str, Any] = {"ws_url": ws_url, "erx": None}

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(ws_url, timeout=300000)
        contexts = browser.contexts
        print(f"Connected! Found {len(contexts)} browser context(s).", flush=True)
        for idx, ctx in enumerate(contexts):
            print(f"  Context {idx}: {[pg.url for pg in ctx.pages]}", flush=True)

        erx_page = find_target_page(contexts, "erx.vn/administrator") or find_target_page(contexts, "erx.vn")
        base_ctx = erx_page.context if erx_page else (contexts[0] if contexts else None)
        if base_ctx is None:
            raise RuntimeError("No browser context available in Chrome.")

        if erx_page is None:
            erx_page = base_ctx.new_page()
            erx_page.goto("https://erx.vn/administrator", wait_until="domcontentloaded", timeout=45000)

        print("Running erx_seo_master_upgrader.js on https://erx.vn/administrator ...", flush=True)
        try:
            summary["erx"] = run_erx_upgrade(erx_page, article_ids=erx_ids)
        except Exception as exc:
            summary["erx"] = {"ok": False, "error": str(exc), "trace": traceback.format_exc()}
        print("erx result:", json.dumps(summary["erx"], ensure_ascii=False)[:800], flush=True)

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Saved full report to {REPORT_PATH}", flush=True)
    return 0 if (summary["erx"] and summary["erx"].get("ok")) else 2


if __name__ == "__main__":
    raise SystemExit(main())
