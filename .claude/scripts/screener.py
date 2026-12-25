"""종목 선별기와 A·C 공정 비교.

  select   규칙으로 후보를 뽑아 portfolio/screener/에 저장한다(주 1회).
  compare  선별된 후보만으로 비교용 A(AI 분석 계획대로 매매)와 C(분석 없이 매수 후 20거래일 보유)를 계산한다.
           주 지표는 후보마다 독립된 계좌로 계산한 후보별 비교이고, 계좌 단위 비교는 참고용이다.
           /portfolio의 A 계좌에는 직접 고른 종목이 섞여 있으므로 C와 비교하지 않는다.

사용:
  py .claude/scripts/screener.py select [--dry-run] [--asof YYYY-MM-DD]
  py .claude/scripts/screener.py compare [--no-update]

시세는 price_cache.py, 체결 규칙은 trade_rules.py, 계좌 계산은 paper_trade.py를 쓴다. 실제 주문 기능은 없다.
"""
import argparse
import datetime as dt
import json
import re
import statistics
import sys
from pathlib import Path

import paper_trade as pt
import price_cache as pc
import trade_rules as tr
from paper_trade import out, pct, won

CONFIG = Path(__file__).with_name("screener_config.json")
SELECTIONS = pc.PORT / "screener"
PAGE_SIZE = 100
MAX_PAGES = 12
MAX_DAILY_MOVE = 1.31     # 가격제한폭(±30%)을 넘는 종가 변화는 가격 조정이나 신규 상장으로 본다
MAX_FAILED_RATIO = 0.05
PAIR_CASH = 1e12          # 후보별 계산용 자금. 1주 단위 반올림과 현금 부족이 수익률에 영향을 주지 않을 만큼 크게 둔다
BLOCKED = re.compile(r"HTTP (403|429)\b")


# ---------------------------------------------------------------- 선별 규칙(네트워크 없음)
def listing_problem(row, rules):
    """목록 값만으로 후보에서 뺄 이유. 시가총액은 여기서 대략만 보고, 기준일 종가로 다시 계산한다."""
    if row["type"] != "ST" or not row["itemcode"].endswith("0"):
        return "보통주 아님"
    if (tr.num(row["marketSum"]) or 0) < rules["min_market_cap"] / MAX_DAILY_MOVE:
        return "시가총액 미달"
    if row["tradeStopYn"] != "N" or row["manageStatusGb"] != "0" or row["marketAlertType"] in ("02", "03"):
        return "거래정지·관리종목·투자경고·투자위험"
    if (tr.num(row["operatingProfit"]) or 0) <= 0:
        return "영업이익 흑자 아님"
    return None


def evaluate(row, daily, turnover, asof, base_day, kospi_ret, rules):
    """(후보 정보, None) 또는 (None, 탈락 사유). 기준일까지의 확정 봉만 쓴다."""
    days = sorted(d for d in daily if d <= asof)
    if not days or days[-1] != asof:
        return None, "기준일 거래 없음"
    if len(days) < max(rules["ma_long"], rules["return_days"] + 1) or days[0] > base_day:
        return None, "일봉 부족"
    closes = [daily[d][4] if daily[d][4] is not None else daily[d][3] for d in days]
    close = closes[-1]
    recent = closes[-(rules["return_days"] + 1):]
    if any(not 1 / MAX_DAILY_MOVE <= b / a <= MAX_DAILY_MOVE for a, b in zip(recent, recent[1:])):
        return None, "가격 조정 의심"
    cap = close * (tr.num(row["listedStockCnt"]) or 0)
    if cap < rules["min_market_cap"]:
        return None, "시가총액 미달"
    last = days[-rules["turnover_days"]:]
    avg_turnover = sum(turnover.get(d) or 0 for d in last) / len(last)
    if avg_turnover < rules["min_avg_turnover"]:
        return None, "거래대금 미달"
    short, long_ = (sum(closes[-n:]) / n for n in (rules["ma_short"], rules["ma_long"]))
    if not close > short > long_:
        return None, "상승 추세 아님"
    base = [c for d, c in zip(days, closes) if d <= base_day][-1]
    ret = (close / base - 1) * 100
    return {"code": row["itemcode"], "name": row["itemname"], "close": close, "ma_short": round(short, 2),
            "ma_long": round(long_, 2), "return_pct": round(ret, 4), "kospi_return_pct": round(kospi_ret, 4),
            "excess_return_pct": round(ret - kospi_ret, 4), "avg_turnover": round(avg_turnover),
            "market_cap": round(cap)}, None


