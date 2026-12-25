"""선별기, A·C 비교, 정규장 가격 누적 테스트. 네트워크를 쓰지 않는다."""
import datetime as dt
import types
import unittest
from unittest import mock

import test_engine as te
from test_engine import A, B, C, DAYS, at, pc, pt, tr

import screener as sc

NOW = "2026-12-21T21:00:00"


def minutes(day, *rows):
    """rows: (HHMM, 시가, 고가, 저가, 종가)"""
    d = day.replace("-", "")
    return [{"localDateTime": f"{d}{t}00", "openPrice": o, "highPrice": h, "lowPrice": l, "currentPrice": c}
            for t, o, h, l, c in rows]


def session(day, start="0900", end="1530"):
    d = day.replace("-", "")
    return (f"{d}{start}00", f"{d}{end}00")


class RegularPriceTest(te.Base):
    DAY = "2026-12-21"

    def bars(self, rows, daily, **kw):
        return pc.regular_bars({self.DAY: minutes(self.DAY, *rows)}, {self.DAY: session(self.DAY, **kw)},
                               {self.DAY: daily}, at(NOW))

    def test_after_hours_bars_are_excluded(self):
        rows = [("0850", 90, 90, 90, 90), ("0900", 100, 105, 99, 104), ("1530", 103, 103, 103, 103), ("1600", 103, 120, 80, 119)]
        self.assertEqual(self.bars(rows, [90, 120, 80, 119, 103]), ({self.DAY: [100, 105, 99, 103]}, []))

    def test_late_session_uses_that_days_hours(self):
        rows = [("0900", 90, 90, 90, 90), ("1000", 100, 105, 99, 104), ("1630", 103, 103, 103, 103)]
        out, _ = self.bars(rows, [100, 120, 80, 119, 103], start="1000", end="1630")
        self.assertEqual(out[self.DAY], [100, 105, 99, 103])

    def test_mismatch_and_unconfirmed_are_not_stored(self):
        rows = [("0900", 100, 105, 99, 104), ("1530", 103, 103, 103, 103)]
        for daily, word in (([100, 105, 99, 104, 104], "종가 불일치"), ([100, 104, 99, 103, 103], "범위"),
                            ([100, 105, 99, 103, None], "종가 불일치")):
            out, problems = self.bars(rows, daily)
            self.assertEqual(out, {})
            self.assertIn(word, problems[0])
        out = pc.regular_bars({self.DAY: minutes(self.DAY, *rows)}, {self.DAY: session(self.DAY)},
                              {self.DAY: [100, 105, 99, 103, 103]}, at("2026-12-21T20:00:00"))
        self.assertEqual(out, ({}, []))

    def update(self, days, now=NOW, price=100.0, fetched=None, error=None):
        rows = {d: [price] * 5 for d in days}
        mins = {d: minutes(d, ("0900", *[price] * 4), ("1530", *[price] * 4)) for d in (fetched or [])}
        with mock.patch.object(pc, "fetch_daily", return_value=(rows, min(rows))), \
                mock.patch.object(pc, "fetch_weekly", return_value={}), \
                mock.patch.object(pc, "fetch_minutes", return_value=mins, side_effect=error), \
                mock.patch.object(pc, "fetch_sessions", return_value={d: session(d) for d in days}) as s:
            failed, warnings = pc.update_prices([A], now=at(now))
        self.assertEqual(failed, [])
        self.assertEqual(s.call_count, 1)
        return warnings, pc.load_cache(A)

    def test_accumulates_and_warns_about_missing_days(self):
        week = te.weekdays(6, "2026-12-14")
        warnings, c = self.update(week[:2], "2026-12-15T21:00:00", fetched=week[:2])
        self.assertEqual((warnings, list(c["regular"])), ([], week[:2]))
        before = pc.series(A)
        warnings, c = self.update(week, fetched=week[4:])
        self.assertEqual(list(c["regular"]), week[:2] + week[4:])
        self.assertEqual(len(warnings), 1)
        self.assertIn(f"누락 2거래일({week[2]}, {week[3]})", warnings[0])
        self.assertEqual(pc.series(A)[:2], before)

    def test_failure_keeps_daily_update(self):
        warnings, c = self.update(["2026-12-21"], error=RuntimeError("404"))
        self.assertEqual((list(c["daily"]), c["regular"]), (["2026-12-21"], {}))
        self.assertIn("정규장 가격 갱신 실패", warnings[0])

    def test_adjustment_separates_old_prices(self):
        self.update(["2026-12-18"], "2026-12-18T21:00:00", fetched=["2026-12-18"])
        _, c = self.update(["2026-12-18", "2026-12-21"], price=20.0, fetched=["2026-12-21"])
        self.assertEqual(list(c["regular"]), ["2026-12-21"])
        self.assertEqual(c["regular_old"][0]["prices"], {"2026-12-18": [100.0] * 4})


