"""모의투자 엔진·가격 캐시·채점·기록 검증 테스트. 네트워크를 쓰지 않는다.

실행: py -m unittest discover -s tests -v
"""
import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".claude" / "scripts"))
import paper_trade as pt  # noqa: E402
import price_cache as pc  # noqa: E402
import review_aggregate as ra  # noqa: E402
import score_history as sh  # noqa: E402
import trade_rules as tr  # noqa: E402

spec = importlib.util.spec_from_file_location("validate_history", ROOT / ".claude" / "hooks" / "validate_history.py")
vh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vh)

A, B, C = "000001", "000002", "000003"
DAY0 = "2026-03-02"  # 월요일


def weekdays(n, start=DAY0):
    d, days = dt.date.fromisoformat(start), []
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d.isoformat())
        d += dt.timedelta(days=1)
    return days


DAYS = weekdays(90)


def at(text):
    return dt.datetime.fromisoformat(text).replace(tzinfo=tr.KST)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.history = self.tmp / "history"
        self.history.mkdir()
        self.review = self.tmp / "review"
        no_net = mock.Mock(side_effect=AssertionError("테스트에서 네트워크 호출"))
        for target, name, value in [(pc, "PRICES", self.tmp / "prices"), (pt, "HISTORY", self.history),
                                    (sh, "HISTORY", self.history), (sh, "REVIEW", self.review),
                                    (pt, "AGENT_DIR", self.tmp / "agent"), (pt, "ME_LEDGER", self.tmp / "me.json"),
                                    (pt, "PORT", self.tmp), (pc, "skill", no_net), (pt, "skill", no_net),
                                    (vh, "STATE", self.tmp / "state")]:
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.cfg = pt.config()
        self.rules = pc.load_json(sh.SCORING, None)
        self.cache("KOSPI", [(d, 1000, 1000, 1000, 1000) for d in DAYS])

    def cache(self, code, rows, weekly=(), verified=(), updated="2026-12-20T21:00:00", **extra):
        """rows: (날짜, 시가, 고가, 저가, 종가[, 정규장 종가])"""
        daily = {r[0]: [*map(float, r[1:5]), float(r[5] if len(r) > 5 else r[4])] for r in rows}
        pc.save_json(pc.cache_path(code), {"code": code, "daily": daily, "weekly": {w[0]: list(map(float, w[1:])) for w in weekly},
                                           "verified": [list(v) for v in verified], "adjustments": [], "updated": updated, **extra})

    def flat(self, code, changes=None, n=90, price=100):
        """기본 100원 보합 일봉에서 {일차(0부터): (시,고,저,종)}만 바꾼다. None이면 그날 봉을 뺀다."""
        changes = changes or {}
        rows = [(d, *(changes[i] if i in changes else (price,) * 4)) for i, d in enumerate(DAYS[:n])
                if not (i in changes and changes[i] is None)]
        self.cache(code, rows)

    def record(self, code=A, date=DAY0, name=None, body="", **fm):
        name = name or f"종목{code}"
        base = {"stock": name, "ticker": code, "analysis_date": date, "reference_price": 100, "verdict": "적극 매수",
                "target_return_pct": 20, "stop_loss_pct": -10, "entry_type": "즉시", "entry_price": "unknown",
                "entry_price_2": "unknown", "entry_valid_days": 10, "stop_price": 90, "target_price": 120}
        base.update(fm)
        text = "---\n" + "\n".join(f"{k}: {v}" for k, v in base.items() if v is not None) + "\n---\n" + body
        path = self.history / f"{name}({date}).md"
        path.write_text(text, encoding="utf-8")
        return path

    def sim(self):
        acct, _, notes, _ = pt.simulate_agent(self.cfg)
        return [(t["date"], t["side"], t["price"], t["reason"]) for t in acct.trades], notes, acct

    def score(self, horizon=20, index=0):
        rows = sh.score_all(self.cfg, self.rules)
        return next(s for s in rows[index]["scores"] if s["horizon"] == horizon)


