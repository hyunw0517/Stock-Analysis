"""모의 투자 엔진 (A: 에이전트 자동 시뮬레이션 / B: 사용자 수동 매매).

  A(you): history/ 기록의 구조화 실행 계획을 일봉에 대입해 규칙대로 체결·청산을 시뮬레이션한다.
          매번 history 전체로부터 재계산하므로 상태 파일이 꼬이지 않는다.
  B(me):  /buy, /sell 로 사용자가 입력한 매매를 portfolio/me/ledger.json 에 누적한다.

사용:
  py .claude/scripts/paper_trade.py update-prices
  py .claude/scripts/paper_trade.py quote --query 삼성전자
  py .claude/scripts/paper_trade.py buy  --query 삼성전자 (--qty 10 | --amount 1000000) [--price 70000]
  py .claude/scripts/paper_trade.py sell --query 삼성전자 (--qty 10 | --all) [--price 72000]
  (--price 생략 시 조회 시점 현재가로 체결)
  py .claude/scripts/paper_trade.py report --account all|me|you [--no-update]
  py .claude/scripts/paper_trade.py ack-adjustment --code 010120   # 가격 조정 경고를 확인했을 때

체결·청산 규칙은 trade_rules.py, 시세 조회와 캐시는 price_cache.py에 있다. 실제 주문 기능은 없다.
"""
import argparse
import datetime as dt
import json
import math
import os
import re
import sys
from pathlib import Path

import price_cache as pc
import trade_rules as tr
from price_cache import PORT, ROOT, load_json, save_json, skill, update_prices
from trade_rules import BUY_VERDICTS, num

CONFIG = Path(__file__).with_name("paper_trade_config.json")
ME_LEDGER = PORT / "me" / "ledger.json"
AGENT_DIR = PORT / "agent"
HISTORY = Path(os.environ.get("PAPER_TRADE_HISTORY") or ROOT / "history")
HOURS_NOTE = ("고가·저가에는 시간외 거래(20:00까지)가 포함됩니다. 정규장에서만 유효한 주문과는 체결·손절·목표 결과가 다를 수 있습니다. "
              "평가와 종가는 정규장 종가 기준입니다.")


# ---------------------------------------------------------------- utils
def out(text):
    sys.stdout.buffer.write((text + "\n").encode("utf-8"))
    sys.stdout.flush()


def die(msg, code=1):
    sys.stderr.buffer.write(("오류: " + msg + "\n").encode("utf-8"))
    sys.exit(code)


def today():
    return tr.now_kst().date().isoformat()


def won(x):
    return f"{x:,.0f}"


def pct(x):
    return "-" if x is None else f"{x:+.2f}%"


def config():
    c = load_json(CONFIG, None)
    if c is None:
        die(f"설정 파일을 읽을 수 없음: {CONFIG}")
    return c


# ---------------------------------------------------------------- 종목·현재가
def summary(code):
    # consensus 등 부가 조회는 404가 나면 전체가 실패하므로 끈다.
    return skill("stock_summary.py", "--code", code, "--no-include-consensus", "--no-include-polling",
                 "--no-include-sosok").get("detail", {})


def resolve(query):
    """종목명 또는 6자리 코드 -> (code, name)."""
    q = query.strip()
    if re.fullmatch(r"A?[0-9A-Za-z]{6}", q) and any(ch.isdigit() for ch in q):
        code = q[-6:].upper()
        detail = summary(code)
        return code, detail.get("itemname", code)
    items = skill("search.py", "autocomplete", "--query", q).get("result", {}).get("items", [])
    items = [i for i in items if i.get("nationCode") == "KOR" and i.get("category") == "stock"]
    exact = [i for i in items if i.get("name", "").replace(" ", "").lower() == q.replace(" ", "").lower()]
    if len(exact) == 1:
        return exact[0]["code"], exact[0]["name"]
    if len(items) == 1:
        return items[0]["code"], items[0]["name"]
    if not items:
        die(f"'{q}'에 해당하는 국내 종목을 찾지 못했습니다.")
    cand = ", ".join(f"{i['name']}({i['code']})" for i in items[:8])
    die(f"'{q}'가 여러 종목과 일치합니다. 종목코드로 다시 입력하십시오: {cand}", 3)


