"""모의 투자 엔진·채점·기록 검증이 함께 쓰는 규칙. 네트워크를 쓰지 않는다.

체결·청산 판정을 이 파일 한 곳에만 두어, 엔진과 채점이 같은 기록을 다르게 해석하지 않게 한다.
"""
import datetime as dt
import math
import re
from collections import namedtuple

KST = dt.timezone(dt.timedelta(hours=9))
NAME_RE = re.compile(r"^(?P<stock>.+)\((?P<date>\d{4}-\d{2}-\d{2})\)\.md$")
CODE_RE = re.compile(r"^\d[0-9A-Z]{5}$")  # 국내 6자리 코드(신형 0193W0 포함)
BUY_VERDICTS = ("적극 매수", "분할 매수")
CONDITIONAL = ("지정가", "돌파")
RULES_SINCE = "2026-12-25"      # 이 날짜 이후 기록부터 recorded_at 등 새 규칙이 필수
RECORD_CUTOFF_HOUR = 8          # 분석일 다음 날 08:00(개장 전 거래 시작)부터는 소급 기록

# start: 이 봉이 담은 첫 날짜. 일봉은 date와 같고, 주봉은 그 주 월요일이다.
Bar = namedtuple("Bar", "date open high low close approx start")


def now_kst():
    return dt.datetime.now(KST)


def num(v):
    if v is None:
        return None
    try:
        x = float(str(v).replace(",", "").strip())
    except ValueError:
        return None
    return x if math.isfinite(x) else None


def monday(date):
    d = dt.date.fromisoformat(date)
    return (d - dt.timedelta(days=d.weekday())).isoformat()


def frontmatter(text):
    """닫는 --- 가 있는 YAML frontmatter를 dict로. 없으면 {}."""
    lines = text.lstrip("\ufeff").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    fm = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return fm
        if ":" in line and not line.lstrip().startswith("#"):
            k, _, v = line.partition(":")
            fm[k.strip()] = re.split(r"\s#", v, maxsplit=1)[0].strip()
    return {}


# ---------------------------------------------------------------- 기록
def parse_recorded_at(value):
    try:
        t = dt.datetime.fromisoformat(str(value).strip())
    except ValueError:
        return None
    return t.replace(tzinfo=KST) if t.tzinfo is None else t.astimezone(KST)


def record_time_problem(analysis_date, recorded_at):
    """기록 시각 때문에 채점·모의투자에서 빼야 하면 이유를, 아니면 None을 돌려준다."""
    if recorded_at in (None, "", "unknown"):
        return "작성 시각 누락" if analysis_date >= RULES_SINCE else None
    t = parse_recorded_at(recorded_at)
    if t is None:
        return "작성 시각 형식 오류"
    day = dt.date.fromisoformat(analysis_date)
    if t.date() < day:
        return "작성 시각이 분석일보다 빠름"
    cutoff = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(RECORD_CUTOFF_HOUR), KST)
    return "소급 기록" if t >= cutoff else None