class EngineTest(Base):
    def test_gap_down_stop_fills_at_open(self):
        self.flat(A, {3: (80, 85, 78, 84)})
        self.record()
        trades, _, _ = self.sim()
        self.assertEqual([t[:3] for t in trades], [(DAYS[1], "매수", 100), (DAYS[3], "매도", 80)])
        self.assertIn("갭하락", trades[1][3])

    def test_same_bar_stop_and_target_is_stop(self):
        self.flat(A, {3: (100, 125, 85, 110)})
        self.record()
        self.assertEqual(self.sim()[0][1][:3], (DAYS[3], "매도", 90))
        self.assertEqual(self.score()["first_touch"], "stop")

    def test_stop_on_entry_day_but_no_target_on_entry_day(self):
        self.flat(A, {1: (100, 130, 85, 100)})
        self.record()
        self.assertEqual([t[:3] for t in self.sim()[0]], [(DAYS[1], "매수", 100), (DAYS[1], "매도", 90)])
        self.flat(A, {1: (100, 130, 95, 100)})
        self.assertEqual(len(self.sim()[0]), 1)

    def test_fill_below_stop_or_above_target_is_cancelled(self):
        for bar in ((85, 95, 80, 90), (130, 140, 125, 130)):
            self.flat(A, {1: bar})
            self.record()
            trades, notes, _ = self.sim()
            self.assertEqual(trades, [])
            self.assertTrue(any("주문 취소" in n for n in notes))
            self.assertEqual(self.score()["result"], "미체결")

    def test_breakout_and_limit_expire_unfilled(self):
        for etype, price, stop, target in (("돌파", 110, 100, 130), ("지정가", 95, 90, 120)):
            # 11거래일째에 조건이 충족되지만 유효기간 10거래일이 지난 뒤다.
            self.flat(A, {11: (100, 115, 94, 100)})
            self.record(entry_type=etype, entry_price=price, stop_price=stop, target_price=target)
            trades, notes, _ = self.sim()
            self.assertEqual(trades, [], etype)
            self.assertTrue(any("유효기간 내 미체결" in n for n in notes))
            self.assertEqual(self.score()["result"], "미체결")

    def test_breakout_fills_on_last_valid_day(self):
        self.flat(A, {10: (100, 115, 105 - 5, 112)})
        self.record(entry_type="돌파", entry_price=110, stop_price=95, target_price=130)
        self.assertEqual(self.sim()[0][0][:3], (DAYS[10], "매수", 110))

    def test_cash_shortage_buys_in_fixed_order(self):
        self.cfg["agent_sizing_pct"] = {"적극 매수": [80]}
        for code in (C, A, B):
            self.flat(code)
            self.record(code)
        _, _, acct = self.sim()
        self.assertEqual([t["code"] for t in acct.trades], [A, B])
        self.assertGreater(acct.trades[0]["qty"], acct.trades[1]["qty"])

    def test_same_result_for_any_hash_seed(self):
        folder = self.tmp / "port"
        prices = folder / "prices"
        prices.mkdir(parents=True)
        codes = [f"{i:06d}" for i in range(1, 9)]  # 20%씩 8종목: 현금이 모자란다
        for i, code in enumerate(codes):
            self.flat(code, {5: (100 + i, 125, 95, 110)})
            self.record(code)
        for f in pc.PRICES.glob("*.json"):
            (prices / f.name).write_bytes(f.read_bytes())
        results = set()
        for seed in ("0", "1", "2", "3", "42"):
            env = {**os.environ, "PYTHONHASHSEED": seed, "PAPER_TRADE_DIR": str(folder), "PAPER_TRADE_HISTORY": str(self.history)}
            p = subprocess.run([sys.executable, str(ROOT / ".claude/scripts/paper_trade.py"), "report", "--account", "you", "--no-update"],
                               env=env, capture_output=True)
            self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace"))
            results.add((p.stdout, (folder / "agent" / "trades.json").read_bytes()))
        self.assertEqual(len(results), 1)

    def test_intraday_sale_cash_is_not_reused_same_day(self):
        self.cfg["agent_sizing_pct"] = {"적극 매수": [100]}
        self.flat(A, {3: (100, 125, 95, 120)})
        self.flat(B)
        self.record(A)
        self.record(B, date=DAYS[2])
        self.assertEqual([t["code"] for t in self.sim()[2].trades], [A, A])

    def test_structured_unknown_prices_are_not_estimated(self):
        self.flat(A)
        self.record()
        self.record(date=DAYS[3], verdict="관망", entry_type="없음", stop_price="unknown", target_price="unknown",
                    stop_loss_pct=-1)
        pos = self.sim()[2].pos[A]
        self.assertEqual((pos["stop"], pos["target"]), (90, 120))


