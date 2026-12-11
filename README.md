# SHiFT Code Finder

A lightweight Python tool that scrapes **33 curated gaming sources across 6 Borderlands & Wonderlands games** to find active SHiFT codes, strips expired and historical dump codes, and lets you copy or optionally auto-redeem them on your Gearbox SHiFT account.

Includes a **zero-dependency local web GUI** (`--gui` or double-click launcher) alongside the classic CLI and interactive menu.

![SHiFT Code Finder — Borderlands 4 Active Codes](docs/shift-gui-bl4.png)

## Supported Games

| Flag | Game | Configured Sources |
|------|------|--------------------|
| `bl4` | Borderlands 4 | 16 |
| `bl3` | Borderlands 3 | 8 |
| `wonderlands` | Tiny Tina's Wonderlands | 4 |
| `bl2` | Borderlands 2 | 2 |
| `bltps` | Borderlands: The Pre-Sequel | 2 |
| `bl1` | Borderlands GOTY Enhanced | 1 |

## Quick Start (Recommended: Local Web GUI)

No Gearbox login is required to scan, verify, and copy active codes.

### Double-Click Launchers (Easiest — Handles `.venv` Automatically)

- **Windows:** Double-click `Launch_SHiFT_Finder.bat`
- **macOS:** Double-click `Launch_SHiFT_Finder.command` *(first run: right-click → Open if Gatekeeper prompts)*
- **Linux:** Run `./Launch_SHiFT_Finder.command`

Each launcher creates an isolated `.venv`, installs the 3 lightweight scraper packages (`requests`, `beautifulsoup4`, `lxml`), and opens the dark-mode desktop web app at `http://127.0.0.1:<port>` using only Python's standard library.

### Manual Terminal Setup (Windows / macOS / Linux — Python 3.12+ / PEP 668 Safe)

Modern Python 3.12+ environments (Homebrew macOS, Ubuntu/Debian, Fedora) block global `pip install` under PEP 668. Use a local virtual environment:

**macOS / Linux:**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install requests beautifulsoup4 lxml
python3 shift_codes.py --gui
```

**Windows (PowerShell / Command Prompt):**
```powershell
py -3 -m venv .venv
.venv\Scripts\activate
pip install requests beautifulsoup4 lxml
python shift_codes.py --gui
```

Running headless or over SSH? Pass `--no-browser` (and optionally `--port 8765`) so the server prints the local URL without trying to open a browser window:

```bash
python3 shift_codes.py --gui --no-browser
```

## GUI Features

- **Game Selector Tabs:** Switch cleanly between Borderlands 4, BL3, Wonderlands, BL2, Pre-Sequel, and BL1 GOTY.
- **Live Scan Progress & Stats:** Real-time per-source progress with **Active Verified**, **Sources Checked**, and **Expired / Dump Stripped** counters plus source confidence badges (`Verified · 6/11 sources`).
- **One-Click Actions:** Copy individual codes, **Copy All Active**, **Export JSON**, or jump straight to the official [SHiFT Rewards page](https://shift.gearboxsoftware.com/rewards) without signing into the app.
- **Optional Auto-Redeem Drawer:** Collapsed and strictly opt-in by default — shows session status, multi-platform checkboxes (`Steam`, `Epic`, `Xbox`, `PlayStation`, `Switch`), live redemption log, and rate-limit cooldown countdown.

## CLI & Interactive Usage

All original CLI flags and interactive menu options remain 100% supported.

### Interactive Terminal Menu

```bash
python3 shift_codes.py
```

The menu lets you link your SHiFT account, scan all games or chosen games, auto-redeem, copy active codes to clipboard, inspect/reset redemption history, clear the page cache, or log out.

### Non-Interactive CLI Flags

Any flag or game argument skips the menu and runs directly:

```bash
# Launch the local web GUI
python3 shift_codes.py --gui
python3 shift_codes.py bl3 --gui          # Open GUI directly on BL3 tab

# Scrape all games immediately (skip menu)
python3 shift_codes.py --auto

# Specific games
python3 shift_codes.py bl4
python3 shift_codes.py bl4 bl3 wonderlands

# Copy all active codes to clipboard
python3 shift_codes.py --copy

# Output as JSON (clean stdout, progress on stderr)
python3 shift_codes.py --json
python3 shift_codes.py --json > codes.json

# Cache fetched pages for 10 minutes (avoids re-scraping on repeated runs)
python3 shift_codes.py --cache

# Auto-redeem codes on your SHiFT account
python3 shift_codes.py --redeem
python3 shift_codes.py --redeem --platform xbox
python3 shift_codes.py bl4 --redeem --platform playstation

