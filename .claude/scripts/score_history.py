"""history/ 기록을 실제 시세로 채점한다. 모든 숫자와 적중 판정은 여기서만 계산한다.

사용: py .claude/scripts/score_history.py [--no-update]
출력: review/scores.json(집계용), review/scores/종목명.md(사람과 에이전트가 읽는 표)

- 매수: 1차 주문의 체결일을 1일째로 센다. 최종 수익률은 수수료·세금을 뺀 값.
- 관망·비중 축소·매도: 분석일 다음 거래일을 1일째로 세고 기준가와 비교한다(비용 없음).
- 기준값: scoring_config.json. 결과를 보고 나서 바꾸지 않는다.
"""
import argparse
import os
import re
import sys
from pathlib import Path

import price_cache as pc
import trade_rules as tr
from paper_trade import HOURS_NOTE, config, out, price_codes, load_me

HISTORY = Path(os.environ.get("PAPER_TRADE_HISTORY") or pc.ROOT / "history")
REVIEW = Path(os.environ.get("REVIEW_DIR") or pc.ROOT / "review")
SCORING = Path(__file__).with_name("scoring_config.json")
SIGNALS = ["financial_grade", "news_sentiment", "industry_outlook", "geopolitical_risk", "technical_signal"]
SCORED = ("적중", "부분 적중", "불일치")


def rnd(x):
    return None if x is None else round(x, 2)


def judge_buy(first_touch, final_net):
    if first_touch == "target":
        return "적중"
    if first_touch == "stop" or final_net <= 0:
        return "불일치"
    return "부분 적중"


def judge_watch(final, rule):
    """관망은 놓친 상승만 틀린 것으로 본다. (판정, 하락 회피 여부)"""
    if final <= rule["hit_max_pct"]:
        return "적중", final < rule["avoided_drop_pct"]
    return ("부분 적중" if final <= rule["partial_max_pct"] else "불일치"), False


def judge_reduce(final, excess):
    good = (final < 0) + (excess < 0)
    return ("불일치", "부분 적중", "적중")[good]


def find_entry(rec, bars, cal):
    """1차 주문의 결과: ("filled", bar, 체결가, 시가 체결) | ("unfilled", 사유) | ("pending", 사유)."""
    expire = tr.nth_day(cal, rec["date"], rec["valid_days"])
    after = [d for d in cal if d > rec["date"]]
    for b in bars:
        if b.start <= rec["date"] or (expire and b.start > expire):
            continue
        fill = tr.entry_fill(rec["entry_type"], rec["entry_price"], b)
        if fill:
            missing = pc.gaps(rec["code"], cal, after[0], b.date)[1]
            if [d for d in missing if d < b.date]:
                return "pending", "일봉 공백으로 체결 여부 확인 불가"
            problem = tr.fill_problem(fill[0], rec["stop"], rec["target"])
            return ("unfilled", f"{b.date} {problem}, 주문 취소") if problem else ("filled", b, *fill)
    if not after:
        return "pending", "다음 거래일 전"
    if pc.gaps(rec["code"], cal, after[0], expire or after[-1])[1]:
        return "pending", "일봉 공백으로 체결 여부 확인 불가"
    if expire is None:
        return "pending", f"진입 대기({len(after)}/{rec['valid_days']}거래일)"
    return "unfilled", f"{expire}까지 진입 조건 미충족"


def kospi_pct(base_price, end):
    rows = [b for b in pc.series("KOSPI") if b.date == end]
    return (rows[0].close / base_price - 1) * 100 if rows and base_price else None


