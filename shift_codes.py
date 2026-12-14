#!/usr/bin/env python3
"""
shift_codes.py — Find all active SHiFT codes for every Borderlands game.
=========================================================================
One file. No browser needed. Just run it.

  python3 shift_codes.py           # Interactive menu
  python3 shift_codes.py --gui     # Launch local web GUI
  python3 shift_codes.py --auto    # Skip menu, scrape all games
  python3 shift_codes.py bl4       # Skip menu, just Borderlands 4
  python3 shift_codes.py --redeem  # Skip menu, scrape + redeem

Redeem at: https://shift.gearboxsoftware.com/rewards
"""

# ── Auto-install deps ─────────────────────────────────────────────

import subprocess, sys, os

def _ensure_deps():
    needed = {"requests": "requests", "bs4": "beautifulsoup4", "lxml": "lxml"}
    missing = []
    for mod, pkg in needed.items():
        try:
            __import__(mod)
        except ImportError:
            missing.append(pkg)
    if missing:
        _log(f"Installing: {', '.join(missing)}...")
        # Prefer venv/user install over --break-system-packages
        cmd = [sys.executable, "-m", "pip", "install", "--user", *missing]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode != 0:
                # Fallback: try without --user
                cmd = [sys.executable, "-m", "pip", "install", *missing]
                r = subprocess.run(cmd, capture_output=True, text=True)
                if r.returncode != 0:
                    _log(f"Auto-install failed. Please install manually:")
                    _log(f"  pip install {' '.join(missing)}")
                    _log(f"  (or create a venv: python3 -m venv .venv && source .venv/bin/activate)")
                    sys.exit(1)
        except Exception as e:
            _log(f"Install failed: {e}")
            sys.exit(1)
        _log("")

# ── Logging helper (stderr for progress, stdout for data) ────────

def _log(msg=""):
    """Print progress/status to stderr so --json output stays clean on stdout."""
    print(msg, file=sys.stderr)

_ensure_deps()

# ── Imports ───────────────────────────────────────────────────────

import re, json, argparse, time, hashlib, getpass, webbrowser, random
from datetime import datetime
from pathlib import Path
import concurrent.futures
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

# ── Config ────────────────────────────────────────────────────────

CODE_RE = re.compile(
    r"\b([A-Z0-9]{5}-[A-Z0-9]{5}-[A-Z0-9]{5}-[A-Z0-9]{5}-[A-Z0-9]{5})\b", re.I
)
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

CACHE_DIR = Path.home() / ".cache" / "shift-codes"
CACHE_TTL = 600  # 10 minutes

MAX_WORKERS = 12
MAX_RETRIES = 2
RETRY_BACKOFF = 1.5  # seconds, doubled each retry

SHIFT_BASE = "https://shift.gearboxsoftware.com"

# ── Game sources ──────────────────────────────────────────────────
#
# Tier 1 — Aggregators & archives (most reliable, structured data)
# Tier 2 — Dedicated community trackers
# Tier 3 — Major gaming outlets (editorial, updated frequently)
# Tier 4 — Supplementary (catch stragglers)

GAMES = {
    "bl4": {
        "name": "Borderlands 4",
        "sources": [
            # Tier 2 — Community trackers
            "https://mentalmars.com/game-news/borderlands-4-shift-codes/",
            "https://www.blueberries.gg/borderlands/active-shift-codes/",
            "https://thebasedotaku.com/codes/borderlands-4/",
            "https://mobalytics.gg/borderlands-4/shift-codes-borderlands-4",
            "https://www.lockercodes.io/borderlands/4/shift-codes",
            "https://kyberscorner.com/borderlands-4-all-known-shift-codes-golden-keys-and-more/",
            # Tier 3 — Major outlets
            "https://www.gamesradar.com/games/borderlands/borderlands-4-shift-codes-golden-keys/",
            "https://www.pcgamer.com/games/fps/borderlands-4-shift-codes/",
            "https://www.pcgamesn.com/borderlands-4/shift-codes",
            "https://www.dexerto.com/gaming/borderlands-4-shift-codes-3249396/",
            "https://gamerant.com/borderlands-4-bl4-shift-codes-golden-keys/",
            "https://www.nme.com/guides/gaming-guides/borderlands-4-shift-codes-3892419",
            # Tier 4 — Supplementary
            "https://progameguides.com/borderlands/borderlands-4-shift-codes/",
            "https://game8.co/games/Borderlands-4/archives/548406",
            "https://thegamepost.com/borderlands-4-all-shift-codes/",
            "https://www.gamingdeputy.com/borderlands-4-shift-codes/",
        ],
    },
    "bl3": {
        "name": "Borderlands 3",
        "sources": [
            # Tier 1 — Official
            "https://borderlands.2k.com/news/borderlands-3-shift-codes/",
            # Tier 2 — Community trackers
            "https://mentalmars.com/game-news/borderlands-3-shift-codes/",
            # Tier 3 — Major outlets
            "https://www.gamesradar.com/borderlands-3-shift-codes/",
            "https://www.pcgamer.com/borderlands-3-shift-codes/",
            "https://www.pcgamesn.com/borderlands-3/shift-codes",
            "https://www.dexerto.com/gaming/borderlands-3-shift-codes-golden-keys-diamond-keys-cosmetics-1838171/",
            "https://www.destructoid.com/borderlands-3-shift-codes/",
            # Tier 4 — Supplementary
            "https://progameguides.com/borderlands/borderlands-3-shift-codes/",
            # Removed: holdtoreset.com, techshout.com, esports.net — dump 190+ historical codes without expired markers
        ],
    },
    "wonderlands": {
        "name": "Tiny Tina's Wonderlands",
        "sources": [
            # Tier 2 — Community trackers
            "https://mentalmars.com/game-news/tiny-tinas-wonderlands-shift-codes/",
            # Tier 3 — Major outlets
            "https://www.gamesradar.com/tiny-tinas-wonderlands-shift-codes/",
            "https://www.pcgamer.com/tiny-tinas-wonderlands-shift-codes-skeleton-keys/",
            # Tier 4 — Supplementary
            "https://progameguides.com/tiny-tinas-wonderlands/tiny-tinas-wonderlands-shift-codes/",
            # Removed: holdtoreset.com — dumps historical codes without expired markers
        ],
    },
    "bl2": {
        "name": "Borderlands 2",
        "sources": [
            # Tier 2 — Community trackers
            "https://mentalmars.com/game-news/borderlands-2-golden-keys/",
            # Tier 4 — Supplementary
            "https://progameguides.com/borderlands/borderlands-2-shift-codes/",
            # Removed: holdtoreset.com — dumps historical codes without expired markers
        ],
    },
    "bltps": {
        "name": "Borderlands: The Pre-Sequel",
        "sources": [
            # Tier 2 — Community trackers
            "https://mentalmars.com/game-news/borderlands-the-pre-sequel-shift-codes/",
            # Tier 4 — Supplementary
            "https://progameguides.com/borderlands/borderlands-the-pre-sequel-shift-codes/",
        ],
    },
    "bl1": {
        "name": "Borderlands GOTY Enhanced",
        "sources": [
            # Tier 2 — Community trackers
            "https://mentalmars.com/game-news/borderlands-game-of-the-year-shift-codes/",
        ],
    },
}

PLATFORMS = ["steam", "epic", "xbox", "playstation", "nintendo"]

# ── Expired detection ─────────────────────────────────────────────

EXPIRED_WORDS = [
    "expired", "no longer", "inactive", "invalid", "removed", "ended",
    "not available", "unavailable", "already redeemed", "claimed out",
    "past codes", "old codes", "previous codes", "historical",
]
EXPIRED_HEADING_WORDS = [
    "expired", "inactive", "past codes", "old codes", "previous codes", "archive",
]
EXPIRED_CSS_CLASSES = [
    "expired", "inactive", "strikethrough", "crossed-out", "line-through",
    "unavailable", "invalid",
]
EXPIRED_CLASS_RE = re.compile(
    r"(?:^|[-_])(expired|inactive|strikethrough|crossed[-_]?out|line[-_]?through|unavailable|invalid)(?:$|[-_])",
    re.I,
)
_BLOCK_STOP_TAGS = frozenset({"body", "html", "main", "article"})
_WIDE_CONTAINER_TAGS = frozenset({
    "body", "html", "main", "article", "section", "table", "tbody", "ul", "ol",
})

