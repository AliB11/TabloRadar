"""آزمون سنگر CDN سرور — همان مسیری که نسخهٔ مستقر (Vercel) را از «هیچ منبعی» نجات می‌دهد.

محیط میزبانی خارج ایران به old.tsetmc.com دسترسی ندارد؛ provider مربوط به CDN باید
با اسکن بذری واقعی (نقشهٔ رسمی نماد↔شناسه + CDN) پاکت live-cdn بسازد و در نبودِ آن،
زنجیره صادقانه شکست بخورد.
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server  # noqa: E402
from tsepy import tsetmc_live as tl  # noqa: E402


BAR = {"d": 20261213.0, "o": 5800.0, "h": 5980.0, "l": 5790.0, "c": 5970.0,
       "v": 2727265981.0, "val": 16279613713640.0, "tno": 30935.0,
       "last": 5980.0, "py": 5810.0}


class ServerCdnProviderTests(unittest.TestCase):
    """هر آزمون از حالت تمیز شروع می‌شود؛ کش/شمارندهٔ تجمعی بین آزمون‌ها نشت نکند."""

    def setUp(self):
        for key in ("market:cdn-seed", "market:cdn-seed:acc", "market:tsetmc",
                    "market:tsetmc-cdn", "sources"):
            server._cache.pop(key, None)
        server._MARKET_FAIL["err"] = ""

    def test_cdn_provider_returns_live_cdn_envelope(self):
        rows = [tl.seed_row_to_instrument(
            {"i": str(1000 + i), "s": f"نماد{i}", "n": f"شرکت {i}", "m": "بورس", "b": "بازار اول"}, BAR)
            for i in range(40)]
        fake = {"rows": rows, "ok": len(rows), "failed": 0,
                "lastSession": "20261213", "as_of": "2026/12/13"}
        server._cache.pop("market:cdn-seed", None)
        with mock.patch.object(tl, "cdn_seed_scan", return_value=fake):
            env = server.source_cdn_seed()
        self.assertEqual(env["kind"], "live-cdn")
        self.assertEqual(len(env["instruments"]), 40)
        self.assertEqual(env["as_of"], "2026/12/13")
        self.assertTrue(all(r["synthetic"] is False for r in env["instruments"]))
        self.assertIn("CDN", env["source"])

    def test_cdn_provider_rejects_thin_scan(self):
        fake = {"rows": [{"l18": "x"}], "ok": 1, "failed": 300, "scanned": 8,
                "lastSession": "", "as_of": "", "overBudget": True}
        server._cache.pop("market:cdn-seed", None)
        with mock.patch.object(tl, "cdn_seed_scan", return_value=fake):
            with self.assertRaises(RuntimeError):
                server.source_cdn_seed()

    def test_provider_order_keeps_cdn_before_html_scrapers(self):
        names = [name for name, _ in server.PROVIDERS]
        self.assertLess(names.index("tsetmc-cdn"), names.index("bourse-trader"))
        self.assertLess(names.index("tsetmc-cdn"), names.index("snapshot"))

    def test_market_envelope_accepts_cdn_when_other_sources_fail(self):
        def boom():
            raise RuntimeError("Iran-only host unreachable")

        rows = [tl.seed_row_to_instrument(
            {"i": str(2000 + i), "s": f"س{i}", "m": "فرابورس", "b": "بازار اول"}, BAR) for i in range(35)]
        fake_cdn = {"kind": "live-cdn", "source": "CDN رسمی TSETMC (اسکن بذری سرور: 35 نماد)",
                    "as_of": "2026/12/13", "instruments": rows, "indices": {},
                    "market_state": {}, "quality": {"instruments": 35}}
        providers = (("brsapi", boom), ("tsetmc", boom), ("tsetmc-cdn", lambda: fake_cdn),
                     ("snapshot", boom))
        with mock.patch.object(server, "PROVIDERS", providers):
            server._MARKET_FAIL["err"] = ""
            env, log = server.market_envelope()
        self.assertEqual(env["kind"], "live-cdn")
        self.assertIn("tsetmc-cdn:ok", log)

    def test_dead_iran_host_does_not_delay_cdn(self):
        """میزبان خارج ایران: old.tsetmc بی‌پاسخ (شبیه تایم‌اوت ۱۵ثانیه‌ای) اما CDN فوری.

        پیش از این اصلاح، زنجیره *سری* بود و پاسخ با تأخیر تایم‌اوت منبع قبلی می‌رسید؛
        مرورگر فقط ۹ ثانیه صبر می‌کند، پس CDN دیر می‌رسید و جدول خالی می‌ماند.
        """
        import time as _t

        def hangs():
            _t.sleep(3.0)              # جای تایم‌اوت واقعی
            raise RuntimeError("TLS closed")

        rows = [tl.seed_row_to_instrument(
            {"i": str(3000 + i), "s": f"c{i}", "m": "بورس", "b": "بازار اول"}, BAR) for i in range(35)]
        cdn_env = {"kind": "live-cdn", "source": "CDN", "as_of": "2026/12/13",
                   "instruments": rows, "indices": {}, "market_state": {},
                   "quality": {"instruments": 35}}
        providers = (("tsetmc", hangs), ("tsetmc-cdn", lambda: cdn_env))
        server._MARKET_FAIL["err"] = ""
        for k in ("market:tsetmc", "market:tsetmc-cdn"):
            server._cache.pop(k, None)
        t0 = _t.time()
        with mock.patch.object(server, "PROVIDERS", providers):
            env, log = server.market_envelope()
        dt = _t.time() - t0
        self.assertEqual(env["kind"], "live-cdn")
        self.assertLess(dt, 1.5, f"پاسخ {dt:.2f}s به تأخیر منبع مرده گره خورد")
        self.assertIn("tsetmc-cdn:ok", log)

    def test_market_returns_cdn_without_waiting_for_unreachable_tsetmc(self):
        """روی Vercel، tsetmc ۳۰+ثانیه معطل می‌ماند؛ /api/market باید بی‌او برگردد."""
        import time as _t
        from tsepy import tsetmc_live as tl2

        rows = [tl2.seed_row_to_instrument(
            {"i": str(4000 + i), "s": f"d{i}", "m": "بورس", "b": "بازار اول"}, BAR) for i in range(40)]
        fake = {"rows": rows, "ok": 40, "failed": 0, "scanned": 40, "attempted": 41,
                "errors": "", "elapsedMs": 900, "aggressive": True,
                "lastSession": "20261213", "as_of": "2026/12/13", "overBudget": False}

        def slow_tsetmc():
            _t.sleep(3.0)
            raise RuntimeError("TLS closed")

        server._cache.pop("market:tsetmc-cdn", None)
        server._cache.pop("market:tsetmc", None)
        server._MARKET_FAIL["err"] = ""
        with mock.patch.object(server, "PROVIDERS", (("tsetmc", slow_tsetmc),
                                                    ("tsetmc-cdn", server.source_cdn_seed))), \
             mock.patch.object(tl2, "cdn_seed_scan", return_value=fake):
            t0 = _t.time()
            env, log = server.market_envelope()
            dt = _t.time() - t0
        self.assertEqual(env["kind"], "live-cdn")
        self.assertGreaterEqual(len(env["instruments"]), 40)
        self.assertLess(dt, 2.0, f"پاسخ {dt:.2f}s معطل tsetmc شد")
        self.assertTrue(any("tsetmc-cdn:ok" in x for x in log))

    def test_cumulative_coverage_grows_across_scans(self):
        """هر اسکن فقط ~۳۰ نماد می‌گیرد؛ پوشش باید در اسکن‌های بعدی رشد کند، نه تکرار.

        بدون این، بازار برای همیشه روی همان ۳۰ نماد ابتدای فهرست می‌ماند.
        """
        import json as _json
        import time as _t
        seed = _json.loads((Path(server.__file__).parent / "data" / "seed-symbols.json")
                           .read_text(encoding="utf-8"))["symbols"]
        calls = {"n": 0}

        def scan_window(**_kw):
            calls["n"] += 1
            start = (calls["n"] - 1) * 15
            rows = [tl.seed_row_to_instrument(s, BAR) for s in seed[start:start + 15]]
            return {"rows": rows, "ok": len(rows), "failed": 0, "scanned": 15, "attempted": 15,
                    "errors": "", "elapsedMs": 900, "aggressive": False,
                    "lastSession": "20261213", "as_of": "2026/12/13", "overBudget": True}

        server._cache.clear()
        server._cache.pop("market:cdn-seed:acc", None)
        with mock.patch.object(tl, "cdn_seed_scan", side_effect=scan_window):
            first = server.source_cdn_seed()
            server._cache.pop("market:cdn-seed", None)
            _t.sleep(0.05)
            second = server.source_cdn_seed()
        self.assertEqual(len(first["instruments"]), 15)
        self.assertGreater(len(second["instruments"]), len(first["instruments"]),
                           "پوشش تجمعی رشد نکرد")
        codes = [r["insCode"] for r in second["instruments"]]
        self.assertEqual(len(codes), len(set(codes)), "ادغام ردیف تکراری ساخت")


if __name__ == "__main__":
    unittest.main()