def rank(rows):
    return sorted(rows, key=lambda r: (-r["excess_return_pct"], r["code"]))


# ---------------------------------------------------------------- 선별 결과
def load_selections():
    items = [{**pc.load_json(p, None), "file": p.name} for p in SELECTIONS.glob("selection(*.json")]
    return sorted(items, key=lambda s: s["created_at"])


def selection_status(sel, cal):
    """"ok", "retro"(소급 생성), "unknown"(거래일 정보가 모자라 아직 판단 불가)."""
    created = tr.parse_recorded_at(sel["created_at"])
    if created is None:
        return "retro"  # 생성 시각을 증명할 수 없으면 비교에 쓰지 않는다
    if not cal or sel["asof"] > cal[-1]:
        return "unknown"
    known = [d for d in cal if pc.confirmed(d, created)]
    return "ok" if known and known[-1] == sel["asof"] else "retro"


def recent_candidates(selections, cal, asof, hold_days):
    """C 보유 기간이 끝나지 않은 이전 후보의 코드. 같은 종목이 겹쳐 뽑히지 않게 한다."""
    codes = set()
    for s in selections:
        if selection_status(s, cal) == "retro":
            continue
        entry = tr.next_open_day(cal, tr.parse_recorded_at(s["created_at"]))
        exit_day = entry and tr.holding_exit_day(cal, entry, hold_days)
        if exit_day is None or exit_day > asof:
            codes |= {c["code"] for c in s["candidates"]}
    return codes


def same_week(selections, cal, now):
    week = now.isocalendar()[:2]
    return next((s for s in selections if selection_status(s, cal) != "retro"
                 and tr.parse_recorded_at(s["created_at"]).isocalendar()[:2] == week), None)


def expected_entry(now):
    """다음 매수일로 예상되는 평일. 휴장일은 미리 알 수 없다."""
    d = now.date()
    while d.weekday() >= 5 or tr.day_start(d.isoformat()) <= now:
        d += dt.timedelta(days=1)
    return d.isoformat()


# ---------------------------------------------------------------- 선별 실행
def fetch_listing(rules):
    rows = {}
    for page in range(MAX_PAGES):
        # --start-idx는 건수가 아니라 페이지 번호다.
        items = pc.skill("market_stock.py", "ranking", "market-cap", "--market-type", "ALL",
                         "--start-idx", str(page), "--page-size", str(PAGE_SIZE))
        rows.update({r["itemcode"]: r for r in items})
        if len(items) < PAGE_SIZE or (tr.num(items[-1]["marketSum"]) or 0) < rules["min_market_cap"] / MAX_DAILY_MOVE:
            return list(rows.values())
    raise RuntimeError(f"종목 목록이 {MAX_PAGES}페이지를 넘어도 끝나지 않음(응답 형식 변경 의심)")


def fetch_bars(code, now):
    """(확정 일봉, 날짜별 거래대금). 후보가 아닌 종목까지 캐시에 쌓지 않도록 저장하지 않는다."""
    payload = pc.v2_payload(code)
    daily, _ = pc.parse_v2(code, payload)
    turnover = {pc.iso(r["tradingDateKst"]): tr.num(r["tradingValue"]) for r in payload["items"]}
    return {d: v for d, v in daily.items() if pc.confirmed(d, now)}, turnover


