#!/usr/bin/env python3
"""
shift_gui.py — Zero-dependency local web GUI for SHiFT Code Finder.
Uses only Python's standard library (http.server, threading, webbrowser)
to serve a modern dark-mode desktop web app on 127.0.0.1:<ephemeral_port>.
"""

import html
import json
import os
import platform
import secrets
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import shift_codes as sc

GAME_TABS = [
    {"key": "bl4", "short": "Borderlands 4", "name": "Borderlands 4"},
    {"key": "bl3", "short": "BL3", "name": "Borderlands 3"},
    {"key": "wonderlands", "short": "Wonderlands", "name": "Tiny Tina's Wonderlands"},
    {"key": "bl2", "short": "BL2", "name": "Borderlands 2"},
    {"key": "bltps", "short": "Pre-Sequel", "name": "Borderlands: The Pre-Sequel"},
    {"key": "bl1", "short": "BL1 GOTY", "name": "Borderlands GOTY Enhanced"},
]

PLATFORM_LABELS = [
    {"id": "steam", "label": "Steam"},
    {"id": "epic", "label": "Epic"},
    {"id": "xbox", "label": "Xbox"},
    {"id": "playstation", "label": "PlayStation"},
    {"id": "nintendo", "label": "Switch"},
]


class GuiState:
    """Thread-safe state container for background scans and auto-redeem jobs."""

    def __init__(self, use_cache=False):
        self.lock = threading.Lock()
        self.csrf_token = secrets.token_urlsafe(24)
        self.use_cache = use_cache
        self.scan_jobs = {}
        self.latest_results = {}
        self.redeem_jobs = {}
        self.shift_session = sc._make_session()

    def start_scan(self, game_key, use_cache=None):
        if game_key == "all":
            keys = list(sc.GAMES.keys())
        elif game_key in sc.GAMES:
            keys = [game_key]
        else:
            raise ValueError(f"Unknown game: {game_key}")

        cache_flag = self.use_cache if use_cache is None else bool(use_cache)
        job_id = secrets.token_hex(8)
        total_sources = sum(len(sc.GAMES[k]["sources"]) for k in keys)

        job = {
            "job_id": job_id,
            "status": "running",
            "game": game_key,
            "games": keys,
            "checked": 0,
            "total": total_sources,
            "current_game": sc.GAMES[keys[0]]["name"],
            "sources": [],
            "results": {},
            "error": None,
            "started_at": time.time(),
            "finished_at": None,
        }
        with self.lock:
            self.scan_jobs[job_id] = job
            if len(self.scan_jobs) > 30:
                finished = [jid for jid, j in self.scan_jobs.items() if j["status"] != "running"]
                for old_id in finished[:-20]:
                    self.scan_jobs.pop(old_id, None)

        def _worker():
            scrape_session = sc._make_session()
            try:
                for k in keys:
                    with self.lock:
                        job["current_game"] = sc.GAMES[k]["name"]

                    def _on_source(report, _done, _tot, _gk=k):
                        with self.lock:
                            job["checked"] += 1
                            job["sources"].append({**report, "game": _gk})

                    res = sc.scrape_game_detailed(
                        k, scrape_session, use_cache=cache_flag, on_source=_on_source
                    )
                    with self.lock:
                        job["results"][k] = res
                        self.latest_results[k] = res

                with self.lock:
                    job["status"] = "done"
                    job["finished_at"] = time.time()
            except Exception as exc:
                with self.lock:
                    job["status"] = "error"
                    job["error"] = f"{type(exc).__name__}: {exc}"
                    job["finished_at"] = time.time()

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        return job_id

    def get_scan(self, job_id):
        with self.lock:
            job = self.scan_jobs.get(job_id)
            if not job:
                return None
            return json.loads(json.dumps(job))

    def start_redeem(self, codes, platforms):
        clean_codes = []
        seen = set()
        for c in codes or []:
            c_up = str(c).strip().upper()
            if sc.CODE_RE.fullmatch(c_up) and c_up not in seen:
                seen.add(c_up)
                clean_codes.append(c_up)
        valid_plats = [p for p in (platforms or []) if p in sc.PLATFORMS]
        if not clean_codes:
            return None, "No valid SHiFT codes selected to redeem."
        if not valid_plats:
            return None, "Select at least one platform."

        sess_info = sc.check_shift_session(self.shift_session, verify_remote=True)
        if not sess_info.get("signed_in"):
            return None, sess_info.get("message") or "Please connect your SHiFT session first."

        job_id = secrets.token_hex(8)
        stop_evt = threading.Event()
        job = {
            "job_id": job_id,
            "status": "running",
            "platforms": valid_plats,
            "total": len(clean_codes) * len(valid_plats),
            "events": [],
            "cooldown": None,
            "summary": {
                "redeemed": 0, "already_redeemed": 0, "expired": 0,
                "invalid": 0, "error": 0, "skipped": 0, "total": 0,
            },
            "stop_event": stop_evt,
        }
        with self.lock:
            self.redeem_jobs[job_id] = job
            if len(self.redeem_jobs) > 30:
                finished = [jid for jid, j in self.redeem_jobs.items() if j["status"] != "running"]
                for old_id in finished[:-20]:
                    self.redeem_jobs.pop(old_id, None)

        def _on_event(evt):
            with self.lock:
                etype = evt.get("type")
                if etype == "cooldown":
                    job["cooldown"] = {
                        "seconds": evt.get("seconds", 0),
                        "reason": evt.get("reason", "pacing"),
                    }
                    return
                if etype in ("checking", "result", "done", "stopped", "error"):
                    job["cooldown"] = None
                if "summary" in evt:
                    job["summary"] = evt["summary"]
                if etype in ("start", "result", "error", "stopped", "done"):
                    job["events"].append({**evt, "ts": time.strftime("%H:%M:%S")})
                if etype == "done":
                    job["status"] = "done"
                elif etype == "stopped":
                    job["status"] = "stopped"
                elif etype == "error":
                    job["status"] = "error"

        def _worker():
            try:
                sc.redeem_codes_stream(
                    self.shift_session,
                    clean_codes,
                    valid_plats,
                    on_event=_on_event,
                    stop_event=stop_evt,
                )
            except Exception as exc:
                with self.lock:
                    job["status"] = "error"
                    job["cooldown"] = None
                    job["events"].append({
                        "type": "error",
                        "message": f"Unexpected error ({type(exc).__name__})",
                        "ts": time.strftime("%H:%M:%S"),
                    })

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        return job_id, None

    def get_redeem(self, job_id):
        with self.lock:
            job = self.redeem_jobs.get(job_id)
            if not job:
                return None
            return {
                "job_id": job["job_id"],
                "status": job["status"],
                "platforms": list(job["platforms"]),
                "total": job["total"],
                "events": list(job["events"]),
                "cooldown": dict(job["cooldown"]) if job["cooldown"] else None,
                "summary": dict(job["summary"]),
            }

    def stop_redeem(self, job_id):
        with self.lock:
            job = self.redeem_jobs.get(job_id)
            if not job:
                return False
            job["stop_event"].set()
            return True