def score(rec, horizon, rules, cfg):
    """기록 한 건을 한 평가 기간으로 채점한 결과."""
    res = {"horizon": horizon, "result": None, "reason": "", "flags": []}

    def done(result, reason=""):
        res.update(result=result, reason=reason)
        return res

    if rec["excluded"]:
        return done("제외", rec["excluded"])
    bars = pc.series(rec["code"])
    if not bars:
        return done("검증 불가", "가격 데이터 없음")
    if not rec["ref"] and rec["verdict"] not in tr.BUY_VERDICTS:
        return done("검증 불가", "기준가 없음")
    if rec["estimated"]:
        res["flags"].append("추정")
    if rec["time_unknown"]:
        res["flags"].append("작성 시각 미확인")
    cal = pc.calendar([rec["code"]])
    buying = rec["verdict"] in tr.BUY_VERDICTS
    kospi = pc.series("KOSPI")

    if buying:
        entry = find_entry(rec, bars, cal)
        if entry[0] != "filled":
            return done("미체결" if entry[0] == "unfilled" else "검증 보류", entry[1])
        _, bar, base, at_open = entry
        window = [d for d in cal if d >= bar.start][:horizon]
        res.update(entry_date=bar.date, entry_price=base, stop=rnd(rec["stop"]), target=rnd(rec["target"]))
        k_base = next((b.open for b in kospi if b.date == window[0]), None)
    else:
        bar, base, at_open = None, rec["ref"], True
        window = [d for d in cal if d > rec["date"]][:horizon]
        k_base = next((b.close for b in reversed(kospi) if b.date <= rec["date"]), None)
    res.update(base_price=base, elapsed=len(window))
    if len(window) < horizon:
        return done("검증 보류", f"기간 부족({len(window)}/{horizon}거래일)")
    start, end = window[0], window[-1]
    res.update(window_start=start, window_end=end)
    weekly, empty = pc.gaps(rec["code"], cal, start, end)
    if empty:
        return done("검증 보류", f"일봉 공백 {len(empty)}거래일({empty[0]}~{empty[-1]})")
    if weekly:
        res["flags"].append("주봉 근사")
    span = [b for b in bars if b.start >= start and b.date <= end]
    if not span:
        return done("검증 보류", "평가 기간에 거래 없음")
    kospi_ret = kospi_pct(k_base, end)
    if kospi_ret is None:
        return done("검증 보류", "KOSPI 데이터 없음")

    # 지정가가 장중에 체결된 날의 고가는 체결 전 값일 수 있어 최고 수익률에서 뺀다.
    highs = [b.high for b in span if not (b is bar and rec["entry_type"] == "지정가" and not at_open)]
    pct = lambda p: (p / base - 1) * 100  # noqa: E731
    final = tr.net_return_pct(base, span[-1].close, cfg) if buying else pct(span[-1].close)
    res.update(max_return_pct=rnd(pct(max(highs))) if highs else None,
               min_return_pct=rnd(pct(min(b.low for b in span))),
               final_return_pct=rnd(final), kospi_return_pct=rnd(kospi_ret), excess_return_pct=rnd(final - kospi_ret))
    if buying:
        touch = None
        for b in span:
            entered = b is bar
            hit = (None if entered else tr.open_exit(b, rec["stop"], rec["target"])) \
                or tr.intraday_exit(b, rec["stop"], rec["target"], entered)
            if hit:
                touch = (b.date, hit[0], hit[1])
                break
        res.update(first_touch=touch[2] if touch else None, exit_date=touch[0] if touch else None,
                   exit_price=rnd(touch[1]) if touch else None,
                   realized_return_pct=rnd(tr.net_return_pct(base, touch[1], cfg)) if touch else None)
        return done(judge_buy(res["first_touch"], final))
    if rec["verdict"] == "관망":
        result, avoided = judge_watch(final, rules["watch"][str(horizon)])
        if avoided:
            res["flags"].append("하락 회피")
        return done(result)
    return done(judge_reduce(final, final - kospi_ret))


