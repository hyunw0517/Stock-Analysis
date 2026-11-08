"""history/종목명(YYYY-MM-DD).md 의 YAML frontmatter 검증기.

두 가지 방식으로 동작한다.
1) PostToolUse hook: stdin으로 hook JSON을 받아, Write/Edit 대상이 history 기록 파일이면 검증.
   실패 시 exit 2 + stderr 메시지 -> Claude(기록한 에이전트)에게 피드백되어 스스로 수정하게 한다.
2) 수동 실행: py .claude/hooks/validate_history.py history/*.md
"""
import json
import os
import re
import sys

REQUIRED = [
    "stock", "ticker", "analysis_date", "reference_price", "verdict",
    "target_return_pct", "stop_loss_pct", "financial_grade", "news_sentiment",
    "industry_outlook", "geopolitical_risk", "technical_signal",
]
# 구조화 실행 계획(모의 투자 엔진용). 이 날짜 이후 분석 기록에만 필수 — 이전 기록은 시뮬레이터가 추정 처리.
PLAN_REQUIRED = ["entry_type", "stop_price", "target_price"]
PLAN_SINCE = "2026-11-09"
ENUMS = {
    "verdict": {"적극 매수", "분할 매수", "관망", "비중 축소", "매도"},
    "financial_grade": {"A", "B", "C", "D", "unknown"},
    "news_sentiment": {"긍정", "중립", "부정", "unknown"},
    "industry_outlook": {"긍정", "중립", "부정", "unknown"},
    "geopolitical_risk": {"긍정", "중립", "부정", "unknown"},
    "technical_signal": {"상승추세전환", "하락추세전환", "상승추세유지", "추세전환진행중", "횡보", "unknown"},
    "entry_type": {"즉시", "지정가", "돌파", "없음"},
}
NUMERIC = ["reference_price", "target_return_pct", "target_return_pct_max", "stop_loss_pct",
           "entry_price", "entry_price_2", "entry_valid_days", "stop_price", "target_price"]
NAME_RE = re.compile(r"^(?P<stock>.+)\((?P<date>\d{4}-\d{2}-\d{2})\)\.md$")
NUM_RE = re.compile(r"^-?\d+(\.\d+)?$")


def is_history_record(path):
    """프로젝트의 history/ 바로 아래에 있는 종목명(날짜).md 파일인지."""
    norm = os.path.normpath(path)
    parent = os.path.basename(os.path.dirname(norm))
    return parent == "history" and NAME_RE.match(os.path.basename(norm)) is not None


def parse_frontmatter(text):
    text = text.lstrip("﻿")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    fields = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return fields
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    return None  # 닫는 --- 없음


def validate(path):
    errors = []
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        return [f"파일을 읽을 수 없음: {e}"]

    fm = parse_frontmatter(text)
    if fm is None:
        return ["파일 맨 위에 '---'로 열고 닫는 YAML frontmatter가 없습니다."]

    for key in REQUIRED:
        if key not in fm:
            errors.append(f"필수 필드 누락: {key} (값을 모르면 unknown으로 기록)")
        elif fm[key] == "" or fm[key] in ('""', "''"):
            errors.append(f"{key}가 비어 있음 (값을 모르면 unknown으로 기록)")

    if fm.get("analysis_date", "") >= PLAN_SINCE:
        for key in PLAN_REQUIRED:
            if key not in fm:
                errors.append(f"구조화 실행 계획 필드 누락: {key} (aggressive-strategist 출력의 '구조화 실행 계획' 블록에서 옮기십시오)")

    for key, allowed in ENUMS.items():
        val = fm.get(key)
        if val and val not in allowed:
            errors.append(f"{key} 값 '{val}'은 허용되지 않음. 허용값: {' | '.join(sorted(allowed))}")
    if fm.get("verdict") == "unknown":
        errors.append("verdict는 unknown일 수 없습니다 (5단계 판정 중 하나).")

    nums = {}
    for key in NUMERIC:
        val = fm.get(key)
        if val is None or val == "" or val == "unknown":
            continue
        if not NUM_RE.match(val):
            errors.append(f"{key} 값 '{val}'은 숫자만 허용 (따옴표·%·원·~·쉼표 금지, 범위는 target_return_pct_max로 분리)")
        else:
            nums[key] = float(val)

    if "stop_loss_pct" in nums and nums["stop_loss_pct"] > 0:
        errors.append(f"stop_loss_pct는 0 이하여야 함 (현재 {fm['stop_loss_pct']}, 예: -15)")
    if "reference_price" in nums and nums["reference_price"] <= 0:
        errors.append("reference_price는 0보다 커야 함")
    if "target_return_pct_max" in nums and "target_return_pct" in nums \
            and nums["target_return_pct_max"] < nums["target_return_pct"]:
        errors.append("target_return_pct_max가 target_return_pct(하한)보다 작음")

    # 구조화 실행 계획(모의 투자 엔진용) 일관성
    etype = fm.get("entry_type")
    if etype in ("지정가", "돌파") and "entry_price" not in nums:
        errors.append(f"entry_type이 {etype}이면 entry_price(숫자)가 필요함")
    is_new = fm.get("analysis_date", "") >= PLAN_SINCE
    if is_new and fm.get("verdict") in ("적극 매수", "분할 매수"):
        if etype == "없음":
            errors.append("매수 계열 판정인데 entry_type이 없음 — 즉시/지정가/돌파 중 하나여야 함")
        for k in ("stop_price", "target_price"):
            if k not in nums:
                errors.append(f"매수 계열 판정이면 {k}(숫자)가 필요함")
    base = nums.get("entry_price") or nums.get("reference_price")
    if base and "stop_price" in nums and nums["stop_price"] >= base:
        errors.append(f"stop_price({fm['stop_price']})가 진입 기준가({base:.0f})보다 낮아야 함")
    if base and "target_price" in nums and nums["target_price"] <= base:
        errors.append(f"target_price({fm['target_price']})가 진입 기준가({base:.0f})보다 높아야 함")

    m = NAME_RE.match(os.path.basename(path))
    if m:
        if fm.get("analysis_date") and fm["analysis_date"] != m.group("date"):
            errors.append(f"analysis_date({fm['analysis_date']})가 파일명 날짜({m.group('date')})와 다름")
        if fm.get("stock") and fm["stock"] != m.group("stock"):
            errors.append(f"stock({fm['stock']})이 파일명 종목명({m.group('stock')})과 다름")
    if fm.get("analysis_date") and not re.match(r"^\d{4}-\d{2}-\d{2}$", fm["analysis_date"]):
        errors.append("analysis_date는 YYYY-MM-DD 형식이어야 함")
    return errors


def out(stream, msg):
    stream.buffer.write((msg + "\n").encode("utf-8"))
    stream.flush()


def hook_mode():
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    except ValueError:
        return 0
    path = (payload.get("tool_input") or {}).get("file_path", "")
    if not path or not is_history_record(path):
        return 0
    errors = validate(path)
    if not errors:
        return 0
    out(sys.stderr, f"[history frontmatter 검증 실패] {path}\n"
        + "\n".join(f"- {e}" for e in errors)
        + "\n위 항목을 고쳐 파일을 다시 저장하십시오. (규칙: .claude/agents/history-writer.md)")
    return 2


def cli_mode(paths):
    failed = 0
    for p in paths:
        errors = validate(p)
        if errors:
            failed += 1
            out(sys.stdout, f"FAIL {p}\n" + "\n".join(f"  - {e}" for e in errors))
        else:
            out(sys.stdout, f"OK   {p}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(cli_mode(sys.argv[1:]) if len(sys.argv) > 1 else hook_mode())