def _build_html(state, default_game="bl4"):
    tabs_meta = []
    for t in GAME_TABS:
        tabs_meta.append({
            **t,
            "sources_total": len(sc.GAMES[t["key"]]["sources"]),
        })

    cfg = {
        "games": tabs_meta,
        "platforms": PLATFORM_LABELS,
        "defaultGame": default_game if default_game in sc.GAMES else "bl4",
        "csrfToken": state.csrf_token,
        "isMac": platform.system() == "Darwin",
        "redeemUrl": f"{sc.SHIFT_BASE}/rewards",
        "loginUrl": f"{sc.SHIFT_BASE}/home",
    }
    cfg_json = json.dumps(cfg).replace("</", "<\\/")

    tab_buttons_html = []
    for t in tabs_meta:
        selected = "true" if t["key"] == cfg["defaultGame"] else "false"
        tab_buttons_html.append(
            f'<button type="button" role="tab" class="game-tab" '
            f'id="tab-{t["key"]}" data-game="{t["key"]}" '
            f'aria-selected="{selected}">'
            f'<span class="tab-label">{html.escape(t["short"])}</span>'
            f'<span class="tab-count" id="tab-count-{t["key"]}" hidden>0</span>'
            f'</button>'
        )

    platform_boxes_html = []
    for p in PLATFORM_LABELS:
        checked = " checked" if p["id"] == "steam" else ""
        platform_boxes_html.append(
            f'<label class="plat-option" for="plat-{p["id"]}">'
            f'<input type="checkbox" id="plat-{p["id"]}" name="platform" value="{p["id"]}"{checked}>'
            f'<span>{html.escape(p["label"])}</span>'
            f'</label>'
        )

    return _HTML_TEMPLATE.replace("__APP_CONFIG__", cfg_json)\
        .replace("__GAME_TABS__", "\n          ".join(tab_buttons_html))\
        .replace("__PLATFORM_BOXES__", "\n            ".join(platform_boxes_html))


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="dark">
  <title>SHiFT Code Finder</title>
  <style>
    :root {
      color-scheme: dark;
      --bg: #0b0e14;
      --bg-glow: rgba(245, 184, 46, 0.08);
      --surface: #121722;
      --surface-2: #171e2d;
      --surface-hover: #1d2638;
      --border: #253047;
      --border-strong: #354563;
      --text: #eef2f8;
      --text-muted: #94a3b8;
      --text-dim: #64748b;
      --vault-gold: #f5b82e;
      --vault-gold-hover: #ffca4d;
      --vault-gold-ink: #0b0e14;
      --cyan: #38bdf8;
      --cyan-bg: rgba(56, 189, 248, 0.13);
      --emerald: #4ade80;
      --emerald-bg: rgba(34, 197, 94, 0.14);
      --amber: #fbbf24;
      --amber-bg: rgba(245, 158, 11, 0.14);
      --red: #f87171;
      --red-bg: rgba(239, 68, 68, 0.14);
      --scroll-track: #101520;
      --scroll-thumb: #334155;
      --radius: 12px;
      --radius-sm: 8px;
      --mono: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace;
      --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, Helvetica, Arial, sans-serif;
      accent-color: var(--vault-gold);
      scrollbar-color: var(--scroll-thumb) var(--scroll-track);
    }

    @supports not (scrollbar-color: auto) {
      ::-webkit-scrollbar { width: 10px; height: 10px; }
      ::-webkit-scrollbar-track { background: var(--scroll-track); }
      ::-webkit-scrollbar-thumb { background: var(--scroll-thumb); border-radius: 6px; }
    }

    *, *::before, *::after { box-sizing: border-box; }
    [hidden] { display: none !important; }

    body {
      margin: 0;
      min-height: 100vh;
      font-family: var(--sans);
      background:
        radial-gradient(900px 420px at 18% -10%, var(--bg-glow), transparent 65%),
        radial-gradient(700px 360px at 88% 0%, rgba(56, 189, 248, 0.05), transparent 60%),
        var(--bg);
      color: var(--text);
      line-height: 1.5;
      -webkit-font-smoothing: antialiased;
    }

    .app-shell {
      max-width: 980px;
      margin: 0 auto;
      padding: 24px 20px 36px;
      display: flex;
      flex-direction: column;
      gap: 18px;
    }

    /* ── Header ─────────────────────────────────────────────── */
    .topbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      flex-wrap: wrap;
    }

    .brand {
      display: flex;
      align-items: center;
      gap: 13px;
    }

    .vault-mark {
      width: 42px;
      height: 42px;
      border-radius: 11px;
      background: linear-gradient(145deg, rgba(245, 184, 46, 0.2), rgba(245, 184, 46, 0.05));
      border: 1px solid rgba(245, 184, 46, 0.45);
      display: grid;
      place-items: center;
      flex-shrink: 0;
      box-shadow: 0 0 24px rgba(245, 184, 46, 0.12);
    }

    .brand-title {
      margin: 0;
      font-size: 1.3rem;
      font-weight: 750;
      letter-spacing: -0.02em;
      color: var(--text);
      line-height: 1.15;
    }

    .brand-sub {
      margin: 2px 0 0;
      font-size: 0.84rem;
      color: var(--text-muted);
    }

    .topbar-actions {
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }

    /* ── Buttons ────────────────────────────────────────────── */
    .btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      font-family: inherit;
      font-size: 0.88rem;
      font-weight: 600;
      padding: 9px 15px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--border);
      background: var(--surface-2);
      color: var(--text);
      text-decoration: none;
      cursor: pointer;
      white-space: nowrap;
      transition: background 0.15s ease, border-color 0.15s ease, transform 0.1s ease;
    }

    .btn:hover:not(:disabled) {
      background: var(--surface-hover);
      border-color: var(--border-strong);
    }

    .btn:active:not(:disabled) { transform: translateY(1px); }
    .btn:disabled { opacity: 0.55; cursor: not-allowed; }
    .btn:focus-visible { outline: 2px solid var(--vault-gold); outline-offset: 2px; }

    .btn-primary {
      background: var(--vault-gold);
      border-color: var(--vault-gold);
      color: var(--vault-gold-ink);
      font-weight: 700;
      padding: 10px 18px;
      box-shadow: 0 4px 18px rgba(245, 184, 46, 0.22);
    }

    .btn-primary:hover:not(:disabled) {
      background: var(--vault-gold-hover);
      border-color: var(--vault-gold-hover);
    }

    .btn-ghost {
      background: transparent;
      border-color: var(--border);
      color: var(--text-muted);
    }

    .btn-ghost:hover:not(:disabled) {
      color: var(--text);
      background: var(--surface-2);
    }

    .btn-sm {
      font-size: 0.8rem;
      padding: 6px 11px;
    }

    .btn-danger {
      background: var(--red-bg);
      border-color: rgba(248, 113, 113, 0.35);
      color: var(--red);
    }

    .btn-danger:hover:not(:disabled) {
      background: rgba(239, 68, 68, 0.24);
      border-color: rgba(248, 113, 113, 0.6);
    }

    /* ── Game Tabs ──────────────────────────────────────────── */
    .tabs-bar {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 6px 8px 0;
      display: flex;
      gap: 4px;
      overflow-x: auto;
      scroll-snap-type: inline proximity;
      scrollbar-width: none;
    }

    .tabs-bar::-webkit-scrollbar { display: none; }

    .game-tab {
      position: relative;
      flex: none;
      scroll-snap-align: start;
      display: inline-flex;
      align-items: center;
      gap: 8px;
      background: transparent;
      border: 0;
      color: var(--text-muted);
      font-family: inherit;
      font-size: 0.9rem;
      font-weight: 600;
      padding: 10px 14px 13px;
      cursor: pointer;
      border-radius: 8px 8px 0 0;
      white-space: nowrap;
      transition: color 0.15s ease, background 0.15s ease;
    }

    .game-tab:hover { color: var(--text); background: rgba(255, 255, 255, 0.03); }
    .game-tab:focus-visible { outline: 2px solid var(--vault-gold); outline-offset: -2px; }

    .game-tab[aria-selected="true"] {
      color: var(--vault-gold);
    }

    .game-tab[aria-selected="true"]::after {
      content: "";
      position: absolute;
      inset: auto 8px 0;
      border-block-end: 3px solid var(--vault-gold);
      border-radius: 3px 3px 0 0;
    }

    .tab-count {
      font-size: 0.72rem;
      font-weight: 700;
      padding: 1px 7px;
      border-radius: 999px;
      background: var(--surface-2);
      color: var(--text-muted);
      border: 1px solid var(--border);
      font-variant-numeric: tabular-nums;
    }

    .game-tab[aria-selected="true"] .tab-count {
      background: rgba(245, 184, 46, 0.16);
      color: var(--vault-gold);
      border-color: rgba(245, 184, 46, 0.35);
    }

    /* ── Control Deck & Stats Pills ─────────────────────────── */
    .control-deck {
      display: grid;
      grid-template-columns: auto 1fr;
      gap: 14px;
      align-items: stretch;
    }

    @media (max-width: 780px) {
      .control-deck { grid-template-columns: 1fr; }
    }

    .scan-actions {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 14px 16px;
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }

    .stats-grid {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 10px;
    }

    @media (max-width: 560px) {
      .stats-grid { grid-template-columns: 1fr; }
    }

    .stat-pill {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 10px 12px;
      display: flex;
      flex-direction: column;
      justify-content: center;
      gap: 2px;
      min-width: 0;
    }

    .stat-label {
      font-size: 0.68rem;
      font-weight: 650;
      text-transform: uppercase;
      letter-spacing: 0.035em;
      color: var(--text-muted);
      white-space: nowrap;
    }

    .stat-value {
      font-size: 1.32rem;
      font-weight: 750;
      font-variant-numeric: tabular-nums;
      letter-spacing: -0.02em;
      color: var(--text);
      line-height: 1.2;
    }

    .stat-value.is-emerald { color: var(--emerald); }
    .stat-value.is-cyan { color: var(--cyan); }
    .stat-value.is-amber { color: var(--amber); }

    /* ── Live Progress Strip ────────────────────────────────── */
    .progress-panel {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 12px 16px;
      display: flex;
      flex-direction: column;
      gap: 9px;
    }

    .progress-panel[hidden] { display: none; }

    .progress-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      font-size: 0.84rem;
    }

    .progress-track {
      height: 6px;
      border-radius: 999px;
      background: var(--surface-2);
      overflow: hidden;
    }

    .progress-fill {
      height: 100%;
      width: 0%;
      border-radius: 999px;
      background: linear-gradient(90deg, var(--vault-gold), #ffe08a);
      transition: width 0.2s ease;
    }

    .source-chips {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }

    .source-chip {
      font-size: 0.74rem;
      font-family: var(--mono);
      padding: 3px 8px;
      border-radius: 6px;
      border: 1px solid var(--border);
      background: var(--surface-2);
      color: var(--text-muted);
    }

    .source-chip.ok { border-color: rgba(74, 222, 128, 0.28); color: #bbf7d0; }
    .source-chip.dump { border-color: rgba(251, 191, 36, 0.35); color: var(--amber); }
    .source-chip.err { border-color: rgba(248, 113, 113, 0.25); color: #fca5a5; opacity: 0.78; }

    /* ── Main Codes Card ────────────────────────────────────── */
    .panel-card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      overflow: hidden;
    }

    .panel-toolbar {
      padding: 14px 16px;
      border-bottom: 1px solid var(--border);
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
    }

    .panel-heading {
      display: flex;
      align-items: center;
      gap: 10px;
      min-width: 0;
    }

    .panel-heading h2 {
      margin: 0;
      font-size: 1.02rem;
      font-weight: 700;
      letter-spacing: -0.01em;
    }

    .toolbar-right {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
    }

    .search-input {
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: var(--radius-sm);
      color: var(--text);
      font-family: inherit;
      font-size: 0.84rem;
      padding: 7px 11px;
      width: 190px;
    }

    .search-input::placeholder { color: var(--text-dim); }
    .search-input:focus { outline: none; border-color: var(--vault-gold); }

    .notice-banner {
      margin: 12px 16px 0;
      padding: 10px 13px;
      border-radius: var(--radius-sm);
      font-size: 0.83rem;
      background: var(--amber-bg);
      border: 1px solid rgba(251, 191, 36, 0.35);
      color: #fde68a;
    }

    .notice-banner[hidden] { display: none; }

    .codes-list {
      display: flex;
      flex-direction: column;
    }

    .code-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 14px;
      padding: 12px 16px;
      border-bottom: 1px solid rgba(37, 48, 71, 0.65);
      transition: background 0.12s ease;
    }

    .code-row:last-child { border-bottom: 0; }
    .code-row:hover { background: rgba(255, 255, 255, 0.02); }

    .code-left {
      display: flex;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
      min-width: 0;
    }

    .code-text {
      font-family: var(--mono);
      font-size: 0.96rem;
      font-weight: 650;
      letter-spacing: 0.04em;
      color: var(--text);
      user-select: all;
    }

    .badges {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      flex-wrap: wrap;
    }

    .badge {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      font-size: 0.73rem;
      font-weight: 650;
      padding: 2px 8px;
      border-radius: 999px;
      white-space: nowrap;
    }

    .badge-verified {
      background: var(--emerald-bg);
      color: var(--emerald);
      border: 1px solid rgba(74, 222, 128, 0.3);
    }

    .badge-cyan {
      background: var(--cyan-bg);
      color: var(--cyan);
      border: 1px solid rgba(56, 189, 248, 0.3);
    }

    .badge-muted {
      background: var(--surface-2);
      color: var(--text-muted);
      border: 1px solid var(--border);
    }

    .badge-amber {
      background: var(--amber-bg);
      color: var(--amber);
      border: 1px solid rgba(251, 191, 36, 0.3);
    }

    .copy-btn {
      min-width: 78px;
    }

    .copy-btn.copied {
      background: var(--emerald-bg);
      border-color: rgba(74, 222, 128, 0.45);
      color: var(--emerald);
    }

    .empty-state {
      padding: 40px 24px;
      text-align: center;
      color: var(--text-muted);
    }

    .empty-state h3 {
      margin: 0 0 6px;
      font-size: 1rem;
      color: var(--text);
    }

    .empty-state p {
      margin: 0;
      font-size: 0.87rem;
      max-width: 460px;
      margin-inline: auto;
    }

    .sources-summary-bar {
      padding: 10px 16px;
      border-top: 1px solid var(--border);
      background: rgba(11, 14, 20, 0.35);
      font-size: 0.8rem;
      color: var(--text-muted);
    }

    .sources-summary-bar[hidden] { display: none; }

    /* ── Collapsible Auto-Redeem Drawer (<details>) ─────────── */
    .redeem-drawer {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      overflow: hidden;
    }

    .redeem-drawer > summary {
      list-style: none;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 14px 16px;
      cursor: pointer;
      user-select: none;
      font-weight: 650;
      font-size: 0.94rem;
      color: var(--text);
    }

    .redeem-drawer > summary::-webkit-details-marker { display: none; }

    .redeem-drawer > summary:hover { background: rgba(255, 255, 255, 0.025); }
    .redeem-drawer > summary:focus-visible { outline: 2px solid var(--vault-gold); outline-offset: -2px; }

    .summary-left {
      display: inline-flex;
      align-items: center;
      gap: 9px;
    }

    .summary-chevron {
      width: 16px;
      height: 16px;
      color: var(--vault-gold);
      transform: rotate(-90deg);
      flex-shrink: 0;
    }

    .redeem-drawer[open] .summary-chevron { transform: rotate(0deg); }

    @media (prefers-reduced-motion: no-preference) {
      .summary-chevron { transition: transform 0.2s ease; }
      .redeem-drawer::details-content {
        interpolate-size: allow-keywords;
        overflow: clip;
        contain: layout;
        transition: block-size 0.25s ease, content-visibility 0.25s allow-discrete;
      }
      .redeem-drawer:not([open])::details-content { block-size: 0; }
    }

    .status-dot {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      font-size: 0.78rem;
      font-weight: 600;
      padding: 3px 10px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--surface-2);
      color: var(--text-muted);
    }

    .status-dot::before {
      content: "";
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: var(--text-dim);
    }

    .status-dot.online {
      border-color: rgba(74, 222, 128, 0.35);
      background: var(--emerald-bg);
      color: var(--emerald);
    }

    .status-dot.online::before { background: var(--emerald); }

    .status-dot.expired {
      border-color: rgba(251, 191, 36, 0.35);
      background: var(--amber-bg);
      color: var(--amber);
    }

    .status-dot.expired::before { background: var(--amber); }

    .drawer-body {
      padding: 16px;
      border-top: 1px solid var(--border);
      display: flex;
      flex-direction: column;
      gap: 16px;
    }

    .session-box {
      background: var(--surface-2);
      border: 1px solid var(--border);
      border-radius: var(--radius-sm);
      padding: 13px 14px;
      display: flex;
      flex-direction: column;
      gap: 11px;
    }

    .session-top {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
    }

    .session-msg {
      font-size: 0.85rem;
      color: var(--text-muted);
    }

    .session-btns {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
    }

    .cookie-import {
      display: flex;
      flex-direction: column;
      gap: 8px;
    }

    .cookie-import[hidden] { display: none; }

    .cookie-textarea {
      width: 100%;
      min-height: 74px;
      resize: vertical;
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: var(--radius-sm);
      color: var(--text);
      font-family: var(--mono);
      font-size: 0.78rem;
      padding: 9px 11px;
    }

    .cookie-textarea:focus { outline: none; border-color: var(--vault-gold); }

    .platforms-group {
      display: flex;
      flex-direction: column;
      gap: 8px;
    }

    .field-label {
      font-size: 0.8rem;
      font-weight: 650;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      color: var(--text-muted);
    }

    .platform-grid {
      display: flex;
      flex-wrap: wrap;
      gap: 9px;
    }

    .plat-option {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      padding: 7px 12px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--border);
      background: var(--surface-2);
      cursor: pointer;
      font-size: 0.86rem;
      font-weight: 550;
      user-select: none;
    }

    .plat-option:hover { border-color: var(--border-strong); }

    .plat-option input[type="checkbox"] {
      width: 15px;
      height: 15px;
      margin: 0;
      accent-color: var(--vault-gold);
      cursor: pointer;
    }

    .redeem-controls {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
    }

    .cooldown-pill {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      font-size: 0.82rem;
      font-weight: 600;
      padding: 6px 12px;
      border-radius: 999px;
      background: var(--amber-bg);
      border: 1px solid rgba(251, 191, 36, 0.35);
      color: var(--amber);
      font-variant-numeric: tabular-nums;
    }

    .cooldown-pill[hidden] { display: none; }

    .redeem-log {
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: var(--radius-sm);
      padding: 10px 12px;
      max-height: 210px;
      overflow-y: auto;
      font-family: var(--mono);
      font-size: 0.79rem;
      display: flex;
      flex-direction: column;
      gap: 5px;
    }

    .redeem-log[hidden] { display: none; }

    .log-line { display: flex; gap: 8px; align-items: baseline; }
    .log-ts { color: var(--text-dim); flex-shrink: 0; }
    .log-ok { color: var(--emerald); }
    .log-warn { color: var(--amber); }
    .log-err { color: var(--red); }
    .log-info { color: var(--text-muted); }

    /* ── Spinner ────────────────────────────────────────────── */
    .spinner {
      width: 14px;
      height: 14px;
      border-radius: 50%;
      border: 2px solid currentColor;
      border-top-color: transparent;
      display: inline-block;
      animation: spin 0.75s linear infinite;
    }

    @keyframes spin { to { transform: rotate(360deg); } }

    /* ── Footer ─────────────────────────────────────────────── */
    .footer {
      margin-top: 6px;
      padding-top: 14px;
      border-top: 1px solid rgba(37, 48, 71, 0.6);
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
      font-size: 0.79rem;
      color: var(--text-dim);
    }

    .footer-links {
      display: flex;
      align-items: center;
      gap: 14px;
    }

    .footer a {
      color: var(--text-muted);
      text-decoration: none;
    }

    .footer a:hover { color: var(--vault-gold); text-decoration: underline; }
  </style>