def quote(code):
    d = summary(code)
    price = num(d.get("nowPrice"))
    if not price:
        raise RuntimeError(f"{code} 현재가 조회 실패")
    return {"code": code, "name": d.get("itemname", code), "price": price,
            "market_status": d.get("marketStatus"), "session": d.get("tradingSessionType"),
            "trade_time": d.get("tradeTime")}


# ---------------------------------------------------------------- account core
class Account:
    def __init__(self, cfg):
        self.cfg = cfg
        self.initial = float(cfg["initial_cash"])
        self.cash = self.initial
        self.pos = {}       # code -> {qty, cost, name, stop, target}
        self.trades = []
        self.realized = []  # 매도별 실현손익

    def buy(self, date, code, name, qty, price, reason, approx=False, extra=None):
        gross = qty * price
        fee = gross * self.cfg["buy_fee_pct"] / 100
        if gross + fee > self.cash + 1e-6:
            raise ValueError(f"현금 부족: 필요 {won(gross + fee)}원, 보유 {won(self.cash)}원")
        self.cash -= gross + fee
        p = self.pos.setdefault(code, {"qty": 0, "cost": 0.0, "name": name, "stop": None, "target": None})
        p["qty"] += qty
        p["cost"] += gross + fee
        t = {"date": date, "code": code, "name": name, "side": "매수", "qty": qty, "price": price,
             "fee": round(fee), "tax": 0, "reason": reason, "approx": approx}
        t.update(extra or {})
        self.trades.append(t)
        return t

    def sell(self, date, code, qty, price, reason, approx=False, extra=None):
        p = self.pos.get(code)
        if not p or p["qty"] <= 0:
            raise ValueError("보유 수량이 없습니다.")
        qty = min(qty, p["qty"])
        gross = qty * price
        fee = gross * self.cfg["sell_fee_pct"] / 100
        tax = gross * self.cfg["sell_tax_pct"] / 100
        cost_part = p["cost"] * qty / p["qty"]
        proceeds = gross - fee - tax
        self.cash += proceeds
        p["qty"] -= qty
        p["cost"] -= cost_part
        pnl = proceeds - cost_part
        self.realized.append({"date": date, "code": code, "pnl": pnl, "ret_pct": pnl / cost_part * 100})
        t = {"date": date, "code": code, "name": p["name"], "side": "매도", "qty": qty, "price": price,
             "fee": round(fee), "tax": round(tax), "reason": reason, "approx": approx,
             "pnl": round(pnl), "ret_pct": round(pnl / cost_part * 100, 2)}
        t.update(extra or {})
        self.trades.append(t)
        if p["qty"] == 0:
            del self.pos[code]
        return t

    def max_qty(self, budget, price):
        unit = price * (1 + self.cfg["buy_fee_pct"] / 100)
        return int(math.floor(min(budget, self.cash) / unit))


def equity_curve(acct_events, codes, start):
    """acct_events: [(date, cash_after, {code: qty})] 시간순 스냅샷. 일별 정규장 종가로 평가."""
    closes = {c: [(b.date, b.close) for b in pc.series(c)] for c in codes}
    dates = sorted({b.date for c in codes for b in pc.series(c) if b.date >= start and not b.approx})
    curve, i, cash, holding = [], 0, None, {}
    for d in dates:
        while i < len(acct_events) and acct_events[i][0] <= d:
            _, cash, holding = acct_events[i]
            i += 1
        if cash is None:
            continue
        val = cash + sum(q * next((v for x, v in reversed(closes[c]) if x <= d), 0) for c, q in holding.items())
        curve.append((d, val))
    return curve


def mdd(curve):
    peak, worst = None, 0.0
    for _, v in curve:
        peak = v if peak is None or v > peak else peak
        if peak:
            worst = min(worst, (v - peak) / peak * 100)
    return worst


