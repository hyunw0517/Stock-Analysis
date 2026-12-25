"""history/종목명(YYYY-MM-DD).md 의 YAML frontmatter 검증기.

두 가지 방식으로 동작한다.
1) PostToolUse hook: stdin으로 hook JSON을 받아, Write/Edit 대상이 history 기록 파일이면 검증.
   실패 시 exit 2 + stderr 메시지 -> Claude(기록한 에이전트)에게 피드백되어 스스로 수정하게 한다.
2) 수동 실행: py .claude/hooks/validate_history.py history/*.md
3) 현재 시각 출력(recorded_at에 쓸 값): py .claude/hooks/validate_history.py --now

recorded_at은 기록을 처음 만들 때만 실제 시각과 대조한다. 그 뒤의 수정에서는 처음 값이 그대로인지만 본다.
이를 위해 .claude/state/records/ 에 파일별 생성 시각과 확정된 recorded_at을 남긴다.
"""
import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import trade_rules as tr  # noqa: E402

STATE = Path(os.environ.get("HISTORY_STATE_DIR") or Path(__file__).resolve().parents[1] / "state" / "records")
CLOCK_TOLERANCE = dt.timedelta(minutes=15)
PCT_TOLERANCE = 0.5  # 가격으로 계산한 %와 기록된 %의 허용 차이(%p)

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
           "entry_price", "entry_price_2", "entry_valid_days", "stop_price", "target_price", "held_stop_price"]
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


def body_plan(text):
    """본문의 '구조화 실행 계획' yaml 블록(마지막 것)."""
    blocks = re.findall(r"```ya?ml\s*\n(.*?)```", text, re.S)
    blocks = [b for b in blocks if re.search(r"^\s*entry_type\s*:", b, re.M)]
    if not blocks:
        return None
    pairs = (line.partition(":") for line in blocks[-1].splitlines() if ":" in line)
    return {k.strip(): re.split(r"\s#", v, maxsplit=1)[0].strip() for k, _, v in pairs}


def new_rule_errors(fm, nums, text):
    """recorded_at 도입 이후 기록에만 적용하는 규칙."""
    errors = []
    verdict, etype, ref = fm.get("verdict"), fm.get("entry_type"), nums.get("reference_price")
    problem = "누락" if not fm.get("recorded_at") else tr.record_time_problem(fm.get("analysis_date", ""), fm["recorded_at"])
    if problem and problem != "소급 기록":  # 소급 분석은 저장할 수 있고, 채점·모의투자에서만 빠진다
        errors.append(f"recorded_at 오류({problem}): 실제 작성 시각을 YYYY-MM-DDTHH:MM:SS로 쓰십시오 "
                      "(py .claude/hooks/validate_history.py --now)")
    for key in PLAN_REQUIRED:
        if key not in fm:
            errors.append(f"구조화 실행 계획 필드 누락: {key}")
    buying = verdict in tr.BUY_VERDICTS
    if not buying:
        if etype != "없음":
            errors.append(f"{verdict} 판정이면 entry_type은 '없음'이어야 함 (현재 {etype}). 조건부 진입 구상은 본문에만 적으십시오")
        for k in ("entry_price", "entry_price_2"):
            if k in nums:
                errors.append(f"{verdict} 판정이면 {k}는 unknown이어야 함")
    entry = nums.get("entry_price") if etype in tr.CONDITIONAL else ref
    stop, target = nums.get("stop_price"), nums.get("target_price")
    if buying:
        for k in ("stop_price", "target_price"):
            if k not in nums:
                errors.append(f"매수 계열 판정이면 {k}(숫자)가 필요함")
        if etype == "즉시" and "entry_price" in nums:
            errors.append("entry_type이 즉시이면 entry_price는 unknown이어야 함 (다음 거래일 시가에 체결)")
        if etype in tr.CONDITIONAL:
            days = nums.get("entry_valid_days")
            if days is None or days < 1 or days != int(days):
                errors.append("지정가·돌파이면 entry_valid_days(1 이상의 정수)가 필요함")
        second = nums.get("entry_price_2")
        if second is not None:
            if verdict != "분할 매수":
                errors.append("entry_price_2는 분할 매수에서만 쓸 수 있음 (적극 매수는 1회 매수)")
            if stop is not None and second <= stop:
                errors.append(f"entry_price_2({fm['entry_price_2']})가 stop_price({fm['stop_price']})보다 높아야 함")
            if entry and second >= entry:
                errors.append(f"entry_price_2({fm['entry_price_2']})가 1차 진입가({entry:g})보다 낮아야 함 (2차는 지정가 눌림 매수)")
    for price, key in ((target, "target_return_pct"), (stop, "stop_loss_pct")):
        if entry and price is not None and key in nums:
            actual = (price / entry - 1) * 100
            if abs(actual - nums[key]) > PCT_TOLERANCE:
                errors.append(f"{key}({fm[key]})가 가격과 맞지 않음: 진입가({entry:g}) 기준 {actual:.1f}%")
    held = nums.get("held_stop_price")
    if held is not None:
        if held <= 0 or (ref and held >= ref):
            errors.append("held_stop_price는 0보다 크고 reference_price보다 낮아야 함")
        if target is not None and held >= target:
            errors.append("held_stop_price는 target_price보다 낮아야 함")
    plan = body_plan(text)
    if plan is None:
        errors.append("본문에 전략가의 '구조화 실행 계획' yaml 블록이 없음 (원문 그대로 옮기십시오)")
    else:
        for k in ("entry_type", "entry_price", "entry_price_2", "entry_valid_days", "stop_price", "target_price",
                  "held_stop_price"):
            a, b = plan.get(k) or "unknown", fm.get(k) or "unknown"
            if a != b and (tr.num(a) is None or tr.num(a) != tr.num(b)):
                errors.append(f"{k}가 본문의 구조화 실행 계획({a})과 frontmatter({b})에서 다름")
    return errors


