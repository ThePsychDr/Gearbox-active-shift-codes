#!/usr/bin/env python3
"""Unit tests for SHiFT Code Finder scraper, expiry stripping, dump cap, and --gui HTTP server."""

import json
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import shift_codes as sc
import shift_gui as sg


def _gen_codes(prefix, count):
    """Generate deterministic valid 25-char SHiFT codes (XXXXX-XXXXX-XXXXX-XXXXX-XXXXX)."""
    out = []
    for i in range(count):
        seg = f"{i:05d}"
        out.append(f"{prefix[:5].upper()}-{seg}-AAAAA-BBBBB-CCCCC")
    return out


class TestExpiryExtraction(unittest.TestCase):
    def test_strips_strikethrough_and_expired_heading_and_data_attr(self):
        html = """
        <html>
          <body class="wp-singular comments-disabled">
            <main>
              <h2>Active SHiFT Codes</h2>
              <ul>
                <li><span class="text-sm font-semibold">AAAAA-11111-BBBBB-22222-CCCCC</span> — 3 Golden Keys (can only be redeemed once per account)</li>
                <li><s>DDDDD-11111-EEEEE-22222-FFFFF</s> — Strikethrough expired</li>
                <li><span style="text-decoration: line-through">GGGGG-11111-HHHHH-22222-JJJJJ</span></li>
                <li data-status="expired"><code>KKKKK-11111-LLLLL-22222-MMMMM</code></li>
                <li class="code-expired"><span>NNNNN-11111-PPPPP-22222-QQQQQ</span></li>
              </ul>
              <h2>Expired SHiFT Codes</h2>
              <table>
                <tr><td><code>RRRRR-11111-SSSSS-22222-TTTTT</code></td></tr>
                <tr><td><code>UUUUU-11111-VVVVV-22222-WWWWW</code></td></tr>
              </table>
            </main>
          </body>
        </html>
        """
        active, expired = sc._extract_codes_from_html(html)
        self.assertEqual(active, ["AAAAA-11111-BBBBB-22222-CCCCC"])
        self.assertEqual(len(expired), 6)
        self.assertIn("DDDDD-11111-EEEEE-22222-FFFFF", expired)
        self.assertIn("RRRRR-11111-SSSSS-22222-TTTTT", expired)
        self.assertIn("UUUUU-11111-VVVVV-22222-WWWWW", expired)

    def test_tailwind_font_semibold_and_body_disabled_not_marked_expired(self):
        html = """
        <html class="dark">
          <body class="wp-singular single-post comments-disabled old-theme">
            <div class="card">
              <span class="text-sm sm:text-lg font-semibold font-bold">3HX3J-RJWSJ-CFBBC-3BJ3B-RWZ36</span>
              <span class="text-muted">Golden Key reward</span>
            </div>
          </body>
        </html>
        """
        active, expired = sc._extract_codes_from_html(html)
        self.assertEqual(active, ["3HX3J-RJWSJ-CFBBC-3BJ3B-RWZ36"])
        self.assertEqual(expired, set())