def build_selection(rules, now, asof=None, skip=()):
    """선별 결과 dict. KOSPI 캐시는 미리 갱신돼 있어야 한다."""
    kospi = {b.date: b.close for b in pc.series("KOSPI")}
    cal = [d for d in sorted(kospi) if pc.confirmed(d, now)]
    asof = asof or cal[-1]
    if asof not in cal:
        raise RuntimeError(f"{asof}는 확정된 거래일이 아닙니다(마지막 확정 거래일 {cal[-1]}).")
    before = cal[:cal.index(asof) + 1]
    if len(before) <= rules["return_days"]:
        raise RuntimeError("KOSPI 일봉이 모자라 상대강도를 계산할 수 없습니다.")
    base_day = before[-(rules["return_days"] + 1)]
    kospi_ret = (kospi[asof] / kospi[base_day] - 1) * 100

    listing = fetch_listing(rules)
    dropped, failed, passed = {}, [], []

    def drop(why):
        dropped[why] = dropped.get(why, 0) + 1

    targets = []
    for row in listing:
        why = listing_problem(row, rules)
        drop(why) if why else targets.append(row)
    for row in targets:
        try:
            daily, turnover = fetch_bars(row["itemcode"], now)
        except Exception as e:  # noqa: BLE001 - 일부 실패는 기록하고, 많으면 아래에서 중단
            if BLOCKED.search(str(e)):
                raise RuntimeError(f"네이버가 조회를 차단해 중단합니다: {e}") from e
            failed.append({"code": row["itemcode"], "name": row["itemname"], "error": str(e)})
            continue
        info, why = evaluate(row, daily, turnover, asof, base_day, kospi_ret, rules)
        drop(why) if why else passed.append(info)
    if not targets or len(failed) > len(targets) * MAX_FAILED_RATIO:
        raise RuntimeError(f"일봉 조회 실패가 많아 중단합니다({len(failed)}/{len(targets)}종목)")
    ranked, created = rank(passed), tr.now_kst()
    if pc.confirmed(now.date().isoformat(), created) != pc.confirmed(now.date().isoformat(), now):
        raise RuntimeError("선별 도중 당일 봉 확정 시각(20:30)이 지나 기준일이 달라질 수 있습니다. 다시 실행하십시오.")
    return {"asof": asof, "return_base_day": base_day, "created_at": created.isoformat(timespec="seconds"),
            "rules": {k: v for k, v in rules.items() if not k.startswith("_")},
            "counts": {"목록": len(listing), "일봉 조회": len(targets), "조건 통과": len(passed), "탈락": dropped},
            "skipped_recent": [f"{r['name']}({r['code']})" for r in ranked if r["code"] in skip],
            "failed": failed,
            "candidates": [r for r in ranked if r["code"] not in skip][:rules["candidates"]]}


def save_selection(sel):
    SELECTIONS.mkdir(parents=True, exist_ok=True)
    stamp = tr.parse_recorded_at(sel["created_at"]).strftime("%Y%m%d-%H%M%S")
    path = SELECTIONS / f"selection({sel['asof']})_{stamp}.json"
    with open(path, "x", encoding="utf-8") as f:  # 기존 결과는 덮어쓰지 않는다
        json.dump(sel, f, ensure_ascii=False, indent=1)
    return path


def selection_text(sel, retro=False):
    r = sel["rules"]
    lines = [f"# 선별 결과 (기준일 {sel['asof']})", "",
             f"- 기준일 {sel['asof']}까지의 확정 일봉만 사용 / 실제 생성 시각 {sel['created_at']}",
             f"- 목록 {sel['counts']['목록']}종목 → 일봉 조회 {sel['counts']['일봉 조회']} → 조건 통과 {sel['counts']['조건 통과']}",
             "- 탈락: " + ", ".join(f"{k} {v}" for k, v in sel["counts"]["탈락"].items())]
    if sel["skipped_recent"]:
        lines.append("- 이전 후보라 건너뜀: " + ", ".join(sel["skipped_recent"]))
    if sel["failed"]:
        lines.append("- ⚠ 조회 실패로 빠진 종목: " + ", ".join(f"{f['name']}({f['code']})" for f in sel["failed"]))
    lines += ["", f"| 순위 | 종목 | 종가 | {r['ma_short']}일선 | {r['ma_long']}일선 | {r['return_days']}거래일 수익률 | KOSPI 초과%p | "
              f"{r['turnover_days']}일 평균 거래대금 | 시가총액 |", "|---|---|---|---|---|---|---|---|---|"]
    for i, c in enumerate(sel["candidates"], 1):
        lines.append(f"| {i} | {c['name']}({c['code']}) | {won(c['close'])} | {won(c['ma_short'])} | {won(c['ma_long'])} | "
                     f"{pct(c['return_pct'])} | {c['excess_return_pct']:+.2f} | {c['avg_turnover'] / 1e8:,.0f}억 | "
                     f"{c['market_cap'] / 1e8:,.0f}억 |")
    if len(sel["candidates"]) < r["candidates"]:
        lines += ["", f"조건을 통과한 새 종목이 {r['candidates']}개보다 적습니다."]
    lines.append("")
    if retro:
        lines.append("⚠ 소급 생성한 결과이므로 A·C 비교에서 제외됩니다.")
    else:
        entry = expected_entry(tr.parse_recorded_at(sel["created_at"]))
        last = (dt.date.fromisoformat(entry) - dt.timedelta(days=1)).isoformat()
        lines.append(f"분석 기한: {entry} 08:00 전(휴장이면 그다음 거래일). 분석 기준일은 {last} 이전이어야 합니다. "
                     "기한 안에 분석하지 않은 후보는 A와 C 모두에서 빠집니다.")
    lines.append("규칙으로 고른 분석 후보이며 매수 추천이 아닙니다.")
    return "\n".join(lines)


def kospi_calendar():
    return pc.calendar([])