def kospi_return(start):
    rows = [b for b in pc.series("KOSPI") if b.date >= start]
    base = [b for b in pc.series("KOSPI") if b.date <= start]
    if not rows:
        return None
    b = base[-1].close if base else rows[0].open
    return (rows[-1].close / b - 1) * 100


# ---------------------------------------------------------------- history records -> plans
def load_plans(cfg):
    """(모의투자에 쓰는 기록, 제외한 기록). 제외 기록에는 excluded 사유가 있다."""
    records = tr.load_records(HISTORY, cfg["default_entry_valid_days"])
    for r in records:
        r["excluded"] = r["excluded"] or pc.adjustment_problem(r)
    return [r for r in records if not r["excluded"]], [r for r in records if r["excluded"]]


def price_codes(cfg, led):
    """시세가 필요한 종목과 가장 이른 날짜(여유 10일)."""
    records = [r for r in tr.load_records(HISTORY) if tr.CODE_RE.match(r["code"])]
    codes = {r["code"] for r in records} | {t["code"] for t in led["trades"]}
    dates = [r["date"] for r in records] + [t["date"] for t in led["trades"]] or [today()]
    return codes, (dt.date.fromisoformat(min(dates)) - dt.timedelta(days=10)).isoformat()


# ---------------------------------------------------------------- A: agent simulation
def simulate_agent(cfg, plans=None):
    """(계좌, 사용한 기록, 참고 메모, 일별 스냅샷).

    하루를 ① 시가 매도 → ② 매수(분석일·종목코드·차수 순) → ③ 장중 청산 순서로 처리한다.
    장중 청산 대금은 체결 순서를 알 수 없으므로 같은 날 매수에 쓰지 않는다.
    plans를 주면 그 기록만으로 계산한다(screener.py의 비교용 A 계좌).
    """
    plans, excluded = load_plans(cfg) if plans is None else (plans, [])
    acct = Account(cfg)
    notes = [f"제외: {r['date']} {r['name']} — {r['excluded']}" for r in excluded]
    if not plans:
        return acct, plans, notes, []
    codes = sorted({p["code"] for p in plans})
    bars = {c: {b.date: b for b in pc.series(c)} for c in codes}
    cal = pc.calendar(codes)
    start = plans[0]["date"]
    days = sorted({d for b in bars.values() for d in b if d > start})
    orders, pending_sell, snaps = [], {}, []
    queue = {c: [p for p in plans if p["code"] == c] for c in codes}

    def set_exits(code, stop, target):
        if stop is not None:
            acct.pos[code]["stop"] = stop
        if target is not None:
            acct.pos[code]["target"] = target

    def drop_orders(code, why=None):
        for o in [x for x in orders if x["code"] == code]:
            orders.remove(o)
            if why:
                notes.append(f"{o['plan']['date']} {o['name']} {o['tranche']}차({o['type']}) 주문 취소: {why}")

    def apply(plan):
        code, v = plan["code"], plan["verdict"]
        drop_orders(code)                    # 새 기록이 이전 미체결 주문을 대체
        pending_sell.pop(code, None)
        held = code in acct.pos
        buying = v in BUY_VERDICTS and plan["entry_type"] != "없음"
        if held:
            # 지정가·돌파의 손절가·목표가는 그 조건이 충족돼야 의미가 있으므로 바로 적용하지 않는다.
            if plan["entry_type"] not in tr.CONDITIONAL:
                set_exits(code, plan["stop"], plan["target"])
            if plan["held_stop"] is not None:
                set_exits(code, plan["held_stop"], None)
        if buying:
            for i, pct_ in enumerate(cfg["agent_sizing_pct"].get(v, [])):
                if i == 0:
                    etype, price = plan["entry_type"], plan["entry_price"]
                elif plan["entry_price_2"] is not None and not held:
                    etype, price = "지정가", plan["entry_price_2"]
                else:
                    continue
                if held and etype not in tr.CONDITIONAL:
                    continue
                if etype in tr.CONDITIONAL and price is None:
                    notes.append(f"{plan['date']} {plan['name']}: {etype} 가격 없음 → {i + 1}차 주문 생략")
                    continue
                orders.append({"code": code, "name": plan["name"], "type": etype, "price": price,
                               "budget": acct.initial * pct_ / 100, "tranche": i + 1, "plan": plan,
                               "replace_only": held,
                               "expire": tr.nth_day(cal, plan["date"], plan["valid_days"])})
        elif v == "비중 축소" and held:
            pending_sell[code] = (cfg["agent_reduce_fraction"], f"{plan['date']} 비중 축소 판정")
        elif v == "매도" and held:
            pending_sell[code] = (1.0, f"{plan['date']} 매도 판정")

    def expire(od, d):
        orders.remove(od)
        notes.append(f"{d} {od['name']} {od['tranche']}차({od['type']} {won(od['price'] or 0)}): 유효기간 내 미체결 → 취소"
                     + (" (보유분의 손절가·목표가는 그대로 유지)" if od["replace_only"] else ""))

    def replace_exits(od, px, d):
        """보유 중 조건부 기록의 조건이 충족됨: 추가 매수 없이 손절가·목표가만 교체. 교체했으면 True."""
        pos, plan = acct.pos[od["code"]], od["plan"]
        # 조건 가격에 닿기 전에 기존 손절·목표가 먼저 닿는 경우는 ③에서 청산한다.
        if (od["type"] == "돌파" and pos["target"] is not None and pos["target"] <= px) or \
                (od["type"] == "지정가" and pos["stop"] is not None and pos["stop"] >= px):
            return False
        set_exits(od["code"], None if plan["held_stop"] is not None else plan["stop"], plan["target"])
        notes.append(f"{d} {od['name']}: {plan['date']} 기록의 {od['type']} {won(od['price'])}원 조건 충족 → "
                     f"추가 매수 없이 손절가 {won(pos['stop']) if pos['stop'] else '-'}원, "
                     f"목표가 {won(pos['target']) if pos['target'] else '-'}원으로 교체")
        return True

    for d in days:
        today_bars = {c: bars[c][d] for c in codes if d in bars[c]}
        entered = set()
        for code, bar in today_bars.items():
            while queue[code] and queue[code][0]["date"] < bar.start:
                apply(queue[code].pop(0))
            # ① 시가 매도
            if code in pending_sell and code in acct.pos:
                frac, why = pending_sell.pop(code)
                q = acct.pos[code]["qty"] if frac >= 1 else max(1, int(acct.pos[code]["qty"] * frac))
                acct.sell(d, code, q, bar.open, why + " → 시가 매도", bar.approx)
            p = acct.pos.get(code)
            hit = p and tr.open_exit(bar, p["stop"], p["target"])
            if hit:
                acct.sell(d, code, p["qty"], hit[0], hit[2], bar.approx)
                drop_orders(code, f"{d} 보유분 청산")
        # ② 매수
        for od in sorted((o for o in orders if o["code"] in today_bars),
                         key=lambda o: (o["plan"]["date"], o["code"], o["tranche"])):
            code, bar, plan = od["code"], today_bars[od["code"]], od["plan"]
            if od["expire"] and bar.start > od["expire"]:
                expire(od, d)
                continue
            fill = tr.entry_fill(od["type"], od["price"], bar)
            if fill is None:
                if od["expire"] and d >= od["expire"]:
                    expire(od, d)
                continue
            px = fill[0]
            orders.remove(od)
            problem = tr.fill_problem(px, plan["stop"], plan["target"])
            if problem:
                notes.append(f"{d} {od['name']} {od['tranche']}차({od['type']}): {problem}({won(px)}원) → 주문 취소")
                continue
            if od["replace_only"]:
                if replace_exits(od, px, d):
                    entered.add(code)
                continue
            q = acct.max_qty(od["budget"], px)
            if q <= 0:
                notes.append(f"{d} {od['name']} {od['tranche']}차: 현금 부족 또는 1주 가격이 배정 금액보다 커서 미체결")
                continue
            acct.buy(d, code, od["name"], q, px,
                     f"{plan['date']} {plan['verdict']} {od['tranche']}차({od['type']})"
                     + (" [추정 계획]" if plan["estimated"] else ""), bar.approx)
            acct.pos[code]["stop"], acct.pos[code]["target"] = plan["stop"], plan["target"]
            entered.add(code)
        # ③ 장중 청산
        for code, bar in today_bars.items():
            p = acct.pos.get(code)
            hit = p and tr.intraday_exit(bar, p["stop"], p["target"], code in entered)
            if hit:
                acct.sell(d, code, p["qty"], hit[0], hit[2], bar.approx)
                drop_orders(code, f"{d} 보유분 청산")
        snaps.append((d, acct.cash, {k: v["qty"] for k, v in acct.pos.items()}))
    for code in codes:  # 아직 다음 거래일이 오지 않은 기록
        for plan in queue[code]:
            apply(plan)
    for od in list(orders):
        if od["expire"]:
            expire(od, od["expire"])
            continue
        used = len([x for x in cal if x > od["plan"]["date"]])
        notes.append(f"대기 {'조건(보유분 손절가·목표가 교체)' if od['replace_only'] else '주문'}: {od['name']} "
                     f"{od['tranche']}차 {od['type']}" + (f" {won(od['price'])}원" if od["price"] else "")
                     + f" (남은 {od['plan']['valid_days'] - used}거래일)")
    for code in codes:
        first = min(p["date"] for p in plans if p["code"] == code)
        notes += gap_notes(code, next(p["name"] for p in plans if p["code"] == code), cal, first)
    return acct, plans, notes, snaps


