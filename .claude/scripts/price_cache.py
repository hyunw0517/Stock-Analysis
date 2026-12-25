"""네이버 시세 조회와 확정 봉 캐시(portfolio/prices/).

- 종목 일봉: daily-prices-v2(최근 100거래일). 더 오래된 구간은 chart-prices --range 로 받는다.
- KOSPI 일봉: marketindex.py chart --range (index-prices는 2026-12 현재 404).
- 고가·저가에는 시간외 거래(20:00까지)가 포함된다. 정규장 종가는 v2의 regularMarketClosingPrice다.
- 당일 봉은 20:30 이후에만 확정 봉으로 저장한다.
- 정규장만의 시가·고가·저가는 최근 5거래일 분봉에서만 구할 수 있어, 갱신할 때마다 캐시의 regular 필드에 쌓는다.
  지금은 저장과 누락 경고만 하고 체결·채점에는 쓰지 않는다.
"""
import datetime as dt
import json
import math
import os
import subprocess
import sys
from pathlib import Path

import trade_rules as tr

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / ".claude" / "skills" / "naverstock-web-api" / "scripts"
PORT = Path(os.environ.get("PAPER_TRADE_DIR") or ROOT / "portfolio")  # 테스트 시 다른 폴더로 교체 가능
PRICES = PORT / "prices"
CONFIRM_TIME = dt.time(20, 30)
REF_TOLERANCE = 1.35  # 하루 가격제한폭(±30%)으로는 설명할 수 없는 차이


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as e:
        # 손상된 파일을 빈 값으로 취급하면 장부를 덮어쓰거나 틀린 계산을 하게 된다.
        raise RuntimeError(f"{path} 를 읽을 수 없습니다: {e}") from e


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# ---------------------------------------------------------------- 스킬 호출
def skill(script, *args):
    proc = subprocess.run([sys.executable, str(SKILL / script), *args], cwd=str(ROOT),
                          capture_output=True, timeout=60)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError(f"{script} {' '.join(args)} 실패: {err[-1] if err else proc.returncode}")
    return json.loads(proc.stdout.decode("utf-8"))


def iso(s):
    s = str(s).strip()
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if s[:8].isdigit() else s[:10]


def bar_values(o, h, l, c, regular=None):
    """[시가, 고가, 저가, 종가(시간외 포함), 정규장 종가]. 거래가 없던 행(0 또는 빈 값)은 None."""
    o, h, l, c, regular = (tr.num(x) for x in (o, h, l, c, regular))
    if None in (o, h, l, c) or min(o, h, l, c) <= 0:
        return None
    if not l <= min(o, c) <= max(o, c) <= h:
        raise RuntimeError(f"일봉 값이 서로 맞지 않음(시가 {o}, 고가 {h}, 저가 {l}, 종가 {c})")
    return [o, h, l, c, regular if regular and regular > 0 else None]


def chart_rows(payload):
    rows = {}
    for r in payload.get("priceInfos", []):
        v = bar_values(r["openPrice"], r["highPrice"], r["lowPrice"], r["closePrice"])
        if v:
            rows[iso(r["localDate"])] = v
    return rows


def v2_payload(code):
    return skill("stock_detail_pages.py", "daily-prices-v2", "--code", code, "--size", "100")


def parse_v2(code, payload):
    """(일봉 dict, 응답에 담긴 첫 날짜)."""
    rows, dates = {}, []
    for r in payload["items"]:
        d = iso(r["tradingDateKst"])
        dates.append(d)
        v = bar_values(r["openingPrice"], r["highPrice"], r["lowPrice"], r["closingPrice"],
                       r["regularMarketClosingPrice"])
        if v:
            rows[d] = v
    if not rows:
        raise RuntimeError(f"{code} 일봉 응답이 비어 있음")
    return rows, min(dates)


def fetch_v2(code):
    return parse_v2(code, v2_payload(code))


def months_back(need_from, now):
    days = (now.date() - dt.date.fromisoformat(need_from)).days
    return str(max(1, min(60, math.ceil(days / 28) + 1)))