def cmd_select(args):
    rules, now = pc.load_json(CONFIG, None), tr.now_kst()
    selections = load_selections()
    need = min([args.asof or now.date().isoformat(), *[s["asof"] for s in selections]])
    need = (dt.date.fromisoformat(need) - dt.timedelta(days=rules["return_days"] * 2)).isoformat()
    failed, warnings = pc.update_prices(["KOSPI"], need, now)
    if failed:
        raise RuntimeError("KOSPI를 갱신하지 못해 기준일을 정할 수 없습니다: " + "; ".join(failed))
    cal = kospi_calendar()
    retro = bool(args.asof) and args.asof != cal[-1]
    if not retro and not args.dry_run:
        existing = same_week(selections, cal, now)
        if existing:
            out("이번 주 선별 결과가 이미 있어 새로 만들지 않았습니다.\n")
            out(selection_text(existing))
            return
    skip = set() if retro else recent_candidates(selections, cal, cal[-1], rules["c_hold_days"])
    sel = build_selection(rules, now, args.asof, skip)
    for w in warnings:
        out(f"⚠ {w}")
    if args.dry_run:
        out("[시험 실행] 저장하지 않으며 비교에도 쓰지 않습니다.\n")
    else:
        path = save_selection(sel)
        retro = selection_status(sel, cal) == "retro"
        out(f"저장: {path}\n")
    out(selection_text(sel, retro))


# ---------------------------------------------------------------- 후보와 분석 연결
def classify(selections, records, cal):
    """후보마다 status를 붙인다: 비교 | 미분석 | 대기 | 가격 조정 등으로 제외 | 소급."""
    rows = []
    for s in selections:
        status, created = selection_status(s, cal), tr.parse_recorded_at(s["created_at"])
        entry = tr.next_open_day(cal, created) if status == "ok" else None
        for i, c in enumerate(s["candidates"], 1):
            row = {"code": c["code"], "name": c["name"], "asof": s["asof"], "rank": i, "entry": entry,
                   "record": None, "status": "소급" if status == "retro" else "대기", "reason": ""}
            rows.append(row)
            if entry is None:
                continue
            deadline = tr.day_start(entry)
            linked = []
            for r in records:
                t = tr.parse_recorded_at(r["fm"].get("recorded_at"))
                if r["code"] == c["code"] and t and created <= t < deadline and tr.nth_day(cal, r["date"], 1) == entry:
                    linked.append((t, r["file"], r))
            if not linked:
                row["status"] = "미분석"
                continue
            row["record"] = min(linked, key=lambda x: x[:2])[2]
            problem = row["record"]["excluded"] or pc.adjustment_problem(row["record"])
            row.update(status="제외" if problem else "비교", reason=problem or "")
    return rows


# ---------------------------------------------------------------- C 계좌
def simulate_c(rows, cfg, rules, cal):
    """(계좌, 메모, 일별 스냅샷, 못 산 건수). 매수일 시가에 사서 정해진 거래일째 종가에 판다. 손절·목표는 없다."""
    acct = pt.Account(cfg)
    notes, snaps, missed = [], [], 0
    bars = {r["code"]: {b.date: b for b in pc.series(r["code"]) if not b.approx} for r in rows}
    budget = acct.initial * rules["c_position_pct"] / 100
    exits = {}
    for d in [d for d in cal if rows and d >= min(r["entry"] for r in rows)]:
        for r in sorted((r for r in rows if r["entry"] == d), key=lambda r: (r["asof"], r["rank"])):
            bar = bars[r["code"]].get(d)
            why, qty = None, 0
            if bar is None:
                why = "매수일 시세 없음(거래정지 또는 일봉 공백)"
            else:
                price = tr.entry_fill("즉시", None, bar)[0]
                qty = acct.max_qty(budget, price)
                if qty <= 0:
                    why = "1주 가격이 배정 금액보다 큼" if price * (1 + cfg["buy_fee_pct"] / 100) > budget else "현금 부족"
            if why:
                missed += 1
                notes.append(f"C 미체결: {d} {r['name']} — {why}")
                continue
            if (qty + 1) * price * (1 + cfg["buy_fee_pct"] / 100) <= budget:
                notes.append(f"C 축소 매수: {d} {r['name']} — 현금이 모자라 배정 금액보다 적게 샀습니다.")
            acct.buy(d, r["code"], r["name"], qty, price, f"{r['asof']} 선별 {r['rank']}위 → 시가 매수")
            exits[r["code"]] = tr.holding_exit_day(cal, d, rules["c_hold_days"])
        for code in list(acct.pos):
            due, bar = exits[code], bars[code].get(d)
            if due and d >= due and bar:
                late = "" if d == due else f"({due} 거래 없음)"
                acct.sell(d, code, acct.pos[code]["qty"], bar.close, f"{rules['c_hold_days']}거래일째 종가 매도{late}")
        snaps.append((d, acct.cash, {k: v["qty"] for k, v in acct.pos.items()}))
    return acct, notes, snaps, missed