class HeldPositionTest(Base):
    def new_plan(self, **kw):
        self.record(stop_price=60, target_price=200)
        self.record(date=DAYS[3], **{**dict(entry_type="돌파", entry_price=110, stop_price=99, target_price=150), **kw})

    def test_conditional_record_waits_for_trigger(self):
        self.flat(A, {6: (100, 112, 100, 111), 7: (111,) * 4, 8: (111, 111, 98, 100)})
        self.new_plan()
        trades, notes, _ = self.sim()
        # 조건 충족 전에는 저가 100 > 99라도 기존 손절(60)이 유지되고, 충족 뒤 새 손절 99가 적용된다.
        self.assertEqual([t[:3] for t in trades], [(DAYS[1], "매수", 100), (DAYS[8], "매도", 99)])
        self.assertTrue(any("추가 매수 없이" in n for n in notes))

    def test_untriggered_stop_does_not_sell_holding(self):
        self.flat(A, {5: (98, 98, 97, 98)})
        self.new_plan()
        trades, notes, acct = self.sim()
        self.assertEqual(len(trades), 1)
        self.assertEqual((acct.pos[A]["stop"], acct.pos[A]["target"]), (60, 200))
        self.assertTrue(any("그대로 유지" in n for n in notes))

    def test_immediate_record_replaces_from_next_day_without_buying(self):
        self.flat(A)
        self.new_plan(entry_type="즉시", entry_price="unknown", stop_price=95)
        trades, _, acct = self.sim()
        self.assertEqual(len(trades), 1)
        self.assertEqual((acct.pos[A]["stop"], acct.pos[A]["target"]), (95, 150))

    def test_held_stop_price_applies_from_next_day(self):
        self.flat(A, {3: (100, 100, 90, 100), 4: (100, 100, 94, 100)})
        self.new_plan(held_stop_price=95)
        # 분석일(3일차) 저가 90에는 적용하지 않고, 다음 거래일 저가 94에서 95원에 손절.
        self.assertEqual(self.sim()[0][1][:3], (DAYS[4], "매도", 95))

    def test_held_stop_price_survives_trigger(self):
        self.flat(A, {6: (100, 112, 100, 111)})
        self.new_plan(held_stop_price=80)
        pos = self.sim()[2].pos[A]
        self.assertEqual((pos["stop"], pos["target"]), (80, 150))


