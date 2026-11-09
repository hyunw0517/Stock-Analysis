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

가격 데이터는 .claude/skills/naverstock-web-api 스킬(읽기 전용)을 호출하며,
일봉은 약 1개월치만 제공되므로 portfolio/prices/ 에 누적 캐시한다. 캐시 이전 구간은 주봉으로 근사(approx)한다.
"""
import argparse
import datetime as dt
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / ".claude" / "skills" / "naverstock-web-api" / "scripts"
CONFIG = Path(__file__).with_name("paper_trade_config.json")
PORT = Path(os.environ.get("PAPER_TRADE_DIR") or ROOT / "portfolio")  # 테스트 시 다른 폴더로 교체 가능
PRICES = PORT / "prices"
ME_LEDGER = PORT / "me" / "ledger.json"
AGENT_DIR = PORT / "agent"
HISTORY = Path(os.environ.get("PAPER_TRADE_HISTORY") or ROOT / "history")

NAME_RE = re.compile(r"^(?P<stock>.+)\((?P<date>\d{4}-\d{2}-\d{2})\)\.md$")
BUY_VERDICTS = ("적극 매수", "분할 매수")


# ---------------------------------------------------------------- utils
def out(text):
    sys.stdout.buffer.write((text + "\n").encode("utf-8"))
    sys.stdout.flush()


def die(msg, code=1):
    sys.stderr.buffer.write(("오류: " + msg + "\n").encode("utf-8"))
    sys.exit(code)


def num(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).replace(",", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def norm_date(s):
    s = str(s).strip()
    if re.fullmatch(r"\d{8}", s):
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return s[:10]


def today():
    return dt.date.today().isoformat()


def won(x):
    return f"{x:,.0f}"


def pct(x):
    return "-" if x is None else f"{x:+.2f}%"


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def config():
    c = load_json(CONFIG, None)
    if c is None:
        die(f"설정 파일을 읽을 수 없음: {CONFIG}")
    return c


# ---------------------------------------------------------------- skill calls
def skill(script, *args):
    proc = subprocess.run([sys.executable, str(SKILL / script), *args], cwd=str(ROOT),
                          capture_output=True, timeout=60)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError(f"{script} {' '.join(args)} 실패: {err[-1] if err else proc.returncode}")
    return json.loads(proc.stdout.decode("utf-8"))


def resolve(query):
    """종목명 또는 6자리 코드 -> (code, name)."""
    q = query.strip()
    if re.fullmatch(r"A?[0-9A-Za-z]{6}", q) and any(ch.isdigit() for ch in q):
        code = q[-6:].upper()
        detail = skill("stock_summary.py", "--code", code).get("detail", {})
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
    d = skill("stock_summary.py", "--code", code).get("detail", {})
    price = num(d.get("nowPrice"))
    if not price:
        raise RuntimeError(f"{code} 현재가 조회 실패")
    return {"code": code, "name": d.get("itemname", code), "price": price,
            "market_status": d.get("marketStatus"), "session": d.get("tradingSessionType"),
            "trade_time": d.get("tradeTime")}


# ---------------------------------------------------------------- price cache
def cache_path(code):
    return PRICES / f"{code}.json"


def update_code(code):
    c = load_json(cache_path(code), {"code": code, "daily": {}, "weekly": {}})
    if code == "KOSPI":
        rows = []
        for page in ("1", "2"):  # page-size는 60까지만 허용됨(80부터 HTTP 400) → 2페이지 약 120거래일
            rows += skill("marketindex.py", "index-prices", "--code", "KOSPI", "--page", page, "--page-size", "60")
        for r in rows:
            c["daily"][norm_date(r["localTradedAt"])] = [num(r["openPrice"]), num(r["highPrice"]),
                                                         num(r["lowPrice"]), num(r["closePrice"])]
    else:
        for ptype, key in (("month", "daily"), ("year", "weekly")):
            rows = skill("stock_detail_pages.py", "chart-prices", "--code", code,
                         "--period-type", ptype).get("priceInfos", [])
            for r in rows:
                c[key][norm_date(r["localDate"])] = [num(r["openPrice"]), num(r["highPrice"]),
                                                     num(r["lowPrice"]), num(r["closePrice"])]
    c["updated"] = dt.datetime.now().isoformat(timespec="seconds")
    save_json(cache_path(code), c)


def update_prices(codes, quiet=False):
    failed = []
    for code in sorted(set(codes)):
        try:
            update_code(code)
        except Exception as e:  # noqa: BLE001 - 네트워크 실패는 캐시로 계속 진행
            failed.append(f"{code}: {e}")
    if failed and not quiet:
        out("가격 갱신 실패(기존 캐시 사용): " + "; ".join(failed))
    return failed


def series(code):
    """[(date, o, h, l, c, approx)] 날짜순. 일봉 캐시 이전 구간은 주봉(approx=True)으로 채움."""
    c = load_json(cache_path(code), {"daily": {}, "weekly": {}})
    daily = {d: v for d, v in c.get("daily", {}).items() if all(x is not None for x in v)}
    first = min(daily) if daily else "9999-12-31"
    rows = [(d, *v, False) for d, v in daily.items()]
    rows += [(d, *v, True) for d, v in c.get("weekly", {}).items()
             if d < first and all(x is not None for x in v)]
    return sorted(rows)


def last_close(code, on_or_before=None):
    rows = [r for r in series(code) if on_or_before is None or r[0] <= on_or_before]
    return rows[-1][4] if rows else None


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
    """acct_events: [(date, cash_after, {code: qty})] 시간순 스냅샷. 일별 종가로 평가."""
    dates = sorted({r[0] for c in codes for r in series(c) if r[0] >= start and not r[5]})
    curve, i, cash, holding = [], 0, None, {}
    for d in dates:
        while i < len(acct_events) and acct_events[i][0] <= d:
            _, cash, holding = acct_events[i]
            i += 1
        if cash is None:
            continue
        val = cash + sum(q * (last_close(c, d) or 0) for c, q in holding.items())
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
    rows = [r for r in series("KOSPI") if r[0] >= start]
    base = [r for r in series("KOSPI") if r[0] <= start]
    if not rows:
        return None
    b = base[-1][4] if base else rows[0][1]
    return (rows[-1][4] / b - 1) * 100


# ---------------------------------------------------------------- history records -> plans
def frontmatter(path):
    text = path.read_text(encoding="utf-8").lstrip("﻿")
    lines = text.splitlines()
    fm = {}
    if lines and lines[0].strip() == "---":
        for line in lines[1:]:
            if line.strip() == "---":
                break
            if ":" in line and not line.lstrip().startswith("#"):
                k, _, v = line.partition(":")
                fm[k.strip()] = v.split("#")[0].strip()
    return fm


def load_plans(cfg):
    plans = []
    if not HISTORY.is_dir():
        return plans
    for p in HISTORY.glob("*.md"):
        m = NAME_RE.match(p.name)
        if not m:
            continue
        fm = frontmatter(p)
        code = fm.get("ticker", "unknown")
        if not re.fullmatch(r"[0-9A-Z]{6}", code or ""):
            continue
        ref = num(fm.get("reference_price"))
        verdict = fm.get("verdict", "")
        etype = fm.get("entry_type")
        estimated = etype is None
        if estimated:  # 구조화 계획 도입 전 기록: 기준가와 % 값으로 추정
            etype = "즉시" if verdict in BUY_VERDICTS else "없음"
        stop, target = num(fm.get("stop_price")), num(fm.get("target_price"))
        if stop is None and ref and num(fm.get("stop_loss_pct")) is not None:
            stop = ref * (1 + num(fm["stop_loss_pct"]) / 100)
        if target is None and ref and num(fm.get("target_return_pct")) is not None:
            target = ref * (1 + num(fm["target_return_pct"]) / 100)
        plans.append({
            "date": fm.get("analysis_date", m.group("date")), "code": code,
            "name": fm.get("stock", m.group("stock")), "verdict": verdict, "entry_type": etype,
            "entry_price": num(fm.get("entry_price")), "entry_price_2": num(fm.get("entry_price_2")),
            "stop": stop, "target": target, "estimated": estimated,
            "valid_days": int(num(fm.get("entry_valid_days")) or cfg["default_entry_valid_days"]),
        })
    return sorted(plans, key=lambda x: (x["date"], x["name"]))


# ---------------------------------------------------------------- A: agent simulation
def simulate_agent(cfg):
    plans = load_plans(cfg)
    acct = Account(cfg)
    if not plans:
        return acct, plans, [], []
    start = plans[0]["date"]
    bars = {c: {r[0]: r for r in series(c)} for c in {p["code"] for p in plans}}
    days = sorted({d for b in bars.values() for d in b if d > start})
    orders, pending_sell, notes, snaps = [], {}, [], []
    queue = list(plans)

    def apply(plan):
        code = plan["code"]
        orders[:] = [o for o in orders if o["code"] != code]   # 새 기록이 이전 미체결 주문을 대체
        pending_sell.pop(code, None)
        held = code in acct.pos
        if held:
            if plan["stop"] is not None:
                acct.pos[code]["stop"] = plan["stop"]
            if plan["target"] is not None:
                acct.pos[code]["target"] = plan["target"]
        v = plan["verdict"]
        if v in BUY_VERDICTS and not held and plan["entry_type"] != "없음":
            sizing = cfg["agent_sizing_pct"].get(v, [])
            for i, pct_ in enumerate(sizing):
                if i == 0:
                    etype, price = plan["entry_type"], plan["entry_price"]
                elif plan["entry_price_2"] is not None:
                    etype, price = "지정가", plan["entry_price_2"]
                else:
                    continue
                if etype in ("지정가", "돌파") and price is None:
                    notes.append(f"{plan['date']} {plan['name']}: {etype} 가격 없음 → {i + 1}차 주문 생략")
                    continue
                orders.append({"code": code, "name": plan["name"], "type": etype, "price": price,
                               "budget": acct.initial * pct_ / 100, "left": plan["valid_days"],
                               "tranche": i + 1, "plan": plan})
        elif v == "비중 축소" and held:
            pending_sell[code] = (cfg["agent_reduce_fraction"], f"{plan['date']} 비중 축소 판정")
        elif v == "매도" and held:
            pending_sell[code] = (1.0, f"{plan['date']} 매도 판정")

    for d in days:
        while queue and queue[0]["date"] < d:
            apply(queue.pop(0))
        for code, b in bars.items():
            bar = b.get(d)
            if not bar:
                continue
            _, o, h, lo, c, approx = bar
            if code in pending_sell and code in acct.pos:
                frac, why = pending_sell.pop(code)
                q = acct.pos[code]["qty"] if frac >= 1 else max(1, int(acct.pos[code]["qty"] * frac))
                acct.sell(d, code, q, o, why + " → 시가 매도", approx)
            filled_today = False
            for od in [x for x in orders if x["code"] == code]:
                px = None
                if od["type"] == "즉시":
                    px = o
                elif od["type"] == "지정가" and lo <= od["price"]:
                    px = min(o, od["price"])
                elif od["type"] == "돌파" and h >= od["price"]:
                    px = max(o, od["price"])
                if px is not None:
                    q = acct.max_qty(od["budget"], px)
                    orders.remove(od)
                    if q <= 0:
                        notes.append(f"{d} {od['name']} {od['tranche']}차: 현금 부족으로 미체결")
                        continue
                    acct.buy(d, code, od["name"], q, px,
                             f"{od['plan']['date']} {od['plan']['verdict']} {od['tranche']}차({od['type']})"
                             + (" [추정 계획]" if od["plan"]["estimated"] else ""), approx)
                    acct.pos[code]["stop"] = od["plan"]["stop"]
                    acct.pos[code]["target"] = od["plan"]["target"]
                    filled_today = True
                else:
                    od["left"] -= 1
                    if od["left"] <= 0:
                        orders.remove(od)
                        notes.append(f"{d} {od['name']} {od['tranche']}차({od['type']} {won(od['price'] or 0)}): "
                                     f"유효기간 내 미체결 → 취소")
            p = acct.pos.get(code)
            if p:
                s, t = p.get("stop"), p.get("target")
                hit = None
                if s and o <= s and not filled_today:
                    hit = (o, "손절(갭하락, 시가)")
                elif s and lo <= s:
                    hit = (s, "손절")
                elif t and not filled_today and o >= t:
                    hit = (o, "목표 도달(갭상승, 시가)")
                elif t and not filled_today and h >= t:
                    hit = (t, "목표 도달")
                if hit:
                    acct.sell(d, code, p["qty"], hit[0], hit[1], approx)
                    orders[:] = [x for x in orders if x["code"] != code]
        snaps.append((d, acct.cash, {k: v["qty"] for k, v in acct.pos.items()}))
    while queue:  # 아직 다음 거래일이 오지 않은 기록
        apply(queue.pop(0))
    for od in orders:
        notes.append(f"대기 주문: {od['name']} {od['tranche']}차 {od['type']}"
                     + (f" {won(od['price'])}원" if od["price"] else "") + f" (남은 {od['left']}거래일)")
    return acct, plans, notes, snaps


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
    t.update({"recorded_at": dt.datetime.now().isoformat(timespec="seconds"),
              "market_status": q["market_status"], "session": q["session"], "quote_time": q["trade_time"],
              "price_source": "지정가" if manual else "현재가", "quote_price": q["price"]})
    led["trades"].append({k: v for k, v in t.items() if k not in ("approx",)})
    save_json(ME_LEDGER, led)
    try:
        update_prices([code, "KOSPI"], quiet=True)
    except Exception:  # noqa: BLE001
        pass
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
def section(title, acct, snaps, start, live, extra_notes=()):
    lines = [f"## {title}", ""]
    if start is None:
        lines += ["거래 기록이 없습니다.", ""]
        return "\n".join(lines)
    held_val, rows = 0.0, []
    for code, p in sorted(acct.pos.items(), key=lambda kv: kv[1]["name"]):
        px = live.get(code) or last_close(code) or 0
        val = p["qty"] * px
        held_val += val
        avg = p["cost"] / p["qty"]
        rows.append(f"| {p['name']}({code}) | {p['qty']:,} | {won(avg)} | {won(px)} | {won(val)} | "
                    f"{pct((px / avg - 1) * 100)} | {won(p['stop']) if p.get('stop') else '-'} | "
                    f"{won(p['target']) if p.get('target') else '-'} |")
    equity = acct.cash + held_val
    realized = sum(r["pnl"] for r in acct.realized)
    wins = sum(1 for r in acct.realized if r["pnl"] > 0)
    curve = equity_curve(snaps, set(acct.pos) | {t["code"] for t in acct.trades}, start)
    k = kospi_return(start)
    total = (equity / acct.initial - 1) * 100
    lines += [
        f"- 기간: {start} ~ {today()}",
        f"- 평가금액 **{won(equity)}원** (초기 {won(acct.initial)}원) → 총수익률 **{pct(total)}**",
        f"- 현금 {won(acct.cash)}원 / 보유 평가 {won(held_val)}원 / 실현손익 {won(realized)}원",
        f"- 매도 {len(acct.realized)}회 중 수익 {wins}회" + (f" (승률 {wins / len(acct.realized) * 100:.0f}%)" if acct.realized else ""),
        f"- 최대낙폭(MDD, 일별 종가 기준): {pct(mdd(curve)) if curve else '-'}",
        f"- 같은 기간 KOSPI: {pct(k)}" + (f" → 초과수익 {pct(total - k)}" if k is not None else " (데이터 없음)"),
        "",
    ]
    if rows:
        lines += ["| 종목 | 수량 | 평균단가 | 현재가 | 평가금액 | 수익률 | 손절가 | 목표가 |",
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
    plans = load_plans(cfg)
    codes = {p["code"] for p in plans} | {t["code"] for t in led["trades"]}
    failed = [] if args.no_update else update_prices(codes | {"KOSPI"}, quiet=True)
    want_you = args.account in ("all", "you")
    want_me = args.account in ("all", "me")
    parts, live = [f"# 모의 투자 현황 ({today()})", ""], {}

    a_acct = a_snaps = None
    if want_you:
        a_acct, plans, notes, a_snaps = simulate_agent(cfg)
    if want_me:
        m_acct, m_snaps = replay_me(cfg, led)
    held = set(a_acct.pos if a_acct else {}) | set(m_acct.pos if want_me else {})
    for code in held:
        try:
            live[code] = quote(code)["price"]
        except Exception:  # noqa: BLE001
            pass

    if want_you:
        est = sum(1 for p in plans if p["estimated"])
        n = list(notes)
        if est:
            n.insert(0, f"구조화 실행 계획이 없는 예전 기록 {est}건은 '다음 거래일 시가 즉시 매수 + 기준가 대비 목표/손절 %'로 추정했습니다.")
        n.append("체결 규칙: 즉시=다음 거래일 시가 / 지정가=저가가 닿으면 min(시가, 지정가) / 돌파=고가가 닿으면 max(시가, 돌파가). "
                 "같은 봉에서 손절·목표가 모두 닿으면 손절로 처리, 매수 당일에는 손절만 판정합니다.")
        parts.append(section("A. 에이전트 계좌 (you) — aggressive-strategist 계획 자동 시뮬레이션",
                             a_acct, a_snaps, plans[0]["date"] if plans else None, live, n))
    if want_me:
        start = led["trades"][0]["date"] if led["trades"] else None
        parts.append(section("B. 내 계좌 (me) — /buy, /sell 수동 매매", m_acct, m_snaps, start, live))
    if want_you and want_me and plans and led["trades"]:
        a_eq = a_acct.cash + sum(p["qty"] * (live.get(c) or last_close(c) or 0) for c, p in a_acct.pos.items())
        m_eq = m_acct.cash + sum(p["qty"] * (live.get(c) or last_close(c) or 0) for c, p in m_acct.pos.items())
        parts += ["## A vs B", "",
                  f"- 에이전트 {pct((a_eq / a_acct.initial - 1) * 100)} vs 나 {pct((m_eq / m_acct.initial - 1) * 100)} "
                  f"(시작일이 다를 수 있으므로 각 계좌의 KOSPI 대비 초과수익도 함께 보십시오)", ""]
    if failed:
        parts += ["> 가격 갱신 실패(캐시 사용): " + "; ".join(failed), ""]
    report = "\n".join(parts)
    if a_acct is not None:
        AGENT_DIR.mkdir(parents=True, exist_ok=True)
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
    a = ap.parse_args()

    if a.cmd == "update-prices":
        cfg = config()
        codes = a.codes or ({p["code"] for p in load_plans(cfg)} | {t["code"] for t in load_me(cfg)["trades"]})
        failed = update_prices(set(codes) | {"KOSPI"})
        out(f"가격 캐시 갱신: {len(set(codes)) + 1 - len(failed)}개 성공, {len(failed)}개 실패")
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
    main()