# ---------------------------------------------------------------- 후보별 비교(주 지표)
def planned_pct(plan, cfg):
    """기록이 계획한 전체 배정 비중(%). simulate_agent와 같이 2차는 entry_price_2가 있을 때만 센다."""
    if plan["verdict"] not in tr.BUY_VERDICTS or plan["entry_type"] == "없음":
        return 0
    sizes = cfg["agent_sizing_pct"].get(plan["verdict"], [])
    return sum(p for i, p in enumerate(sizes) if i == 0 or plan["entry_price_2"] is not None)


def pair_a(record, cfg, last_day, last_close):
    """(계획한 전체 배정 금액 대비 순수익률 %, 매수 차수, 청산 사유). 다른 후보와 섞이지 않게 기록 하나만으로 계산한다."""
    acct = pt.simulate_agent({**cfg, "initial_cash": PAIR_CASH}, [record])[0]
    trades = [t for t in acct.trades if t["date"] <= last_day]  # 그 뒤의 체결·청산은 비교 기간 밖이다
    buys = [t for t in trades if t["side"] == "매수"]
    if not buys:
        return 0.0, 0, "매수 안 함"
    budget = PAIR_CASH * planned_pct(record, cfg) / 100
    buy_cost, sell_cost = 1 + cfg["buy_fee_pct"] / 100, 1 - (cfg["sell_fee_pct"] + cfg["sell_tax_pct"]) / 100
    sells = [t for t in trades if t["side"] == "매도"]
    left = sum(t["qty"] for t in buys) - sum(t["qty"] for t in sells)
    pnl = (sum(t["qty"] * t["price"] for t in sells) + left * last_close) * sell_cost \
        - sum(t["qty"] * t["price"] for t in buys) * buy_cost
    return pnl / budget * 100, len(buys), "기간 끝 종가" if left else sells[-1]["reason"]


def pair_results(rows, cfg, rules, cal):
    """후보마다 state를 붙인다: 완료(a, c 수익률 포함) | 진행 중 | 계산 불가."""
    results = []
    for r in rows:
        res = {**r, "state": "진행 중", "note": "", "elapsed": sum(d >= r["entry"] for d in cal)}
        results.append(res)
        bars = {b.date: b for b in pc.series(r["code"]) if not b.approx}
        weekly, empty = pc.gaps(r["code"], cal, r["entry"], cal[-1])
        due = tr.holding_exit_day(cal, r["entry"], rules["c_hold_days"])
        # 20거래일째에 거래가 없으면 A와 C 모두 그 뒤 첫 거래일 종가에 정리한다.
        last_day = due and min((d for d in bars if d >= due), default=None)
        end = last_day or due or cal[-1]
        missing = [d for d in weekly + empty if d <= end]
        if missing:
            res.update(state="계산 불가", note=f"일봉 공백 {len(missing)}거래일")
        elif r["entry"] not in bars:
            res.update(state="계산 불가", note="매수일 거래정지")
        elif due and not last_day:
            res["note"] = f"{due}부터 거래정지"
        elif last_day:
            close = bars[last_day].close
            entry_price = tr.entry_fill("즉시", None, bars[r["entry"]])[0]
            a, tranches, how = pair_a(r["record"], cfg, last_day, close)
            res.update(state="완료", a=a, c=tr.net_return_pct(entry_price, close, cfg), tranches=tranches, how=how,
                       last_day=last_day)
    return results


def pair_stats(done):
    a, c = [r["a"] for r in done], [r["c"] for r in done]
    diff = [x - y for x, y in zip(a, c)]
    best = max(done, key=lambda r: r["a"] - r["c"])
    return {"n": len(done), "a_mean": statistics.fmean(a), "c_mean": statistics.fmean(c), "diff_mean": statistics.fmean(diff),
            "a_median": statistics.median(a), "c_median": statistics.median(c), "diff_median": statistics.median(diff),
            "a_better": sum(round(d, 2) > 0 for d in diff),  # 표시 자릿수에서 같으면 동률로 본다
            "ties": sum(round(d, 2) == 0 for d in diff), "best": best,
            "diff_without_best": (sum(diff) - (best["a"] - best["c"])) / (len(done) - 1) if len(done) > 1 else None}