def fetch_daily(code, need_from, now):
    """(일봉 dict, 빠짐없이 받은 첫 날짜)."""
    rng = months_back(need_from, now)
    if code == "KOSPI":
        rows = chart_rows(skill("marketindex.py", "chart", "--code", "KOSPI", "--period-type", "month", "--range", rng))
        if not rows:
            raise RuntimeError("KOSPI 일봉 응답이 비어 있음")
        return {d: [*v[:4], v[3]] for d, v in rows.items()}, min(rows)
    rows, first = fetch_v2(code)
    if need_from < first:
        older = chart_rows(skill("stock_detail_pages.py", "chart-prices", "--code", code,
                                 "--period-type", "month", "--range", rng))
        rows = {**older, **rows}
        first = min(first, *older) if older else first
    return rows, first


def fetch_weekly(code):
    if code == "KOSPI":
        return {}
    rows = chart_rows(skill("stock_detail_pages.py", "chart-prices", "--code", code, "--period-type", "year"))
    return {d: v[:4] for d, v in rows.items()}


# ---------------------------------------------------------------- 정규장 가격
def fetch_sessions():
    """최근 5거래일의 정규장 시간 {날짜: (시작, 끝)}. 개장이 늦춰지는 날이 있어 지수 차트에서 날짜별로 읽는다."""
    infos = skill("marketindex.py", "chart", "--code", "KOSPI", "--period-type", "week")["marketTimeInfos"]
    return {iso(d): (v["openTime"], v["closeTime"]) for d, v in infos.items()}


def fetch_minutes(code):
    """최근 5거래일의 10분봉 {날짜: [봉]}. 시간외 거래(20:00까지)도 들어 있다."""
    payload = skill("stock_detail_pages.py", "chart-prices", "--code", code, "--period-type", "week")
    return {iso(d): rows for d, rows in payload["priceInfos"].items()}


def regular_bars(minutes, sessions, daily, now):
    """({날짜: [시가, 고가, 저가, 종가]}, 저장하지 않은 이유 목록). 확정된 날만, 일봉과 맞을 때만 담는다."""
    out, problems = {}, []
    for d, bars in sorted(minutes.items()):
        if not confirmed(d, now) or d not in daily:
            continue
        if d not in sessions:
            problems.append(f"{d} 정규장 시간 확인 불가")
            continue
        start, end = sessions[d]
        bars = sorted((b for b in bars if start <= b["localDateTime"] <= end), key=lambda b: b["localDateTime"])
        if not bars:
            problems.append(f"{d} 정규장 분봉 없음")
            continue
        o, c = float(bars[0]["openPrice"]), float(bars[-1]["currentPrice"])
        h, l = float(max(b["highPrice"] for b in bars)), float(min(b["lowPrice"] for b in bars))
        _, day_high, day_low, _, close = daily[d]
        if close is None or c != close:
            problems.append(f"{d} 정규장 종가 불일치(분봉 {c:,.10g}, 일봉 {close or 0:,.10g})")
        elif h > day_high or l < day_low or not l <= min(o, c) <= max(o, c) <= h:
            problems.append(f"{d} 정규장 고가·저가가 일봉 범위를 벗어남")
        else:
            out[d] = [o, h, l, c]
    return out, problems


def regular_missing(cache):
    """정규장 가격을 쌓기 시작한 날 이후, 일봉은 있는데 정규장 가격이 없는 날."""
    regular = cache["regular"]
    return [d for d in sorted(cache["daily"]) if regular and d > min(regular) and d not in regular]


# ---------------------------------------------------------------- 확정 봉
def confirmed(date, at):
    """at 시점에 date의 일봉이 확정됐는지."""
    return at >= dt.datetime.combine(dt.date.fromisoformat(date), CONFIRM_TIME, tr.KST)


def one_per_week(weekly, at):
    """끝난 주의 주봉만, 주당 마지막 날짜 하나만 남긴다."""
    last = {}
    for d in sorted(weekly):
        friday = (dt.date.fromisoformat(tr.monday(d)) + dt.timedelta(days=4)).isoformat()
        if confirmed(friday, at):
            last[tr.monday(d)] = d
    return {d: weekly[d] for d in last.values()}


def cache_path(code):
    return PRICES / f"{code}.json"