</head>
<body>
  <div class="app-shell">
    <header class="topbar">
      <div class="brand">
        <div class="vault-mark" aria-hidden="true">
          <svg width="24" height="24" viewBox="0 0 24 24" fill="none">
            <circle cx="12" cy="12" r="9.2" stroke="#f5b82e" stroke-width="2"/>
            <path d="M7.2 16.8L12 5.8L16.8 16.8M9.3 13.5H14.7" stroke="#f5b82e" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
          </svg>
        </div>
        <div>
          <h1 class="brand-title">SHiFT Code Finder</h1>
          <p class="brand-sub">Live active Borderlands SHiFT codes — filtered &amp; verified locally</p>
        </div>
      </div>

      <div class="topbar-actions">
        <a class="btn" id="open-shift-link" href="https://shift.gearboxsoftware.com/rewards" target="_blank" rel="noopener noreferrer">
          Open SHiFT Redeem Page
          <span aria-hidden="true">↗</span>
        </a>
      </div>
    </header>

    <nav class="tabs-bar" role="tablist" aria-label="Borderlands Games" id="game-tablist">
          __GAME_TABS__
    </nav>

    <section class="control-deck" aria-label="Scanner controls and statistics">
      <div class="scan-actions">
        <button type="button" class="btn btn-primary" id="btn-scan">
          <span id="btn-scan-label">Scan Active Codes</span>
        </button>
        <button type="button" class="btn btn-ghost" id="btn-scan-all">
          Scan All 6
        </button>
      </div>

      <div class="stats-grid">
        <div class="stat-pill">
          <span class="stat-label">Active Verified</span>
          <span class="stat-value is-emerald" id="stat-active">—</span>
        </div>
        <div class="stat-pill">
          <span class="stat-label">Sources Checked</span>
          <span class="stat-value is-cyan" id="stat-sources">0 / 16</span>
        </div>
        <div class="stat-pill">
          <span class="stat-label">Expired / Dump Stripped</span>
          <span class="stat-value is-amber" id="stat-stripped">—</span>
        </div>
      </div>
    </section>

    <section class="progress-panel" id="progress-panel" hidden aria-live="polite">
      <div class="progress-head">
        <span id="progress-text">Checking live sources...</span>
        <span id="progress-pct" style="font-variant-numeric: tabular-nums; color: var(--vault-gold); font-weight: 700;">0%</span>
      </div>
      <div class="progress-track">
        <div class="progress-fill" id="progress-fill"></div>
      </div>
      <div class="source-chips" id="progress-chips"></div>
    </section>

    <main class="panel-card" role="tabpanel" id="codes-tabpanel" aria-labelledby="tab-bl4">
      <div class="panel-toolbar">
        <div class="panel-heading">
          <h2 id="active-game-title">Borderlands 4</h2>
          <span class="badge badge-muted" id="active-count-badge">Not scanned yet</span>
        </div>
        <div class="toolbar-right">
          <input type="search" class="search-input" id="filter-input" placeholder="Filter codes..." aria-label="Filter active codes">
          <button type="button" class="btn btn-sm" id="btn-copy-all" disabled>Copy All Active</button>
          <button type="button" class="btn btn-sm" id="btn-export-json" disabled>Export JSON</button>
        </div>
      </div>

      <div class="notice-banner" id="dump-notice" hidden></div>

      <div class="codes-list" id="codes-list">
        <div class="empty-state">
          <h3>Ready to scan live SHiFT codes</h3>
          <p>Click <strong>Scan Active Codes</strong> above to fetch and cross-verify working codes for this game. No Gearbox login is required to find and copy codes.</p>
        </div>
      </div>

      <div class="sources-summary-bar" id="sources-summary" hidden></div>
    </main>

    <details class="redeem-drawer" id="redeem-drawer">
      <summary>
        <span class="summary-left">
          <svg class="summary-chevron" viewBox="0 0 20 20" fill="none" aria-hidden="true">
            <path d="M5 7.5L10 12.5L15 7.5" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
          </svg>
          <span>Optional Auto-Redeem</span>
          <span class="badge badge-muted">Opt-in · Gearbox SHiFT</span>
        </span>
        <span class="status-dot" id="session-badge">Not Signed In</span>
      </summary>

      <div class="drawer-body">
        <div class="session-box">
          <div class="session-top">
            <div class="session-msg" id="session-msg">No saved SHiFT session detected locally.</div>
            <div class="session-btns">
              <button type="button" class="btn btn-sm btn-primary" id="btn-shift-login" title="Open Gearbox's official SHiFT sign-in page (PSN, Xbox, Steam, Epic, Nintendo, 2K, Google, or Email)">Sign in on SHiFT.com</button>
              <button type="button" class="btn btn-sm" id="btn-check-session">Check Session</button>
              <a class="btn btn-sm" id="btn-open-shift-ext" href="https://shift.gearboxsoftware.com/account" target="_blank" rel="noopener noreferrer">Open SHiFT ↗</a>
              <button type="button" class="btn btn-sm" id="btn-browser-cookies" hidden>Import Browser</button>
              <button type="button" class="btn btn-sm btn-ghost" id="btn-toggle-paste">Paste Cookies</button>
              <button type="button" class="btn btn-sm btn-danger" id="btn-logout" hidden>Sign Out</button>
            </div>
          </div>

          <div class="session-hint" id="session-login-hint" style="font-size:0.78rem; color:var(--text-dim);">
            Supports PSN, Xbox, Steam, Epic, Nintendo, 2K, Google &amp; Email directly on Gearbox's official login page — this app never asks for your password.
          </div>

          <div class="cookie-import" id="browser-login-help" hidden>
            <div style="font-size:0.81rem; color:var(--text-muted); line-height:1.45;">
              <strong>Browser sign-in steps:</strong> Sign in on the official <code>shift.gearboxsoftware.com</code> tab (PSN, Xbox, Steam, Epic, Nintendo, 2K, Google, or Email), then click <strong>Import Browser</strong> (macOS) or <strong>Paste Cookies</strong> below. Your session cookie is stored locally only (<code>0600</code>).
            </div>
          </div>

          <div class="cookie-import" id="cookie-import" hidden>
            <textarea class="cookie-textarea" id="cookie-input" placeholder="Paste Cookie Editor JSON export, Netscape cookies, or Cookie header string from shift.gearboxsoftware.com..."></textarea>
            <div style="display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap;">
              <span style="font-size:0.78rem; color:var(--text-dim);">Stored locally with 0600 permissions in ~/.cache/shift-codes/session.json. Never shared externally.</span>
              <button type="button" class="btn btn-sm btn-primary" id="btn-import-cookies">Connect Session</button>
            </div>
          </div>
        </div>

        <div class="platforms-group">
          <span class="field-label">Target Platforms</span>
          <div class="platform-grid" id="platform-grid">
            __PLATFORM_BOXES__
          </div>
        </div>

        <div class="redeem-controls">
          <div style="display:flex; gap:10px; align-items:center; flex-wrap:wrap;">
            <button type="button" class="btn btn-primary" id="btn-start-redeem" disabled>Auto-Redeem Active Codes</button>
            <button type="button" class="btn btn-danger" id="btn-stop-redeem" hidden>Stop</button>
          </div>
          <div class="cooldown-pill" id="cooldown-pill" hidden>
            <span class="spinner" aria-hidden="true"></span>
            <span id="cooldown-text">Waiting 3s...</span>
          </div>
        </div>

        <div class="redeem-log" id="redeem-log" hidden aria-live="polite"></div>
      </div>
    </details>

    <footer class="footer">
      <span>SHiFT Code Finder · Not affiliated with Gearbox Software or 2K Games</span>
      <div class="footer-links">
        <a href="https://github.com/ThePsychDr/Gearbox-active-shift-codes" target="_blank" rel="noopener noreferrer">GitHub</a>
        <a href="https://ko-fi.com/thepsychdr" target="_blank" rel="noopener noreferrer">Support on Ko-fi</a>
      </div>
    </footer>
  </div>

  <script>
    const CONFIG = __APP_CONFIG__;
    const state = {
      activeGame: CONFIG.defaultGame,
      results: {},
      history: {},
      scanning: false,
      scanJobId: null,
      redeeming: false,
      redeemJobId: null,
      signedIn: false,
      filterText: "",
    };

    const $ = (id) => document.getElementById(id);

    function apiHeaders() {
      return {
        "Content-Type": "application/json",
        "X-Shift-Token": CONFIG.csrfToken,
      };
    }

    function gameMeta(key) {
      return CONFIG.games.find((g) => g.key === key) || CONFIG.games[0];
    }

    async function copyText(text) {
      if (navigator.clipboard && window.isSecureContext) {
        try {
          await navigator.clipboard.writeText(text);
          return true;
        } catch (_) {}
      }
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      let ok = false;
      try { ok = document.execCommand("copy"); } catch (_) {}
      ta.remove();
      return ok;
    }

    function selectGame(key) {
      state.activeGame = key;
      document.querySelectorAll(".game-tab").forEach((btn) => {
        const isSel = btn.dataset.game === key;
        btn.setAttribute("aria-selected", String(isSel));
        if (isSel) {
          btn.scrollIntoView({ block: "nearest", inline: "nearest" });
        }
      });
      $("codes-tabpanel").setAttribute("aria-labelledby", `tab-${key}`);
      renderCurrentGame();
    }

    function renderTabBadges() {
      for (const g of CONFIG.games) {
        const res = state.results[g.key];
        const badge = $(`tab-count-${g.key}`);
        if (!badge) continue;
        if (res) {
          badge.hidden = false;
          badge.textContent = String(res.active.length);
        } else {
          badge.hidden = true;
        }
      }
    }

    function isCodeRedeemedAny(code) {
      const entry = state.history[code];
      if (!entry || !entry.platforms) return [];
      return Object.entries(entry.platforms)
        .filter(([, info]) => info && (info.status === "redeemed" || info.status === "already_redeemed"))
        .map(([plat]) => plat);
    }

    function renderCurrentGame() {
      const meta = gameMeta(state.activeGame);
      const res = state.results[state.activeGame];

      $("active-game-title").textContent = meta.name;

      if (!res) {
        $("stat-active").textContent = "—";
        $("stat-sources").textContent = `0 / ${meta.sources_total}`;
        $("stat-stripped").textContent = "—";
        $("active-count-badge").textContent = "Not scanned yet";
        $("active-count-badge").className = "badge badge-muted";
        $("btn-copy-all").disabled = true;
        $("btn-export-json").disabled = true;
        $("dump-notice").hidden = true;
        $("sources-summary").hidden = true;
        $("codes-list").innerHTML = `
          <div class="empty-state">
            <h3>Ready to scan ${escapeHtml(meta.name)}</h3>
            <p>Click <strong>Scan Active Codes</strong> above to fetch and cross-verify working codes from ${meta.sources_total} live source${meta.sources_total === 1 ? "" : "s"}. No login required.</p>
          </div>`;
        updateRedeemButtonState();
        return;
      }

      const strippedTotal = (res.expired_count || 0) + (res.dump_filtered_count || 0);
      $("stat-active").textContent = String(res.active.length);
      $("stat-sources").textContent = `${res.sources_ok} / ${res.sources_total}`;
      $("stat-stripped").textContent = String(strippedTotal);

      $("active-count-badge").textContent = `${res.active.length} active`;
      $("active-count-badge").className = res.active.length > 0 ? "badge badge-verified" : "badge badge-muted";

      $("btn-copy-all").disabled = res.active.length === 0;
      $("btn-export-json").disabled = false;

      if (res.dump_only_capped) {
        $("dump-notice").hidden = false;
        $("dump-notice").textContent = `Only historical dump sources responded for ${meta.name}. Safety cap applied: showing top ${res.active.length} codes (${res.dump_filtered_count} unverified dump codes stripped).`;
      } else {
        $("dump-notice").hidden = true;
      }

      const q = state.filterText.trim().toUpperCase();
      const filtered = q ? res.active.filter((c) => c.includes(q)) : res.active;

      if (res.active.length === 0) {
        $("codes-list").innerHTML = `
          <div class="empty-state">
            <h3>No active codes found for ${escapeHtml(meta.name)}</h3>
            <p>${res.sources_ok} of ${res.sources_total} sources responded, and ${strippedTotal} expired/dump codes were filtered out.</p>
          </div>`;
      } else if (filtered.length === 0) {
        $("codes-list").innerHTML = `
          <div class="empty-state">
            <h3>No codes match "${escapeHtml(state.filterText)}"</h3>
            <p>Clear the search box to view all ${res.active.length} active codes.</p>
          </div>`;
      } else {
        const denom = Math.max(res.sources_ok || 1, 1);
        $("codes-list").innerHTML = filtered.map((code) => {
          const count = (res.source_counts && res.source_counts[code]) || 1;
          let confClass = "badge-muted";
          let confText = `${count}/${denom} source${denom === 1 ? "" : "s"}`;
          if (res.dump_only_capped) {
            confClass = "badge-amber";
            confText = "Unverified dump cap";
          } else if (count >= 3) {
            confClass = "badge-verified";
            confText = `Verified · ${count}/${denom} sources`;
          } else if (count === 2) {
            confClass = "badge-cyan";
            confText = `2/${denom} sources`;
          }
          const redeemedPlats = isCodeRedeemedAny(code);
          const redeemedTag = redeemedPlats.length
            ? `<span class="badge badge-muted">Redeemed (${escapeHtml(redeemedPlats.join(", "))})</span>`
            : "";

          return `
            <div class="code-row">
              <div class="code-left">
                <code class="code-text">${escapeHtml(code)}</code>
                <span class="badges">
                  <span class="badge ${confClass}">${escapeHtml(confText)}</span>
                  ${redeemedTag}
                </span>
              </div>
              <button type="button" class="btn btn-sm copy-btn" data-copy-code="${escapeHtml(code)}">Copy</button>
            </div>`;
        }).join("");
      }

      // Source summary strip
      if (res.sources && res.sources.length) {
        const chips = res.sources.map((s) => {
          const cls = !s.ok ? "err" : (s.is_dump ? "dump" : "ok");
          const detail = !s.ok ? (s.error || "err") : `${s.active_count}${s.is_dump ? " dump" : ""}`;
          return `<span class="source-chip ${cls}">${s.ok ? "✓" : "×"} ${escapeHtml(s.domain)} (${escapeHtml(detail)})</span>`;
        }).join("");
        $("sources-summary").hidden = false;
        $("sources-summary").innerHTML = `<div class="source-chips">${chips}</div>`;
      } else {
        $("sources-summary").hidden = true;
      }

      updateRedeemButtonState();
    }

    function escapeHtml(str) {
      return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }

    async function startScan(targetGame) {
      if (state.scanning) return;
      state.scanning = true;
      $("btn-scan").disabled = true;
      $("btn-scan-all").disabled = true;
      $("btn-scan-label").innerHTML = `<span class="spinner" aria-hidden="true"></span> Scanning...`;
      $("progress-panel").hidden = false;
      $("progress-fill").style.width = "4%";
      $("progress-pct").textContent = "0%";
      $("progress-text").textContent = targetGame === "all"
        ? "Scanning all 6 Borderlands games..."
        : `Scanning ${gameMeta(targetGame).name}...`;
      $("progress-chips").innerHTML = "";

      try {
        const resp = await fetch("/api/scan", {
          method: "POST",
          headers: apiHeaders(),
          body: JSON.stringify({ game: targetGame }),
        });
        const data = await resp.json();
        if (!resp.ok || !data.job_id) {
          throw new Error(data.error || "Scan failed to start");
        }
        state.scanJobId = data.job_id;
        await pollScan(data.job_id);
      } catch (err) {
        $("progress-text").textContent = `Scan error: ${err.message}`;
      } finally {
        state.scanning = false;
        $("btn-scan").disabled = false;
        $("btn-scan-all").disabled = false;
        $("btn-scan-label").textContent = "Scan Active Codes";
      }
    }

    async function pollScan(jobId) {
      while (true) {
        const resp = await fetch(`/api/scan/status?job_id=${encodeURIComponent(jobId)}`);
        const job = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          throw new Error(job.error || `Server returned ${resp.status}`);
        }
        const total = Math.max(job.total || 1, 1);
        const pct = Math.min(100, Math.round((job.checked / total) * 100));

        $("progress-fill").style.width = `${pct}%`;
        $("progress-pct").textContent = `${pct}%`;
        $("progress-text").textContent = job.status === "running"
          ? `Checking ${job.current_game} (${job.checked}/${job.total} sources)...`
          : (job.status === "error"
            ? `Scan error: ${job.error || "Unknown error"}`
            : `Scan complete — checked ${job.checked}/${job.total} sources.`);

        if (job.sources && job.sources.length) {
          $("progress-chips").innerHTML = job.sources.slice(-14).map((s) => {
            const cls = !s.ok ? "err" : (s.is_dump ? "dump" : "ok");
            return `<span class="source-chip ${cls}">${s.ok ? "✓" : "×"} ${escapeHtml(s.domain)}</span>`;
          }).join("");
        }

        if (job.results) {
          Object.assign(state.results, job.results);
          renderTabBadges();
          renderCurrentGame();
        }

        if (job.status === "done" || job.status === "error") {
          if (job.status === "done") {
            setTimeout(() => { if (!state.scanning) $("progress-panel").hidden = true; }, 1200);
          }
          break;
        }
        await new Promise((r) => setTimeout(r, 250));
      }
    }

    function updateSessionUI(info) {
      state.signedIn = Boolean(info && info.signed_in);
      const badge = $("session-badge");
      if (state.signedIn) {
        badge.textContent = "Signed In";
        badge.className = "status-dot online";
        $("btn-logout").hidden = false;
        $("cookie-import").hidden = true;
        if ($("browser-login-help")) $("browser-login-help").hidden = true;
      } else if (info && info.status === "expired") {
        badge.textContent = "Session Expired";
        badge.className = "status-dot expired";
        $("btn-logout").hidden = false;
      } else {
        badge.textContent = "Not Signed In";
        badge.className = "status-dot";
        $("btn-logout").hidden = true;
      }
      $("session-msg").textContent = (info && info.message) || "Not signed in.";
      updateRedeemButtonState();
    }

    function updateRedeemButtonState() {
      const res = state.results[state.activeGame];
      const hasCodes = Boolean(res && res.active && res.active.length > 0);
      $("btn-start-redeem").disabled = state.redeeming || !state.signedIn || !hasCodes;
    }

    async function checkSession(verifyRemote = true, autoImport = false) {
      $("session-msg").textContent = autoImport
        ? "Checking SHiFT session (including browser cookies)..."
        : (verifyRemote ? "Checking SHiFT session..." : "Checking local session...");
      try {
        const resp = await fetch(`/api/session?verify=${verifyRemote ? "1" : "0"}&auto_import=${autoImport ? "1" : "0"}`);
        const data = await resp.json();
        updateSessionUI(data);
      } catch (err) {
        $("session-msg").textContent = "Could not check session status.";
      }
    }

    function getSelectedPlatforms() {
      return Array.from(document.querySelectorAll('#platform-grid input[name="platform"]:checked'))
        .map((el) => el.value);
    }

    function renderRedeemLog(events) {
      const box = $("redeem-log");
      if (!events || !events.length) {
        box.hidden = true;
        return;
      }
      box.hidden = false;
      box.innerHTML = events.map((e) => {
        let cls = "log-info";
        let msg = "";
        if (e.type === "start") {
          msg = `Starting auto-redeem: ${e.total} queued (${e.skipped} skipped from history) on ${e.platforms.join(", ")}.`;
        } else if (e.type === "result") {
          const st = e.status;
          cls = st === "redeemed" ? "log-ok" : (st === "already_redeemed" ? "log-info" : (st === "expired" || st === "invalid" ? "log-warn" : "log-err"));
          msg = `[${e.index}/${e.total}] ${e.code} (${e.platform}) → ${st.replace("_", " ")}`;
        } else if (e.type === "error") {
          cls = "log-err";
          msg = e.message || "Redemption error";
        } else if (e.type === "stopped") {
          cls = "log-warn";
          msg = "Auto-redeem stopped by user.";
        } else if (e.type === "done") {
          cls = "log-ok";
          const s = e.summary || {};
          msg = e.message || `Finished: ${s.redeemed || 0} redeemed, ${s.already_redeemed || 0} already redeemed, ${s.expired || 0} expired, ${s.invalid || 0} invalid, ${s.error || 0} errors.`;
        }
        return `<div class="log-line"><span class="log-ts">${escapeHtml(e.ts || "")}</span><span class="${cls}">${escapeHtml(msg)}</span></div>`;
      }).join("");
      box.scrollTop = box.scrollHeight;
    }

    async function startRedeem() {
      const res = state.results[state.activeGame];
      if (!res || !res.active.length) return;
      const platforms = getSelectedPlatforms();
      if (!platforms.length) {
        renderRedeemLog([{ type: "error", message: "Select at least one platform checkbox first.", ts: "" }]);
        return;
      }

      state.redeeming = true;
      $("btn-stop-redeem").hidden = false;
      updateRedeemButtonState();

      try {
        const resp = await fetch("/api/redeem", {
          method: "POST",
          headers: apiHeaders(),
          body: JSON.stringify({ codes: res.active, platforms }),
        });
        const data = await resp.json();
        if (!resp.ok || !data.job_id) {
          renderRedeemLog([{ type: "error", message: data.error || "Could not start auto-redeem.", ts: "" }]);
          return;
        }
        state.redeemJobId = data.job_id;
        await pollRedeem(data.job_id);
      } catch (err) {
        renderRedeemLog([{ type: "error", message: err.message || "Lost connection to local server.", ts: "" }]);
      } finally {
        state.redeeming = false;
        $("btn-stop-redeem").hidden = true;
        $("cooldown-pill").hidden = true;
        updateRedeemButtonState();
        // Refresh local history badges
        try {
          const meta = await (await fetch("/api/meta")).json();
          state.history = meta.history || {};
          renderCurrentGame();
        } catch (_) {}
      }
    }

    async function pollRedeem(jobId) {
      while (true) {
        const resp = await fetch(`/api/redeem/status?job_id=${encodeURIComponent(jobId)}`);
        const job = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          throw new Error(job.error || `Server returned ${resp.status}`);
        }
        renderRedeemLog(job.events || []);

        if (job.cooldown && job.cooldown.seconds > 0) {
          $("cooldown-pill").hidden = false;
          const prefix = job.cooldown.reason === "rate_limited"
            ? "SHiFT rate limit — retrying in"
            : "Cooldown — next code in";
          $("cooldown-text").textContent = `${prefix} ${job.cooldown.seconds}s`;
        } else {
          $("cooldown-pill").hidden = true;
        }

        if (job.status !== "running") {
          break;
        }
        await new Promise((r) => setTimeout(r, 350));
      }
    }

    function exportJson() {
      const meta = gameMeta(state.activeGame);
      const res = state.results[state.activeGame];
      if (!res) return;
      const payload = {
        exported_at: new Date().toISOString(),
        game: state.activeGame,
        name: meta.name,
        active_count: res.active.length,
        expired_count: res.expired_count,
        dump_filtered_count: res.dump_filtered_count,
        codes: res.active.map((c) => ({
          code: c,
          sources_confirmed: (res.source_counts && res.source_counts[c]) || 1,
        })),
      };
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `shift-codes-${state.activeGame}.json`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    }

    // ── Event Wiring ─────────────────────────────────────────
    $("game-tablist").addEventListener("click", (e) => {
      const btn = e.target.closest(".game-tab");
      if (btn) selectGame(btn.dataset.game);
    });

    $("game-tablist").addEventListener("keydown", (e) => {
      const tabs = Array.from(document.querySelectorAll(".game-tab"));
      const idx = tabs.findIndex((t) => t.dataset.game === state.activeGame);
      if (idx < 0) return;
      let next = null;
      if (e.key === "ArrowRight") next = tabs[(idx + 1) % tabs.length];
      else if (e.key === "ArrowLeft") next = tabs[(idx - 1 + tabs.length) % tabs.length];
      else if (e.key === "Home") next = tabs[0];
      else if (e.key === "End") next = tabs[tabs.length - 1];
      if (next) {
        e.preventDefault();
        next.focus();
        selectGame(next.dataset.game);
      }
    });

    $("btn-scan").addEventListener("click", () => startScan(state.activeGame));
    $("btn-scan-all").addEventListener("click", () => startScan("all"));

    $("filter-input").addEventListener("input", (e) => {
      state.filterText = e.target.value;
      renderCurrentGame();
    });

    $("codes-list").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-copy-code]");
      if (!btn) return;
      const code = btn.getAttribute("data-copy-code");
      if (await copyText(code)) {
        btn.classList.add("copied");
        btn.textContent = "Copied ✓";
        setTimeout(() => {
          btn.classList.remove("copied");
          btn.textContent = "Copy";
        }, 1500);
      }
    });

    $("btn-copy-all").addEventListener("click", async () => {
      const res = state.results[state.activeGame];
      if (!res || !res.active.length) return;
      if (await copyText(res.active.join("\n"))) {
        const btn = $("btn-copy-all");
        const prev = btn.textContent;
        btn.textContent = `Copied ${res.active.length} ✓`;
        setTimeout(() => { btn.textContent = prev; }, 1600);
      }
    });

    $("btn-export-json").addEventListener("click", exportJson);

    function hasNativeShiftLogin() {
      return Boolean(
        window.webkit &&
        window.webkit.messageHandlers &&
        window.webkit.messageHandlers.shiftLogin
      );
    }

    window.__shiftNativeLoginStatus = function(payload) {
      if (!payload || typeof payload !== "object") return;
      if (payload.state === "signed_in") {
        updateSessionUI({
          signed_in: true,
          status: "signed_in",
          message: payload.message || "Signed in on SHiFT.com (session verified & saved locally).",
        });
      } else if (payload.state === "opened") {
        $("session-msg").textContent = payload.message || "Sign in on the Gearbox SHiFT window (PSN, Xbox, Steam, Epic, or Email)...";
      } else if (payload.state === "verifying") {
        $("session-msg").textContent = payload.message || "Verifying SHiFT session...";
      } else if (payload.state === "closed") {
        if (!state.signedIn) {
          $("session-msg").textContent = payload.message || "SHiFT sign-in window closed.";
        }
      } else if (payload.state === "error") {
        if (!state.signedIn) {
          $("session-msg").textContent = payload.message || "Could not verify SHiFT sign-in.";
        }
      }
    };

    $("btn-check-session").addEventListener("click", () => checkSession(true, false));
    $("btn-shift-login").addEventListener("click", () => {
      $("cookie-import").hidden = true;
      if (hasNativeShiftLogin()) {
        $("browser-login-help").hidden = true;
        $("session-msg").textContent = "Opening official Gearbox SHiFT sign-in window...";
        window.webkit.messageHandlers.shiftLogin.postMessage({
          action: "open",
          csrfToken: CONFIG.csrfToken,
          apiBase: window.location.origin,
        });
      } else {
        window.open("https://shift.gearboxsoftware.com/account", "_blank", "noopener,noreferrer");
        $("browser-login-help").hidden = false;
        $("session-msg").textContent = "Sign in on the SHiFT.com tab, then click Import Browser or Paste Cookies.";
      }
    });
    $("btn-toggle-paste").addEventListener("click", () => {
      $("cookie-import").hidden = !$("cookie-import").hidden;
      if (!$("cookie-import").hidden) $("browser-login-help").hidden = true;
    });

    $("btn-import-cookies").addEventListener("click", async () => {
      const raw = $("cookie-input").value.trim();
      if (!raw) return;
      $("btn-import-cookies").disabled = true;
      $("session-msg").textContent = "Verifying cookies with SHiFT...";
      try {
        const resp = await fetch("/api/session/import", {
          method: "POST",
          headers: apiHeaders(),
          body: JSON.stringify({ cookies: raw }),
        });
        const data = await resp.json().catch(() => ({}));
        if (data.ok) $("cookie-input").value = "";
        updateSessionUI({ signed_in: Boolean(data.ok), status: data.ok ? "signed_in" : "not_signed_in", message: data.message || data.error || "Could not verify cookies." });
      } catch (_) {
        $("session-msg").textContent = "Could not reach local SHiFT Finder server.";
      } finally {
        $("btn-import-cookies").disabled = false;
      }
    });

    $("btn-browser-cookies").addEventListener("click", async () => {
      $("btn-browser-cookies").disabled = true;
      $("session-msg").textContent = "Reading browser cookies...";
      try {
        const resp = await fetch("/api/session/browser", {
          method: "POST",
          headers: apiHeaders(),
          body: JSON.stringify({}),
        });
        const data = await resp.json().catch(() => ({}));
        updateSessionUI({ signed_in: Boolean(data.ok), status: data.ok ? "signed_in" : "not_signed_in", message: data.message || data.error || "Could not read browser cookies." });
      } catch (_) {
        $("session-msg").textContent = "Could not reach local SHiFT Finder server.";
      } finally {
        $("btn-browser-cookies").disabled = false;
      }
    });

    $("btn-logout").addEventListener("click", async () => {
      try {
        await fetch("/api/session/logout", {
          method: "POST",
          headers: apiHeaders(),
          body: JSON.stringify({}),
        });
        if (hasNativeShiftLogin()) {
          window.webkit.messageHandlers.shiftLogin.postMessage({ action: "clearCookies" });
        }
        updateSessionUI({ signed_in: false, status: "not_signed_in", message: "Signed out and cleared local session cookies." });
      } catch (_) {
        $("session-msg").textContent = "Could not reach local SHiFT Finder server.";
      }
    });

    $("btn-start-redeem").addEventListener("click", startRedeem);
    $("btn-stop-redeem").addEventListener("click", async () => {
      if (!state.redeemJobId) return;
      await fetch("/api/redeem/stop", {
        method: "POST",
        headers: apiHeaders(),
        body: JSON.stringify({ job_id: state.redeemJobId }),
      });
    });

    // ── Boot ─────────────────────────────────────────────────
    async function init() {
      if (hasNativeShiftLogin()) {
        $("btn-shift-login").textContent = "Sign in on SHiFT.com (PSN / Xbox / Steam / Epic / Email)";
        $("btn-open-shift-ext").hidden = true;
      }
      if (CONFIG.isMac) {
        $("btn-browser-cookies").hidden = false;
      }
      renderCurrentGame();
      try {
        const meta = await (await fetch("/api/meta")).json();
        state.history = meta.history || {};
        if (meta.latest_results) {
          Object.assign(state.results, meta.latest_results);
          renderTabBadges();
          renderCurrentGame();
        }
        if (meta.session) {
          updateSessionUI(meta.session);
        }
      } catch (_) {}
    }

    init();
  </script>