def gap_notes(code, name, cal, first):
    after = [d for d in cal if d > first]
    if not after:
        return []
    weekly, empty = pc.gaps(code, cal, after[0], after[-1])
    notes = []
    if weekly:
        notes.append(f"⚠ {name}: 일봉이 없는 {weekly[0]}~{weekly[-1]} 중 {len(weekly)}거래일을 주봉으로 근사했습니다.")
    if empty:
        notes.append(f"⚠ {name}: 일봉 공백 {len(empty)}거래일({', '.join(empty[:5])}{' 등' if len(empty) > 5 else ''}). "
                     "이 기간의 체결·손절·목표는 반영되지 않았습니다.")
    return notes


# ---------------------------------------------------------------- B: manual ledger
def load_me(cfg):
    led = load_json(ME_LEDGER, None)
    if led is None:
        led = {"initial_cash": cfg["initial_cash"], "created": today(), "trades": []}
    return led


def replay_me(cfg, led):
    c = dict(cfg)
    c["initial_cash"] = led["initial_cash"]
    acct = Account(c)
    snaps = []
    for t in led["trades"]:
        if t["side"] == "매수":
            acct.buy(t["date"], t["code"], t["name"], t["qty"], t["price"], t.get("reason", "수동 매수"))
        else:
            acct.sell(t["date"], t["code"], t["qty"], t["price"], t.get("reason", "수동 매도"))
        snaps.append((t["date"], acct.cash, {k: v["qty"] for k, v in acct.pos.items()}))
    return acct, snaps