class TestDumpFilteringAndSafetyCap(unittest.TestCase):
    def test_curated_sources_strip_dump_only_codes(self):
        dump_codes = _gen_codes("DUMPA", 146)
        curated_codes = dump_codes[:3] + ["CURAT-00001-AAAAA-BBBBB-CCCCC"]

        def fake_scrape(_session, url, use_cache=False):
            if "pcgamer" in url:
                return dump_codes, set(), "www.pcgamer.com", None
            if "mentalmars" in url:
                return curated_codes, set(), "mentalmars.com", None
            return [], set(), url.split("/")[2], "HTTPError"

        with mock.patch.object(sc, "_scrape_url_ordered", side_effect=fake_scrape):
            res = sc.scrape_game_detailed("wonderlands", sc._make_session())

        self.assertFalse(res["dump_only_capped"])
        self.assertEqual(set(res["active"]), set(curated_codes))
        self.assertEqual(res["dump_filtered_count"], 143)
        # Multi-source codes appear before single-source curated code
        self.assertEqual(res["source_counts"][dump_codes[0]], 2)
        self.assertEqual(res["source_counts"]["CURAT-00001-AAAAA-BBBBB-CCCCC"], 1)

    def test_wonderlands_dump_only_safety_cap_when_curated_returns_zero(self):
        dump_codes = _gen_codes("WLAND", 146)

        def fake_scrape(_session, url, use_cache=False):
            if "pcgamer" in url:
                return dump_codes, set(), "www.pcgamer.com", None
            if "mentalmars" in url:
                return [], set(), "mentalmars.com", None
            return [], set(), url.split("/")[2], "HTTPError"

        with mock.patch.object(sc, "_scrape_url_ordered", side_effect=fake_scrape):
            res = sc.scrape_game_detailed("wonderlands", sc._make_session())

        self.assertTrue(res["dump_only_capped"])
        self.assertEqual(len(res["active"]), sc.DUMP_ONLY_CAP)
        self.assertEqual(res["dump_filtered_count"], 146 - sc.DUMP_ONLY_CAP)
        # Top-of-page ordering preserved (newest first)
        self.assertEqual(res["active"], dump_codes[:sc.DUMP_ONLY_CAP])

    def test_readme_source_counts_match_games_dict(self):
        total = sum(len(cfg["sources"]) for cfg in sc.GAMES.values())
        self.assertEqual(total, 33)
        self.assertEqual(len(sc.GAMES["bl4"]["sources"]), 16)
        self.assertEqual(len(sc.GAMES["bl3"]["sources"]), 8)
        self.assertEqual(len(sc.GAMES["wonderlands"]["sources"]), 4)
        self.assertEqual(len(sc.GAMES["bl2"]["sources"]), 2)
        self.assertEqual(len(sc.GAMES["bltps"]["sources"]), 2)
        self.assertEqual(len(sc.GAMES["bl1"]["sources"]), 1)