</body>
</html>
"""


def make_handler(gui_state, default_game="bl4"):
    """Create a request handler class bound to a specific GuiState instance."""

    class ShiftGuiHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            # Keep terminal quiet unless SHIFT_GUI_DEBUG=1
            if os.environ.get("SHIFT_GUI_DEBUG"):
                super().log_message(format, *args)

        def _send_json(self, payload, status=HTTPStatus.OK):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, content):
            body = content.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self):
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length < 0 or length > 2_000_000:
                raise ValueError("Invalid request body length")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            parsed = json.loads(raw.decode("utf-8") or "{}")
            if not isinstance(parsed, dict):
                raise ValueError("JSON object required")
            return parsed

        def _verify_post_guard(self):
            host = (self.headers.get("Host") or "").split(":")[0].lower()
            if host not in ("127.0.0.1", "localhost"):
                self._send_json({"error": "Invalid Host header"}, HTTPStatus.FORBIDDEN)
                return False
            origin = self.headers.get("Origin")
            if origin:
                orig_host = (urlparse(origin).hostname or "").lower()
                if orig_host not in ("127.0.0.1", "localhost"):
                    self._send_json({"error": "Invalid Origin header"}, HTTPStatus.FORBIDDEN)
                    return False
            tok = self.headers.get("X-Shift-Token", "")
            if not secrets.compare_digest(tok, gui_state.csrf_token):
                self._send_json({"error": "Invalid or missing CSRF token"}, HTTPStatus.FORBIDDEN)
                return False
            return True

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path in ("/", "/index.html"):
                self._send_html(_build_html(gui_state, default_game=default_game))
                return

            if path == "/api/health":
                self._send_json({"ok": True})
                return

            if path == "/api/meta":
                with gui_state.lock:
                    latest = json.loads(json.dumps(gui_state.latest_results))
                sess = sc.check_shift_session(verify_remote=False)
                self._send_json({
                    "games": [
                        {**t, "sources_total": len(sc.GAMES[t["key"]]["sources"])}
                        for t in GAME_TABS
                    ],
                    "platforms": PLATFORM_LABELS,
                    "history": sc._load_history(),
                    "session": sess,
                    "latest_results": latest,
                })
                return

            if path == "/api/scan/status":
                job_id = (qs.get("job_id") or [""])[0]
                job = gui_state.get_scan(job_id)
                if not job:
                    self._send_json({"error": "Unknown scan job"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json(job)
                return

            if path == "/api/session":
                verify = (qs.get("verify") or ["1"])[0] != "0"
                auto_import = (qs.get("auto_import") or ["0"])[0] == "1"
                info = sc.check_shift_session(
                    gui_state.shift_session,
                    verify_remote=verify,
                    auto_import_browser=auto_import,
                )
                self._send_json(info)
                return

            if path == "/api/redeem/status":
                job_id = (qs.get("job_id") or [""])[0]
                job = gui_state.get_redeem(job_id)
                if not job:
                    self._send_json({"error": "Unknown redeem job"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_json(job)
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self):
            if not self._verify_post_guard():
                return

            parsed = urlparse(self.path)
            path = parsed.path

            try:
                body = self._read_json_body()
            except Exception:
                self._send_json({"error": "Invalid JSON body"}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/scan":
                game = body.get("game", "bl4")
                use_cache = body.get("use_cache")
                try:
                    job_id = gui_state.start_scan(game, use_cache=use_cache)
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json({"job_id": job_id, "status": "running"})
                return

            if path == "/api/shift/save-session":
                res = sc.save_shift_session_cookies(
                    body.get("cookies"),
                    session=gui_state.shift_session,
                )
                if res.get("ok"):
                    status = HTTPStatus.OK
                elif res.get("status") == "error":
                    status = HTTPStatus.BAD_GATEWAY
                elif not body.get("cookies"):
                    status = HTTPStatus.BAD_REQUEST
                else:
                    status = HTTPStatus.UNAUTHORIZED
                self._send_json(res, status)
                return

            if path == "/api/session/import":
                res = sc.import_shift_cookies(body.get("cookies", ""), session=gui_state.shift_session)
                self._send_json(res, HTTPStatus.OK if res["ok"] else HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/session/browser":
                res = sc.try_browser_cookie_login(session=gui_state.shift_session)
                self._send_json(res, HTTPStatus.OK if res["ok"] else HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/session/logout":
                res = sc.logout_shift_session(session=gui_state.shift_session)
                self._send_json(res)
                return

            if path == "/api/redeem":
                job_id, err = gui_state.start_redeem(body.get("codes"), body.get("platforms"))
                if err:
                    self._send_json({"error": err}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json({"job_id": job_id, "status": "running"})
                return

            if path == "/api/redeem/stop":
                ok = gui_state.stop_redeem(body.get("job_id", ""))
                self._send_json({"ok": ok})
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    return ShiftGuiHandler


def create_server(port=0, default_game="bl4", use_cache=False):
    """Create (but do not block on) the local 127.0.0.1 HTTP server + GuiState."""
    gui_state = GuiState(use_cache=use_cache)
    handler = make_handler(gui_state, default_game=default_game)
    server = ThreadingHTTPServer(("127.0.0.1", int(port)), handler)
    server.daemon_threads = True
    return server, gui_state


def _is_headless():
    """Best-effort detection for headless shells where opening a browser fails."""
    if platform.system() == "Linux" and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return True
    return False


def run_gui(port=0, open_browser=True, default_game="bl4", use_cache=False):
    """Start the local web GUI server and optionally open the default browser."""
    server, _state = create_server(port=port, default_game=default_game, use_cache=use_cache)
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/"

    print(f"\n{'=' * 55}")
    print("  SHiFT Code Finder — Local Web GUI")
    print(f"  Running at: {url}")
    print("  Press Ctrl+C to stop.")
    print(f"{'=' * 55}\n", flush=True)

    if open_browser and not _is_headless():
        def _open():
            time.sleep(0.35)
            try:
                if not webbrowser.open(url):
                    print(f"  Open this URL in your browser: {url}", flush=True)
            except Exception:
                print(f"  Open this URL in your browser: {url}", flush=True)

        threading.Thread(target=_open, daemon=True).start()
    elif open_browser:
        print(f"  Headless environment detected. Open manually: {url}", flush=True)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  Shutting down SHiFT Code Finder GUI...\n")
    finally:
        server.server_close()


if __name__ == "__main__":
    run_gui()