def load_records(history_dir, default_valid_days=10):
    """history/*.md -> 기록 dict 목록(분석일, 코드, 이름 순). excluded에 제외 사유가 들어간다."""
    records = []
    if not history_dir.is_dir():
        return records
    for path in history_dir.glob("*.md"):
        m = NAME_RE.match(path.name)
        if not m:
            continue
        fm = frontmatter(path.read_text(encoding="utf-8"))
        date = fm.get("analysis_date", m.group("date"))
        try:
            dt.date.fromisoformat(date)
        except ValueError:
            date = m.group("date")
        code, verdict = fm.get("ticker", "unknown"), fm.get("verdict", "")
        ref = num(fm.get("reference_price"))
        stop, target = num(fm.get("stop_price")), num(fm.get("target_price"))
        estimated = "entry_type" not in fm
        etype = fm.get("entry_type")
        if estimated:
            # 구조화 계획 도입 전 기록에만 기준가와 %로 추정한다. 구조화 기록의 unknown은 추정하지 않는다.
            etype = "즉시" if verdict in BUY_VERDICTS else "없음"
            sp, tp = num(fm.get("stop_loss_pct")), num(fm.get("target_return_pct"))
            if stop is None and ref and sp is not None:
                stop = ref * (1 + sp / 100)
            if target is None and ref and tp is not None:
                target = ref * (1 + tp / 100)
        excluded = None
        if not CODE_RE.match(code):
            excluded = "미지원(해외 종목 또는 코드 없음)"
        excluded = excluded or record_time_problem(date, fm.get("recorded_at"))
        records.append({
            "file": path.name, "fm": fm, "date": date, "code": code,
            "name": fm.get("stock", m.group("stock")), "verdict": verdict, "ref": ref,
            "entry_type": etype, "entry_price": num(fm.get("entry_price")),
            "entry_price_2": num(fm.get("entry_price_2")), "stop": stop, "target": target,
            "held_stop": num(fm.get("held_stop_price")), "estimated": estimated,
            "time_unknown": not fm.get("recorded_at"),
            "valid_days": int(num(fm.get("entry_valid_days")) or default_valid_days),
            "excluded": excluded,
        })
    return sorted(records, key=lambda r: (r["date"], r["code"], r["name"]))


# ---------------------------------------------------------------- 거래일
def nth_day(calendar, after, n):
    """after 다음 거래일을 1일째로 센 n일째 날짜. 아직 오지 않았으면 None."""
    days = [d for d in calendar if d > after]
    return days[n - 1] if len(days) >= n else None


def next_open_day(calendar, moment):
    """moment 뒤에 처음 열리는 거래일(그날 08:00가 moment보다 늦은 날). 아직 일봉이 없으면 None."""
    return next((d for d in calendar if day_start(d) > moment), None)


def day_start(date):
    return dt.datetime.combine(dt.date.fromisoformat(date), dt.time(RECORD_CUTOFF_HOUR), KST)


def holding_exit_day(calendar, entry_day, n):
    """매수일을 1일째로 센 n일째 거래일. 아직 오지 않았으면 None."""
    days = [d for d in calendar if d >= entry_day]
    return days[n - 1] if len(days) >= n else None


# ---------------------------------------------------------------- 체결·청산
def entry_fill(etype, price, bar):
    """(체결가, 시가 체결 여부) 또는 None."""
    if etype == "즉시":
        return bar.open, True
    if etype == "지정가" and price is not None and bar.low <= price:
        return min(bar.open, price), bar.open <= price
    if etype == "돌파" and price is not None and bar.high >= price:
        return max(bar.open, price), bar.open >= price
    return None


def fill_problem(price, stop, target):
    """체결가가 이미 손절가 이하이거나 목표가 이상이면 계획이 무너진 것이므로 주문을 취소한다."""
    if stop is not None and price <= stop:
        return "체결가가 손절가 이하"
    if target is not None and price >= target:
        return "체결가가 목표가 이상"
    return None


def open_exit(bar, stop, target):
    """전날부터 보유한 물량이 시가에 청산되는지. (가격, 종류, 사유) 또는 None."""
    if stop is not None and bar.open <= stop:
        return bar.open, "stop", "손절(갭하락, 시가)"
    if target is not None and bar.open >= target:
        return bar.open, "target", "목표 도달(갭상승, 시가)"
    return None


def intraday_exit(bar, stop, target, entered_today):
    """장중 청산. 한 봉에서 둘 다 닿으면 손절이 먼저이고, 진입 당일에는 손절만 판정한다."""
    if stop is not None and bar.low <= stop:
        return stop, "stop", "손절"
    if target is not None and not entered_today and bar.high >= target:
        return target, "target", "목표 도달"
    return None


def net_return_pct(buy_price, sell_price, cfg):
    """수수료와 매도세를 뺀 수익률(%)."""
    cost = buy_price * (1 + cfg["buy_fee_pct"] / 100)
    proceeds = sell_price * (1 - (cfg["sell_fee_pct"] + cfg["sell_tax_pct"]) / 100)
    return (proceeds / cost - 1) * 100