class CacheTest(Base):
    def test_daily_gap_is_reported_and_scoring_is_held(self):
        self.flat(A, {i: None for i in (6, 7)})  # 같은 주에 일봉이 남아 있어 주봉으로 메우지 않는다
        self.record()
        self.assertTrue(any("일봉 공백 2거래일" in n for n in self.sim()[1]))
        s = self.score()
        self.assertEqual(s["result"], "검증 보류")
        self.assertIn("공백", s["reason"])

    def test_week_without_daily_uses_one_weekly_bar(self):
        rows = [(d, 100, 100, 100, 100) for i, d in enumerate(DAYS) if not 5 <= i < 10]
        weekly = [(DAYS[7], 100, 101, 99, 100), (DAYS[9], 100, 105, 95, 102), (DAYS[14], 1, 1, 1, 1)]
        self.cache(A, rows, weekly)
        approx = [b for b in pc.series(A) if b.approx]
        self.assertEqual([(b.date, b.high, b.start) for b in approx], [(DAYS[9], 105, DAYS[5])])
        self.record()
        self.assertTrue(any("주봉으로 근사" in n for n in self.sim()[1]))
        self.assertIn("주봉 근사", self.score()["flags"])

    def test_verified_missing_day_is_not_a_gap(self):
        self.cache(A, [(d, 100, 100, 100, 100) for i, d in enumerate(DAYS) if i != 6], verified=[(DAYS[0], DAYS[-1])])
        self.assertEqual(pc.gaps(A, DAYS, DAYS[0], DAYS[-1]), ([], []))

    def test_intraday_bar_in_old_cache_is_ignored(self):
        self.cache(A, [("2026-11-13", 1, 1, 1, 1), ("2026-11-16", 2, 2, 2, 2)],
                   [("2026-11-10", 1, 1, 1, 1), ("2026-11-13", 1, 2, 1, 1), ("2026-11-16", 2, 2, 2, 2)],
                   updated="2026-11-16T14:10:18")
        c = pc.load_cache(A)
        self.assertEqual(list(c["daily"]), ["2026-11-13"])
        self.assertEqual(list(c["weekly"]), ["2026-11-13"])

    def update(self, rows, now, weekly=None):
        with mock.patch.object(pc, "fetch_daily", return_value=(rows, min(rows))) as f, \
                mock.patch.object(pc, "fetch_weekly", return_value=weekly or {}):
            return pc.update_code(A, now=at(now)), f

    def test_today_bar_saved_only_after_after_hours_close(self):
        rows = {"2026-11-13": [1.0] * 5, "2026-11-16": [2.0] * 5}
        for now, expected in (("2026-11-16T14:10:00", 1), ("2026-11-16T16:00:00", 1), ("2026-11-16T20:31:00", 2)):
            self.update(rows, now)
            self.assertEqual(len(pc.load_json(pc.cache_path(A), None)["daily"]), expected, now)

    def test_price_adjustment_refetches_and_flags_record(self):
        self.flat(A)
        self.record()
        new = {d: [20.0] * 5 for d in DAYS}
        warnings, fetch = self.update(new, "2026-12-21T21:00:00")
        self.assertEqual(fetch.call_count, 2)
        self.assertIn("다시 받음", warnings[0])
        self.assertEqual({b.close for b in pc.series(A)}, {20.0})
        trades, notes, _ = self.sim()
        self.assertEqual(trades, [])
        self.assertTrue(any("가격 조정 확인 필요" in n for n in notes))
        self.assertIn("가격 조정 확인 필요", self.score()["reason"])

    def test_v2_response_parsing(self):
        row = {"tradingDateKst": "2026-12-24", "openingPrice": "158200", "highPrice": "159500", "lowPrice": "154900",
               "closingPrice": "155800", "regularMarketClosingPrice": "156100"}
        halted = {**row, "tradingDateKst": "2026-12-23", "openingPrice": "0", "highPrice": "0", "lowPrice": "0"}
        with mock.patch.object(pc, "skill", return_value={"items": [row, halted]}):
            self.assertEqual(pc.fetch_v2(A), ({"2026-12-24": [158200, 159500, 154900, 155800, 156100]}, "2026-12-23"))
        with mock.patch.object(pc, "skill", return_value={"items": [{**row, "lowPrice": "160000"}]}):
            self.assertRaises(RuntimeError, pc.fetch_v2, A)

    def test_failed_refetch_keeps_old_cache(self):
        self.flat(A)
        before = pc.cache_path(A).read_bytes()
        new = {d: [20.0] * 5 for d in DAYS}
        with mock.patch.object(pc, "fetch_daily", side_effect=[(new, DAYS[0]), RuntimeError("404")]):
            failed, _ = pc.update_prices([A], now=at("2026-12-21T21:00:00"))
        self.assertEqual(len(failed), 1)
        self.assertEqual(pc.cache_path(A).read_bytes(), before)

    def test_reference_price_out_of_range_is_flagged(self):
        self.flat(A)
        self.record(reference_price=500)
        self.assertIn("가격 조정 확인 필요", self.score()["reason"])

    def test_regular_close_is_used_for_valuation(self):
        self.cache(A, [(DAYS[0], 100, 110, 90, 95, 105)])
        self.assertEqual(pc.series(A)[0].close, 105)