class TestGuiHttpServer(unittest.TestCase):
    def setUp(self):
        self.server, self.state = sg.create_server(port=0, default_game="bl4")
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def _get(self, path):
        with urlopen(f"{self.base}{path}", timeout=5) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read().decode("utf-8")

    def _post(self, path, payload, token=None):
        data = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["X-Shift-Token"] = token
        req = Request(f"{self.base}{path}", data=data, headers=headers, method="POST")
        try:
            with urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_index_html_and_health_and_meta(self):
        status, ctype, body = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)
        self.assertIn('<meta name="color-scheme" content="dark">', body)
        self.assertIn("Open SHiFT Redeem Page", body)
        self.assertIn("https://github.com/ThePsychDr/Gearbox-active-shift-codes", body)
        self.assertIn("https://ko-fi.com/thepsychdr", body)
        for key in sc.GAMES:
            self.assertIn(f'data-game="{key}"', body)

        status, _, health_raw = self._get("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(health_raw), {"ok": True})

        status, _, meta_raw = self._get("/api/meta")
        self.assertEqual(status, 200)
        meta = json.loads(meta_raw)
        self.assertEqual(len(meta["games"]), 6)
        self.assertEqual(sum(g["sources_total"] for g in meta["games"]), 33)
        self.assertEqual(len(meta["platforms"]), 5)

    def test_post_requires_csrf_token(self):
        code, body = self._post("/api/scan", {"game": "bl4"}, token=None)
        self.assertEqual(code, 403)
        self.assertIn("CSRF", body["error"])

    def test_post_rejects_non_object_json_and_foreign_origin(self):
        # Non-object JSON body must return 400 cleanly (never 500 AttributeError)
        code, body = self._post("/api/scan", ["not", "an", "object"], token=self.state.csrf_token)
        self.assertEqual(code, 400)
        self.assertIn("Invalid JSON", body["error"])

        # Foreign Origin header must be rejected with 403 even with a valid CSRF token
        data = json.dumps({"game": "bl4"}).encode("utf-8")
        req = Request(
            f"{self.base}/api/scan",
            data=data,
            headers={
                "Content-Type": "application/json",
                "X-Shift-Token": self.state.csrf_token,
                "Origin": "https://evil.example",
            },
            method="POST",
        )
        with self.assertRaises(HTTPError) as ctx:
            urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 403)

    def test_security_headers_and_empty_html_extraction(self):
        with urlopen(f"{self.base}/", timeout=5) as r:
            self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
            self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(r.headers.get("Referrer-Policy"), "no-referrer")
        self.assertEqual(sc._extract_codes_from_html(""), ([], set()))
        self.assertEqual(sc._extract_codes_from_html(None), ([], set()))

    def test_load_history_handles_corrupt_non_dict_json(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "redeemed_history.json"
            p.write_text('["not", "a", "dict"]', encoding="utf-8")
            with mock.patch.object(sc, "HISTORY_PATH", p):
                self.assertEqual(sc._load_history(), {})

    def test_scan_endpoint_streams_and_completes(self):
        sample = ["3HX3J-RJWSJ-CFBBC-3BJ3B-RWZ36", "39FJB-CT5S3-5FTTW-BBB3J-F3HKZ"]

        def fake_scrape(_session, url, use_cache=False):
            return sample, {"EXPRD-00000-00000-00000-00000"}, url.split("/")[2], None

        with mock.patch.object(sc, "_scrape_url_ordered", side_effect=fake_scrape):
            code, start = self._post("/api/scan", {"game": "bl1"}, token=self.state.csrf_token)
            self.assertEqual(code, 200)
            job_id = start["job_id"]

            job = None
            for _ in range(40):
                st, _, raw = self._get(f"/api/scan/status?job_id={job_id}")
                self.assertEqual(st, 200)
                job = json.loads(raw)
                if job["status"] == "done":
                    break
                time.sleep(0.05)

            self.assertIsNotNone(job)
            self.assertEqual(job["status"], "done")
            self.assertEqual(job["results"]["bl1"]["active"], sample)
            self.assertEqual(job["results"]["bl1"]["expired_count"], 1)
            self.assertEqual(job["results"]["bl1"]["sources_ok"], 1)

    def test_redeem_endpoint_validation_and_stream(self):
        # Empty codes rejected
        code, err = self._post("/api/redeem", {"codes": [], "platforms": ["steam"]}, token=self.state.csrf_token)
        self.assertEqual(code, 400)
        self.assertIn("No valid SHiFT codes", err["error"])

        # Valid mocked signed-in redemption
        with (
            mock.patch.object(sc, "check_shift_session", return_value={"signed_in": True, "status": "signed_in"}),
            mock.patch.object(sc, "_redeem_code", return_value="redeemed"),
            mock.patch.object(sc, "_load_history", return_value={}),
            mock.patch.object(sc, "_save_history", return_value=None),
            mock.patch.object(sc.time, "sleep", return_value=None),
        ):
            code, start = self._post(
                "/api/redeem",
                {"codes": ["3HX3J-RJWSJ-CFBBC-3BJ3B-RWZ36"], "platforms": ["steam", "playstation"]},
                token=self.state.csrf_token,
            )
            self.assertEqual(code, 200)
            job_id = start["job_id"]

            job = None
            for _ in range(40):
                st, _, raw = self._get(f"/api/redeem/status?job_id={job_id}")
                self.assertEqual(st, 200)
                job = json.loads(raw)
                if job["status"] == "done":
                    break
                time.sleep(0.05)

            self.assertEqual(job["status"], "done")
            self.assertEqual(job["summary"]["redeemed"], 2)

    def test_cli_help_backwards_compatibility(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "shift_codes.py"), "--help"],
            capture_output=True,
            text=True,
            check=True,
        )
        for flag in ("--gui", "--auto", "--copy", "--json", "--cache", "--redeem", "--platform", "--reset-history"):
            self.assertIn(flag, proc.stdout)

    def test_decrypt_chromium_v10_mac_openssl_fallback(self):
        import hashlib, shutil
        openssl_bin = shutil.which("openssl") or "/usr/bin/openssl"
        dk = hashlib.pbkdf2_hmac("sha1", b"test-keychain-pass", b"saltysalt", 1003, dklen=16)
        # Chromium 130+ format: 32-byte domain hash + cookie value, PKCS7-padded
        plain = (b"\xab" * 32) + b"shift_sess_abc123"
        pad = 16 - (len(plain) % 16)
        padded = plain + bytes([pad] * pad)
        enc = subprocess.run(
            [openssl_bin, "enc", "-e", "-aes-128-cbc", "-K", dk.hex(), "-iv", ("20" * 16), "-nopad"],
            input=padded,
            capture_output=True,
            check=True,
        ).stdout
        self.assertEqual(sc._decrypt_chromium_v10_mac(b"v10" + enc, dk), "shift_sess_abc123")

    def test_check_session_auto_imports_browser_cookies_when_requested(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            missing_cookie = Path(td) / "session.json"
            with (
                mock.patch.object(sc, "_cookie_path", return_value=missing_cookie),
                mock.patch.object(sc, "_load_settings", return_value={"platform": "steam"}),
                mock.patch.object(sc.sys, "platform", "darwin"),
                mock.patch.object(
                    sc,
                    "try_browser_cookie_login",
                    return_value={"ok": True, "message": "Imported and verified SHiFT session from browser."},
                ) as mock_imp,
            ):
                # Silent startup check (auto_import_browser=False) does not touch browser cookies
                res_silent = sc.check_shift_session(verify_remote=True, auto_import_browser=False)
                self.assertFalse(res_silent["signed_in"])
                mock_imp.assert_not_called()

                # Explicit Check Session click (auto_import_browser=True) auto-imports from browser
                res_click = sc.check_shift_session(verify_remote=True, auto_import_browser=True)
                self.assertTrue(res_click["signed_in"])
                self.assertEqual(res_click["status"], "signed_in")
                mock_imp.assert_called_once()

    def test_is_shift_response_signed_in_markers(self):
        class FakeResp:
            def __init__(self, status_code, text):
                self.status_code = status_code
                self.text = text

        self.assertTrue(sc._is_shift_response_signed_in(FakeResp(200, '<div class="sh_signed_in"></div>')))
        self.assertTrue(sc._is_shift_response_signed_in(FakeResp(200, '<a href="/logout">Sign Out</a>')))
        self.assertFalse(sc._is_shift_response_signed_in(FakeResp(302, "sh_signed_in")))
        self.assertFalse(sc._is_shift_response_signed_in(FakeResp(200, '<form action="/sessions"></form>')))

    def test_scrape_game_cuts_off_slow_straggler_source(self):
        fake_games = {
            "bl4": {
                "name": "Borderlands 4",
                "sources": [
                    "https://fast1.example/bl4",
                    "https://fast2.example/bl4",
                    "https://hung.example/bl4",
                ],
            }
        }

        def fake_scrape(session, url, use_cache=False):
            if "hung.example" in url:
                time.sleep(5.0)
                return [], set(), "hung.example", "Timeout"
            return ["3HX3J-RJWSJ-CFBBC-3BJ3B-RWZ36"], set(), url.split("/")[2], None

        t0 = time.monotonic()
        with (
            mock.patch.dict(sc.GAMES, fake_games, clear=False),
            mock.patch.object(sc, "_scrape_url_ordered", side_effect=fake_scrape),
            mock.patch.object(sc, "SCAN_STRAGGLER_GRACE", 0.25),
            mock.patch.object(sc, "SCAN_HARD_TIMEOUT", 1.0),
        ):
            res = sc.scrape_game_detailed("bl4", sc._make_session(), use_cache=False)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.2)
        self.assertEqual(res["sources_ok"], 2)
        self.assertEqual(res["sources_failed"], 1)
        self.assertIn("3HX3J-RJWSJ-CFBBC-3BJ3B-RWZ36", res["active"])

    def test_official_shift_web_login_ui_and_no_password_form(self):
        status, _, body = self._get("/")
        self.assertEqual(status, 200)
        self.assertNotIn('type="password"', body)
        self.assertIn("btn-shift-login", body)
        self.assertIn("window.webkit.messageHandlers.shiftLogin", body)
        self.assertIn("__shiftNativeLoginStatus", body)

        code, data = self._post(
            "/api/unknown-endpoint",
            {},
            token=self.state.csrf_token,
        )
        self.assertEqual(code, 404)
        self.assertIn("Not found", data["error"])

    def test_save_shift_session_rejects_guest_cookies_and_non_shift_domains(self):
        import tempfile

        class FakeResp:
            def __init__(self, status_code, text):
                self.status_code = status_code
                self.text = text

        with tempfile.TemporaryDirectory() as td:
            cookie_file = Path(td) / "session.json"
            settings_file = Path(td) / "settings.json"

            # 1. Requires CSRF token
            code, data = self._post(
                "/api/shift/save-session",
                {"cookies": [{"name": "_session_id", "value": "guest123", "domain": "shift.gearboxsoftware.com"}]},
                token=None,
            )
            self.assertEqual(code, 403)

            # 2. Rejects third-party OAuth cookies (e.g. Sony PSN) without any SHiFT cookies
            with mock.patch.object(sc, "_cookie_path", return_value=cookie_file):
                code, data = self._post(
                    "/api/shift/save-session",
                    {
                        "cookies": [
                            {"name": "npsso", "value": "secret-sony-token", "domain": ".ca.account.sony.com"},
                            {"name": "steamLoginSecure", "value": "secret-steam", "domain": "steamcommunity.com"},
                        ]
                    },
                    token=self.state.csrf_token,
                )
                self.assertEqual(code, 401)
                self.assertFalse(data["ok"])
                self.assertFalse(data["signed_in"])
                self.assertFalse(cookie_file.exists())

            # 3. Rejects anonymous guest _session_id cookie when /account redirects (302)
            fake_session = sc._make_session()
            with (
                mock.patch.object(sc, "_cookie_path", return_value=cookie_file),
                mock.patch.object(sc, "_make_session", return_value=fake_session),
                mock.patch.object(fake_session, "get", return_value=FakeResp(302, "Redirecting to /home")),
            ):
                code, data = self._post(
                    "/api/shift/save-session",
                    {
                        "cookies": [
                            {"name": "_session_id", "value": "anon_guest_cookie", "domain": "shift.gearboxsoftware.com"}
                        ]
                    },
                    token=self.state.csrf_token,
                )
                self.assertEqual(code, 401)
                self.assertFalse(data["ok"])
                self.assertFalse(data["signed_in"])
                self.assertFalse(cookie_file.exists())

            # 4. Accepts verified signed-in cookies, strips non-SHiFT domains, saves with 0600 perms
            verified_session = sc._make_session()
            with (
                mock.patch.object(sc, "_cookie_path", return_value=cookie_file),
                mock.patch.object(sc, "SETTINGS_PATH", settings_file),
                mock.patch.object(sc, "_make_session", return_value=verified_session),
                mock.patch.object(
                    verified_session,
                    "get",
                    return_value=FakeResp(200, '<body class="sh_signed_in"><a href="/logout">Sign Out</a></body>'),
                ),
            ):
                code, data = self._post(
                    "/api/shift/save-session",
                    {
                        "cookies": [
                            {"name": "npsso", "value": "do-not-save", "domain": ".ca.account.sony.com"},
                            {"name": "_session_id", "value": "real_auth_sess", "domain": "shift.gearboxsoftware.com"},
                            {"name": "si", "value": "real_si_token", "domain": ".shift.gearboxsoftware.com"},
                        ]
                    },
                    token=self.state.csrf_token,
                )
                self.assertEqual(code, 200)
                self.assertTrue(data["ok"])
                self.assertTrue(data["signed_in"])
                self.assertTrue(cookie_file.exists())
                self.assertEqual(cookie_file.stat().st_mode & 0o777, 0o600)
                saved = json.loads(cookie_file.read_text(encoding="utf-8"))
                self.assertEqual(saved, {"_session_id": "real_auth_sess", "si": "real_si_token"})
                self.assertNotIn("npsso", saved)

    def test_tcc_permission_error_points_to_official_shift_signin(self):
        def fake_read(domain, status_out=None):
            if isinstance(status_out, dict):
                status_out["reason"] = "permission_denied"
                status_out["browsers"] = ["Google Chrome"]
            return None

        with mock.patch.object(sc, "_read_browser_cookies", side_effect=fake_read):
            res = sc.try_browser_cookie_login()
            self.assertFalse(res["ok"])
            self.assertIn("macOS blocked reading Google Chrome cookies", res["message"])
            self.assertIn("Full Disk Access", res["message"])
            self.assertIn("Sign in on SHiFT.com", res["message"])


if __name__ == "__main__":
    unittest.main()
