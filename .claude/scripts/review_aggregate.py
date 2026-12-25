"""/review 전체 평가용 집계. score_history.py가 만든 review/scores.json만 읽는다.

사용: py .claude/scripts/review_aggregate.py [--from YYYY-MM-DD] [--to YYYY-MM-DD] [--scores review/scores.json]
"""
import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCORED = ("적중", "부분 적중", "불일치")
SIGNALS = ["financial_grade", "news_sentiment", "industry_outlook", "geopolitical_risk", "technical_signal"]


def pct(a, b):
    return f"{a / b * 100:.0f}%" if b else "-"


def avg(xs):
    xs = [x for x in xs if x is not None]
    return f"{sum(xs) / len(xs):+.1f}" if xs else "-"


def group_table(title, items, keyfn):
    groups = defaultdict(list)
    for r, s in items:
        groups[keyfn(r)].append(s)
    lines = [f"#### {title}", "",
             "| 값 | 건수 | 적중 | 부분 | 불일치 | 적중률 | (적중+부분)률 | 평균 최고% | 평균 최종% | 평균 KOSPI 초과%p |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for k in sorted(groups, key=lambda x: (-len(groups[x]), x)):
        g = groups[k]
        n = Counter(s["result"] for s in g)
        lines.append(f"| {k} | {len(g)} | {n['적중']} | {n['부분 적중']} | {n['불일치']} | {pct(n['적중'], len(g))} | "
                     f"{pct(n['적중'] + n['부분 적중'], len(g))} | {avg(s['max_return_pct'] for s in g)} | "
                     f"{avg(s['final_return_pct'] for s in g)} | {avg(s['excess_return_pct'] for s in g)} |")
    return "\n".join(lines) + "\n"


def aggregate(data, d_from=None, d_to=None, min_sample=10):
    records = [r for r in data["records"] if (not d_from or r["analysis_date"] >= d_from)
               and (not d_to or r["analysis_date"] <= d_to)]
    lines = ["## 집계 범위", "", f"- 기간: {d_from or '처음'} ~ {d_to or '현재'} / 기록 {len(records)}건",
             f"- 채점 시각: {data['generated_at']} / 확정 봉: {data['prices_until']}까지", f"- {data['price_basis']}"]
    lines += [f"- ⚠ {w}" for w in data["price_warnings"]]
    if data["update_failed"]:
        lines.append("- ⚠ 가격 갱신 실패(이전 캐시로 채점): " + "; ".join(data["update_failed"]))
    lines.append("")
    for h in sorted({s["horizon"] for r in records for s in r["scores"]}):
        items = [(r, s) for r in records for s in r["scores"] if s["horizon"] == h]
        scored = [(r, s) for r, s in items if s["result"] in SCORED]
        n = Counter(s["result"] for _, s in items)
        hit, part = n["적중"], n["부분 적중"]
        lines += [f"## {h}거래일 평가", "",
                  f"- 채점 {len(scored)}건 / 미체결 {n['미체결']}건 / 검증 보류 {n['검증 보류']}건 / "
                  f"검증 불가 {n['검증 불가']}건 / 제외 {n['제외']}건",
                  f"- 적중 {hit} / 부분 적중 {part} / 불일치 {n['불일치']} "
                  f"(적중률 {pct(hit, len(scored))}, 적중+부분 {pct(hit + part, len(scored))})",
                  f"- 관망 적중 중 하락 회피: {sum('하락 회피' in s['flags'] for _, s in scored)}건",
                  f"- 추정 계획으로 채점: {sum('추정' in s['flags'] for _, s in scored)}건"]
        if len(scored) < min_sample:
            lines.append(f"- ⚠ 표본 부족, 잠정: 채점 {len(scored)}건은 통계적으로 의미가 약합니다.")
        lines.append("")
        others = [(r, s) for r, s in items if s["result"] not in SCORED]
        if others:
            lines += ["채점하지 않은 기록:", "",
                      *[f"- {r['stock']}({r['analysis_date']}): {s['result']} — {s['reason']}" for r, s in others], ""]
        if not scored:
            continue
        lines.append(group_table("최종 판정별", scored, lambda r: r["verdict"]))
        lines.append(group_table("종목별", scored, lambda r: r["stock"]))
        for sig in SIGNALS:
            lines.append(group_table(f"{sig}별", scored, lambda r, k=sig: r["signals"][k]))
        buys = [s for _, s in scored if "first_touch" in s]
        t = sum(s["first_touch"] == "target" for s in buys)
        x = sum(s["first_touch"] == "stop" for s in buys)
        gaps = [s["max_return_pct"] - (s["target"] / s["base_price"] - 1) * 100 for s in buys
                if s["target"] and s["max_return_pct"] is not None]
        lines += ["#### 목표·손절 편향 (체결된 매수)", "",
                  f"- 목표 먼저 도달: {t}/{len(buys)} ({pct(t, len(buys))})",
                  f"- 손절 먼저 도달: {x}/{len(buys)} ({pct(x, len(buys))})",
                  f"- 평균 (실제 최고% − 목표%): {avg(gaps)}%p  (체결가 기준, 음수면 목표가 과대)",
                  f"- 계획대로 청산했을 때 평균 수익률(비용 차감): {avg(s['realized_return_pct'] for s in buys)}%", ""]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="d_from")
    ap.add_argument("--to", dest="d_to")
    ap.add_argument("--scores", default=str(ROOT / "review" / "scores.json"))
    a = ap.parse_args()
    try:
        data = json.loads(Path(a.scores).read_text(encoding="utf-8"))
        rules = json.loads(Path(__file__).with_name("scoring_config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        sys.stderr.buffer.write(f"오류: 채점 결과를 읽을 수 없습니다({e}). score_history.py를 먼저 실행하십시오.\n".encode("utf-8"))
        sys.exit(1)
    sys.stdout.buffer.write((aggregate(data, a.d_from, a.d_to, rules["min_sample"]) + "\n").encode("utf-8"))


if __name__ == "__main__":
    main()