class ScoreTest(Base):
    def test_target_is_measured_from_entry_not_reference(self):
        # LS ELECTRIC(2026-11-16)과 같은 구조: 기준가 118,650 / 돌파 131,500 / 목표 160,000 / 손절 117,500
        self.flat(A, {0: (118650,) * 4, 1: (120000, 132000, 119000, 131000), 2: (131000, 150000, 130000, 149000)},
                  price=140000)
        self.record(reference_price=118650, verdict="분할 매수", entry_type="돌파", entry_price=131500, stop_price=117500,
                    target_price=160000, target_return_pct=22, stop_loss_pct=-10.6)
        s = self.score()
        # 기준가 +22%(144,753원)는 넘었지만 목표가 160,000원에는 닿지 않았다.
        self.assertIsNone(s["first_touch"])
        self.assertEqual(s["base_price"], 131500)
        self.assertEqual(s["result"], "부분 적중")

    def test_window_counts_entry_day_as_day_one(self):
        self.flat(A, {4: (100, 111, 100, 110)}, price=100)
        self.record(entry_type="돌파", entry_price=110, stop_price=80, target_price=150)
        s = self.score()
        self.assertEqual((s["window_start"], s["window_end"]), (DAYS[4], DAYS[23]))
        self.record(verdict="관망", entry_type="없음")
        s = self.score()
        self.assertEqual((s["window_start"], s["window_end"]), (DAYS[1], DAYS[20]))

    def test_kospi_uses_same_window(self):
        self.cache("KOSPI", [(d, 1000 + i, 1000 + i, 1000 + i, 1000 + i) for i, d in enumerate(DAYS)])
        self.flat(A)
        self.record()
        self.assertAlmostEqual(self.score()["kospi_return_pct"], round((1020 / 1001 - 1) * 100, 2))
        self.record(verdict="관망", entry_type="없음")
        self.assertAlmostEqual(self.score()["kospi_return_pct"], 2.0)

    def test_buy_final_return_is_net_of_costs(self):
        self.flat(A, {20: (100, 100.1, 100, 100.1)})  # 비용 전 +0.1%, 비용 후 손실
        self.record()
        s = self.score()
        self.assertLess(s["final_return_pct"], 0)
        self.assertEqual(s["result"], "불일치")

    def test_short_period_is_held(self):
        self.flat(A, n=15)
        self.cache("KOSPI", [(d, 1000, 1000, 1000, 1000) for d in DAYS[:15]])
        self.record()
        self.assertEqual(self.score()["result"], "검증 보류")

    def test_watch_only_penalizes_upside(self):
        cases = {20: [(10, "적중", False), (-10, "적중", False), (-11, "적중", True), (15, "부분 적중", False), (15.1, "불일치", False)],
                 60: [(17, "적중", False), (-18, "적중", True), (26, "부분 적중", False), (27, "불일치", False)]}
        for h, items in cases.items():
            for final, result, avoided in items:
                self.assertEqual(sh.judge_watch(final, self.rules["watch"][str(h)]), (result, avoided), (h, final))

    def test_reduce_needs_both_drop_and_underperformance(self):
        self.assertEqual([sh.judge_reduce(-5, -1), sh.judge_reduce(-5, 1), sh.judge_reduce(5, -1), sh.judge_reduce(5, 1)],
                         ["적중", "부분 적중", "부분 적중", "불일치"])

    def test_legacy_record_is_estimated(self):
        self.flat(A)
        self.record(entry_type=None, stop_price=None, target_price=None, reference_price=100, stop_loss_pct=-15, target_return_pct=30)
        s = self.score()
        self.assertIn("추정", s["flags"])
        self.assertEqual((s["stop"], s["target"]), (85, 130))

    def test_retroactive_records_are_excluded(self):
        self.flat(A)
        day1 = DAYS[1]
        for value, reason in ((f"{day1}T07:59:00", None), (f"{day1}T08:00:00", "소급 기록"), (f"{DAY0}T23:00:00", None)):
            self.record(recorded_at=value)
            self.assertEqual(bool(self.sim()[0]), reason is None, value)
            s = self.score()
            self.assertEqual(s["result"] == "제외", reason is not None, value)
            self.assertEqual(s["reason"], reason or "")

    def test_new_record_without_time_is_excluded_and_foreign_unsupported(self):
        self.assertEqual(tr.record_time_problem(tr.RULES_SINCE, None), "작성 시각 누락")
        self.assertIsNone(tr.record_time_problem("2026-11-16", None))
        self.record("NVDA", name="엔비디아")
        self.assertIn("미지원", self.score()["reason"])

    def test_aggregate_excludes_unfilled_from_hit_rate(self):
        self.flat(A, {3: (100, 125, 100, 120)})
        self.flat(B)
        self.record(A)
        self.record(B, entry_type="돌파", entry_price=110, stop_price=100, target_price=130)
        sh.write_reports(sh.score_all(self.cfg, self.rules), [], [])
        text = ra.aggregate(json.loads((self.review / "scores.json").read_text(encoding="utf-8")))
        self.assertIn("채점 1건 / 미체결 1건", text)
        self.assertIn("적중률 100%", text)