def cmd_trade(args, side):
    cfg = config()
    code, name = resolve(args.query)
    manual = args.price is not None
    if manual and args.price <= 0:
        die("가격(--price)은 0보다 커야 합니다.", 2)
    try:
        q = quote(code)
    except Exception as e:  # noqa: BLE001  지정가가 있으면 시세 조회 실패해도 기록 가능
        if not manual:
            raise
        q = {"code": code, "name": name, "price": None, "market_status": None, "session": None, "trade_time": None}
        out(f"참고: 현재가 조회 실패({e}) — 지정한 가격으로만 기록합니다.")
    led = load_me(cfg)
    acct, _ = replay_me(cfg, led)
    price = float(args.price) if manual else q["price"]
    if side == "매수":
        if args.qty:
            qty = args.qty
        elif args.amount:
            qty = acct.max_qty(args.amount, price)
        else:
            die("수량(--qty) 또는 금액(--amount)을 지정하십시오.", 2)
        if qty <= 0:
            die(f"금액이 1주 가격({won(price)}원)보다 작거나 현금이 부족합니다. 현금 {won(acct.cash)}원", 2)
        try:
            t = acct.buy(today(), code, q["name"], qty, price, "수동 매수")
        except ValueError as e:
            die(str(e), 2)
    else:
        held = acct.pos.get(code, {}).get("qty", 0)
        if held <= 0:
            die(f"{q['name']}({code}) 보유 수량이 없습니다.", 2)
        qty = held if args.all else (args.qty or 0)
        if qty <= 0:
            die("수량(--qty) 또는 --all을 지정하십시오.", 2)
        if qty > held:
            die(f"보유 수량({held}주)보다 많이 팔 수 없습니다.", 2)
        t = acct.sell(today(), code, qty, price, "수동 매도")
    t.update({"recorded_at": tr.now_kst().replace(tzinfo=None).isoformat(timespec="seconds"),
              "market_status": q["market_status"], "session": q["session"], "quote_time": q["trade_time"],
              "price_source": "지정가" if manual else "현재가", "quote_price": q["price"]})
    led["trades"].append({k: v for k, v in t.items() if k not in ("approx",)})
    save_json(ME_LEDGER, led)
    update_prices([code, "KOSPI"])
    closed = not manual and q["market_status"] != "OPEN"
    out(f"[모의 {side}{' · 지정가' if manual else ''}] {q['name']}({code}) {qty}주 × {won(price)}원 = {won(qty * price)}원"
        f" | 수수료 {won(t['fee'])}원" + (f" 세금 {won(t['tax'])}원" if t["tax"] else "")
        + (f" | 실현손익 {won(t['pnl'])}원 ({t['ret_pct']:+.2f}%)" if side == "매도" else "")
        + f" | 남은 현금 {won(acct.cash)}원")
    if closed:
        out(f"참고: 시장 상태 {q['market_status']}({q['session']}) — 장중이 아니므로 마지막 체결가로 기록했습니다.")
    if manual and q["price"]:
        diff = (price / q["price"] - 1) * 100
        out(f"참고: 지정한 가격으로 기록했습니다(조회 시점 현재가 {won(q['price'])}원 대비 {diff:+.2f}%). "
            "실제 체결 가능 여부는 확인하지 않습니다.")