def pair_section(results, rules):
    done, running, broken = ([r for r in results if r["state"] == s] for s in ("완료", "진행 중", "계산 불가"))
    days = rules["c_hold_days"]
    pp = lambda x: "-" if x is None else f"{round(x, 2) + 0:+.2f}%p"  # noqa: E731
    lines = ["## 후보별 비교 (주 지표)", "",
             f"완료 {len(done)}건 / 진행 중 {len(running)}건(평균에서 제외) / 계산 불가 {len(broken)}건", ""]
    if done:
        s = pair_stats(done)
        if len(done) < rules["min_sample"]:
            lines += [f"⚠ **표본 부족, 잠정**: 완료된 후보가 {len(done)}건뿐이라 차이를 실력으로 볼 수 없습니다.", ""]
        lines += ["| | A (AI 분석) | C (기계적 매매) | A − C |", "|---|---|---|---|",
                  f"| **평균 순수익률** | {pct(s['a_mean'])} | {pct(s['c_mean'])} | **{pp(s['diff_mean'])}** |",
                  f"| 중앙값 (A − C는 후보별 차이의 중앙값) | {pct(s['a_median'])} | {pct(s['c_median'])} | {pp(s['diff_median'])} |", "",
                  f"- A가 C보다 나았던 후보: **{s['a_better']}/{s['n']}건**" + (f" (동률 {s['ties']}건)" if s["ties"] else ""),
                  f"- 최고 성과 후보 1건을 뺀 평균 차이: **{pp(s['diff_without_best'])}** "
                  f"(뺀 후보: A − C가 가장 큰 {s['best']['name']}, {pp(s['best']['a'] - s['best']['c'])})", "",
                  "| A의 매수 여부 | 건수 | A 평균 | C 평균 | 평균 차이 | 차이 중앙값 | A가 나은 건수 |", "|---|---|---|---|---|---|---|"]
        for label, group in (("매수함", [r for r in done if r["tranches"]]), ("매수 안 함", [r for r in done if not r["tranches"]])):
            if group:
                g = pair_stats(group)
                lines.append(f"| {label} | {g['n']} | {pct(g['a_mean'])} | {pct(g['c_mean'])} | {pp(g['diff_mean'])} | "
                             f"{pp(g['diff_median'])} | {g['a_better']}/{g['n']} |")
            else:
                lines.append(f"| {label} | 0 | - | - | - | - | - |")
        lines += ["", "| 기준일 | 종목 | 비교 기간 | A의 판정 | A 매수 | A 청산 | A | C | A − C |", "|---|---|---|---|---|---|---|---|---|"]
        for r in done:
            lines.append(f"| {r['asof']} | {r['name']}({r['code']}) | {r['entry']}~{r['last_day']} | {r['record']['verdict']} | "
                         f"{str(r['tranches']) + '회' if r['tranches'] else '-'} | {r['how']} | {pct(r['a'])} | {pct(r['c'])} | {pp(r['a'] - r['c'])} |")
        lines.append("")
    else:
        lines += [f"아직 {days}거래일이 지난 후보가 없습니다.", ""]
    if running:
        lines += ["진행 중:", "", *[f"- {r['name']}({r['asof']} 선별): {r['elapsed']}/{days}거래일"
                                 + (f", {r['note']}" if r["note"] else "") for r in running], ""]
    if broken:
        lines += ["계산 불가:", "", *[f"- {r['name']}({r['asof']} 선별): {r['note']}" for r in broken], ""]
    return lines + [
        f"- 후보마다 독립된 계좌로 계산합니다. C는 매수일 시가에 사서 {days}거래일째 종가에 판 순수익률입니다.",
        f"- A는 같은 기간에 분석 계획대로 매매하고, {days}거래일째에도 보유 중이면 그날 종가에 판 것으로 계산합니다. "
        "수익률은 계획한 전체 배정 금액 대비이며, 매수하지 않은 금액은 0%의 현금으로 봅니다.",
        "- 모두 수수료와 세금을 뺀 값입니다.", ""]


# ---------------------------------------------------------------- 계좌 단위 비교(참고)
def round_trips(acct, marks):
    """[(손익, 종목명)]. 한 종목의 첫 매수부터 전량 매도까지가 1건이고, 보유 중이면 평가손익으로 센다."""
    open_, done = {}, []
    for t in acct.trades:
        p = open_.setdefault(t["code"], {"qty": 0, "pnl": 0.0, "name": t["name"]})
        gross = t["qty"] * t["price"]
        if t["side"] == "매수":
            p["qty"] += t["qty"]
            p["pnl"] -= gross * (1 + acct.cfg["buy_fee_pct"] / 100)
        else:
            p["qty"] -= t["qty"]
            p["pnl"] += gross * (1 - (acct.cfg["sell_fee_pct"] + acct.cfg["sell_tax_pct"]) / 100)
        if p["qty"] == 0:
            done.append((p["pnl"], p["name"]))
            del open_[t["code"]]
    return done + [(p["pnl"] + p["qty"] * marks[c][0], p["name"] + "(보유 중)") for c, p in open_.items()]