def validate(path, created=False):
    """created=True면 방금 새로 만든 기록이므로 분석일이 과거여도 새 규칙을 적용한다."""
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

    if created or "recorded_at" in fm or fm.get("analysis_date", "") >= tr.RULES_SINCE:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", fm.get("analysis_date", "")):
            errors += [e for e in new_rule_errors(fm, nums, text) if e not in errors]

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


def clock_errors(path, tool, now=None):
    """(오류 목록, 새 기록 여부). 새 기록이면 recorded_at을 생성 시각과 대조하고, 확정된 뒤에는 값이 유지되는지 본다."""
    now = now or tr.now_kst()
    name = os.path.basename(path)
    state_file = STATE / (hashlib.sha256(name.encode("utf-8")).hexdigest()[:16] + ".json")
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = None
    if state is None:
        if tool != "Write":
            return [], False  # 이 규칙 이전부터 있던 기록을 고친 것
        state = {"file": name, "created": now.isoformat(timespec="seconds"), "recorded_at": None}
    with open(path, encoding="utf-8") as f:
        value = (parse_frontmatter(f.read()) or {}).get("recorded_at", "")
    t = tr.parse_recorded_at(value)
    errors = []
    near = lambda base: t is not None and abs(t - base) <= CLOCK_TOLERANCE  # noqa: E731
    if state["recorded_at"] is None:
        if near(tr.parse_recorded_at(state["created"])) or near(now):
            state["recorded_at"] = value
        else:
            errors.append(f"recorded_at({value or '없음'})이 실제 작성 시각과 다름. 지금 시각: {now:%Y-%m-%dT%H:%M:%S}")
    elif value != state["recorded_at"]:
        if tool == "Write" and near(now):  # 새 분석으로 통째로 덮어쓴 경우
            state["recorded_at"] = value
        else:
            errors.append(f"recorded_at은 처음 값({state['recorded_at']})을 유지해야 함 (현재 {value or '없음'})")
    STATE.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    return errors, True


def hook_mode():
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    except ValueError:
        return 0
    path = (payload.get("tool_input") or {}).get("file_path", "")
    if not path or not is_history_record(path):
        return 0
    if not os.path.exists(path):
        return 0
    clock, created = clock_errors(path, payload.get("tool_name", ""))
    errors = validate(path, created) + clock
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
    if sys.argv[1:] == ["--now"]:
        out(sys.stdout, f"{tr.now_kst():%Y-%m-%dT%H:%M:%S}")
        sys.exit(0)
    sys.exit(cli_mode(sys.argv[1:]) if len(sys.argv) > 1 else hook_mode())