# ---------------------------------------------------------------- report
def mark(acct, code):
    """평가 가격: 마지막 정규장 종가. 그 뒤에 산 종목이면 현재가(실패 시 체결가)."""
    bars = pc.series(code)
    last_trade = [t for t in acct.trades if t["code"] == code][-1]
    if bars and bars[-1].date >= last_trade["date"]:
        return bars[-1].close, bars[-1].date
    try:
        return quote(code)["price"], "현재가"
    except Exception:  # noqa: BLE001
        return last_trade["price"], "체결가"


def equity(acct, marks):
    return acct.cash + sum(p["qty"] * marks[c][0] for c, p in acct.pos.items())


def section(title, acct, snaps, start, marks, extra_notes=()):
    lines = [f"## {title}", ""]
    if start is None:
        lines += ["거래 기록이 없습니다.", "", *[f"- {n}" for n in extra_notes], ""]
        return "\n".join(lines)
    held_val, rows = 0.0, []
    for code, p in sorted(acct.pos.items(), key=lambda kv: kv[1]["name"]):
        px, when = marks[code]
        val = p["qty"] * px
        held_val += val
        avg = p["cost"] / p["qty"]
        rows.append(f"| {p['name']}({code}) | {p['qty']:,} | {won(avg)} | {won(px)} ({when}) | {won(val)} | "
                    f"{pct((px / avg - 1) * 100)} | {won(p['stop']) if p.get('stop') else '-'} | "
                    f"{won(p['target']) if p.get('target') else '-'} |")
    value = acct.cash + held_val
    realized = sum(r["pnl"] for r in acct.realized)
    wins = sum(1 for r in acct.realized if r["pnl"] > 0)
    curve = equity_curve(snaps, set(acct.pos) | {t["code"] for t in acct.trades}, start)
    k = kospi_return(start)
    total = (value / acct.initial - 1) * 100
    lines += [
        f"- 기간: {start} ~ {today()}",
        f"- 평가금액 **{won(value)}원** (초기 {won(acct.initial)}원) → 총수익률 **{pct(total)}**",
        f"- 현금 {won(acct.cash)}원 / 보유 평가 {won(held_val)}원 / 실현손익 {won(realized)}원",
        f"- 매도 {len(acct.realized)}회 중 수익 {wins}회" + (f" (승률 {wins / len(acct.realized) * 100:.0f}%)" if acct.realized else ""),
        f"- 최대낙폭(MDD, 일별 종가 기준): {pct(mdd(curve)) if curve else '-'}",
        f"- 같은 기간 KOSPI: {pct(k)}" + (f" → 초과수익 {pct(total - k)}" if k is not None else " (데이터 없음)"),
        "",
    ]
    if rows:
        lines += ["| 종목 | 수량 | 평균단가 | 평가가격(기준) | 평가금액 | 수익률 | 손절가 | 목표가 |",
                  "|---|---|---|---|---|---|---|---|", *rows, ""]
    else:
        lines += ["보유 종목 없음", ""]
    if acct.trades:
        lines += ["### 거래 내역", "", "| 날짜 | 구분 | 종목 | 수량 | 가격 | 손익 | 사유 |", "|---|---|---|---|---|---|---|"]
        for t in acct.trades[-30:]:
            pnl = f"{won(t['pnl'])} ({t['ret_pct']:+.2f}%)" if "pnl" in t else ""
            lines.append(f"| {t['date']} | {t['side']} | {t['name']} | {t['qty']:,} | {won(t['price'])} | {pnl} | "
                         f"{t['reason']}{' ⚠주봉근사' if t.get('approx') else ''} |")
        if len(acct.trades) > 30:
            lines.append(f"\n(최근 30건만 표시, 전체 {len(acct.trades)}건)")
        lines.append("")
    if extra_notes:
        lines += ["### 참고", "", *[f"- {n}" for n in extra_notes], ""]
    return "\n".join(lines)


