"""/review 전체 평가용 집계 스크립트.

history/종목명(YYYY-MM-DD).md 의 frontmatter(판정·전문가 신호)와
review/accuracy/종목명.md 의 '## 건별 결과' 표(실제 결과)를 (종목, 분석일)로 조인해
판정별·신호별 적중률과 목표/손절 편향을 Markdown으로 출력한다.

사용: py .claude/scripts/review_aggregate.py [--from YYYY-MM-DD] [--to YYYY-MM-DD]
                                           [--history-dir history] [--review-dir review]
"""
import argparse
import glob
import os
import re
import sys
from collections import defaultdict

NAME_RE = re.compile(r"^(?P<stock>.+)\((?P<date>\d{4}-\d{2}-\d{2})\)\.md$")
SIGNALS = ["financial_grade", "news_sentiment", "industry_outlook", "geopolitical_risk", "technical_signal"]
COLUMNS = ["analysis_date", "verdict", "reference_price", "max_return_pct", "min_return_pct",
           "last_return_pct", "target_hit", "stop_hit", "result", "note"]
SCORED = ("적중", "부분 적중", "불일치")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read().lstrip("﻿")


def frontmatter(text):
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" in line and not line.lstrip().startswith("#"):
            k, _, v = line.partition(":")
            out[k.strip()] = v.split("#")[0].strip()
    return out


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def result_table(text):
    """'## 건별 결과' 섹션의 첫 Markdown 표를 dict 리스트로."""
    m = re.search(r"^##\s*건별 결과\s*$(.*?)(?=^##\s|\Z)", text, re.M | re.S)
    if not m:
        return []
    rows, header = [], None
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line.startswith("|"):
            if header:
                break
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if header is None:
            header = cells
        elif set("".join(cells)) <= set("-: "):
            continue
        else:
            rows.append(dict(zip(header, cells)))
    return rows


def load(history_dir, review_dir, d_from, d_to):
    records = {}
    for p in glob.glob(os.path.join(history_dir, "*.md")):
        m = NAME_RE.match(os.path.basename(p))
        if not m:
            continue
        fm = frontmatter(read(p))
        date = fm.get("analysis_date", m.group("date"))
        if (d_from and date < d_from) or (d_to and date > d_to):
            continue
        records[(fm.get("stock", m.group("stock")), date)] = fm

    joined, missing = [], []
    results = {}
    for p in glob.glob(os.path.join(review_dir, "accuracy", "*.md")):
        text = read(p)
        stock = frontmatter(text).get("stock") or os.path.splitext(os.path.basename(p))[0]
        for row in result_table(text):
            results[(stock, row.get("analysis_date", ""))] = row
    for key, fm in sorted(records.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        row = results.get(key)
        if row is None:
            missing.append(key)
        else:
            joined.append((key, fm, row))
    return joined, missing


def pct(a, b):
    return f"{a / b * 100:.0f}%" if b else "-"


def avg(xs):
    xs = [x for x in xs if x is not None]
    return f"{sum(xs) / len(xs):+.1f}" if xs else "-"


def group_table(title, joined, keyfn):
    groups = defaultdict(list)
    for item in joined:
        groups[keyfn(item)].append(item)
    lines = [f"### {title}", "",
             "| 값 | 건수 | 적중 | 부분 | 불일치 | 적중률 | (적중+부분)률 | 평균 최대수익% | 평균 최종수익% |",
             "|---|---|---|---|---|---|---|---|---|"]
    for k in sorted(groups, key=lambda x: (-len(groups[x]), x)):
        g = [it for it in groups[k] if it[2].get("result") in SCORED]
        if not g:
            continue
        hit = sum(1 for it in g if it[2]["result"] == "적중")
        part = sum(1 for it in g if it[2]["result"] == "부분 적중")
        miss = len(g) - hit - part
        lines.append(f"| {k} | {len(g)} | {hit} | {part} | {miss} | {pct(hit, len(g))} | {pct(hit + part, len(g))} | "
                     f"{avg(num(it[2].get('max_return_pct')) for it in g)} | "
                     f"{avg(num(it[2].get('last_return_pct')) for it in g)} |")
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="d_from")
    ap.add_argument("--to", dest="d_to")
    ap.add_argument("--history-dir", default="history")
    ap.add_argument("--review-dir", default="review")
    a = ap.parse_args()

    joined, missing = load(a.history_dir, a.review_dir, a.d_from, a.d_to)
    scored = [it for it in joined if it[2].get("result") in SCORED]
    pending = [it for it in joined if it[2].get("result") not in SCORED]
    hit = sum(1 for it in scored if it[2]["result"] == "적중")
    part = sum(1 for it in scored if it[2]["result"] == "부분 적중")

    out = [f"## 집계 범위\n\n- 기간: {a.d_from or '처음'} ~ {a.d_to or '현재'}",
           f"- 기록 {len(joined) + len(missing)}건 / 검증 결과와 매칭 {len(joined)}건 / "
           f"채점 대상 {len(scored)}건 / 검증 보류·불가 {len(pending)}건 / 검증 결과 없음 {len(missing)}건"]
    if missing:
        out.append("- 검증 결과 없음: " + ", ".join(f"{s}({d})" for s, d in missing))
    out.append("")
    out.append("## 전체 적중률\n")
    out.append(f"- 적중 {hit} / 부분 적중 {part} / 불일치 {len(scored) - hit - part} "
               f"(적중률 {pct(hit, len(scored))}, 적중+부분 {pct(hit + part, len(scored))})")
    if len(scored) < 10:
        out.append(f"- ⚠ 채점 대상이 {len(scored)}건뿐이라 아래 비율은 통계적으로 의미가 약합니다.")
    out.append("")

    out.append("## 판정·신호별 적중률\n")
    out.append(group_table("최종 판정(verdict)별", scored, lambda it: it[1].get("verdict", "unknown")))
    out.append(group_table("종목별", scored, lambda it: it[0][0]))
    for sig in SIGNALS:
        out.append(group_table(f"{sig}별", scored, lambda it, s=sig: it[1].get(s, "unknown") or "unknown"))

    out.append("## 목표·손절 편향\n")
    gaps, stop_hits, stop_n, tgt_hits, tgt_n = [], 0, 0, 0, 0
    for _, fm, row in scored:
        t, mx = num(fm.get("target_return_pct")), num(row.get("max_return_pct"))
        if t is not None and mx is not None:
            gaps.append(mx - t)
        if row.get("target_hit") in ("Y", "Y+", "N"):
            tgt_n += 1
            tgt_hits += row["target_hit"] in ("Y", "Y+")
        if row.get("stop_hit") in ("Y", "N"):
            stop_n += 1
            stop_hits += row["stop_hit"] == "Y"
    out.append(f"- 목표 도달률: {tgt_hits}/{tgt_n} ({pct(tgt_hits, tgt_n)})")
    out.append(f"- 평균 (실제 최대수익% − 목표%): {avg(gaps)}%p  (음수면 목표가 과대)")
    out.append(f"- 손절 터치율: {stop_hits}/{stop_n} ({pct(stop_hits, stop_n)})")
    out.append("")
    sys.stdout.buffer.write(("\n".join(out) + "\n").encode("utf-8"))


if __name__ == "__main__":
    main()