def _context_expired(tag):
    """Check whether a code tag appears in an 'expired' context via DOM inspection."""
    ctx = ""
    # Check immediate enclosing inline/row container (never full-page/table wrappers)
    for anc in [tag.parent, getattr(tag.parent, "parent", None)]:
        if anc and anc.name not in _WIDE_CONTAINER_TAGS:
            ctx += " " + anc.get_text(" ", strip=True).lower()
    # Also check nearby text BEFORE/AFTER this tag (e.g., "Expired:" label)
    for sib in tag.find_all_previous(string=True, limit=2):
        ctx += " " + sib.strip().lower()
    for sib in tag.find_all_next(string=True, limit=2):
        ctx += " " + sib.strip().lower()

    # Check strikethrough / line-through / expired CSS classes on nearby ancestors
    # (stop before body/html/main/article so site-wide WP classes like 'disabled' don't trigger)
    depth = 0
    for p in tag.parents:
        if p.name in _BLOCK_STOP_TAGS:
            break
        if p.name in ("s", "del", "strike"):
            return True
        style = (p.get("style") or "").lower()
        if "line-through" in style or "text-decoration: line" in style:
            return True
        for cls_tok in (p.get("class") or []):
            if EXPIRED_CLASS_RE.search(cls_tok):
                return True
        # Check data attributes (some sites use data-status="expired")
        for attr_k, attr_val in p.attrs.items():
            if attr_k in ("class", "style"):
                continue
            if isinstance(attr_val, str) and "expired" in attr_val.lower():
                return True
        depth += 1
        if depth >= 5:
            break

    # Check nearest preceding section heading (e.g. <h2>Expired SHiFT Codes</h2>)
    heading = tag.find_previous(["h1", "h2", "h3", "h4"])
    if heading:
        htxt = heading.get_text(" ", strip=True).lower()
        if any(w in htxt for w in EXPIRED_HEADING_WORDS):
            return True

    return any(w in ctx for w in EXPIRED_WORDS)

# ── HTTP helpers ─────────────────────────────────────────────────

def _make_session():
    """Create a requests.Session with default headers for connection reuse."""
    s = requests.Session()
    s.headers.update(HEADERS)
    return s

def _fetch_with_retry(session, url, retries=MAX_RETRIES, timeout=(3.0, 4.5)):
    """GET a URL with short connect/read timeouts and fast 5xx retry."""
    delay = min(RETRY_BACKOFF, 0.5)
    last_err = None
    for attempt in range(1 + retries):
        try:
            r = session.get(url, timeout=timeout)
            r.raise_for_status()
            return r
        except requests.exceptions.HTTPError as e:
            status = e.response.status_code if e.response is not None else 0
            if status >= 500 and attempt < min(retries, 1):
                last_err = e
                time.sleep(delay)
                delay *= 2
                continue
            raise
        except requests.exceptions.Timeout as e:
            # Never burn 20s retrying a timed-out mirror when other sources respond in <1s
            raise e
        except requests.exceptions.ConnectionError as e:
            last_err = e
            break
    if last_err is not None:
        raise last_err
    raise requests.exceptions.RequestException(f"Failed to fetch {url}")

# ── Cache helpers ────────────────────────────────────────────────

def _cache_key(url):
    return hashlib.md5(url.encode()).hexdigest()

def _get_cached(url):
    path = CACHE_DIR / _cache_key(url)
    try:
        age = time.time() - path.stat().st_mtime
        if age < CACHE_TTL:
            return path.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        pass
    return None

def _set_cache(url, text):
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path = CACHE_DIR / _cache_key(url)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass

# ── Redeemed history ─────────────────────────────────────────────

HISTORY_PATH = CACHE_DIR / "redeemed_history.json"

def _load_history():
    """Load redeemed code history. Returns {code: {status, date, platform}}."""
    if HISTORY_PATH.exists():
        try:
            data = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return {}

def _save_history(history):
    """Persist redeemed code history to disk atomically."""
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = HISTORY_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(history, indent=2), encoding="utf-8")
    os.replace(tmp, HISTORY_PATH)