def cmd_report(args):
    cfg = config()
    led = load_me(cfg)
    codes, need_from = price_codes(cfg, led)
    failed, warnings = ([], []) if args.no_update else update_prices(codes | {"KOSPI"}, need_from)
    want_you = args.account in ("all", "you")
    want_me = args.account in ("all", "me")
    kospi = pc.series("KOSPI")
    parts = [f"# 모의 투자 현황 ({today()})", "",
             f"> 시세 기준: 확정 봉 {kospi[-1].date if kospi else '없음'}까지. {HOURS_NOTE}", ""]
    if warnings:
        parts += [*[f"> ⚠ {w}" for w in warnings], ""]

    a_acct = None
    if want_you:
        a_acct, plans, notes, a_snaps = simulate_agent(cfg)
        a_marks = {c: mark(a_acct, c) for c in a_acct.pos}
        n = list(notes)
        est = sum(1 for p in plans if p["estimated"])
        if est:
            n.insert(0, f"구조화 실행 계획이 없는 예전 기록 {est}건은 '다음 거래일 시가 즉시 매수 + 기준가 대비 목표/손절 %'로 추정했습니다.")
        unknown = sum(1 for p in plans if p["time_unknown"])
        if unknown:
            n.append(f"작성 시각 미확인: recorded_at 도입 전 기록 {unknown}건은 소급 여부를 확인하지 못한 채 포함했습니다.")
        n.append("체결 규칙: 즉시=다음 거래일 시가 / 지정가=저가가 닿으면 min(시가, 지정가) / 돌파=고가가 닿으면 max(시가, 돌파가). "
                 "같은 봉에서 손절·목표가 모두 닿으면 손절로 처리, 매수 당일에는 손절만 판정합니다.")
        parts.append(section("A. 에이전트 계좌 (you) — aggressive-strategist 계획 자동 시뮬레이션",
                             a_acct, a_snaps, plans[0]["date"] if plans else None, a_marks, n))
    if want_me:
        m_acct, m_snaps = replay_me(cfg, led)
        m_marks = {c: mark(m_acct, c) for c in m_acct.pos}
        start = led["trades"][0]["date"] if led["trades"] else None
        m_notes = [f"⚠ {c}: 가격 조정 확인 필요 — 장부의 수량·가격은 자동으로 바꾸지 않습니다."
                   for c in sorted({t["code"] for t in led["trades"]})
                   if any(not a["acknowledged"] and any(t["code"] == c and t["date"] <= a["last_cached"]
                                                        for t in led["trades"])
                          for a in pc.load_cache(c)["adjustments"])]
        parts.append(section("B. 내 계좌 (me) — /buy, /sell 수동 매매", m_acct, m_snaps, start, m_marks, m_notes))
    if want_you and want_me and plans and led["trades"]:
        parts += ["## A vs B", "",
                  f"- 에이전트 {pct((equity(a_acct, a_marks) / a_acct.initial - 1) * 100)} vs "
                  f"나 {pct((equity(m_acct, m_marks) / m_acct.initial - 1) * 100)} "
                  f"(시작일이 다를 수 있으므로 각 계좌의 KOSPI 대비 초과수익도 함께 보십시오)", ""]
    if failed:
        parts += ["> 가격 갱신 실패(캐시 사용): " + "; ".join(failed), ""]
    report = "\n".join(parts)
    if a_acct is not None:
        save_json(AGENT_DIR / "trades.json", a_acct.trades)
    PORT.mkdir(parents=True, exist_ok=True)
    (PORT / f"portfolio({today()})-{args.account}.md").write_text(report, encoding="utf-8")
    out(report)


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    up = sub.add_parser("update-prices")
    up.add_argument("--codes", nargs="*")
    qp = sub.add_parser("quote")
    qp.add_argument("--query", required=True)
    for name in ("buy", "sell"):
        p = sub.add_parser(name)
        p.add_argument("--query", required=True)
        p.add_argument("--qty", type=int)
        p.add_argument("--price", type=float, help="체결가 지정(원). 생략하면 현재가")
        if name == "buy":
            p.add_argument("--amount", type=float)
        else:
            p.add_argument("--all", action="store_true")
    rp = sub.add_parser("report")
    rp.add_argument("--account", choices=["all", "me", "you"], default="all")
    rp.add_argument("--no-update", action="store_true")
    ak = sub.add_parser("ack-adjustment", help="가격 조정 경고 확인: 기록의 가격이 그대로 유효할 때만")
    ak.add_argument("--code", required=True)
    a = ap.parse_args()

    if a.cmd == "update-prices":
        cfg = config()
        codes, need_from = price_codes(cfg, load_me(cfg))
        codes = set(a.codes or codes) | {"KOSPI"}
        failed, warnings = update_prices(codes, need_from)
        out(f"가격 캐시 갱신: {len(codes) - len(failed)}개 성공, {len(failed)}개 실패")
        for w in warnings:
            out(f"⚠ {w}")
        if failed:
            out("가격 갱신 실패(기존 캐시 사용): " + "; ".join(failed))
    elif a.cmd == "ack-adjustment":
        out(f"{a.code}: 가격 조정 경고 {pc.acknowledge(a.code)}건을 확인 처리했습니다.")
    elif a.cmd == "quote":
        code, _ = resolve(a.query)
        out(json.dumps(quote(code), ensure_ascii=False))
    elif a.cmd == "buy":
        cmd_trade(a, "매수")
    elif a.cmd == "sell":
        cmd_trade(a, "매도")
    elif a.cmd == "report":
        cmd_report(a)


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        die(str(e))