class ScreenBase(te.Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(sc, "SELECTIONS", self.tmp / "screener")
        p.start()
        self.addCleanup(p.stop)
        self.srules = pc.load_json(sc.CONFIG, None)

    def selection(self, codes=(A,), day=0, created=None, **kw):
        """day일차를 기준일로 그날 21시에 만든 선별 결과."""
        sel = {"asof": DAYS[day], "created_at": at(created or f"{DAYS[day]}T21:00:00").isoformat(), "rules": {},
               "candidates": [{"code": c, "name": f"종목{c}"} for c in codes], **kw}
        sc.save_selection(sel)
        return sel


def listing(code=A, **kw):
    return {"itemcode": code, "itemname": f"종목{code}", "type": "ST", "marketSum": "1000000000000", "tradeStopYn": "N",
            "manageStatusGb": "0", "marketAlertType": "00", "operatingProfit": "10", "listedStockCnt": "10000000000", **kw}


class SelectTest(ScreenBase):
    def test_listing_filters(self):
        self.assertIsNone(sc.listing_problem(listing("000010"), self.srules))
        self.assertIsNone(sc.listing_problem(listing("000010", marketAlertType="01"), self.srules))
        for kw in ({"type": "RT"}, {"code": "000015"}, {"operatingProfit": None}, {"operatingProfit": "-1"},
                   {"tradeStopYn": "Y"}, {"manageStatusGb": "2"}, {"marketAlertType": "02"}, {"marketAlertType": "03"},
                   {"marketSum": "300000000000"}):
            self.assertIsNotNone(sc.listing_problem(listing(**{"code": "000010", **kw}), self.srules), kw)

    def evaluate(self, closes, turnover=1e10, row=None, asof=None):
        days = DAYS[:len(closes)]
        daily = {d: [c, c, c, c, float(c)] for d, c in zip(days, closes)}
        return sc.evaluate(row or listing(), daily, {d: turnover for d in days}, asof or DAYS[69], DAYS[9], 5.0, self.srules)

    def test_bar_conditions(self):
        up = [100 + i for i in range(70)]
        info, why = self.evaluate(up)
        self.assertIsNone(why)
        self.assertEqual(info["close"], 169)
        self.assertAlmostEqual(info["ma_short"], sum(range(150, 170)) / 20)
        self.assertAlmostEqual(info["excess_return_pct"], (169 / 109 - 1) * 100 - 5, places=3)
        self.assertEqual(self.evaluate(up[::-1])[1], "상승 추세 아님")
        self.assertEqual(self.evaluate(up, turnover=1e9)[1], "거래대금 미달")
        self.assertEqual(self.evaluate(up, row=listing(listedStockCnt="1000"))[1], "시가총액 미달")
        self.assertEqual(self.evaluate(up[:69])[1], "기준일 거래 없음")
        self.assertEqual(self.evaluate(up[:50], asof=DAYS[49])[1], "일봉 부족")
        self.assertEqual(self.evaluate([*up[:40], *[x * 5 for x in up[40:]]])[1], "가격 조정 의심")
        self.assertEqual(self.evaluate([*up, 1])[0], info)  # 기준일 뒤의 봉은 쓰지 않는다

    def test_rank_breaks_ties_by_code(self):
        rows = [{"code": c, "excess_return_pct": e} for c, e in ((C, 5), (B, 9), (A, 5))]
        self.assertEqual([r["code"] for r in sc.rank(rows)], [B, A, C])

    def build(self, now, bars=None, **kw):
        codes = ["000010", "000020", "000030", "000040"]
        daily = lambda code, _: ({d: [100.0 + i * int(code) / 40] * 5 for i, d in enumerate(DAYS)},  # noqa: E731
                                 {d: 1e10 for d in DAYS})
        with mock.patch.object(tr, "now_kst", return_value=at(now)), \
                mock.patch.object(sc, "fetch_listing", return_value=[listing(c) for c in codes]), \
                mock.patch.object(sc, "fetch_bars", side_effect=bars or daily):
            return sc.build_selection(self.srules, at(now), **kw)

    def test_asof_is_last_confirmed_day(self):
        for time, day in (("14:00", 79), ("20:29", 79), ("20:30", 80)):
            sel = self.build(f"{DAYS[80]}T{time}:00")
            self.assertEqual(sel["asof"], DAYS[day], time)
            self.assertEqual([c["code"] for c in sel["candidates"]], ["000040", "000030", "000020"])
            self.assertEqual(sc.selection_status(sel, DAYS), "ok")
            self.assertIn(DAYS[day], sc.selection_text(sel))

    def test_recent_candidate_is_skipped(self):
        sel = self.build(f"{DAYS[80]}T21:00:00", skip={"000040"})
        self.assertEqual([c["code"] for c in sel["candidates"]], ["000030", "000020", "000010"])
        self.assertEqual(sel["skipped_recent"], ["종목000040(000040)"])
        old = self.selection()  # 기준일 0일차, 매수 1일차, 매도 20일차
        self.assertEqual(sc.recent_candidates([old], DAYS, DAYS[19], 20), {A})
        self.assertEqual(sc.recent_candidates([old], DAYS, DAYS[20], 20), set())

    def test_failures_stop_selection(self):
        for error in ("HTTP 429. Stop", "timeout"):
            with self.assertRaises(RuntimeError):
                self.build(f"{DAYS[80]}T21:00:00", bars=RuntimeError(error))

    def test_retro_selection_is_not_official(self):
        sel = self.build(f"{DAYS[80]}T21:00:00", asof=DAYS[70])
        self.assertEqual(sc.selection_status(sel, DAYS), "retro")
        self.assertIsNone(sc.same_week([sel], DAYS, at(f"{DAYS[80]}T22:00:00")))
        self.assertEqual(sc.recent_candidates([sel], DAYS, DAYS[80], 20), set())
        self.assertEqual(sc.selection_status({**sel, "created_at": "?"}, DAYS), "retro")

    def test_one_official_selection_per_week(self):
        sel = self.selection(day=0)
        self.assertEqual(sc.same_week([sel], DAYS, at(f"{DAYS[4]}T21:00:00")), sel)
        self.assertIsNone(sc.same_week([sel], DAYS, at(f"{DAYS[5]}T21:00:00")))
        with self.assertRaises(FileExistsError):
            sc.save_selection(sel)

    def test_select_command_does_not_redraw(self):
        cal = DAYS[:81]
        self.cache("KOSPI", [(d, 1000, 1000, 1000, 1000) for d in cal])
        args = types.SimpleNamespace(asof=None, dry_run=False)
        sel = self.build(f"{DAYS[80]}T21:00:00")
        with mock.patch.object(tr, "now_kst", return_value=at(f"{DAYS[80]}T21:00:00")), \
                mock.patch.object(pc, "update_prices", return_value=([], [])), mock.patch.object(sc, "out"), \
                mock.patch.object(sc, "build_selection", return_value=sel) as build:
            sc.cmd_select(args)
            sc.cmd_select(args)
            self.assertEqual(build.call_count, 1)
            sc.cmd_select(types.SimpleNamespace(asof=None, dry_run=True))
        self.assertEqual(len(sc.load_selections()), 1)


class CompareTest(ScreenBase):
    def analysis(self, code=A, day=0, time="22:00:00", recorded=None, **fm):
        return self.record(code, DAYS[day], recorded_at=recorded or f"{DAYS[day]}T{time}", **fm)

    def rows(self):
        records = tr.load_records(self.history)
        return sc.classify(sc.load_selections(), records, sc.kospi_calendar())

    def run_c(self, rows=None):
        return sc.simulate_c([r for r in rows or self.rows() if r["status"] == "비교"], self.cfg, self.srules, DAYS)

    def report(self):
        return sc.compare(sc.load_selections(), tr.load_records(self.history), self.cfg, self.srules)

    def test_c_buys_next_open_and_sells_on_20th_close(self):
        # 3일차에 손절가와 목표가를 모두 지나지만 C는 그대로 보유한다.
        self.flat(A, {1: (110, 111, 100, 105), 3: (100, 200, 50, 100), 20: (100, 130, 100, 120), 21: (1, 1, 1, 1)})
        self.selection()
        self.analysis()
        acct, _, _, missed = self.run_c()
        self.assertEqual([(t["date"], t["side"], t["price"]) for t in acct.trades],
                         [(DAYS[1], "매수", 110), (DAYS[20], "매도", 120)])
        self.assertEqual((missed, acct.trades[0]["qty"]), (0, 7271))

    def test_intraday_selection_does_not_buy_past_open(self):
        self.flat(A)
        self.selection(day=0, created=f"{DAYS[1]}T14:00:00")
        self.analysis(day=1, time="15:00:00")
        row = self.rows()[0]
        self.assertEqual((row["status"], row["entry"]), ("비교", DAYS[2]))
        self.assertEqual(self.run_c()[0].trades[0]["date"], DAYS[2])
        a = pt.simulate_agent(self.cfg, [row["record"]])[0]
        self.assertEqual(a.trades[0]["date"], DAYS[2])

    def test_unanalyzed_late_and_hand_picked_are_left_out_of_both(self):
        for code in (A, B, C, "000004", "000005"):
            self.flat(code)
        self.selection((A, B, C, "000005"))
        self.analysis(A)
        self.analysis(B, day=1, recorded=f"{DAYS[1]}T09:00:00")  # C 매수일 08:00 이후
        self.analysis("000005", time="20:00:00")                 # 선별 전에 쓴 기록
        self.analysis("000004")                                  # 직접 고른 종목
        self.assertEqual([r["status"] for r in self.rows()], ["비교", "미분석", "미분석", "미분석"])
        text = self.report()
        self.assertIn("비교 대상 1건", text)
        self.assertIn("기한 내 분석 없음(A·C 모두 제외): 3건", text)
        self.assertNotIn("000004", text)
        self.assertEqual({t["code"] for t in self.run_c()[0].trades}, {A})
        self.assertEqual({t["code"] for t in self.sim()[2].trades}, {A, B, "000004", "000005"})  # 기존 A 계좌는 그대로

    def test_analysis_dated_on_entry_day_does_not_count(self):
        self.flat(A)
        self.selection()
        self.analysis(day=1, recorded=f"{DAYS[1]}T07:00:00")  # A가 C보다 하루 늦게 출발하게 된다
        self.assertEqual(self.rows()[0]["status"], "미분석")

    def test_first_analysis_is_used(self):
        self.flat(A)
        fri = 4
        self.selection(day=fri)
        self.analysis(day=fri, verdict="관망", entry_type="없음")
        sunday = (dt.date.fromisoformat(DAYS[fri]) + dt.timedelta(days=2)).isoformat()
        self.record(A, sunday, recorded_at=f"{sunday}T10:00:00")
        self.assertEqual(self.rows()[0]["record"]["verdict"], "관망")

    def test_retro_adjusted_and_pending(self):
        for code in (A, B):
            self.flat(code)
        self.selection((A,), created=f"{DAYS[3]}T21:00:00")
        self.selection((B,), day=1)
        self.analysis(B, day=1, reference_price=500)
        self.selection((C,), day=89)
        self.assertEqual({r["code"]: r["status"] for r in self.rows()}, {A: "소급", B: "제외", C: "대기"})
        self.assertIn("아직 비교할 수 있는 후보가 없습니다", self.report())

    def test_watch_verdict_stays_in_comparison(self):
        self.flat(A)
        self.selection()
        self.analysis(verdict="관망", entry_type="없음")
        text = self.report()
        self.assertIn("비교 대상 1건", text)
        self.assertIn("| 매수하지 않은 후보 | 1 | 0 | |", text)

    def test_c_missed_buys_are_counted(self):
        codes = [f"0001{i:02d}" for i in range(14)]
        for c in codes:
            self.flat(c)
        self.flat(A, {1: None})
        self.flat(B, price=2_000_000)
        self.selection((A, B, *codes))
        for c in (A, *codes):
            self.analysis(c)
        self.analysis(B, reference_price=2_000_000, stop_price=1_800_000, target_price=2_400_000)
        acct, notes, _, missed = self.run_c()
        text = "\n".join(notes)
        for why in ("시세 없음", "배정 금액보다 큼", "현금 부족"):
            self.assertIn(why, text)
        self.assertEqual(missed + len(acct.trades), len(codes) + 2 + sum(t["side"] == "매도" for t in acct.trades))
        self.assertGreaterEqual(acct.cash, 0)

    def test_halted_exit_day_sells_at_next_close(self):
        self.flat(A, {20: None, 21: (90, 90, 90, 90)})
        self.selection()
        self.analysis()
        last = self.run_c()[0].trades[-1]
        self.assertEqual((last["date"], last["price"]), (DAYS[21], 90))
        self.assertIn("거래 없음", last["reason"])

    def test_return_without_best_trade(self):
        self.flat(A, {i: (150,) * 4 for i in range(20, 90)})
        self.flat(B, {i: (90,) * 4 for i in range(20, 90)})
        self.selection((A, B))
        self.analysis(A)
        self.analysis(B)
        acct, _, snaps, _ = self.run_c()
        s = sc.summarize(acct, snaps, DAYS[0])
        by = {r["code"]: r["pnl"] for r in acct.realized}
        self.assertEqual(s["best"][1], f"종목{A}")
        self.assertAlmostEqual(s["total"], (by[A] + by[B]) / 1e7 * 100)
        self.assertAlmostEqual(s["without_best"], by[B] / 1e7 * 100)

    def test_open_position_counts_and_losses_are_not_removed(self):
        self.flat(A, {9: (150,) * 4}, n=10)
        self.cache("KOSPI", [(d, 1000, 1000, 1000, 1000) for d in DAYS[:10]])
        self.selection()
        self.analysis()
        rows = self.rows()
        acct, _, snaps, _ = sc.simulate_c(rows, self.cfg, self.srules, DAYS[:10])
        s = sc.summarize(acct, snaps, DAYS[0])
        self.assertEqual(s["best"][1], f"종목{A}(보유 중)")
        self.assertAlmostEqual(s["without_best"], 0)
        self.flat(A, {9: (50,) * 4}, n=10)
        s = sc.summarize(acct, snaps, DAYS[0])
        self.assertEqual((s["best"][1], s["without_best"]), (None, s["total"]))

    # ---- 후보별 비교
    def pairs(self, cal=None):
        rows = [r for r in self.rows() if r["status"] == "비교"]
        return sc.pair_results(rows, self.cfg, self.srules, cal or sc.kospi_calendar())

    def net(self, buy, sell):
        return tr.net_return_pct(buy, sell, self.cfg)

    def test_pair_forces_exit_on_20th_close(self):
        # 21일차에 목표가를 넘지만 비교 기간(1~20일차) 밖이다.
        self.flat(A, {20: (100, 112, 100, 110), 21: (150,) * 4})
        self.selection()
        self.analysis()
        r = self.pairs()[0]
        self.assertEqual((r["state"], r["last_day"], r["tranches"], r["how"]), ("완료", DAYS[20], 1, "기간 끝 종가"))
        self.assertAlmostEqual(r["a"], self.net(100, 110), places=4)
        self.assertAlmostEqual(r["c"], self.net(100, 110))

    def test_pair_a_follows_stop_while_c_holds(self):
        self.flat(A, {3: (100, 100, 85, 95), 20: (100, 115, 100, 115)})
        self.selection()
        self.analysis()
        r = self.pairs()[0]
        self.assertAlmostEqual(r["a"], self.net(100, 90), places=4)
        self.assertAlmostEqual(r["c"], self.net(100, 115))
        self.assertEqual(r["how"], "손절")

    def test_pair_watch_is_zero_percent_cash(self):
        self.flat(A, {20: (80,) * 4})
        self.selection()
        self.analysis(verdict="관망", entry_type="없음")
        r = self.pairs()[0]
        self.assertEqual((r["state"], r["a"], r["tranches"]), ("완료", 0, 0))
        self.assertAlmostEqual(r["c"], self.net(100, 80))
        self.assertEqual(sc.pair_stats([r])["a_better"], 1)

    def test_pair_unfilled_second_tranche_is_cash(self):
        plan = {"verdict": "분할 매수", "entry_price_2": 95}
        self.flat(A, {20: (110,) * 4})
        self.selection()
        self.analysis(**plan)
        r = self.pairs()[0]
        self.assertEqual(r["tranches"], 1)
        self.assertAlmostEqual(r["a"], self.net(100, 110) / 2, places=4)
        self.flat(A, {5: (100, 100, 95, 100), 20: (110,) * 4})  # 2차까지 체결
        r = self.pairs()[0]
        self.assertEqual(r["tranches"], 2)
        self.assertAlmostEqual(r["a"], (self.net(100, 110) + self.net(95, 110)) / 2, places=4)
        # 2차 진입가가 없으면 1차 금액이 계획한 전체 금액이다.
        self.flat(A, {20: (110,) * 4})
        self.analysis(verdict="분할 매수")
        self.assertAlmostEqual(self.pairs()[0]["a"], self.net(100, 110), places=4)

    def test_pair_fill_after_window_does_not_count(self):
        self.flat(A, {21: (100, 100, 95, 100), 25: (110,) * 4})
        self.selection()
        self.analysis(entry_type="지정가", entry_price=95, entry_valid_days=40)
        self.assertEqual([(r["a"], r["tranches"]) for r in self.pairs()], [(0, 0)])

    def test_pair_reselected_while_held_is_independent(self):
        self.flat(A, {i: (110,) * 4 for i in range(45, 90)})
        for day in (0, 25):
            self.selection(day=day)
            self.analysis(day=day)
        rows = self.rows()
        self.assertEqual([r["status"] for r in rows], ["비교", "비교"])
        account = pt.simulate_agent(self.cfg, [r["record"] for r in rows])[0]
        self.assertEqual(sum(t["side"] == "매수" for t in account.trades), 1)  # 계좌 단위에서는 보유 중이라 사지 않는다
        first, second = self.pairs()
        self.assertEqual((first["tranches"], second["tranches"]), (1, 1))
        self.assertAlmostEqual(first["a"], self.net(100, 100), places=4)
        self.assertAlmostEqual(second["a"], self.net(100, 110), places=4)

    def test_pair_ignores_cash_and_share_price(self):
        codes = [f"0001{i:02d}" for i in range(12)]
        for c in codes:
            self.flat(c, {20: (3_300_000,) * 4}, price=3_000_000)
        self.selection(codes)
        for c in codes:
            self.analysis(c, reference_price=3_000_000, stop_price=2_700_000, target_price=3_600_000)
        for r in self.pairs():
            self.assertEqual(r["tranches"], 1)
            self.assertAlmostEqual(r["a"], self.net(100, 110), places=2)
            self.assertAlmostEqual(r["a"], r["c"], places=2)
        s = sc.pair_stats(self.pairs())
        self.assertEqual((s["a_better"], s["ties"]), (0, 12))

    def test_pair_in_progress_is_not_averaged(self):
        self.flat(A, {20: (110,) * 4}, n=26)
        self.flat(B, {25: (1,) * 4}, n=26)
        self.cache("KOSPI", [(d, 1000, 1000, 1000, 1000) for d in DAYS[:26]])
        self.selection((A,))
        self.analysis(A)
        self.selection((B,), day=6)  # 매수 7일차 → 25일차는 19거래일째
        self.analysis(B, day=6)
        done, running = self.pairs()
        self.assertEqual((done["state"], running["state"], running["elapsed"]), ("완료", "진행 중", 19))
        text = self.report()
        self.assertIn("완료 1건 / 진행 중 1건", text)
        self.assertIn(f"종목{B}({DAYS[6]} 선별): 19/20거래일", text)
        self.assertIn(f"| **평균 순수익률** | {self.net(100, 110):+.2f}% | {self.net(100, 110):+.2f}% |", text)

    def test_pair_gap_and_halt(self):
        self.flat(A, {5: None})
        self.flat(B, {1: None})
        self.flat(C, {20: None, 21: (105,) * 4})
        for code in (B, C):  # 거래 없음이 확인된 날
            cache = pc.load_cache(code)
            pc.save_json(pc.cache_path(code), {**cache, "verified": [[DAYS[0], DAYS[-1]]]})
        self.selection((A, B, C))
        for code in (A, B, C):
            self.analysis(code)
        a, b, c = self.pairs()
        self.assertEqual((a["state"], b["state"], b["note"]), ("계산 불가", "계산 불가", "매수일 거래정지"))
        self.assertIn("일봉 공백", a["note"])
        self.assertEqual(c["last_day"], DAYS[21])
        self.assertAlmostEqual(c["a"], c["c"], places=4)

    def test_pair_statistics(self):
        done = [{"name": n, "a": a, "c": c} for n, a, c in (("가", 30, 0), ("나", 0, 4), ("다", 1, 3), ("라", 5, 5))]
        s = sc.pair_stats(done)
        self.assertEqual((s["a_mean"], s["c_mean"], s["diff_mean"]), (9, 3, 6))
        self.assertEqual((s["a_median"], s["c_median"], s["diff_median"]), (3, 3.5, -1))
        self.assertEqual((s["a_better"], s["best"]["name"], s["diff_without_best"]), (1, "가", -2))
        self.assertIsNone(sc.pair_stats(done[:1])["diff_without_best"])

    def test_pair_report_comes_first_and_splits_by_purchase(self):
        self.flat(A, {20: (110,) * 4})
        self.flat(B, {20: (90,) * 4})
        self.selection((A, B))
        self.analysis(A)
        self.analysis(B, verdict="관망", entry_type="없음")
        text = self.report()
        self.assertLess(text.index("## 후보별 비교 (주 지표)"), text.index("## 후보 집계"))
        self.assertLess(text.index("## 후보 집계"), text.index("## 참고: 계좌 단위 비교"))
        up, down = self.net(100, 110), self.net(100, 90)
        self.assertIn(f"| 매수함 | 1 | {up:+.2f}% | {up:+.2f}% |", text)
        self.assertIn(f"| 매수 안 함 | 1 | +0.00% | {down:+.2f}% | {-down:+.2f}%p | {-down:+.2f}%p | 1/1 |", text)

    def test_compare_command_writes_report(self):
        self.flat(A)
        self.selection()
        self.analysis()
        with mock.patch.object(sc, "out"):
            sc.cmd_compare(types.SimpleNamespace(no_update=True))
        text = next(self.tmp.glob("compare(*.md")).read_text(encoding="utf-8")
        self.assertIn("최대 수익 거래 1건을 뺀 수익률", text)
        self.assertIn("표본 부족, 잠정", text)


if __name__ == "__main__":
    unittest.main()