def load_cache(code):
    c = load_json(cache_path(code), {})
    out = {"code": code, "daily": {}, "weekly": {}, "verified": [], "adjustments": [], "regular": {},
           "regular_old": [], "updated": None, **c}
    if out["updated"]:
        # 장중에 받은 당일 봉과 진행 중인 주의 주봉은 읽을 때도 버린다(예전 캐시 포함).
        at = tr.parse_recorded_at(out["updated"])
        out["daily"] = {d: v for d, v in out["daily"].items() if confirmed(d, at)}
        out["weekly"] = one_per_week(out["weekly"], at)
    return out


def update_code(code, need_from=None, now=None, sessions=None):
    """캐시를 갱신하고 경고 목록을 돌려준다. 조회에 실패하면 기존 캐시를 건드리지 않고 예외를 낸다.

    sessions: fetch_sessions() 결과. 여러 종목을 갱신할 때 한 번만 받아 넘긴다.
    """
    now = now or tr.now_kst()
    old = load_cache(code)
    need_from = need_from or (now.date() - dt.timedelta(days=60)).isoformat()
    rows, first = fetch_daily(code, need_from, now)
    rows = {d: v for d, v in rows.items() if confirmed(d, now)}
    warnings, daily, verified = [], dict(old["daily"]), list(old["verified"])
    changed = sorted(d for d in rows if d in daily and rows[d][:4] != daily[d][:4])
    if changed:
        # 액면분할 등으로 과거 봉이 바뀌었다. 옛 봉과 섞지 않고 전 구간을 다시 받아 교체한다.
        rows, first = fetch_daily(code, min(need_from, min(daily)), now)
        rows = {d: v for d, v in rows.items() if confirmed(d, now)}
        sample = changed[-1]
        old["adjustments"].append({
            "detected_at": now.isoformat(timespec="seconds"), "last_cached": max(daily),
            "changed_days": len(changed), "sample_date": sample, "acknowledged": False,
            "old_close": daily[sample][3], "new_close": rows.get(sample, [None] * 4)[3]})
        warnings.append(f"{code}: 저장된 확정 봉 {len(changed)}일이 새 값과 다름(예: {sample} 종가 "
                        f"{daily[sample][3]:,.10g} → {rows.get(sample, [0] * 4)[3]:,.10g}) → 전체를 다시 받음")
        daily, verified = {}, []
        old["weekly"] = {}
        if old["regular"]:  # 가격 기준이 달라졌으므로 새 값과 섞지 않고 따로 보관한다
            old["regular_old"].append({"detected_at": now.isoformat(timespec="seconds"), "prices": old["regular"]})
            old["regular"] = {}
    for d, v in rows.items():
        if v[4] is None and d in daily and len(daily[d]) > 4:
            v = [*v[:4], daily[d][4]]
        daily[d] = v
    # 이 구간은 원본이 거래일을 빠짐없이 준 것이므로, 봉이 없는 날은 공백이 아니라 거래 없음이다.
    verified.append([first, max(rows, default=first)])
    try:
        weekly = {**old["weekly"], **fetch_weekly(code)}
    except Exception as e:  # noqa: BLE001 - 주봉은 근사용이라 실패해도 일봉은 저장
        weekly = old["weekly"]
        warnings.append(f"{code}: 주봉 갱신 실패({e})")
    regular = old["regular"]
    if code != "KOSPI":
        try:
            minutes = fetch_minutes(code)
            fresh, problems = regular_bars(minutes, fetch_sessions() if sessions is None else sessions, daily, now)
            regular = {**regular, **fresh}
            if problems:
                warnings.append(f"{code}: 정규장 가격을 저장하지 않음 — {'; '.join(problems)}")
        except Exception as e:  # noqa: BLE001 - 정규장 가격은 누적용이라 실패해도 일봉은 저장
            warnings.append(f"{code}: 정규장 가격 갱신 실패({e})")
        missing = regular_missing({"daily": daily, "regular": regular})
        if missing:
            warnings.append(f"{code}: 정규장 가격 누락 {len(missing)}거래일({', '.join(missing[-5:])}). "
                            "5거래일이 지난 날은 다시 받을 수 없습니다(체결·채점에는 영향 없음)")
    save_json(cache_path(code), {
        "code": code, "schema": 2, "daily": dict(sorted(daily.items())),
        "weekly": dict(sorted(one_per_week(weekly, now).items())), "verified": merge_ranges(verified),
        "adjustments": old["adjustments"], "regular": dict(sorted(regular.items())),
        "regular_old": old["regular_old"], "updated": now.isoformat(timespec="seconds")})
    return warnings