def summarize(acct, snaps, start):
    marks = {c: pt.mark(acct, c) for c in acct.pos}
    profit = pt.equity(acct, marks) - acct.initial
    trips = round_trips(acct, marks)
    best = max(trips, default=(0, None))
    best = best if best[0] > 0 else (0, None)
    kospi, curve = pt.kospi_return(start), pt.equity_curve(snaps, {t["code"] for t in acct.trades}, start)
    total = profit / acct.initial * 100
    return {"total": total, "without_best": (profit - best[0]) / acct.initial * 100, "best": best,
            "kospi": kospi, "excess": None if kospi is None else total - kospi,
            "mdd": pt.mdd(curve) if curve else 0.0, "trades": len(trips), "wins": sum(p > 0 for p, _ in trips),
            "holding": len(acct.pos)}


def compare(selections, records, cfg, rules):
    """비교 보고서(Markdown)."""
    cal = kospi_calendar()
    rows = classify(selections, records, cal)
    used = [r for r in rows if r["status"] == "비교"]
    group = {k: [r for r in rows if r["status"] == k] for k in ("미분석", "대기", "제외", "소급")}
    lines = [f"# 비교용 A vs C ({pt.today()})", "",
             "> 같은 후보를 AI 분석 계획대로 매매한 결과(비교용 A)와 분석 없이 기계적으로 매매한 결과(C)입니다. "
             "`/portfolio`의 A 계좌에는 직접 고른 종목이 섞여 있으므로 C와 비교하지 마십시오.",
             f"> 시세 기준: 확정 봉 {cal[-1] if cal else '없음'}까지. {pt.HOURS_NOTE}", ""]
    if used:
        lines += pair_section(pair_results(used, cfg, rules, cal), rules)
    lines += ["## 후보 집계", "",
             f"- 선별 {len(selections)}회, 후보 {len(rows)}건 → **비교 대상 {len(used)}건**"]
    labels = {"미분석": "기한 내 분석 없음(A·C 모두 제외)", "대기": "매수일 확정 봉 대기",
              "제외": "가격 조정 등으로 제외(A·C 모두 제외)", "소급": "소급 생성한 선별 결과(제외)"}
    for k, label in labels.items():
        names = ", ".join(f"{r['name']}({r['asof']}{', ' + r['reason'] if r['reason'] else ''})" for r in group[k])
        lines.append(f"- {label}: {len(group[k])}건" + (f" — {names}" if names else ""))
    if len({json.dumps(s["rules"], sort_keys=True) for s in selections}) > 1:
        lines.append("- ⚠ 선별 기준이 중간에 바뀌었습니다. 서로 다른 기준의 결과가 섞여 있습니다.")
    lines.append("")
    if not used:
        return "\n".join([*lines, "아직 비교할 수 있는 후보가 없습니다.", ""])

    first = min(r["entry"] for r in used)
    start = max((d for d in cal if d < first), default=first)
    a_acct, _, a_notes, a_snaps = pt.simulate_agent(cfg, sorted((r["record"] for r in used),
                                                               key=lambda r: (r["date"], r["code"], r["name"])))
    c_acct, c_notes, c_snaps, missed = simulate_c(used, cfg, rules, cal)
    a, c = summarize(a_acct, a_snaps, start), summarize(c_acct, c_snaps, start)
    best = lambda s: f"{s['best'][1]} {won(s['best'][0])}원" if s["best"][1] else "수익 거래 없음"  # noqa: E731
    # 매수 사유는 기록의 분석일로 시작한다.
    bought = {(t["reason"][:10], t["code"]) for t in a_acct.trades if t["side"] == "매수"}
    not_bought = sum((r["record"]["date"], r["code"]) not in bought for r in used)
    lines += ["## 참고: 계좌 단위 비교", "",
              "투자 비중, 현금 부족, 보유 기간의 차이가 섞여 있으므로 분석의 효과는 위의 후보별 비교로 판단하십시오.", "",
              f"기간: {first} 시가부터 / 초기 자금 각 {won(a_acct.initial)}원", "",
              "| | 비교용 A | C | A − C |", "|---|---|---|---|",
              f"| 총수익률 | {pct(a['total'])} | {pct(c['total'])} | {a['total'] - c['total']:+.2f}%p |",
              f"| **최대 수익 거래 1건을 뺀 수익률** | {pct(a['without_best'])} | {pct(c['without_best'])} | "
              f"{a['without_best'] - c['without_best']:+.2f}%p |",
              f"| 뺀 거래 | {best(a)} | {best(c)} | |",
              f"| KOSPI 대비 초과수익 (KOSPI {pct(a['kospi'])}) | {pct(a['excess'])} | {pct(c['excess'])} | |",
              f"| 최대낙폭(MDD) | {pct(a['mdd'])} | {pct(c['mdd'])} | |",
              f"| 거래(보유 중 포함) / 수익 | {a['trades']} / {a['wins']} | {c['trades']} / {c['wins']} | |",
              f"| 보유 중 | {a['holding']} | {c['holding']} | |",
              f"| 매수하지 않은 후보 | {not_bought} | {missed} | |", "",
              "- A가 매수하지 않은 후보에는 관망·매도 판정과 진입 조건 미충족이 들어 있습니다. 이것도 분석의 결과이므로 빼지 않습니다.",
              f"- C는 매수일 시가에 후보당 초기 자금의 {rules['c_position_pct']}%를 사서 {rules['c_hold_days']}거래일째 종가에 팝니다. 손절·목표는 없습니다.",
              "- A는 보유 기간 제한이 없고 투자 비중도 달라, 그 차이도 수익률 차이에 섞여 있습니다.", "",
              "### 후보별 판정", "", "| 기준일 | 종목 | 매수일 | A의 판정 |", "|---|---|---|---|",
              *[f"| {r['asof']} | {r['name']}({r['code']}) | {r['entry']} | {r['record']['verdict']} |" for r in used], ""]
    for title, acct in (("비교용 A", a_acct), ("C", c_acct)):
        lines += [f"### {title} 거래 내역", ""]
        if not acct.trades:
            lines += ["거래 없음", ""]
            continue
        lines += ["| 날짜 | 구분 | 종목 | 수량 | 가격 | 손익 | 사유 |", "|---|---|---|---|---|---|---|"]
        for t in acct.trades:
            pnl = f"{won(t['pnl'])} ({t['ret_pct']:+.2f}%)" if "pnl" in t else ""
            lines.append(f"| {t['date']} | {t['side']} | {t['name']} | {t['qty']:,} | {won(t['price'])} | {pnl} | {t['reason']} |")
        lines.append("")
    notes = [*[f"A: {n}" for n in a_notes], *c_notes]
    if notes:
        lines += ["### 계좌 계산 메모", "", *[f"- {n}" for n in notes], ""]
    return "\n".join(lines)