def score_all(cfg, rules):
    rows = []
    for rec in tr.load_records(HISTORY, cfg["default_entry_valid_days"]):
        rec["excluded"] = rec["excluded"] or pc.adjustment_problem(rec)
        rows.append({
            "stock": rec["name"], "ticker": rec["code"], "analysis_date": rec["date"], "verdict": rec["verdict"],
            "reference_price": rec["ref"], "signals": {s: rec["fm"].get(s) or "unknown" for s in SIGNALS},
            "scores": [score(rec, h, rules, cfg) for h in rules["horizons"]]})
    return rows


HEADER = ("| 분석일 | 판정 | 기간 | 결과 | 기준·체결가 | 평가 구간 | 최고% | 최저% | 최종% | KOSPI% | 초과%p | 먼저 도달 | 비고 |\n"
          "|---|---|---|---|---|---|---|---|---|---|---|---|---|")


def table(rows):
    f = lambda v: "-" if v is None else f"{v:+.2f}"  # noqa: E731
    lines = [HEADER]
    for r in rows:
        for s in r["scores"]:
            touch = {"target": "목표", "stop": "손절"}.get(s.get("first_touch"))
            base = s.get("base_price")
            lines.append(
                f"| {r['analysis_date']} | {r['verdict']} | {s['horizon']}일 | {s['result']} | "
                f"{f'{base:,.0f}' if base else '-'} | "
                f"{s['window_start'] + '~' + s['window_end'] if 'window_end' in s else '-'} | "
                + " | ".join(f(s.get(k)) for k in ("max_return_pct", "min_return_pct", "final_return_pct",
                                                   "kospi_return_pct", "excess_return_pct"))
                + f" | {touch + ' ' + s['exit_date'] if touch else '-'} | "
                  f"{', '.join([*([s['reason']] if s['reason'] else []), *s['flags']]) or '-'} |")
    return "\n".join(lines)


def write_reports(rows, failed, warnings):
    asof = pc.series("KOSPI")
    meta = {"generated_at": tr.now_kst().isoformat(timespec="seconds"), "prices_until": asof[-1].date if asof else None,
            "price_basis": HOURS_NOTE, "update_failed": failed, "price_warnings": warnings}
    pc.save_json(REVIEW / "scores.json", {**meta, "records": rows})
    folder = REVIEW / "scores"
    folder.mkdir(parents=True, exist_ok=True)
    for stock in sorted({r["stock"] for r in rows}):
        mine = [r for r in rows if r["stock"] == stock]
        safe = re.sub(r'[\\/:*?"<>|]', "_", stock)
        (folder / f"{safe}.md").write_text(
            f"# {stock} 채점 결과 (스크립트 계산, 수정 금지)\n\n- 생성: {meta['generated_at']} / 확정 봉: {meta['prices_until']}까지\n"
            f"- {HOURS_NOTE}\n- 매수의 최종%는 수수료·세금 차감, 최고%·최저%는 가격 기준\n\n{table(mine)}\n", encoding="utf-8")
    return meta


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-update", action="store_true", help="시세를 새로 받지 않고 캐시만 사용")
    a = ap.parse_args()
    cfg, rules = config(), pc.load_json(SCORING, None)
    failed, warnings = [], []
    if not a.no_update:
        codes, need_from = price_codes(cfg, load_me(cfg))
        failed, warnings = pc.update_prices(codes | {"KOSPI"}, need_from)
    rows = score_all(cfg, rules)
    meta = write_reports(rows, failed, warnings)
    out(f"채점 완료: 기록 {len(rows)}건, 확정 봉 {meta['prices_until']}까지 → {REVIEW / 'scores.json'}\n")
    for r in rows:
        out(f"### {r['stock']}({r['analysis_date']})\n\n{table([r])}\n")
    for w in warnings:
        out(f"⚠ {w}")
    if failed:
        out("⚠ 가격 갱신 실패(기존 캐시 사용): " + "; ".join(failed))


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        sys.stderr.buffer.write(f"오류: {e}\n".encode("utf-8"))
        sys.exit(1)