def merge_ranges(ranges):
    out = []
    for a, b in sorted(ranges):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def update_prices(codes, need_from=None, now=None):
    """(실패 목록, 경고 목록)."""
    failed, warnings, sessions = [], [], {}
    if set(codes) - {"KOSPI"}:
        try:
            sessions = fetch_sessions()
        except Exception as e:  # noqa: BLE001 - 정규장 가격만 이번에 쌓지 못한다
            warnings.append(f"정규장 시간 조회 실패({e})")
    for code in sorted(set(codes)):
        try:
            warnings += update_code(code, need_from, now, sessions)
        except Exception as e:  # noqa: BLE001 - 실패한 종목은 기존 캐시로 계속 진행
            failed.append(f"{code}: {e}")
    return failed, warnings


# ---------------------------------------------------------------- 읽기
def series(code):
    """Bar 목록(날짜순). 일봉이 하나도 없는 주만 주봉으로 근사한다. close는 정규장 종가(없으면 최종 종가)."""
    c = load_cache(code)
    rows = [tr.Bar(d, *v[:3], (v[4] if len(v) > 4 and v[4] is not None else v[3]), False, d)
            for d, v in c["daily"].items()]
    weeks = {tr.monday(d) for d in c["daily"]}
    rows += [tr.Bar(d, *v[:4], True, tr.monday(d)) for d, v in c["weekly"].items() if tr.monday(d) not in weeks]
    return sorted(rows)


def calendar(codes):
    """KOSPI와 종목 일봉에 나타난 모든 거래일."""
    return sorted({b.date for c in {"KOSPI", *codes} for b in series(c) if not b.approx})


def gaps(code, cal, start, end):
    """[start, end] 거래일 중 일봉이 없는 날을 (주봉 근사, 공백)으로 나눈다. 거래 없음이 확인된 날은 뺀다."""
    c = load_cache(code)
    weeks = {tr.monday(b.date) for b in series(code) if b.approx}
    missing = [d for d in cal if start <= d <= end and d not in c["daily"]
               and not any(a <= d <= b for a, b in c["verified"])]
    return [d for d in missing if tr.monday(d) in weeks], [d for d in missing if tr.monday(d) not in weeks]


def last_close(code, on_or_before=None):
    rows = [b for b in series(code) if on_or_before is None or b.date <= on_or_before]
    return rows[-1].close if rows else None


def adjustment_problem(record):
    """액면분할 등으로 기록의 가격과 지금 시세의 기준이 다를 수 있으면 설명을 돌려준다."""
    for a in load_cache(record["code"])["adjustments"]:
        if not a["acknowledged"] and record["date"] <= a["last_cached"]:
            return f"가격 조정 확인 필요({a['sample_date']} 종가 {a['old_close']:,.10g} → {a['new_close'] or 0:,.10g})"
    daily = [b for b in series(record["code"]) if not b.approx]
    near = [b for b in daily if b.date <= record["date"]][-1:] + [b for b in daily if b.date > record["date"]][:1]
    if near and record["ref"]:
        lo, hi = min(b.low for b in near), max(b.high for b in near)
        if record["ref"] > hi * REF_TOLERANCE or record["ref"] < lo / REF_TOLERANCE:
            return f"가격 조정 확인 필요(기준가 {record['ref']:,.10g}, 당시 시세 {lo:,.10g}~{hi:,.10g})"
    return None


def acknowledge(code):
    c = load_json(cache_path(code), None)
    if not c or not any(not a["acknowledged"] for a in c.get("adjustments", [])):
        return 0
    n = 0
    for a in c["adjustments"]:
        n += not a["acknowledged"]
        a["acknowledged"] = True
    save_json(cache_path(code), c)
    return n