def cmd_compare(args):
    cfg, rules, selections = pt.config(), pc.load_json(CONFIG, None), load_selections()
    if not selections:
        out("선별 결과가 없습니다. 먼저 select를 실행하십시오.")
        return
    records = tr.load_records(pt.HISTORY, cfg["default_entry_valid_days"])
    failed, warnings = [], []
    if not args.no_update:
        codes = {c["code"] for s in selections for c in s["candidates"]} & {r["code"] for r in records}
        need = (dt.date.fromisoformat(min(s["asof"] for s in selections)) - dt.timedelta(days=10)).isoformat()
        failed, warnings = pc.update_prices(codes | {"KOSPI"}, need)
    report = compare(selections, records, cfg, rules)
    if warnings or failed:
        report += "\n## 시세 경고\n\n" + "\n".join([*[f"- ⚠ {w}" for w in warnings],
                                                 *[f"- ⚠ 가격 갱신 실패(캐시 사용) {f}" for f in failed]]) + "\n"
    pt.PORT.mkdir(parents=True, exist_ok=True)
    (pt.PORT / f"compare({pt.today()}).md").write_text(report, encoding="utf-8")
    out(report)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("select", help="후보 선별(주 1회 저장)")
    s.add_argument("--dry-run", action="store_true", help="저장하지 않고 결과만 출력")
    s.add_argument("--asof", type=lambda v: dt.date.fromisoformat(v).isoformat(), help="과거 기준일(소급 결과로 남고 비교에서 제외)")
    c = sub.add_parser("compare", help="비교용 A와 C 계산")
    c.add_argument("--no-update", action="store_true", help="시세를 새로 받지 않고 캐시만 사용")
    a = ap.parse_args()
    (cmd_select if a.cmd == "select" else cmd_compare)(a)


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        pt.die(str(e))