def _record_redeem(history, code, status, platform, save=True):
    """Record a redemption attempt in history, tracked per-platform.
    Some codes can be redeemed on multiple platforms, so we track each separately."""
    if code not in history:
        history[code] = {"platforms": {}}
    history[code]["platforms"][platform] = {
        "status": status,
        "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    if save:
        _save_history(history)

def _is_redeemed(history, code, platform):
    """Check if a code was already successfully redeemed on a specific platform."""
    entry = history.get(code, {})
    plat_entry = entry.get("platforms", {}).get(platform, {})
    return plat_entry.get("status") in ("redeemed", "already_redeemed")

# ── Scraper ───────────────────────────────────────────────────────

def _extract_codes_from_html(html):
    """Parse HTML and return (active_ordered_list, expired_set)."""
    if not html:
        return [], set()
    soup = BeautifulSoup(html, "lxml")
    for junk in soup(["script", "style", "nav", "footer", "header"]):
        junk.decompose()

    active_ordered = []
    active_seen = set()
    expired = set()
    for node in soup.find_all(string=CODE_RE):
        for m in CODE_RE.finditer(str(node)):
            code = m.group(1).upper()
            if _context_expired(node):
                expired.add(code)
            elif code not in active_seen:
                active_seen.add(code)
                active_ordered.append(code)
    # Remove any code also flagged expired on the same page
    if expired:
        active_ordered = [c for c in active_ordered if c not in expired]
    return active_ordered, expired

def _scrape_url_ordered(session, url, use_cache=False):
    """Scrape a single URL and return (active_ordered_list, expired_set, domain, error)."""
    domain = url.split("/")[2]
    try:
        html = None
        if use_cache:
            html = _get_cached(url)
        if html is None:
            r = _fetch_with_retry(session, url)
            html = r.text
            if use_cache:
                _set_cache(url, html)

        active_ordered, expired = _extract_codes_from_html(html)
        return active_ordered, expired, domain, None
    except Exception as e:
        err_type = type(e).__name__
        return [], set(), domain, err_type

def _scrape_url(session, url, use_cache=False):
    """Scrape a single URL and return (active_codes_set, expired_codes_set, domain, error)."""
    active_ordered, expired, domain, err = _scrape_url_ordered(session, url, use_cache=use_cache)
    return set(active_ordered), expired, domain, err

SOURCE_CAP = 40      # Sources returning more codes than this are "historical dumps"
DUMP_ONLY_CAP = 15   # Safety cap when ONLY dump sources return codes (curated = 0)
SCAN_HARD_TIMEOUT = 6.5      # Overall wall-clock cap for a single game scan
SCAN_STRAGGLER_GRACE = 1.8   # Once >=50% of sources responded, cap remaining stragglers

def scrape_game_detailed(key, session, use_cache=False, on_source=None):
    """Scrape all sources for a game and return structured details + stats."""
    cfg = GAMES[key]
    all_active, all_expired = set(), set()
    source_counts = {}      # code -> number of sources that list it as active
    curated_codes = set()   # codes found on sources returning <= SOURCE_CAP codes
    first_seen_rank = {}    # code -> earliest rank on page (preserves newest-first order)
    source_reports = []
    sources_ok = 0
    sources_failed = 0
    had_dump_source = False

    urls = list(cfg["sources"])
    total_sources = len(urls)
    if total_sources == 0:
        return {
            "active": [], "expired_count": 0, "source_counts": {},
            "sources_ok": 0, "sources_failed": 0, "sources_total": 0,
            "sources": [], "dump_filtered_count": 0, "dump_only_capped": False,
        }

    pool = ThreadPoolExecutor(max_workers=max(MAX_WORKERS, min(total_sources, 12)))
    futures = {}
    t_start = time.monotonic()
    deadline = t_start + SCAN_HARD_TIMEOUT
    halfway_mark = max(1, (total_sources + 1) // 2)
    straggler_clamped = False
    completed_futures = set()

    try:
        for url in urls:
            # Give each worker its own shallow session to avoid shared adapter lock contention
            f = pool.submit(_scrape_url_ordered, session, url, use_cache)
            futures[f] = url

        pending = set(futures.keys())
        while pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            done_now, pending = concurrent.futures.wait(
                pending,
                timeout=min(remaining, 0.25),
                return_when=concurrent.futures.FIRST_COMPLETED,
            )
            for f in done_now:
                completed_futures.add(f)
                url = futures[f]
                try:
                    active_ordered, expired, domain, err = f.result()
                except Exception as exc:
                    active_ordered, expired, domain, err = [], set(), url.split("/")[2], type(exc).__name__

                active = set(active_ordered)
                is_dump = (not err) and (len(active) > SOURCE_CAP)
                if err:
                    sources_failed += 1
                    _log(f"    x {domain} ({err})")
                else:
                    sources_ok += 1
                    tag = " ⚠ historical dump, needs confirmation" if is_dump else ""
                    _log(f"    + {domain} ({len(active)} codes{tag})")
                    if is_dump:
                        had_dump_source = True

                report = {
                    "domain": domain,
                    "url": url,
                    "ok": err is None,
                    "active_count": len(active),
                    "expired_count": len(expired),
                    "is_dump": is_dump,
                    "error": err,
                }
                source_reports.append(report)
                if on_source:
                    try:
                        on_source(report, len(source_reports), total_sources)
                    except Exception:
                        pass

                all_active |= active
                all_expired |= expired
                for idx, code in enumerate(active_ordered):
                    source_counts[code] = source_counts.get(code, 0) + 1
                    if code not in first_seen_rank or idx < first_seen_rank[code]:
                        first_seen_rank[code] = idx
                if not err and len(active) <= SOURCE_CAP:
                    curated_codes |= active

            # Once at least half of sources have finished (and at least 1 succeeded),
            # cap lingering stragglers so the last slow site never freezes the UI
            if (not straggler_clamped) and sources_ok >= 1 and len(completed_futures) >= halfway_mark:
                deadline = min(deadline, time.monotonic() + SCAN_STRAGGLER_GRACE)
                straggler_clamped = True

        # Cleanly finalize any timed-out stragglers without blocking shutdown
        for f in pending:
            url = futures[f]
            domain = url.split("/")[2]
            f.cancel()
            sources_failed += 1
            _log(f"    x {domain} (Timed out — skipped)")
            report = {
                "domain": domain,
                "url": url,
                "ok": False,
                "active_count": 0,
                "expired_count": 0,
                "is_dump": False,
                "error": "Timeout",
            }
            source_reports.append(report)
            if on_source:
                try:
                    on_source(report, len(source_reports), total_sources)
                except Exception:
                    pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    all_active -= all_expired

    dump_filtered_count = 0
    dump_only_capped = False

    # Case 1: At least one curated source found codes — drop dump-only codes
    if curated_codes:
        dump_only = all_active - curated_codes
        if dump_only:
            dump_filtered_count = len(dump_only)
            _log(f"    Filtered {dump_filtered_count} codes only found on dump sites")
            all_active &= curated_codes
    # Case 2: Curated sources returned 0 active codes and only dump source(s) responded —
    # apply safety cap so an SEO dump page never floods output with 120+ unverified codes
    elif all_active and had_dump_source:
        multi_dump = {c for c in all_active if source_counts.get(c, 0) >= 2}
        candidate_pool = multi_dump if multi_dump else all_active
        ranked = sorted(
            candidate_pool,
            key=lambda c: (-source_counts.get(c, 0), first_seen_rank.get(c, 9999), c),
        )
        kept = set(ranked[:DUMP_ONLY_CAP])
        suppressed = len(all_active) - len(kept)
        if suppressed > 0:
            dump_filtered_count = suppressed
            dump_only_capped = True
            _log(
                f"    ⚠ Only dump sources responded — capped to top {len(kept)} codes "
                f"({suppressed} unverified dump codes suppressed)"
            )
            all_active = kept

    # Sort by confidence: codes found on more sources first, then page order, then code
    sorted_active = sorted(
        all_active,
        key=lambda c: (-source_counts.get(c, 0), first_seen_rank.get(c, 9999), c),
    )
    sorted_expired = sorted(all_expired)
    return {
        "game": key,
        "name": cfg["name"],
        "active": sorted_active,
        "expired": sorted_expired,
        "expired_count": len(sorted_expired),
        "source_counts": {c: source_counts.get(c, 1) for c in sorted_active},
        "sources_total": len(cfg["sources"]),
        "sources_checked": len(source_reports),
        "sources_ok": sources_ok,
        "sources_failed": sources_failed,
        "dump_filtered_count": dump_filtered_count,
        "dump_only_capped": dump_only_capped,
        "sources": source_reports,
    }

def scrape_game(key, session, use_cache=False):
    res = scrape_game_detailed(key, session, use_cache=use_cache)
    return res["active"], res["expired"], res["source_counts"]

# ── SHiFT Redeem ─────────────────────────────────────────────────

def _extract_csrf(html):
    """Extract CSRF token from a SHiFT page's HTML."""
    m = re.search(r'name="csrf-token"\s+content="([^"]+)"', html)
    if not m:
        m = re.search(r'name="authenticity_token".*?value="([^"]+)"', html)
    return m.group(1) if m else None

def _shift_login(session):
    """Log in to shift.gearboxsoftware.com. Returns True on success."""
    _log("\n  Logging in to SHiFT...")

    # Check for saved cookies first
    cookie_path = Path.home() / ".cache" / "shift-codes" / "session.json"
    if cookie_path.exists():
        try:
            saved = json.loads(cookie_path.read_text())
            for name, value in saved.items():
                session.cookies.set(name, value, domain="shift.gearboxsoftware.com")
            # Verify session is still valid
            r = session.get(f"{SHIFT_BASE}/account", timeout=15, allow_redirects=False)
            if r.status_code == 200 and "sh_signed_in" in r.text:
                _log("  Resumed saved session.")
                return True
            # Session expired, clear and re-login
            session.cookies.clear()
        except Exception:
            pass

    # If env vars are set, use email/password login silently
    if os.environ.get("SHIFT_EMAIL") and os.environ.get("SHIFT_PASSWORD"):
        return _shift_login_credentials(session, cookie_path)

    # Browser-based login (default for interactive use)
    return _shift_login_browser(session, cookie_path)


def _decrypt_chromium_v10_mac(encrypted_value, dk):
    """Decrypt Chromium 'v10' AES-128-CBC cookie on macOS (cryptography or built-in openssl)."""
    if not encrypted_value or encrypted_value[:3] != b"v10":
        return None
    ciphertext = encrypted_value[3:]
    if not ciphertext or (len(ciphertext) % 16) != 0:
        return None

    decrypted = None
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from cryptography.hazmat.backends import default_backend
        iv = b" " * 16
        cipher = Cipher(algorithms.AES(dk), modes.CBC(iv), backend=default_backend())
        decryptor = cipher.decryptor()
        decrypted = decryptor.update(ciphertext) + decryptor.finalize()
    except ImportError:
        # Zero-dependency fallback using macOS / Homebrew openssl CLI
        import shutil as _shutil
        openssl_bin = _shutil.which("openssl") or "/usr/bin/openssl"
        res = subprocess.run(
            [
                openssl_bin, "enc", "-d", "-aes-128-cbc",
                "-K", dk.hex(),
                "-iv", ("20" * 16),
                "-nopad",
            ],
            input=ciphertext,
            capture_output=True,
        )
        if res.returncode != 0 or not res.stdout:
            return None
        decrypted = res.stdout
    except Exception:
        return None

    if not decrypted:
        return None
    pad_len = decrypted[-1]
    if isinstance(pad_len, int) and 1 <= pad_len <= 16:
        if all(b == pad_len for b in decrypted[-pad_len:]):
            decrypted = decrypted[:-pad_len]
    # Chromium 130+ prepends a 32-byte SHA-256 domain hash before the cookie value
    if len(decrypted) > 32:
        trimmed = decrypted[32:]
        try:
            value = trimmed.decode("utf-8")
            value.encode("latin-1")
            if value and all(ord(ch) >= 0x20 for ch in value):
                return value
        except (UnicodeDecodeError, UnicodeEncodeError):
            pass
    try:
        value = decrypted.decode("utf-8")
        value.encode("latin-1")
        if value and all(ord(ch) >= 0x20 for ch in value):
            return value
    except (UnicodeDecodeError, UnicodeEncodeError):
        return None
    return None


def _read_browser_cookies(domain, status_out=None):
    """Try to read cookies for a domain from Chromium browsers or Firefox on macOS."""
    import sqlite3, tempfile, shutil, hashlib as _hlib

    # 1. Chromium-based browsers across Default + Profile * directories
    chromium_browsers = [
        ("Google Chrome", "Chrome", Path.home() / "Library/Application Support/Google/Chrome"),
        ("Microsoft Edge", "Microsoft Edge", Path.home() / "Library/Application Support/Microsoft Edge"),
        ("Brave", "Brave", Path.home() / "Library/Application Support/BraveSoftware/Brave-Browser"),
        ("Arc", "Arc", Path.home() / "Library/Application Support/Arc/User Data"),
        ("Vivaldi", "Vivaldi", Path.home() / "Library/Application Support/Vivaldi"),
    ]
    key_cache = {}
    permission_blocked = []
    keychain_denied = []
    for name, keychain_label, root in chromium_browsers:
        if not root.exists():
            continue
        profile_dbs = []
        default_db = root / "Default" / "Cookies"
        if default_db.exists():
            profile_dbs.append(default_db)
        for p in sorted(root.glob("Profile */Cookies")):
            if p.exists():
                profile_dbs.append(p)
        if not profile_dbs:
            continue

        # Only query macOS Keychain if at least one profile actually has SHiFT cookies
        matching_dbs = []
        for db_path in profile_dbs:
            tmp = None
            try:
                tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
                tmp.close()
                shutil.copy2(str(db_path), tmp.name)
                conn = sqlite3.connect(tmp.name)
                rows = conn.execute(
                    "SELECT name, value, encrypted_value FROM cookies WHERE host_key LIKE ?",
                    (f"%{domain}%",),
                ).fetchall()
                conn.close()
                if rows:
                    matching_dbs.append((db_path.parent.name, rows))
            except PermissionError:
                permission_blocked.append(name)
            except Exception:
                pass
            finally:
                if tmp is not None:
                    try:
                        os.unlink(tmp.name)
                    except Exception:
                        pass
        if not matching_dbs:
            continue

        if keychain_label not in key_cache:
            key_cmd = ["security", "find-generic-password", "-s", f"{keychain_label} Safe Storage", "-w"]
            try:
                result = subprocess.run(key_cmd, capture_output=True, text=True, timeout=20)
            except subprocess.TimeoutExpired:
                result = None
            if result is not None and result.returncode == 0 and result.stdout.strip():
                key_cache[keychain_label] = _hlib.pbkdf2_hmac(
                    "sha1", result.stdout.strip().encode(), b"saltysalt", 1003, dklen=16
                )
            else:
                key_cache[keychain_label] = None
                keychain_denied.append(name)
        dk = key_cache[keychain_label]

        for prof_name, rows in matching_dbs:
            cookies = {}
            for cname, plain_val, encrypted_value in rows:
                if plain_val:
                    cookies[cname] = str(plain_val)
                    continue
                if encrypted_value and dk is not None:
                    dec = _decrypt_chromium_v10_mac(encrypted_value, dk)
                    if dec is not None:
                        cookies[cname] = dec
            if cookies:
                _log(f"  Read {len(cookies)} cookies from {name} ({prof_name}).")
                return cookies

    # 2. Firefox fallback (unencrypted cookies.sqlite)
    ff_root = Path.home() / "Library/Application Support/Firefox/Profiles"
    if ff_root.exists():
        for db_path in sorted(ff_root.glob("*/cookies.sqlite")):
            tmp = None
            try:
                tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".sqlite")
                tmp.close()
                shutil.copy2(str(db_path), tmp.name)
                conn = sqlite3.connect(tmp.name)
                rows = conn.execute(
                    "SELECT name, value FROM moz_cookies WHERE host LIKE ?",
                    (f"%{domain}%",),
                ).fetchall()
                conn.close()
                cookies = {str(n): str(v) for n, v in rows if n and v}
                if cookies:
                    _log(f"  Read {len(cookies)} cookies from Firefox.")
                    return cookies
            except PermissionError:
                permission_blocked.append("Firefox")
            except Exception:
                pass
            finally:
                if tmp is not None:
                    try:
                        os.unlink(tmp.name)
                    except Exception:
                        pass
    if isinstance(status_out, dict):
        if permission_blocked:
            status_out["reason"] = "permission_denied"
            status_out["browsers"] = sorted(set(permission_blocked))
        elif keychain_denied:
            status_out["reason"] = "keychain_denied"
            status_out["browsers"] = sorted(set(keychain_denied))
    return None


def _parse_cookie_input(raw, session):
    """Parse cookies from various formats into the session. Returns count of cookies loaded."""
    count = 0
    # 1. Try JSON (Cookie Editor JSON export)
    try:
        cookie_list = json.loads(raw)
        if isinstance(cookie_list, list):
            for c in cookie_list:
                if isinstance(c, dict) and "name" in c and "value" in c:
                    session.cookies.set(c["name"], str(c["value"]),
                                        domain=c.get("domain", "shift.gearboxsoftware.com"))
                    count += 1
            if count:
                _log(f"  Loaded {count} cookies from JSON export.")
                return count
    except (json.JSONDecodeError, TypeError):
        pass

    # 2. Try Netscape/curl cookie format (tab-separated, from Cookie Editor "Netscape" export)
    if "\t" in raw:
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 7:
                domain, _, path, secure, expires, name, value = parts[:7]
                session.cookies.set(name, value, domain=domain, path=path)
                count += 1
        if count:
            _log(f"  Loaded {count} cookies from Netscape format.")
            return count

    # 3. Fall back to semicolon-separated cookie string
    for pair in raw.replace("\n", "").split(";"):
        pair = pair.strip()
        if "=" in pair:
            name, value = pair.split("=", 1)
            session.cookies.set(name.strip(), value.strip(),
                                domain="shift.gearboxsoftware.com")
            count += 1
    if count:
        _log(f"  Loaded {count} cookies from cookie string.")
    return count


def _shift_login_browser(session, cookie_path):
    """Open browser to SHiFT login page and capture session cookies."""
    _log(f"\n  Opening SHiFT login in your browser...")
    webbrowser.open(f"{SHIFT_BASE}/home")

    _log(f"  Log in to your SHiFT account if not already logged in.")
    _log(f"  Once logged in, come back here and press Enter.\n")

    input("  Press Enter after logging in on the website...")

    # Try to read cookies automatically from the browser
    _log("\n  Reading cookies from browser...")
    cookies = _read_browser_cookies("shift.gearboxsoftware.com")

    if cookies:
        for name, value in cookies.items():
            session.cookies.set(name, value, domain="shift.gearboxsoftware.com")
    else:
        _log("  Could not read cookies automatically.")
        _log("  Use Cookie Editor extension (or similar) to export cookies:\n")
        _log("    1. On the SHiFT website, click the Cookie Editor extension icon")
        _log("    2. Click \"Export\" (copies JSON to clipboard)")
        _log("    3. Paste here and press Enter twice when done\n")
        _log("  (Or paste a semicolon-separated cookie string)\n")

        # Read multiple lines to handle JSON paste
        _log("  Paste cookies below, then press Enter:")
        lines = []
        while True:
            try:
                line = input()
                lines.append(line)
                joined = "\n".join(lines).strip()
                # Stop when we have valid JSON (starts with [ and ends with ])
                if joined.startswith("[") and joined.endswith("]"):
                    try:
                        json.loads(joined)
                        break  # valid JSON, stop reading
                    except json.JSONDecodeError:
                        continue  # incomplete JSON, keep reading
                # For non-JSON input (cookie string), stop on empty line
                elif not joined.startswith("[") and line == "":
                    break
            except EOFError:
                break
        raw = "\n".join(lines).strip()

        if not raw:
            _log("  No cookies provided. Try email/password? (y/n)")
            if input("  ").strip().lower() == "y":
                return _shift_login_credentials(session, cookie_path)
            return False

        parsed = _parse_cookie_input(raw, session)
        if not parsed:
            _log("  Could not parse any cookies from input.")
            return False

    # Verify the session works
    try:
        r = session.get(f"{SHIFT_BASE}/account", timeout=15, allow_redirects=False)
        # If logged in, /account returns 200. If not, it redirects (302) to /home.
        if r.status_code == 302 or r.status_code == 301:
            _log("  Session cookies are invalid or expired.")
            _log("  Try exporting cookies as JSON format in Cookie Editor.")
            session.cookies.clear()
            return False
        if r.status_code != 200:
            _log(f"  SHiFT returned status {r.status_code}.")
            session.cookies.clear()
            return False
        # Double-check: logged-in pages have 'sh_signed_in' in the body class
        if "sh_signed_in" not in r.text:
            _log("  Session cookies are invalid or expired.")
            session.cookies.clear()
            return False
    except Exception as e:
        _log(f"  Could not verify session: {e}")
        return False

    # Save session cookies for reuse
    _save_shift_cookies(session, cookie_path)
    _log("  Logged in successfully!")
    return True


def _shift_login_credentials(session, cookie_path):
    """Log in using email/password (env vars or interactive prompt)."""
    # Fetch login page for CSRF token
    try:
        r = session.get(f"{SHIFT_BASE}/home", timeout=15)
        r.raise_for_status()
    except Exception as e:
        _log(f"  Failed to reach SHiFT: {e}")
        return False

    csrf = _extract_csrf(r.text)
    if not csrf:
        _log("  Could not find CSRF token on login page.")
        return False

    email = os.environ.get("SHIFT_EMAIL") or input("  SHiFT email: ")
    password = os.environ.get("SHIFT_PASSWORD") or getpass.getpass("  SHiFT password: ")

    try:
        r = session.post(
            f"{SHIFT_BASE}/sessions",
            data={
                "authenticity_token": csrf,
                "user[email]": email,
                "user[password]": password,
            },
            headers={"Referer": f"{SHIFT_BASE}/home"},
            timeout=15,
        )
    except Exception as e:
        _log(f"  Login request failed: {e}")
        return False

    # Check if login succeeded
    try:
        r = session.get(f"{SHIFT_BASE}/rewards", timeout=15)
        if "sign in" in r.text.lower() or r.status_code != 200:
            _log("  Login failed — check your email/password.")
            return False
    except Exception as e:
        _log(f"  Could not verify login: {e}")
        return False

    _save_shift_cookies(session, cookie_path)
    _log("  Logged in successfully!")
    return True


def _save_shift_cookies(session, cookie_path):
    """Save SHiFT session cookies to disk for reuse (with restricted 0o600 permissions)."""
    try:
        cookie_path.parent.mkdir(parents=True, exist_ok=True)
        cookies = {c.name: c.value for c in session.cookies if "shift" in (c.domain or "")}
        payload = json.dumps(cookies)
        fd = os.open(str(cookie_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        try:
            cookie_path.chmod(0o600)
        except OSError:
            pass
    except Exception:
        pass

def _parse_redeem_status(response):
    """Parse a SHiFT redemption status response into a status string.
    Returns None if the status is not yet final (still processing)."""
    text = ""
    has_url = False
    try:
        data = response.json()
        text = data.get("text", "")
        has_url = bool(data.get("url"))
    except (json.JSONDecodeError, ValueError, AttributeError):
        text = response.text if hasattr(response, "text") else str(response)

    t = text.lower()

    # "already" must be checked BEFORE "redeemed" since "already redeemed" contains both
    if "already" in t and ("redeemed" in t or "used" in t):
        return "already_redeemed"
    if "expired" in t:
        return "expired"
    if "invalid" in t or "not found" in t or "not a valid" in t:
        return "invalid"
    if "limit" in t and ("reached" in t or "exceed" in t):
        return "already_redeemed"
    if "redeemed" in t or "success" in t:
        return "redeemed"
    if "failed" in t or "unavailable" in t or "not available" in t:
        return "invalid"
    # If JSON has a redirect URL, processing is done
    if has_url:
        return "redeemed"
    # No definitive status — still processing
    return None


def _redeem_code(session, code, platform):
    """
    Redeem a single SHiFT code. Returns a status string:
    'redeemed', 'already_redeemed', 'expired', 'invalid', or 'error:<detail>'
    """
    # Map platform names to SHiFT service identifiers
    platform_service_map = {
        "playstation": "psn",
        "xbox": "xbl",
        "steam": "steam",
        "epic": "epic",
        "nintendo": "nintendo",
    }
    service_id = platform_service_map.get(platform, platform)

    ajax_headers = {
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "text/html, */*; q=0.01",
        "Referer": f"{SHIFT_BASE}/rewards",
    }

    # Phase 1: GET code check — returns HTML with platform-specific forms
    try:
        r = session.get(
            f"{SHIFT_BASE}/entitlement_offer_codes",
            params={"code": code},
            headers=ajax_headers,
            timeout=20,
        )
    except Exception as e:
        return f"error:check ({type(e).__name__})"

    if r.status_code == 429:
        return "error:rate_limited"
    if r.status_code in (401, 403):
        return "error:auth_expired"
    if r.status_code >= 400:
        return "invalid"

    response_lower = r.text.lower()

    # Check for immediate status messages in the response
    if "not a valid" in response_lower or "not found" in response_lower:
        return "invalid"
    if "expired" in response_lower and "form" not in response_lower:
        return "expired"
    if "already" in response_lower and "redeemed" in response_lower and "form" not in response_lower:
        return "already_redeemed"
    if "limit" in response_lower and ("reached" in response_lower or "exceed" in response_lower):
        return "already_redeemed"

    # Phase 2: Find and submit the platform-specific redemption form
    soup = BeautifulSoup(r.text, "lxml")
    forms = soup.find_all("form")
    if not forms:
        if "already" in response_lower or "redeemed" in response_lower:
            return "already_redeemed"
        return "error:no_forms_found"

    # Find the form matching the desired platform/service
    target_form = None
    for form in forms:
        # Check the service hidden input
        svc_input = form.find("input", {"name": "archway_code_redemption[service]"})
        if svc_input and svc_input.get("value", "").lower() == service_id:
            target_form = form
            break
        # Fallback: check button text
        submit_btn = form.find("input", {"type": "submit"})
        if submit_btn:
            btn_val = submit_btn.get("value", "").lower()
            if service_id in btn_val or platform in btn_val:
                target_form = form
                break

    if not target_form:
        # SHiFT may use a single form with platform pre-selected from account settings
        # Fall back to the first form (this is the normal case for most codes)
        target_form = forms[0]

    # Build form data from all inputs in the form
    form_data = {}
    for inp in target_form.find_all("input"):
        name = inp.get("name")
        if name:
            form_data[name] = inp.get("value", "")

    action = target_form.get("action", "/code_redemptions")
    action_url = urljoin(SHIFT_BASE, action)

    # Phase 3: POST the redemption form
    try:
        r = session.post(
            action_url,
            data=form_data,
            headers={
                "X-Requested-With": "XMLHttpRequest",
                "Accept": "text/html, */*; q=0.01",
                "Referer": f"{SHIFT_BASE}/rewards",
            },
            timeout=20,
            allow_redirects=False,
        )
    except Exception as e:
        return f"error:redeem ({type(e).__name__})"

    if r.status_code == 429:
        return "error:rate_limited"

    # Phase 4: Follow redirect to status-polling endpoint
    if r.status_code in (301, 302, 303):
        status_url = r.headers.get("Location", "")
        if not status_url.startswith("http"):
            status_url = f"{SHIFT_BASE}{status_url}"

        # Poll the status endpoint (SHiFT processes async)
        for attempt in range(10):
            time.sleep(2)
            try:
                sr = session.get(status_url, headers=ajax_headers, timeout=10)
                status = _parse_redeem_status(sr)
                if status is not None:
                    return status
                # None = still processing, keep polling
            except Exception:
                pass
        return "error:poll_timeout"

    # Non-redirect response — check text directly
    status = _parse_redeem_status(r)
    return status if status is not None else "error:unknown_response"

def redeem_codes(session, codes, platform):
    """Redeem a list of codes, skipping ones already redeemed on this platform."""
    history = _load_history()

    # Filter out codes already redeemed on this specific platform
    new_codes = [c for c in codes if not _is_redeemed(history, c, platform)]
    skipped = len(codes) - len(new_codes)

    if skipped:
        _log(f"\n  Skipping {skipped} codes already redeemed on {platform}")
    if not new_codes:
        _log(f"  All {len(codes)} codes already redeemed on {platform}. Nothing to do.\n")
        return {"redeemed": 0, "already_redeemed": 0, "expired": 0, "invalid": 0, "error": 0, "skipped": skipped}

    _log(f"\n  Redeeming {len(new_codes)} codes for {platform}...\n")
    results = {"redeemed": 0, "already_redeemed": 0, "expired": 0, "invalid": 0, "error": 0, "skipped": skipped}

    for i, code in enumerate(new_codes, 1):
        status = _redeem_code(session, code, platform)

        if status == "redeemed":
            _log(f"    [{i}/{len(new_codes)}] {code} — Redeemed!")
            results["redeemed"] += 1
        elif status == "already_redeemed":
            _log(f"    [{i}/{len(new_codes)}] {code} — Already redeemed")
            results["already_redeemed"] += 1
        elif status == "expired":
            _log(f"    [{i}/{len(new_codes)}] {code} — Expired")
            results["expired"] += 1
        elif status == "invalid":
            _log(f"    [{i}/{len(new_codes)}] {code} — Invalid code")
            results["invalid"] += 1
        else:
            _log(f"    [{i}/{len(new_codes)}] {code} — {status}")
            results["error"] += 1

        # Record result in history (per-platform, defer save to end)
        _record_redeem(history, code, status, platform, save=False)

        # Rate-limit delay between redemptions
        if status == "error:rate_limited":
            wait = min(30 * (2 ** (results["error"] - 1)), 120)  # exponential: 30, 60, 120s
            _log(f"    Rate limited — waiting {wait}s...")
            time.sleep(wait)
        elif i < len(new_codes):
            time.sleep(2 + random.random() * 2)  # 2-4s jittered delay

    _log(f"\n  Results: {results['redeemed']} redeemed, "
         f"{results['already_redeemed']} already redeemed, "
         f"{results['expired']} expired, "
         f"{results['invalid']} invalid, "
         f"{results['error']} errors"
         + (f", {results['skipped']} skipped (previously redeemed)" if results['skipped'] else ""))
    # Save history once at the end (instead of after every code)
    _save_history(history)
    return results

# ── Session & streaming redeem helpers (GUI / programmatic) ──────

def _cookie_path():
    return CACHE_DIR / "session.json"

def _is_shift_response_signed_in(resp):
    """Return True if a GET /account response indicates an authenticated SHiFT session."""
    if getattr(resp, "status_code", None) != 200:
        return False
    text = getattr(resp, "text", "") or ""
    return (
        "sh_signed_in" in text
        or 'href="/logout"' in text
        or 'action="/logout"' in text
        or 'id="sh_account_details"' in text
    )


def check_shift_session(session=None, verify_remote=True, auto_import_browser=False):
    """Check whether saved SHiFT session cookies exist and (optionally) are still valid.

    When auto_import_browser=True (e.g. user clicked 'Check Session' on macOS) and no
    active saved session is found, automatically tries importing & verifying active
    browser cookies so signing in via the browser works in one click.
    """
    cookie_path = _cookie_path()
    settings = _load_settings()
    s = session or _make_session()

    def _try_browser_fallback(default_resp):
        if auto_import_browser and sys.platform == "darwin":
            imported = try_browser_cookie_login(session=s)
            if imported.get("ok"):
                return {
                    "signed_in": True,
                    "has_saved_cookies": True,
                    "status": "signed_in",
                    "message": imported.get("message") or "Imported and verified SHiFT session from browser.",
                    "platform": settings.get("platform", "steam"),
                }
            # Surface actionable browser message if cookies existed but failed verification
            bmsg = imported.get("message") or ""
            if "expired" in bmsg.lower() or "keychain" in bmsg.lower():
                default_resp = dict(default_resp)
                default_resp["message"] = bmsg
        return default_resp

    if not cookie_path.exists():
        return _try_browser_fallback({
            "signed_in": False,
            "has_saved_cookies": False,
            "status": "not_signed_in",
            "message": "No saved SHiFT session — sign in on SHiFT, then click Check Session or Paste Cookies",
            "platform": settings.get("platform", "steam"),
        })

    try:
        saved = json.loads(cookie_path.read_text(encoding="utf-8"))
        if not isinstance(saved, dict) or not saved:
            return _try_browser_fallback({
                "signed_in": False,
                "has_saved_cookies": False,
                "status": "not_signed_in",
                "message": "Saved session file is empty",
                "platform": settings.get("platform", "steam"),
            })
        for name, value in saved.items():
            s.cookies.set(name, value, domain="shift.gearboxsoftware.com")
    except Exception:
        return _try_browser_fallback({
            "signed_in": False,
            "has_saved_cookies": False,
            "status": "error",
            "message": "Could not read saved session",
            "platform": settings.get("platform", "steam"),
        })

    if not verify_remote:
        return {
            "signed_in": True,
            "has_saved_cookies": True,
            "status": "saved",
            "message": "Saved session cookies found (unverified)",
            "platform": settings.get("platform", "steam"),
        }

    try:
        r = s.get(f"{SHIFT_BASE}/account", timeout=15, allow_redirects=False)
        if _is_shift_response_signed_in(r):
            return {
                "signed_in": True,
                "has_saved_cookies": True,
                "status": "signed_in",
                "message": "SHiFT session is active",
                "platform": settings.get("platform", "steam"),
            }
        s.cookies.clear()
        return _try_browser_fallback({
            "signed_in": False,
            "has_saved_cookies": True,
            "status": "expired",
            "message": "Saved SHiFT session expired — please sign in again",
            "platform": settings.get("platform", "steam"),
        })
    except Exception as e:
        return {
            "signed_in": False,
            "has_saved_cookies": True,
            "status": "error",
            "message": f"Could not reach SHiFT ({type(e).__name__})",
            "platform": settings.get("platform", "steam"),
        }

def import_shift_cookies(raw_text, session=None):
    """Parse pasted cookies, verify against SHiFT, and persist if valid."""
    s = session or _make_session()
    s.cookies.clear()
    count = _parse_cookie_input(raw_text or "", s)
    if not count:
        return {"ok": False, "message": "Could not parse cookies. Export JSON from Cookie Editor or paste a Cookie header string."}
    try:
        r = s.get(f"{SHIFT_BASE}/account", timeout=15, allow_redirects=False)
        if _is_shift_response_signed_in(r):
            _save_shift_cookies(s, _cookie_path())
            settings = _load_settings()
            settings["logged_in"] = True
            _save_settings(settings)
            return {"ok": True, "message": f"Connected SHiFT session ({count} cookies verified)."}
        s.cookies.clear()
        return {"ok": False, "message": "Cookies were parsed but SHiFT rejected the session (expired or not signed in)."}
    except Exception as e:
        return {"ok": False, "message": f"Verification request failed ({type(e).__name__})."}

def _filter_shift_cookies(cookies_payload):
    """Extract only Gearbox SHiFT cookies from a list of cookie dicts or a {name: value} dict."""
    filtered = {}
    specific = set()

    if isinstance(cookies_payload, dict):
        for name, value in cookies_payload.items():
            k = str(name or "").strip()
            v = str(value or "")
            if k and v:
                filtered[k] = v
        return filtered

    if isinstance(cookies_payload, list):
        for item in cookies_payload:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            value = str(item.get("value") or "")
            if not name or not value:
                continue
            raw_dom = item.get("domain")
            dom = str(raw_dom if raw_dom is not None else "shift.gearboxsoftware.com").strip().lower().lstrip(".")
            is_shift_host = (dom == "shift.gearboxsoftware.com" or dom.endswith(".shift.gearboxsoftware.com"))
            is_gearbox_root = (dom == "gearboxsoftware.com")
            if not (is_shift_host or is_gearbox_root):
                continue
            # Prefer exact shift.gearboxsoftware.com cookies over broader .gearboxsoftware.com ones
            if is_shift_host or name not in specific:
                filtered[name] = value
                if is_shift_host:
                    specific.add(name)
        return filtered

    return filtered


def save_shift_session_cookies(cookies_payload, session=None):
    """Verify captured SHiFT.com browser/webview cookies and save them locally (0600) only if signed in."""
    filtered = _filter_shift_cookies(cookies_payload)
    if not filtered:
        return {
            "ok": False,
            "signed_in": False,
            "status": "not_signed_in",
            "message": "No shift.gearboxsoftware.com cookies received.",
        }

    probe = _make_session()
    for name, value in filtered.items():
        probe.cookies.set(name, value, domain="shift.gearboxsoftware.com")

    try:
        r = probe.get(f"{SHIFT_BASE}/account", timeout=15, allow_redirects=False)
        if _is_shift_response_signed_in(r):
            _save_shift_cookies(probe, _cookie_path())
            settings = _load_settings()
            settings["logged_in"] = True
            _save_settings(settings)
            if session is not None:
                session.cookies.clear()
                for c in probe.cookies:
                    if "shift" in (c.domain or ""):
                        session.cookies.set(c.name, c.value, domain="shift.gearboxsoftware.com")
            return {
                "ok": True,
                "signed_in": True,
                "has_saved_cookies": True,
                "status": "signed_in",
                "message": f"Signed in on SHiFT.com ({len(filtered)} cookies verified & saved locally with 0600 permissions).",
                "platform": settings.get("platform", "steam"),
            }
        return {
            "ok": False,
            "signed_in": False,
            "status": "not_signed_in",
            "message": "Not signed in to SHiFT yet (guest or expired session cookie).",
        }
    except Exception as e:
        return {
            "ok": False,
            "signed_in": False,
            "status": "error",
            "message": f"Verification request failed ({type(e).__name__}).",
        }


def try_browser_cookie_login(session=None):
    """Attempt automatic browser cookie import (Chrome/Edge/Brave/Arc/Vivaldi/Firefox on macOS) and verify."""
    s = session or _make_session()
    s.cookies.clear()
    diag = {}
    cookies = _read_browser_cookies("shift.gearboxsoftware.com", status_out=diag)
    if not cookies:
        if diag.get("reason") == "permission_denied":
            bnames = ", ".join(diag.get("browsers") or ["browser"])
            return {
                "ok": False,
                "message": f"macOS blocked reading {bnames} cookies (System Settings -> Privacy & Security -> Full Disk Access). Use 'Sign in on SHiFT.com' or 'Paste Cookies' instead — no system permissions needed.",
            }
        if diag.get("reason") == "keychain_denied":
            bnames = ", ".join(diag.get("browsers") or ["browser"])
            return {
                "ok": False,
                "message": f"macOS Keychain access for {bnames} Safe Storage was cancelled or timed out. Use 'Sign in on SHiFT.com' or 'Paste Cookies' instead.",
            }
        return {"ok": False, "message": "No SHiFT cookies found in Chrome/Edge/Brave/Arc/Firefox. Use 'Sign in on SHiFT.com' or 'Paste Cookies' instead."}
    for name, value in cookies.items():
        s.cookies.set(name, value, domain="shift.gearboxsoftware.com")
    try:
        r = s.get(f"{SHIFT_BASE}/account", timeout=15, allow_redirects=False)
        if _is_shift_response_signed_in(r):
            _save_shift_cookies(s, _cookie_path())
            settings = _load_settings()
            settings["logged_in"] = True
            _save_settings(settings)
            return {"ok": True, "message": "Imported and verified SHiFT session from browser."}
        s.cookies.clear()
        return {"ok": False, "message": "Browser cookies found, but SHiFT session is expired — sign in on the website first."}
    except Exception as e:
        return {"ok": False, "message": f"Verification failed ({type(e).__name__})."}

def logout_shift_session(session=None):
    """Clear local saved SHiFT session cookies."""
    cp = _cookie_path()
    if cp.exists():
        cp.unlink()
    if session is not None:
        session.cookies.clear()
    settings = _load_settings()
    settings["logged_in"] = False
    settings.pop("email", None)
    _save_settings(settings)
    return {"ok": True, "message": "Signed out and cleared local session cookies."}

def redeem_codes_stream(session, codes, platforms, on_event=None, stop_event=None):
    """Redeem codes across one or more platforms, emitting progress events via on_event."""
    history = _load_history()
    valid_platforms = [p for p in platforms if p in PLATFORMS] or ["steam"]
    work_items = []
    skipped = 0
    for plat in valid_platforms:
        for code in codes:
            if _is_redeemed(history, code, plat):
                skipped += 1
            else:
                work_items.append((code, plat))

    summary = {
        "redeemed": 0, "already_redeemed": 0, "expired": 0,
        "invalid": 0, "error": 0, "skipped": skipped, "total": len(work_items),
    }

    def emit(evt):
        if on_event:
            try:
                on_event(evt)
            except Exception:
                pass

    emit({"type": "start", "total": len(work_items), "skipped": skipped, "platforms": valid_platforms})

    if not work_items:
        emit({"type": "done", "summary": summary, "message": "All selected codes are already in your redeemed history."})
        return summary

    rate_limit_hits = 0
    for idx, (code, plat) in enumerate(work_items, 1):
        if stop_event and stop_event.is_set():
            emit({"type": "stopped", "summary": summary})
            break

        emit({"type": "checking", "index": idx, "total": len(work_items), "code": code, "platform": plat})
        status = _redeem_code(session, code, plat)

        if status in ("redeemed", "already_redeemed", "expired", "invalid"):
            summary[status] += 1
        else:
            summary["error"] += 1

        _record_redeem(history, code, status, plat, save=False)
        emit({
            "type": "result", "index": idx, "total": len(work_items),
            "code": code, "platform": plat, "status": status, "summary": dict(summary),
        })

        if status == "error:auth_expired":
            emit({"type": "error", "message": "SHiFT session expired mid-run. Please reconnect your session."})
            break

        if status == "error:rate_limited":
            rate_limit_hits += 1
            wait = min(30 * (2 ** (rate_limit_hits - 1)), 120)
            for rem in range(wait, 0, -1):
                if stop_event and stop_event.is_set():
                    break
                emit({"type": "cooldown", "seconds": rem, "reason": "rate_limited"})
                time.sleep(1)
        elif idx < len(work_items):
            delay = int(round(2 + random.random() * 2))
            for rem in range(delay, 0, -1):
                if stop_event and stop_event.is_set():
                    break
                emit({"type": "cooldown", "seconds": rem, "reason": "pacing"})
                time.sleep(1)

    _save_history(history)
    emit({"type": "done", "summary": summary})
    return summary

# ── Clipboard ────────────────────────────────────────────────────

def _copy_to_clipboard(codes):
    """Copy codes to clipboard. Returns True on success."""
    text = "\n".join(codes)
    try:
        import pyperclip
        pyperclip.copy(text)
        return True
    except ImportError:
        pass
    # Platform fallback
    import platform as _p
    cmd = {"Darwin": "pbcopy", "Windows": "clip"}.get(_p.system())
    if cmd:
        try:
            subprocess.run([cmd], input=text.encode(), check=True)
            return True
        except Exception:
            pass
    return False

# ── Settings persistence ─────────────────────────────────────────

SETTINGS_PATH = CACHE_DIR / "settings.json"

def _load_settings():
    if SETTINGS_PATH.exists():
        try:
            return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass
    return {}

def _save_settings(settings):
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(settings, indent=2), encoding="utf-8")

# ── Interactive menu helpers ─────────────────────────────────────

def _prompt(msg, valid=None, default=None):
    while True:
        suffix = f" [{default}]" if default else ""
        raw = input(f"  {msg}{suffix}: ").strip()
        if not raw and default:
            return default
        if valid is None or raw.lower() in [v.lower() for v in valid]:
            return raw
        print(f"  Invalid choice. Options: {', '.join(valid)}")

def _print_banner():
    print(f"\n{'='*55}")
    print(f"  SHiFT Code Finder — {datetime.now().strftime('%B %d, %Y')}")
    print(f"{'='*55}")

def _print_menu(settings):
    platform = settings.get("platform", "not set")
    logged_in = settings.get("logged_in", False)
    account = settings.get("email", "not linked")
    last_checked = settings.get("last_checked", "never")

    print()
    print(f"  Account:  {account}")
    print(f"  Platform: {platform.title()}")
    print(f"  Status:   {'Logged in' if logged_in else 'Not logged in'}")
    print(f"  Last run: {last_checked}")
    print()
    print("  1) Link SHiFT Account / Select Platform")
    print("  2) Find Codes — All Games")
    print("  3) Find Codes — Choose Game")
    print("  4) Find & Auto-Redeem Codes")
    print("  5) Copy All Active Codes to Clipboard")
    print("  6) View Redemption History")
    print("  7) Reset History")
    print("  8) Clear Cache")
    if logged_in:
        print("  9) Log Out")
    print("  0) Exit")
    print()
    return input("  Choose [0-9]: ").strip()

def _action_link_account(settings, session):
    print()
    print("  -- Platform Selection --")
    print()
    for i, p in enumerate(PLATFORMS, 1):
        marker = " (current)" if p == settings.get("platform") else ""
        print(f"    {i}) {p.title()}{marker}")
    print()
    cur_idx = str(PLATFORMS.index(settings.get("platform", "steam")) + 1)
    choice = _prompt("Select platform (1-5)", [str(i) for i in range(1, len(PLATFORMS) + 1)], default=cur_idx)
    settings["platform"] = PLATFORMS[int(choice) - 1]
    print(f"\n  Platform set to: {settings['platform'].title()}")

    print()
    print("  -- SHiFT Account --")
    print()
    print("  Link your Gearbox SHiFT account to enable auto-redeem.")
    print("  (You can also set SHIFT_EMAIL and SHIFT_PASSWORD env vars)")
    print()
    link = _prompt("Link account now? (y/n)", ["y", "n"], default="y")
    if link.lower() == "y":
        if _shift_login(session):
            settings["logged_in"] = True
            settings["email"] = os.environ.get("SHIFT_EMAIL", settings.get("email", "linked"))
        else:
            settings["logged_in"] = False
    else:
        print("  Skipped. You can link later from the menu.")

    _save_settings(settings)
    print()

def _action_find_codes(session, settings, game_keys=None, use_cache=False, out=None):
    if game_keys is None:
        game_keys = list(GAMES.keys())
    if out is None:
        out = print

    history = _load_history()
    platform = settings.get("platform", "steam")

    all_results = {}
    all_codes = []
    seen_codes = set()

    for key in game_keys:
        name = GAMES[key]["name"]
        out(f"\n  {name}...")
        active, expired, source_counts = scrape_game(key, session, use_cache=use_cache)
        all_results[key] = {"name": name, "active": active, "expired_count": len(expired)}

        for c in active:
            if c not in seen_codes:
                all_codes.append(c)
                seen_codes.add(c)

        if active:
            redeemed_on_platform = [c for c in active if _is_redeemed(history, c, platform)]
            new_count = len(active) - len(redeemed_on_platform)
            suffix = ""
            if redeemed_on_platform:
                suffix = f" ({new_count} new, {len(redeemed_on_platform)} redeemed on {platform})"
            out(f"\n  {len(active)} active codes{suffix}:")
            for c in active:
                markers = []
                if _is_redeemed(history, c, platform):
                    markers.append("redeemed")
                sc = source_counts.get(c, 0)
                if sc >= 3:
                    markers.append(f"✓ {sc} sources")
                elif sc == 1:
                    markers.append("1 source")
                tag = f" [{', '.join(markers)}]" if markers else ""
                out(f"     {c}{tag}")
        else:
            out(f"\n  No active codes found")
        out(f"  ({len(expired)} expired codes filtered out)")

    total_active = sum(len(v["active"]) for v in all_results.values())
    total_new = sum(
        len([c for c in v["active"] if not _is_redeemed(history, c, platform)])
        for v in all_results.values()
    )
    out(f"\n{'='*55}")
    out(f"  TOTAL: {total_active} active codes across {len(game_keys)} games")
    if history and total_new < total_active:
        out(f"  NEW:   {total_new} codes not yet redeemed on {platform}")
    out(f"  Redeem at: https://shift.gearboxsoftware.com/rewards")
    out(f"{'='*55}\n")

    # Save last-checked timestamp
    settings["last_checked"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    _save_settings(settings)

    return all_results, all_codes

def _action_clear_cache():
    """Clear cached page fetches."""
    count = 0
    if CACHE_DIR.exists():
        for f in CACHE_DIR.iterdir():
            if f.is_file() and f.name not in ("redeemed_history.json", "settings.json", "session.json"):
                f.unlink()
                count += 1
    print(f"\n  Cleared {count} cached pages.\n")

def _action_choose_game():
    print()
    print("  -- Select Games --")
    print()
    keys = list(GAMES.keys())
    for i, key in enumerate(keys, 1):
        print(f"    {i}) {GAMES[key]['name']}")
    print(f"    A) All games")
    print()
    raw = _prompt("Enter numbers separated by spaces, or A for all", default="A")
    if raw.upper() == "A":
        return keys
    selected = []
    for part in raw.split():
        try:
            idx = int(part) - 1
            if 0 <= idx < len(keys):
                selected.append(keys[idx])
        except ValueError:
            if part.lower() in GAMES:
                selected.append(part.lower())
    return selected or keys

def _action_view_history():
    history = _load_history()
    if not history:
        print("\n  No redemption history yet.\n")
        return
    print(f"\n  -- Redemption History ({len(history)} codes) --\n")
    for code, data in sorted(history.items()):
        platforms = data.get("platforms", {})
        parts = []
        for plat, info in platforms.items():
            parts.append(f"{plat}: {info['status']} ({info['date']})")
        print(f"  {code}")
        for p in parts:
            print(f"    {p}")
    print()

# ── Main ──────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser(
        description="Find all active SHiFT codes for Borderlands games",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""games:
  bl4          Borderlands 4
  bl3          Borderlands 3
  wonderlands  Tiny Tina's Wonderlands
  bl2          Borderlands 2
  bltps        Borderlands: The Pre-Sequel
  bl1          Borderlands GOTY Enhanced

examples:
  python3 shift_codes.py              Interactive menu
  python3 shift_codes.py --gui        Launch local web GUI
  python3 shift_codes.py --auto       Skip menu, scrape all games
  python3 shift_codes.py bl4 bl3      Skip menu, specific games
  python3 shift_codes.py --redeem     Scrape + auto-redeem
  python3 shift_codes.py --json       JSON output (non-interactive)""")
    ap.add_argument("games", nargs="*", choices=[*GAMES.keys(), []], default=[],
                    help="Games to check (skips menu)")
    ap.add_argument("--gui", action="store_true",
                    help="Launch the local web GUI in your browser")
    ap.add_argument("--port", type=int, default=0,
                    help="Port for --gui server (default: 0 = automatic ephemeral port)")
    ap.add_argument("--no-browser", action="store_true",
                    help="With --gui, start the server without opening a browser tab")
    ap.add_argument("--auto", action="store_true",
                    help="Skip menu, scrape all games immediately")
    ap.add_argument("--copy", action="store_true",
                    help="Copy all active codes to clipboard")
    ap.add_argument("--json", action="store_true",
                    help="Output as JSON (to stdout; progress goes to stderr)")
    ap.add_argument("--cache", action="store_true",
                    help=f"Cache page fetches for {CACHE_TTL // 60} minutes")
    ap.add_argument("--redeem", action="store_true",
                    help="Auto-redeem all found codes on your SHiFT account")
    ap.add_argument("--platform", choices=PLATFORMS, default=None,
                    help="Platform to redeem for (overrides saved setting)")
    ap.add_argument("--reset-history", action="store_true",
                    help="Clear the redeemed code history and start fresh")
    args = ap.parse_args()

    session = _make_session()
    settings = _load_settings()

    # CLI --platform overrides saved setting
    if args.platform:
        settings["platform"] = args.platform
        _save_settings(settings)
    elif "platform" not in settings:
        settings["platform"] = "steam"

    # Handle history reset
    if args.reset_history:
        if HISTORY_PATH.exists():
            HISTORY_PATH.unlink()
            print("  Redeemed history cleared.\n")
        else:
            print("  No history to clear.\n")

    # ── Local web GUI mode ───────────────────────────────────────
    if args.gui:
        try:
            import shift_gui
        except ImportError:
            script_dir = str(Path(__file__).resolve().parent)
            if script_dir not in sys.path:
                sys.path.insert(0, script_dir)
            import shift_gui
        default_game = args.games[0] if args.games else "bl4"
        shift_gui.run_gui(
            port=args.port,
            open_browser=not args.no_browser,
            default_game=default_game,
            use_cache=args.cache,
        )
        return

    # ── Non-interactive mode (any CLI flag or game arg) ──────────
    non_interactive = args.auto or args.games or args.json or args.redeem or args.copy
    if non_interactive:
        game_keys = args.games if args.games else list(GAMES.keys())
        out = _log if args.json else print

        out(f"\n{'='*55}")
        out(f"  SHiFT Code Finder — {datetime.now().strftime('%B %d, %Y')}")
        out(f"{'='*55}\n")

        _results, all_codes = _action_find_codes(
            session, settings, game_keys, args.cache,
            out=_log if args.json else print
        )

        if args.json:
            print(json.dumps(_results, indent=2))

        if args.copy and all_codes:
            if _copy_to_clipboard(all_codes):
                (print if not args.json else _log)(f"  {len(all_codes)} codes copied to clipboard!")
            else:
                (print if not args.json else _log)("  Couldn't copy — install pyperclip or copy manually above.")

        if args.redeem and all_codes:
            if _shift_login(session):
                redeem_codes(session, all_codes, settings.get("platform", "steam"))
            else:
                print("\n  Skipping redeem — login failed.")
                print("  Set SHIFT_EMAIL and SHIFT_PASSWORD env vars, or use the menu.\n")
        return

    # ── Interactive menu mode ────────────────────────────────────
    _print_banner()

    while True:
        choice = _print_menu(settings)

        if choice == "0":
            print("\n  Goodbye!\n")
            break

        elif choice == "1":
            _action_link_account(settings, session)

        elif choice == "2":
            _action_find_codes(session, settings, use_cache=args.cache)
            input("  Press Enter to continue...")

        elif choice == "3":
            game_keys = _action_choose_game()
            if game_keys:
                _action_find_codes(session, settings, game_keys, use_cache=args.cache)
            input("  Press Enter to continue...")

        elif choice == "4":
            if not settings.get("platform"):
                print("\n  Please select a platform first (option 1).\n")
                continue
            game_keys = _action_choose_game()
            _results, all_codes = _action_find_codes(session, settings, game_keys, use_cache=args.cache)
            if all_codes:
                if not settings.get("logged_in"):
                    print("  Need to log in first...")
                    if _shift_login(session):
                        settings["logged_in"] = True
                        _save_settings(settings)
                    else:
                        print("  Login failed. Skipping redeem.\n")
                        input("  Press Enter to continue...")
                        continue
                redeem_codes(session, all_codes, settings["platform"])
            else:
                print("  No codes to redeem.")
            input("\n  Press Enter to continue...")

        elif choice == "5":
            _results, all_codes = _action_find_codes(session, settings, use_cache=args.cache)
            if all_codes:
                if _copy_to_clipboard(all_codes):
                    print(f"  {len(all_codes)} codes copied to clipboard!")
                else:
                    print("  Couldn't copy — install pyperclip or copy manually above.")
            input("  Press Enter to continue...")

        elif choice == "6":
            _action_view_history()
            input("  Press Enter to continue...")

        elif choice == "7":
            if HISTORY_PATH.exists():
                confirm = _prompt("Are you sure? This cannot be undone (y/n)", ["y", "n"], default="n")
                if confirm.lower() == "y":
                    HISTORY_PATH.unlink()
                    print("\n  Redeemed history cleared.\n")
                else:
                    print("\n  Cancelled.\n")
            else:
                print("\n  No history to clear.\n")

        elif choice == "8":
            _action_clear_cache()

        elif choice == "9":
            # Log out — clear saved session
            cookie_path = CACHE_DIR / "session.json"
            if cookie_path.exists():
                cookie_path.unlink()
            session.cookies.clear()
            settings["logged_in"] = False
            settings.pop("email", None)
            _save_settings(settings)
            print("\n  Logged out. Session cookies cleared.\n")

        else:
            print("\n  Invalid choice.\n")


if __name__ == "__main__":
    main()