class ValidatorTest(Base):
    PLAN = ("entry_type", "entry_price", "entry_price_2", "entry_valid_days", "stop_price", "target_price", "held_stop_price")

    def write(self, now="2026-12-28T10:00:00", date="2026-12-28", **kw):
        fm = {"entry_type": "즉시", "entry_price": "unknown", "entry_price_2": "unknown", "entry_valid_days": 10,
              "stop_price": 90, "target_price": 120, "recorded_at": now, "financial_grade": "A", "news_sentiment": "긍정",
              "industry_outlook": "긍정", "geopolitical_risk": "중립", "technical_signal": "횡보", "verdict": "분할 매수", **kw}
        block = "\n".join(f"{k}: {fm[k]}" for k in self.PLAN if k in fm)
        return self.record(date=date, body=f"\n```yaml\n{block}\n```\n", **fm)

    def test_valid_new_record(self):
        self.assertEqual(vh.validate(self.write()), [])
        self.assertEqual(vh.validate(self.write(held_stop_price=85)), [])

    def test_contradictions_are_blocked(self):
        cases = [dict(verdict="관망"), dict(verdict="매도", entry_type="지정가", entry_price=95), dict(verdict="비중 축소"),
                 dict(entry_price_2=90), dict(target_return_pct=30), dict(held_stop_price=100), dict(recorded_at="unknown"),
                 dict(verdict="적극 매수", entry_price_2=95), dict(entry_type="돌파", entry_price=110)]
        for kw in cases:
            self.assertTrue(vh.validate(self.write(**kw)), kw)

    def test_body_and_frontmatter_must_match(self):
        path = self.write()
        path.write_text(path.read_text(encoding="utf-8").replace("stop_price: 90", "stop_price: 91", 1), encoding="utf-8")
        self.assertTrue(any("다름" in e for e in vh.validate(path)))

    def test_old_records_keep_old_rules(self):
        path = self.write(date="2026-11-10", recorded_at=None, verdict="관망", entry_type="돌파", entry_price=110)
        self.assertEqual(vh.validate(path), [])
        self.assertTrue(vh.validate(path, created=True))  # 지금 새로 만든 과거 기준일 기록은 새 규칙

    def test_clock_is_checked_only_on_creation(self):
        path = self.write()
        self.assertEqual(vh.clock_errors(path, "Write", at("2026-12-28T10:05:00")), ([], True))
        # 며칠 뒤 오타 수정: 값이 그대로면 통과, 바꾸면 실패
        self.assertEqual(vh.clock_errors(path, "Edit", at("2026-12-30T09:00:00")), ([], True))
        self.write(recorded_at="2026-12-30T09:00:00")
        self.assertTrue(vh.clock_errors(path, "Edit", at("2026-12-30T09:00:00"))[0])

    def test_backdated_time_on_creation_is_rejected_until_fixed(self):
        path = self.write(date="2026-12-01", recorded_at="2026-12-01T10:00:00")
        self.assertTrue(vh.clock_errors(path, "Write", at("2026-12-28T10:00:00"))[0])
        self.assertTrue(vh.clock_errors(path, "Edit", at("2026-12-28T10:01:00"))[0])
        self.write(date="2026-12-01", recorded_at="2026-12-28T10:00:00")
        self.assertEqual(vh.clock_errors(path, "Edit", at("2026-12-28T10:02:00"))[0], [])
        self.assertEqual(vh.validate(path, created=True), [])  # 소급 기록도 저장은 된다

    def test_legacy_edit_is_allowed(self):
        path = self.record(date="2026-11-10")
        self.assertEqual(vh.clock_errors(path, "Edit", at("2026-12-28T10:00:00")), ([], False))

    def test_hook_exit_code(self):
        path = self.write(verdict="관망")
        payload = json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(path)}}).encode("utf-8")
        with mock.patch.object(vh.sys, "stdin", mock.Mock(buffer=io.BytesIO(payload))), \
                contextlib.redirect_stderr(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):
            self.assertEqual(vh.hook_mode(), 2)


if __name__ == "__main__":
    unittest.main()