# Clear your redeemed code history
python3 shift_codes.py --reset-history
```

Flags combine freely — for example, `python3 shift_codes.py bl4 --json --copy --cache`.

## Auto-Redeem (Optional)

The GUI Auto-Redeem drawer (collapsed and opt-in by default) or CLI `--redeem` flag submits active codes directly to `shift.gearboxsoftware.com` using your session cookies and CSRF tokens.

![SHiFT Code Finder — Optional Auto-Redeem Drawer](docs/shift-gui-redeem.png)

### Authentication Order

1. **Saved session** — reuses verified cookies from `~/.cache/shift-codes/session.json` (`0600` owner-only permissions).
2. **Environment variables** — set `SHIFT_EMAIL` and `SHIFT_PASSWORD` for headless CLI runs:
   ```bash
   export SHIFT_EMAIL="you@example.com"
   export SHIFT_PASSWORD="yourpassword"
   python3 shift_codes.py --redeem
   ```
3. **Browser cookies (macOS)** — optionally reads SHiFT cookies from Chrome or Edge if `cryptography` is installed.
4. **Cookie import / browser login** — paste a Cookie Editor JSON export, Netscape format, or `Cookie` header string from `shift.gearboxsoftware.com`.

### Supported Platforms

| Flag | Platform |
|------|----------|
| `steam` | Steam (default) |
| `epic` | Epic Games Store |
| `xbox` | Xbox |
| `playstation` | PlayStation |
| `nintendo` | Nintendo Switch |

## How Code Scraping & Filtering Work

1. **Concurrent scraping:** Fetches each game's configured sources in parallel (12-worker thread pool with retries and exponential backoff).
2. **Pattern extraction:** Extracts valid 25-character SHiFT codes (`XXXXX-XXXXX-XXXXX-XXXXX-XXXXX`) in page order.
3. **DOM & heading expiry stripping:** Inspects strikethrough tags (`<s>`, `<del>`, `<strike>`, `line-through`), expired CSS class tokens, data attributes, surrounding row text, and enclosing section headings (such as *"Expired SHiFT Codes"*).
4. **Historical dump protection:** Sources returning more than 40 active codes are treated as historical dumps. When curated sources (`<= 40` codes) respond, dump-only codes are stripped. If *only* dump sources respond (e.g., when curated guides return 0), a safety cap keeps at most the top 15 highest-confidence / top-of-page codes instead of flooding output with 120+ unverified historical codes.
5. **Confidence ranking:** Deduplicates across all sources and sorts multi-source confirmed codes first.

### Configured Sources (33 Total)

- **Tier 1 — Official (1):** `borderlands.2k.com` (BL3)
- **Tier 2 — Community Trackers (11):** MentalMars (all 6 games), Blueberries.gg, TheBasedOtaku, Mobalytics, LockerCodes.io, Kyber's Corner (BL4)
- **Tier 3 — Major Gaming Outlets (13):** GamesRadar (BL4, BL3, Wonderlands), PCGamer (BL4, BL3, Wonderlands), PCGamesN (BL4, BL3), Dexerto (BL4, BL3), Game Rant (BL4), NME (BL4), Destructoid (BL3)
- **Tier 4 — Supplementary Guides (8):** ProGameGuides (BL4, BL3, Wonderlands, BL2, Pre-Sequel), Game8 (BL4), TheGamePost (BL4), GamingDeputy (BL4)

## Redeeming Codes Manually

- **Website:** Go to [shift.gearboxsoftware.com/rewards](https://shift.gearboxsoftware.com/rewards), log in, paste a code, and click **Check**.
- **In-game:** Open the **SHiFT** menu from the main menu or pause screen, switch to **Rewards**, and enter the code.

## Data Storage

Local data is stored only on your machine under `~/.cache/shift-codes/`:

| File | Purpose |
|------|---------|
| `session.json` | Optional saved SHiFT login cookies (`0600` permissions) |
| `settings.json` | Saved platform preference and last-checked timestamp |
| `redeemed_history.json` | Per-code, per-platform redemption log with timestamps |
| `<md5 hash>` | Temporary cached HTML pages when `--cache` is used (10-minute TTL) |

## Requirements

- Python 3.9+
- Internet connection
- Packages: `requests`, `beautifulsoup4`, `lxml` (auto-installed by the double-click launchers; optional `pyperclip` for CLI clipboard and `cryptography` for macOS browser cookie import).
- The `--gui` web app uses **zero extra dependencies** beyond the Python standard library.

## License

Personal use. Not affiliated with Gearbox Software or 2K Games. SHiFT is a trademark of Gearbox Software, LLC.

Free forever — if this saved you from hunting dead codes, you can leave a tip on [Ko-fi](https://ko-fi.com/thepsychdr).
