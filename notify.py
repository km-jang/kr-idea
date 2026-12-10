#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""텔레그램 브리핑 발송 - data.json을 읽어 '오늘의 아이디어'를 텔레그램으로 보낸다.

필요 환경변수 (GitHub Secrets로 등록):
  TELEGRAM_BOT_TOKEN : @BotFather에서 발급받은 봇 토큰
  TELEGRAM_CHAT_ID   : 받을 사람의 chat id (@userinfobot으로 확인)

실행:
  python notify.py            # data.json 기준 브리핑 발송
  python notify.py --dry-run  # 발송 없이 메시지 내용만 출력 (테스트)
"""

import argparse
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
DATA_PATH = ROOT / "data.json"
WATCHLIST_PATH = ROOT / "watchlist.txt"
SITE_URL = "https://km-jang.github.io/kr-idea/"
# V7.4 (2026-10-07): 텔레그램 종목 이름을 누르면 네이버 증권 휴대폰 종목 화면이 열린다 (알파와 같은 주소).
# 대시보드의 '차트' 버튼은 옛 PC 주소 그대로다 (휴대폰에서 열면 한 번 넘어간다).
NAVER_STOCK = "https://m.stock.naver.com/domestic/stock/{}/total"
STOCK_CODE = re.compile(r"[0-9A-Z]{6}")   # 숫자 6자리 + 영문 섞인 새 번호 (예: 0126Z0, 00680K)
TAG_RE = re.compile(r"<[^>]+>")


def name_index(data):
    """그날 all_stocks로 만든 이름별 종목번호 표. 회사 이름만 있는 줄(공시 등)에 링크를 걸 때 쓴다 (V7.4)."""
    return {s.get("name"): s.get("code") for s in ((data or {}).get("all_stocks") or [])
            if s.get("name") and s.get("code")}


def stock_link(name, code=None, index=None):
    """종목 이름 하나를 텔레그램 HTML로 (V7.4). 종목번호가 있으면(없으면 index에서 이름으로 찾아)
    누르면 네이버 증권이 열리게 링크를 건다. 번호를 못 구하면 이스케이프한 이름만 쓴다."""
    nm = html.escape(str(name or ""))
    c = str(code or (index or {}).get(name) or "")
    return f'<a href="{NAVER_STOCK.format(c)}">{nm}</a>' if STOCK_CODE.fullmatch(c) else nm


def plain_text(text):
    """HTML 서식을 걷어낸 보통 글 (보이는 글자 그대로). 길이 셈과 서식 거부 재발송에 쓴다 (V7.4)."""
    return html.unescape(TAG_RE.sub("", text or ""))


def tg_len(text):
    """텔레그램 길이 셈: 서식을 뺀 보이는 글자를 UTF-16 단위로 (이모지는 2로 센다).
    텔레그램이 글자 수와 UTF-16 단위 중 무엇으로 4096을 재는지 확인 못 해 더 긴 쪽으로 센다 (V7.4)."""
    return len(plain_text(text).encode("utf-16-le")) // 2


def parse_rejected(status, body):
    """텔레그램이 HTML 서식을 해석하지 못해 거부했나 (400 "can't parse entities")."""
    return status == 400 and "can't parse entities" in (body or "").lower()


_BOT_RE = re.compile(r"(/bot)\d+:[A-Za-z0-9_-]+")


def mask_bot_token(text, token=None):
    """오류 문구 속 텔레그램 봇 토큰을 가린다. requests 예외 문구에는 요청 주소 전체가 들어가
    /bot<토큰>/ 부분이 Actions 로그(공개 저장소)로 샐 수 있어서, 발송 실패 줄을 찍기 전에 거친다.
    token을 주면 주소 모양이 달라도 그 값 자체를 가린다 (2026-12-09)."""
    out = _BOT_RE.sub(r"\1***", str(text))
    if token:
        out = out.replace(token, "***")
    return out


def tg_post(url, payload, post=None):
    """텔레그램에 한 번 보낸다. HTML 서식을 거부하면 서식을 뺀 보통 글로 그 자리에서 한 번 더 보낸다
    (V7.4, 알파와 같은 대비. 재시도 횟수에 넣지 않는다). 마지막 응답을 돌려준다.
    notify.send와 closing_scan.send_telegram이 같이 쓴다."""
    post = post or requests.post
    r = post(url, json=payload, timeout=20)
    if payload.get("parse_mode") and parse_rejected(r.status_code, r.text):
        print(f"텔레그램이 서식을 거부해 서식을 빼고 다시 보냅니다: {r.status_code} {mask_bot_token(r.text[:200])}")
        plain = {k: v for k, v in payload.items() if k != "parse_mode"}
        plain["text"] = plain_text(payload["text"])
        r = post(url, json=plain, timeout=20)
    return r


def parse_watchlist(text):
    """watchlist.txt 내용 → 종목코드 리스트. '# 주석'과 빈 줄 무시, 6자리 숫자만 추출."""
    codes = []
    for line in (text or "").splitlines():
        line = line.split("#", 1)[0].strip()
        m = __import__("re").search(r"\b(\d{6})\b", line)
        if m and m.group(1) not in codes:
            codes.append(m.group(1))
    return codes


def watchlist_lines(data, codes):
    """관심종목 현황 라인 생성 (data.json의 all_stocks 기준). V7.4부터 HTML 줄이다 (종목 이름은 링크)."""
    if not codes:
        return []
    pool = {s["code"]: s for s in (data.get("all_stocks") or [])}
    if not pool:
        for s in (data.get("flow_scan") or []) + (data.get("ideas") or []):
            pool.setdefault(s["code"], s)
    out = []
    for c in codes[:15]:
        s = pool.get(c)
        if not s:
            continue
        chg = s.get("change_pct")
        sign = "" if chg is None else ("▲" if chg > 0 else ("▼" if chg < 0 else "-"))
        chg_s = "" if chg is None else f" {sign}{abs(chg):.1f}%"
        extra = ""
        if (s.get("f_streak") or 0) >= 3:
            extra = f" · 외인{s['f_streak']}일↑"
        out.append(f"· {stock_link(s['name'], c)} {fmt_num(s.get('price'), 0)}{chg_s}{extra}")
    return out


def fmt_num(v, d=2):
    if v is None:
        return "-"
    return f"{v:,.{d}f}".rstrip("0").rstrip(".") if d else f"{v:,.0f}"


def arrow(pct):
    if pct is None:
        return ""
    return "▲" if pct > 0 else ("▼" if pct < 0 else "-")


# ---------------------------------------------------------------------------
# 미국장 연동 (stooq.com 무료 데이터, 키 불필요)
# ---------------------------------------------------------------------------

US_INDICES = [
    ("^spx", "S&P500"), ("^ndq", "나스닥"), ("^sox", "반도체SOX"),
    ("usdkrw", "환율"), ("cl.f", "WTI"),
    ("10usy.b", "미국10년물"),   # V7.0: 금리 수준 한 줄 (야후 ^TNX 폴백). 자동 대응 규칙은 없다
]
US_MAP_PATH = ROOT / "us_kr_map.json"


# stooq 실패 시 야후 파이낸스로 자동 전환하기 위한 심볼 대응표
YAHOO_MAP = {
    "^spx": "^GSPC", "^ndq": "^IXIC", "^sox": "^SOX",
    "usdkrw": "KRW=X", "cl.f": "CL=F", "10usy.b": "^TNX",
    "nvda.us": "NVDA", "mu.us": "MU", "amd.us": "AMD", "tsla.us": "TSLA",
    "aapl.us": "AAPL", "lly.us": "LLY", "avgo.us": "AVGO",
}


def fetch_stooq_change(symbol, days=10):
    """미국 시세: stooq 우선, 실패 시 야후 폴백 → (최근종가, 등락률%)."""
    val, chg = _stooq(symbol, days)
    if val is not None:
        return val, chg
    return _yahoo(YAHOO_MAP.get(symbol, symbol))


def _stooq(symbol, days=10):
    try:
        import datetime as _dt
        end = _dt.date.today()
        start = end - _dt.timedelta(days=days)
        url = (f"https://stooq.com/q/d/l/?s={symbol}"
               f"&d1={start:%Y%m%d}&d2={end:%Y%m%d}&i=d")
        r = requests.get(url, timeout=10,
                         headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code != 200:
            return None, None
        return parse_stooq_csv(r.text)
    except Exception:
        return None, None


def _yahoo(symbol):
    """야후 차트 API (키 불필요) → (최근종가, 등락률%)."""
    try:
        url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
               f"?range=5d&interval=1d")
        r = requests.get(url, timeout=10,
                         headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code != 200:
            return None, None
        return parse_yahoo_chart(r.json())
    except Exception:
        return None, None


def parse_yahoo_chart(data):
    """야후 v8 chart 응답 → (마지막 종가, 등락률%)"""
    try:
        res = data["chart"]["result"][0]
        closes = [c for c in res["indicators"]["quote"][0]["close"] if c is not None]
        if len(closes) >= 2:
            return round(closes[-1], 2), round((closes[-1] / closes[-2] - 1) * 100, 2)
        if closes:
            return round(closes[-1], 2), None
    except (KeyError, IndexError, TypeError):
        pass
    return None, None


def parse_stooq_csv(text):
    """stooq CSV (Date,Open,High,Low,Close[,Volume]) → (마지막 종가, 등락률%)"""
    rows = [ln.split(",") for ln in (text or "").strip().splitlines()[1:] if "," in ln]
    closes = []
    for row in rows:
        try:
            closes.append(float(row[4]))
        except (IndexError, ValueError):
            continue
    if len(closes) < 2:
        return (closes[-1], None) if closes else (None, None)
    last, prev = closes[-1], closes[-2]
    return last, round((last / prev - 1) * 100, 2)


def us_mood_line(chg_map):
    """규칙 기반 시장 분위기 워딩 (API 불필요)."""
    ndq = chg_map.get("나스닥")
    sox = chg_map.get("반도체SOX")
    fx = chg_map.get("환율")
    lines = []
    if ndq is not None:
        if ndq >= 1.5:
            lines.append("미국 기술주 강세 마감 · 성장주 우호적 출발 기대")
        elif ndq <= -1.5:
            lines.append("미국 기술주 약세 마감 · 보수적 접근 권장")
    if sox is not None and abs(sox) >= 2 and (ndq is None or abs(sox) > abs(ndq)):
        lines.append("반도체지수 변동 큼 · 반도체 대형주 갭 주의"
                     if sox < 0 else "반도체지수 강세 · 반도체 대형주 주목")
    if fx is not None and fx >= 0.5:
        lines.append("환율 상승(원화 약세) · 외국인 수급에 부담 가능")
    elif fx is not None and fx <= -0.5:
        lines.append("환율 하락(원화 강세) · 외국인 수급 우호적")
    return " · ".join(lines[:2])


def load_us_map():
    try:
        return json.loads(US_MAP_PATH.read_text(encoding="utf-8")).get("mappings", [])
    except Exception:
        return []


def gap_signal_lines(fetch=None, threshold=3.0, index=None):
    """연동주 매핑: 미국 종목 ±threshold% 이상이면 국내 관련주 라인 생성.
    index(이름별 종목번호 표)를 주면 국내 종목 이름에 링크를 건다 (V7.4)."""
    fetch = fetch or fetch_stooq_change
    out = []
    for m in load_us_map()[:10]:
        _, chg = fetch(m.get("us", ""))
        if chg is None or abs(chg) < threshold:
            continue
        sign = "▲" if chg > 0 else "▼"
        mood = "주목" if chg > 0 else "약세 주의"
        krs = "·".join(stock_link(n, index=index) for n in m.get("kr", [])[:3])
        out.append(f"⚡ {html.escape(str(m.get('us_name') or ''))} {sign}{abs(chg):.1f}% → "
                   f"{html.escape(str(m.get('theme') or ''))} ({krs}) {mood}")
    return out[:4]


def us_part(name, val, chg):
    """미국장 블록의 항목 하나를 문구로. 금리는 %p 등락이 아니라 수준(4.98%)이 정보라 값만 싣는다."""
    arrow_s = "" if chg is None else ("▲" if chg > 0 else "▼")
    if name == "환율":
        return f"환율 {val:,.0f}원{arrow_s}"
    if name == "WTI":
        return f"WTI {val:,.1f}"
    if name == "미국10년물":
        return f"미국10년물 {val:.2f}%{arrow_s}"
    chg_s = "" if chg is None else f"{arrow_s}{abs(chg):.1f}%"
    return f"{name} {chg_s}"


def earn_note(s):
    """V7.0 분기 실적 태그를 아침 브리핑 5선 줄에 한 단어로 (없으면 빈 문자열)."""
    tag = (s.get("earn") or {}).get("tag")
    return {"growth": " · 📈실적 성장", "turn_profit": " · 📈흑자 전환",
            "turn_loss": " · 🩹적자 전환", "loss": " · 🩹연속 적자"}.get(tag, "")


def us_market_block(index=None):
    """아침 브리핑용 미국장 블록. 어떤 실패에도 빈 리스트 반환 (브리핑 발송은 계속).
    index는 연동주 이름 링크용 이름별 종목번호 표 (V7.4)."""
    try:
        chg_map, parts, misses = {}, [], []
        for sym, name in US_INDICES:
            val, chg = fetch_stooq_change(sym)
            if val is None:
                misses.append(name)
                continue
            chg_map[name] = chg
            parts.append(us_part(name, val, chg))
        print(f"미국장 데이터: {len(parts)}/{len(US_INDICES)} 수신"
              + (f" (실패: {', '.join(misses)})" if misses else ""))
        if not parts:
            return []
        lines = ["🌎 <b>밤사이 미국장</b>", html.escape(" · ".join(parts))]   # S&P500의 & (V7.4b)
        mood = us_mood_line(chg_map)
        if mood:
            lines.append(f"<i>{mood}</i>")
        lines.extend(gap_signal_lines(index=index))
        lines.append("")
        return lines
    except Exception:
        return []


KST = timezone(timedelta(hours=9))   # 이 모듈엔 원래 없었다 (V6.1 핫픽스, 2026-08-31)

# 예약 시각 (KST) · 이 시각보다 크게 늦게 도착하면 "지연 발송"임을 머리말로 밝힌다.
# (2026-08-27 실사고: GitHub 크론이 5~11시간 밀려 아침 브리핑이 13:29, 점심 맥박이
#  23:05에 도착했다. 정보 자체는 쓸모 있으므로 발송은 하되 혼동만 막는다)
SCHEDULE_HHMM = {"morning": (8, 3), "evening": (19, 13), "weekly": (18, 7)}
LATE_AFTER_MIN = 120          # 예약보다 이 분수 이상 늦으면 표시


def late_notice(mode, now=None):
    """지연 발송 머리말 (정상 시각이면 빈 문자열). 순수 함수."""
    plan = SCHEDULE_HHMM.get(mode)
    if not plan:
        return ""
    now = now or datetime.now(KST)
    scheduled = now.replace(hour=plan[0], minute=plan[1], second=0, microsecond=0)
    late_min = (now - scheduled).total_seconds() / 60
    if late_min < 0:                       # 자정 넘겨 실행 = 전날 몫이 늦게 온 것
        late_min += 24 * 60
        scheduled -= timedelta(days=1)
    if late_min < LATE_AFTER_MIN:
        return ""
    hours = late_min / 60
    return (f"⏰ <b>지연 발송</b> <i>(예약 {plan[0]:02d}:{plan[1]:02d} → 실제 "
            f"{now:%m/%d %H:%M} · {hours:.1f}시간 늦음)</i>\n"
            f"<i>GitHub 예약 실행이 밀린 것이며 데이터 자체는 정상입니다.</i>\n\n")


def build_message(data):
    """data.json → 텔레그램 메시지 (HTML 포맷)."""
    e = lambda s: html.escape(str(s or ""))
    md = (data.get("market_date") or "").replace("-", ".")
    lines = [f"📊 <b>국내장 아이디어 브리핑</b>  <i>({e(md)} 장 마감 기준)</i>", ""]
    name_codes = name_index(data)     # 회사 이름만 있는 줄에 종목 링크를 걸 때 (V7.4)

    lines.extend(us_market_block(name_codes))   # 🌎 밤사이 미국장 (실패 시 자동 생략)
    lines.extend(compass_lines(data, index=name_codes))  # 🧭 뉴스 나침반 (테마 점화·데뷔)

    idx = data.get("indices") or {}
    k, q = idx.get("KOSPI") or {}, idx.get("KOSDAQ") or {}
    if k.get("value"):
        lines.append(
            f"KOSPI {fmt_num(k['value'])} {arrow(k.get('change_pct'))}"
            f"{abs(k.get('change_pct') or 0):.2f}%"
            f" · KOSDAQ {fmt_num(q.get('value'))} {arrow(q.get('change_pct'))}"
            f"{abs(q.get('change_pct') or 0):.2f}%")
        lines.append("")

    ideas = data.get("ideas") or []
    if ideas:
        bench = data.get("ideas_bench") or {}
        if bench.get("benched"):      # 5선 벤치 (2026-09-21): 성적 부진 구간엔 낮춰 부른다
            lines.append("<b>오늘의 관찰 목록 5선</b>")
            lines.append(f"<i>🪑 최근 {bench.get('n')}거래일 중 시장 평균을 이긴 날 "
                         f"{bench.get('win')}일 · 회복하면 자동 복귀</i>")
        else:
            lines.append("<b>오늘의 아이디어 5선</b>")
        for i, s in enumerate(ideas, 1):
            reasons = " · ".join(s.get("reasons", [])[:2]) or "-"
            lines.append(f"{i}. <b>{stock_link(s['name'], s.get('code'))}</b> ({s.get('score')}점)")
            lines.append(f"   {e(reasons)}{earn_note(s)}")
    else:
        lines.append("오늘은 조건을 만족하는 종목이 없습니다.")
    lines.append("")

    pos = [d for d in (data.get("disclosures") or []) if d.get("sentiment") == "positive"]
    if pos:
        head = ", ".join(f"{stock_link(d['company'], d.get('code'), index=name_codes)}({e(d['tag'])})" for d in pos[:4])
        more = f" 외 {len(pos)-4}건" if len(pos) > 4 else ""
        lines.append(f"🟢 호재성 공시: {head}{more}")

    neg = [d for d in (data.get("disclosures") or []) if d.get("sentiment") == "negative"]
    if neg:
        head = ", ".join(f"{stock_link(d['company'], d.get('code'), index=name_codes)}({e(d['tag'])})" for d in neg[:3])
        more = f" 외 {len(neg)-3}건" if len(neg) > 3 else ""
        lines.append(f"🔴 악재성 공시: {head}{more}")

    it = data.get("insider_trades") or []
    if it:
        buys = [x for x in it if x["net_amt_100m"] > 0][:3]
        sells = [x for x in it if x["net_amt_100m"] < 0][:2]
        if buys:
            head = " · ".join(f"<b>{stock_link(x['name'], x.get('code'))}</b>(+{x['net_amt_100m']}억)"
                              for x in buys)
            lines.append(f"👤 내부자 매수 우세: {head}")
        if sells:
            head = " · ".join(f"{stock_link(x['name'], x.get('code'))}({x['net_amt_100m']}억)" for x in sells)
            lines.append(f"👤 내부자 매도 우세: {head}")
    else:
        iw = data.get("insider_watch") or []
        if iw:
            head = " · ".join(f"{stock_link(x['company'], x.get('code'), index=name_codes)}({x['count']}건)" for x in iw[:4])
            lines.append(f"👤 내부자·대주주 신고 몰림: {head} · 매수/매도 방향은 공시 원문 확인")

    if pos or neg:
        lines.append("")

    sr = data.get("scan_review")
    if sr and sr.get("items"):
        avg = sr["avg_ret_pct"]
        lines.append(f"🔔 어제 종가스캔 성적: 평균 {'+' if avg>0 else ''}{avg}% "
                     f"({len(sr['items'])}종목)")
        lines.append("")

    hot = [s for s in (data.get("all_stocks") or [])
           if (s.get("trend_ratio") or 0) >= 3 or (s.get("news_24h") or 0) >= 10]
    if hot:
        hot.sort(key=lambda s: -(s.get("trend_ratio") or 0))
        names = ", ".join(stock_link(s["name"], s.get("code")) for s in hot[:5])
        lines.append(f"🔥 관심 급증: {names}")
        lines.append("")

    codes = parse_watchlist(
        WATCHLIST_PATH.read_text(encoding="utf-8") if WATCHLIST_PATH.exists() else "")
    events = watchlist_events(data, codes)
    if events:
        lines.append("<b>🚨 관심종목 이벤트</b>")
        lines.extend(events)          # V7.4부터 HTML 줄 (종목 이름 링크, 이스케이프는 함수 안에서)
        lines.append("")
    wl = watchlist_lines(data, codes)
    if wl:
        lines.append("<b>⭐ 내 관심종목</b>")
        lines.extend(wl)
        lines.append("")

    lines.append(f'📈 <a href="{SITE_URL}">대시보드 전체 보기</a>')
    lines.append("<i>투자 참고 자료이며 매수·매도 추천이 아닙니다.</i>")
    return "\n".join(lines)


def watchlist_events(data, codes):
    """관심종목에 생긴 주목 이벤트: 5선 진입 / 급등락 / 공시 발생. V7.4부터 HTML 줄이다 (종목 이름은 링크)."""
    if not codes:
        return []
    codes = codes[:15]   # 1군만 (watchlist.txt 머리말: 16번째부터 2군은 텔레그램 알림 제외, V7.4b)
    out = []
    pool = {s["code"]: s for s in (data.get("all_stocks") or [])}
    names = {c: pool[c]["name"] for c in codes if c in pool}
    idea_codes = {s["code"]: s for s in (data.get("ideas") or [])}
    for c in codes:
        if c not in names:
            continue
        nm = stock_link(names[c], c)
        if c in idea_codes:
            days = idea_codes[c].get("idea_days")
            tag = "오늘의 5선 진입!" if days == 1 else f"5선 {days}일째 선정"
            out.append(f"· {nm} · {tag}")
        chg = pool[c].get("change_pct")
        if chg is not None and abs(chg) >= 5:
            out.append(f"· {nm} · {'급등' if chg > 0 else '급락'} "
                       f"{'+' if chg > 0 else ''}{chg:.1f}%")
    watch_codes = {nm: c for c, nm in names.items()}
    for d in (data.get("disclosures") or []):
        if d.get("company") in watch_codes:
            mark = {"positive": "호재성", "negative": "악재성"}.get(d.get("sentiment"), "")
            out.append(f"· {stock_link(d['company'], watch_codes[d['company']])} · {mark} 공시: "
                       f"{html.escape(str(d.get('tag') or ''))}")
    return out[:6]




def compass_lines(data, brief=False, index=None):
    """뉴스 나침반 블록 (아침·저녁 공용). brief=True면 압축판. index는 이름별 종목번호 표 (V7.4, 없으면 만든다)."""
    e = lambda s: html.escape(str(s or ""))
    nc = data.get("news_compass")
    if not nc:
        return []
    lines = []
    hot = nc.get("hot_themes") or []
    debuts = nc.get("debuts") or []
    if not hot and not debuts:
        return []
    lines.append("🧭 <b>뉴스 나침반</b>")
    name_codes = name_index(data) if index is None else index   # 테마 종목에 번호가 없을 때 (V7.4)
    for t in hot[:3]:
        lines.append(f"🔥 {e(t['name'])} 점화 · 기사 {t['count']}건 (평소 {t['mult']}배)")
        for s in (t.get("stocks") or [])[:3]:
            chg = s.get("change_pct")
            chg_s = "" if chg is None else f" {'+' if chg > 0 else ''}{chg:.1f}%"
            lines.append(f"   {stock_link(s['name'], s.get('code'), name_codes)}{chg_s} · {e(s['verdict'])}")
    if debuts and not brief:
        names = " · ".join(
            f"{stock_link(d['name'], d.get('code'))}({d['news_24h']}건{'·호재' if (d.get('news_pos') or 0) > (d.get('news_neg') or 0) else ''})"
            for d in debuts[:4])
        lines.append(f"🐣 뉴스 데뷔: {names}")
    elif debuts:
        lines.append(f"🐣 뉴스 데뷔 {len(debuts)}종목 (대시보드 확인)")
    lines.append("")
    return lines

SCREEN_LABELS = {"vacancy": "🏦 빈집털이", "pullback": "🎯 대장주 눌림목",
                 "hotmoney": "🔥 종합 수급", "stealth": "🤫 몰래 매집",
                 "gate52": "🚪 신고가 문앞", "turnflow": "🚰 수급 물꼬"}

BENCHED_DEFAULT = ("gate52", "hotmoney")   # 구 data.json(플래그 없음) 폴백 · 원본은 collect.CONFIG_BENCH


def screen_lines(data):
    """조건 검색 적중 블록 (저녁 요약용) - 적중 없으면 빈 리스트.
    V6.8 벤치 제도: 누적 부진 검색식은 채점만 계속하고 브리핑엔 안 싣는다. 서버 판정(screen_stats의
    benched/revived)이 부활이면 🔁 표시로 돌아온다. 플래그가 없는 구 데이터는 기본 벤치 목록으로."""
    e = lambda t: html.escape(str(t or ""))
    screens = data.get("screens") or {}
    stats = data.get("screen_stats") or {}
    out = []
    for key, label in SCREEN_LABELS.items():
        hits = screens.get(key) or []
        st = stats.get(key) or {}
        benched = st["benched"] if "benched" in st else (key in BENCHED_DEFAULT)
        if benched and not st.get("revived"):
            continue
        if hits:
            names = " · ".join(f"<b>{stock_link(h['name'], h.get('code'))}</b>({e(h['why'])})" for h in hits[:3])
            out.append(f"{'🔁 ' if benched else ''}{label}: {names}")
    if out:
        out.insert(0, "🔎 <b>조건 검색 적중</b>")
        out.append("")
    return out


def swing_lines(data, top=3):
    """5일선 스윙 후보 상위 (저녁 요약용) - 후보 없으면 빈 리스트 (0픽셀)."""
    e = lambda t: html.escape(str(t or ""))
    swing = data.get("swing") or []
    if not swing:
        return []
    out = [f'📈 <b><a href="{SITE_URL}swing.html">스윙 후보</a></b> (5일선 단기)']
    for p in swing[:top]:
        setup = e(p["setups"][0]) if p.get("setups") else ""
        tail = f" · {setup}" if setup else ""
        out.append(f"<b>{stock_link(p.get('name'), p.get('code'))}</b> {p.get('swing')}점{tail} · "
                   f"목표 +{p.get('target_pct')}% / 손절 {p.get('stop_pct')}%")
    out.append("")
    return out


def swing_exit_signal(s):
    """종목 1개의 청산 신호 판정 (이평선 기준). 반환: (레벨, 문구) 또는 None.
    🔴 생명선(20일선) 이탈 = 손절 검토 · 🟡 5일선 이탈 = 단기 주의."""
    px, ma5, ma20 = s.get("price"), s.get("ma5"), s.get("ma20")
    if not (px and ma20):
        return None
    if px < ma20:
        return ("stop", f"20일선(생명선) {fmt_num(ma20, 0)} 이탈, 손절 검토")
    if ma5 and px < ma5:
        return ("warn", f"5일선 {fmt_num(ma5, 0)} 이탈, 단기 주의")
    return None


def swing_exit_lines(data):
    """관심종목(watchlist.txt)의 청산 신호 (저녁 요약용) - 신호 있을 때만 (0픽셀)."""
    e = lambda t: html.escape(str(t or ""))
    try:
        codes = parse_watchlist(WATCHLIST_PATH.read_text(encoding="utf-8")
                                if WATCHLIST_PATH.exists() else "")
    except Exception:
        codes = []
    if not codes:
        return []
    by = {s.get("code"): s for s in (data.get("all_stocks") or [])}
    hits = []
    for c in codes:
        s = by.get(c)
        if not s:
            continue
        sig = swing_exit_signal(s)
        if sig:
            hits.append((sig[0], s.get("name"), sig[1], c))
    if not hits:
        return []
    order = {"stop": 0, "warn": 1}
    hits.sort(key=lambda h: order.get(h[0], 9))
    out = ["🚪 <b>내 종목 청산 신호</b>"]
    for lvl, name, why, code in hits[:5]:
        icon = "🔴" if lvl == "stop" else "🟡"
        out.append(f"{icon} <b>{stock_link(name, code)}</b> · {e(why)}")
    out.append("")
    return out


def stale_notice(data, today=None):
    """침묵 정지 방어: 평일인데 데이터 기준일이 오늘이 아니면 경고 라인."""
    today = today or kst_today()
    md = data.get("market_date") or ""
    try:
        t = datetime.strptime(today, "%Y-%m-%d")
    except Exception:
        return []
    if t.weekday() >= 5 or not md or md == today:
        return []
    return [f"⚠️ 오늘({today}) 새 데이터가 수집되지 않았습니다 · 기준일 {md}",
            "휴장일이면 정상 · 평일인데 이틀 연속이면 PLAYBOOK 점검 필요", ""]


def mine_lines(data):
    """지뢰 경고 (저녁 요약용) - 감지된 날만, 관심종목 겹침은 강조."""
    e = lambda t: html.escape(str(t or ""))
    mines = data.get("mines") or []
    if not mines:
        return []
    top = mines[0]
    extra = f" 외 {len(mines)-1}종목" if len(mines) > 1 else ""
    out = [f"💣 위험 신호 누적: <b>{stock_link(top['name'], top.get('code'))}</b>({top['score']}점 · "
           f"{e(top['reasons'][0] if top.get('reasons') else '')}){extra}"]
    try:
        codes = parse_watchlist(WATCHLIST_PATH.read_text(encoding="utf-8"))
    except Exception:
        codes = []
    hit = [m for m in mines if m.get("code") in codes]
    if hit:
        out.append("⚠️ <b>관심종목 중 지뢰 감지</b>: " +
                   " · ".join(f"{stock_link(m['name'], m.get('code'))}({m['score']}점)" for m in hit[:3]))
    out.append("")
    return out


def build_evening_message(data):
    """저녁 마감 요약 - 짧은 버전."""
    e = lambda s: html.escape(str(s or ""))
    md = (data.get("market_date") or "").replace("-", ".")
    idx = data.get("indices") or {}
    k, q = idx.get("KOSPI") or {}, idx.get("KOSDAQ") or {}
    lines = [f"🌙 <b>마감 요약</b>  <i>({e(md)})</i>", ""]
    lines.extend(stale_notice(data))
    lines.extend(swing_exit_lines(data))
    lines.extend(swing_lines(data))
    lines.extend(screen_lines(data))
    lines.extend(mine_lines(data))
    if k.get("value"):
        lines.append(
            f"KOSPI {fmt_num(k['value'])} {arrow(k.get('change_pct'))}"
            f"{abs(k.get('change_pct') or 0):.2f}%"
            f" · KOSDAQ {fmt_num(q.get('value'))} {arrow(q.get('change_pct'))}"
            f"{abs(q.get('change_pct') or 0):.2f}%")
    ideas = data.get("ideas") or []
    if ideas:
        names = " · ".join(
            f"{stock_link(s['name'], s.get('code'))}{' 🆕' if s.get('idea_days') == 1 else ''}" for s in ideas)
        label = "관찰 목록 5선" if (data.get("ideas_bench") or {}).get("benched") else "오늘의 5선"
        lines.append(f"{label}: {names}")
    lines.extend([""] if compass_lines(data, brief=True) else [])
    lines.extend(compass_lines(data, brief=True))
    movers = sorted([s for s in (data.get("all_stocks") or [])
                     if abs(s.get("change_pct") or 0) >= 8],
                    key=lambda s: -abs(s.get("change_pct") or 0))[:3]
    if movers:
        lines.append("🚀 오늘 급등락: " + " · ".join(
            f"{stock_link(s['name'], s.get('code'))} {'+' if s['change_pct']>0 else ''}{s['change_pct']:.1f}%"
            for s in movers))
    wl = watchlist_lines(data, parse_watchlist(
        WATCHLIST_PATH.read_text(encoding="utf-8") if WATCHLIST_PATH.exists() else ""))
    if wl:
        lines.append("")
        lines.append("<b>⭐ 내 관심종목</b>")
        lines.extend(wl)              # V7.4부터 HTML 줄
    lines.append("")
    lines.append(f'상세는 내일 아침 8시 브리핑 또는 <a href="{SITE_URL}">대시보드</a>에서.')
    return "\n".join(lines)


def week_span(trend):
    """주간 등락의 구간: 지난주 마지막 거래일 종가 → 이번 주 마지막 종가.
    예전엔 최근 5개 점의 첫날을 기준으로 삼아 월요일 하루 등락이 빠졌다
    (2026-09-14 주: 월요일 -5%가 빠져 +3.14%로 표시). 날짜를 못 읽으면 옛 방식."""
    if len(trend) < 2:
        return []
    try:
        last = datetime.strptime(trend[-1]["d"], "%Y-%m-%d")
        monday = (last - timedelta(days=last.weekday())).strftime("%Y-%m-%d")
        prev = [t for t in trend if t["d"] < monday]
        if prev:
            return [prev[-1], trend[-1]]
    except Exception:
        pass
    return trend[-5:]


def ideas_vs_market(hist_dir=None, max_days=30):
    """5선이 시장 평균(전 종목 단순 평균)을 이겼는지 날짜별로 한 번씩만 센다.

    성적표의 '선정일→현재' 승률은 같은 종목이 매일 뽑히면 한 묶음을 여러 번
    세는 값이라, 다음날·5거래일 뒤 기준의 시장 대비 성적을 나란히 보여준다.
    history/만 읽는다 (요청 0, data.json 무변경). 표본 5일 미만이면 None."""
    hist_dir = Path(hist_dir) if hist_dir else ROOT / "history"
    try:
        files = sorted(hist_dir.glob("*.json"))[-(max_days + 5):]
    except Exception:
        return None
    days = []
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        px = {s["code"]: s["price"] for s in d.get("all_stocks") or []
              if s.get("code") and s.get("price")}
        ideas = [s for s in d.get("ideas") or [] if s.get("code") and s.get("price")]
        ideas = [s for i, s in enumerate(ideas)   # 같은 종목번호는 한 번만 (옛 기록 중복, 2026-12-10)
                 if s["code"] not in {x["code"] for x in ideas[:i]}]
        days.append((px, ideas))

    def excess(i, h):
        px, ideas = days[i]
        nxt = days[i + h][0]
        uni = [nxt[c] / p - 1 for c, p in px.items() if c in nxt]
        mine = [nxt[s["code"]] / s["price"] - 1 for s in ideas if s["code"] in nxt]
        if len(uni) < 50 or not mine:
            return None
        return (sum(mine) / len(mine) - sum(uni) / len(uni)) * 100

    out = {}
    for h in (1, 5):
        ex = [x for x in (excess(i, h) for i in range(len(days) - h)) if x is not None]
        ex = ex[-max_days:]
        if len(ex) >= 5:
            out[f"d{h}"] = {"n": len(ex), "avg": round(sum(ex) / len(ex), 2),
                            "win_pct": round(sum(1 for x in ex if x > 0) / len(ex) * 100)}
    # 쏠림: 최근 5일 5선에서 한 섹터가 차지한 비중
    secs = [s.get("sector") for _, ideas in days[-5:] for s in ideas if s.get("sector")]
    if len(secs) >= 10:
        top = max(set(secs), key=secs.count)
        out["crowd"] = {"sector": top, "pct": round(secs.count(top) / len(secs) * 100)}
    return out or None


def build_weekly_message(data, hist_dir=None):
    """일요일 저녁 주간 결산 - 성과 트래킹 기반."""
    e = lambda s: html.escape(str(s or ""))
    lines = ["📅 <b>주간 결산</b>", ""]

    trend = data.get("kospi_trend") or []
    week = week_span(trend)
    if len(week) >= 2 and week[0].get("v"):
        chg = (week[-1]["v"] / week[0]["v"] - 1) * 100
        sign = "▲" if chg > 0 else ("▼" if chg < 0 else "-")
        lines.append(f"KOSPI 주간 {sign}{abs(chg):.2f}%  "
                     f"({fmt_num(week[0]['v'])} → {fmt_num(week[-1]['v'])})")
        lines.append("")

    p = data.get("performance") or {}
    s = p.get("summary") or {}
    if p.get("days"):
        lines.append("<b>아이디어 5선 성적표</b>")
        avg = s.get("avg_ret_pct")
        lines.append(f"· 평균 수익률(선정일→현재): "
                     f"{'+' if (avg or 0) > 0 else ''}{avg}%")
        lines.append(f"· 승률: {s.get('win_rate_pct')}%  ·  "
                     f"KOSPI 대비 우위: {s.get('beat_kospi_pct')}%  ·  "
                     f"추적 {p['days']}일")
        lines.append("  <i>위 두 값은 지난 선정분을 모두 오늘 가격으로 잰 것이라, "
                     "같은 종목이 여러 날 뽑히면 한꺼번에 움직입니다.</i>")
        vm = ideas_vs_market(hist_dir) or {}
        for h, label in ((1, "다음 거래일"), (5, "5거래일 뒤")):
            x = vm.get(f"d{h}")
            if x:
                lines.append(f"· {label} 시장 평균을 이긴 날: {x['win_pct']}% "
                             f"({x['n']}일, 평균 {x['avg']:+.2f}%p)")
        c = vm.get("crowd")
        if c and c["pct"] >= 50:
            lines.append(f"· ⚠️ 쏠림: 최근 5일 5선의 {c['pct']}%가 {e(c['sector'])}")
        recs = p.get("records") or []
        if recs:
            best = max(recs, key=lambda r: r["avg_ret_pct"])
            worst = min(recs, key=lambda r: r["avg_ret_pct"])
            lines.append(f"· 최고의 날: {e(best['date'][5:])} "
                         f"({best['avg_ret_pct']:+}%) / 아쉬운 날: {e(worst['date'][5:])} "
                         f"({worst['avg_ret_pct']:+}%)")
            # 이번 주 최다 선정 종목
            cnt, code_of = {}, {}
            for r in recs[:5]:
                for it in r.get("ideas", []):
                    cnt[it["name"]] = cnt.get(it["name"], 0) + 1
                    code_of.setdefault(it["name"], it.get("code"))   # V7.4 이름 링크용
            top = sorted(cnt.items(), key=lambda x: -x[1])[:3]
            if top:
                lines.append("· 최다 선정: " +
                             ", ".join(f"{stock_link(n, code_of.get(n))}({c}회)" for n, c in top))
    else:
        lines.append("아직 성과 데이터가 쌓이는 중입니다. 다음 주부터 성적표가 나옵니다.")

    race = (data.get("strategy_race") or {}).get("rank") or []
    if race:
        lines.append("")
        lines.append("<b>🏁 전략 리그 순위</b>")
        for i, x in enumerate(race, 1):
            v = x["total_pct"]
            note = " (시험 선수 · 합류 전 구간은 재계산값)" if x["name"] == "전환형" else ""
            lines.append(f"{i}위 {e(x['name'])} {'+' if v > 0 else ''}{v}%{note}")
    duel = (data.get("strategy_race") or {}).get("duel") or {}
    if duel.get("days"):
        lines.append(f"🆕 {e(duel.get('name'))} 합류 후 {duel['days']}일: "
                     f"{duel.get('pct') or 0:+}% · 기본형 {duel.get('base_pct') or 0:+}%")
    lines.append("")
    lines.extend(weekly_extra_lines(data))
    lines.append(f'📈 <a href="{SITE_URL}">대시보드에서 상세 보기</a>')
    lines.append("<i>투자 참고 자료이며 매수·매도 추천이 아닙니다.</i>")
    return "\n".join(lines)


def weekly_extra_lines(data, today=None):
    """주간 결산 끝: 졸업생 복기(S12) + 튜닝 제안(S13) + 시스템 건강 체크
    + (매월 첫 일요일) 백업 리마인더."""
    today = today or kst_today()
    out = []
    # S12: 5선 졸업생 복기 · 내보낸 판단이 옳았나
    grads = data.get("graduates") or []
    if grads:
        best, worst = grads[0], grads[-1]
        parts = []
        if best.get("ret_pct", 0) >= 3:
            parts.append(f"아쉬움 <b>{stock_link(best['name'], best.get('code'))}</b> "
                         f"제외 후 +{best['ret_pct']}%")
        if worst.get("ret_pct", 0) <= -3 and worst is not best:
            parts.append(f"잘 내보냄 <b>{stock_link(worst['name'], worst.get('code'))}</b> "
                         f"{worst['ret_pct']}%")
        if parts:
            out.append("🎓 졸업생 복기: " + " · ".join(parts))
    # S13: 전략 리그 기반 튜닝 제안
    # 전환형은 가중치 조합이 아닌 시험 선수(합류 전 구간은 재계산값)라 이 제안에서 뺀다
    rank = [x for x in (data.get("strategy_race") or {}).get("rank") or []
            if x.get("name") != "전환형"]
    if len(rank) >= 2:
        leader = rank[0]
        base = next((x for x in rank if "기본" in x.get("name", "")), None)
        if base and leader is not base:
            margin = round(leader["total_pct"] - base["total_pct"], 1)
            if margin >= 2.0:
                out.append(f"💡 튜닝 제안: <b>{html.escape(leader['name'])}</b>이 "
                           f"기본형을 {margin}%p 앞서는 중 · 2~3주 지속되면 "
                           f"CONFIG 가중치 반영 검토 (README 튜닝 가이드)")
    # 시스템 건강: 최근 7일간 수집된 거래일 수
    trend = data.get("kospi_trend") or []
    try:
        from datetime import date
        t = date(*map(int, today.split("-")))
        recent = [p for p in trend if p.get("d")
                  and 0 <= (t - date(*map(int, p["d"].split("-")))).days <= 6]
        n = len({p["d"] for p in recent})
    except Exception:
        n = 0
    if trend:
        latest = trend[-1].get("d", "?")
        out.append(f"🔧 시스템: 이번 주 수집 {n}일 · 최신 데이터 {latest}")
    # 매월 첫 일요일 = 백업의 날
    if int(today.split("-")[2]) <= 7:
        out.append("💾 <b>백업의 날</b>: ① 저장소에서 Code→Download ZIP "
                   "② 대시보드 포트폴리오 백업(CSV) · 자세한 방법은 PLAYBOOK.md 7번")
    if out:
        out.append("")
    return out


def clamp_telegram(text, limit=4096):
    """텔레그램 4096자 제한 방어. 초과 시 줄 경계에서 잘라 태그 균형 유지 + 안내 한 줄.
    (줄 단위로 자르므로 <b>…</b> 같은 한 줄 안의 태그가 중간에 끊기지 않는다.)
    V7.4: 텔레그램은 서식을 해석한 뒤 보이는 글자로 세므로 태그·링크 주소는 빼고 센다 (tg_len)
    (예전처럼 원문으로 세면 종목 링크 40개 안팎이 붙은 아침 브리핑 끝이 잘린다)."""
    if tg_len(text) <= limit:
        return text
    notice = "\n…(길어서 일부 생략 · 대시보드에서 전체 확인)"
    budget = limit - tg_len(notice)
    kept, used = [], 0
    for line in text.split("\n"):
        n = tg_len(line) + (1 if kept else 0)
        if used + n > budget:
            break
        kept.append(line)
        used += n
    if used < budget // 2:           # 적당한 줄 경계가 없으면 서식을 빼고 보이는 글자로 자름
        cut = plain_text(text)[:budget]
        while len(cut.encode("utf-16-le")) // 2 > budget:   # 이모지(UTF-16 2단위)가 섞이면 더 덜어낸다
            cut = cut[:-1]
        return html.escape(cut, quote=False) + notice
    return "\n".join(kept) + notice


def send(token, chat_id, text, retries=3, wait_s=4):
    """텔레그램 발송. 일시적 오류(네트워크·서버)는 재시도, 설정 오류(400번대)는 즉시 중단.
    V7.4: 서식 거부면 tg_post가 보통 글로 한 번 더 보낸다."""
    text = clamp_telegram(text)
    last = ""
    for attempt in range(1, retries + 1):
        try:
            r = tg_post(f"https://api.telegram.org/bot{token}/sendMessage",
                        {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                         "disable_web_page_preview": True})
            if r.status_code == 200 and r.json().get("ok"):
                return True
            last = mask_bot_token(f"{r.status_code} {r.text[:300]}", token)
            if 400 <= r.status_code < 500 and r.status_code != 429:
                break  # 토큰/챗ID 오류 등은 재시도해도 소용없음
        except Exception as exc:
            last = mask_bot_token(f"{type(exc).__name__}: {exc}", token)
        if attempt < retries:
            print(f"발송 실패({attempt}/{retries}) - {wait_s}초 후 재시도: {last}")
            time.sleep(wait_s)
    print(f"텔레그램 발송 실패: {last}")
    return False


SENT_LOG = Path(__file__).parent / "sent_log.json"

def mark_sent(mode):
    """발송 장부 기록 (예비 알람의 중복 발송 방지용)."""
    try:
        log = json.loads(SENT_LOG.read_text(encoding="utf-8")) if SENT_LOG.exists() else {}
    except Exception:
        log = {}
    log[mode] = kst_today()
    try:
        SENT_LOG.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as exc:
        print(f"발송 장부 기록 실패(무시): {exc}")

def already_sent(mode):
    try:
        log = json.loads(SENT_LOG.read_text(encoding="utf-8"))
        return log.get(mode) == kst_today()
    except Exception:
        return False

def kst_today(now=None):
    """발송 장부·경고 문구의 '오늘' = 기준일 (B안, 2026-09-22). 06시 전 실행은 전날 몫.
    예전엔 달력 날짜라 8/31 저녁 발송이 9/1 새벽에 돌자 장부에 9/1로 적혀 성적표가 X가 됐다."""
    try:
        import holidays_kr
    except ImportError:          # 달력 모듈이 없으면 옛 방식 (보정 없음)
        return (datetime.now(KST) if now is None else now).strftime("%Y-%m-%d")
    return holidays_kr.base_day(now)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="발송 없이 내용만 출력")
    ap.add_argument("--evening", action="store_true", help="저녁 마감 요약 (짧은 버전)")
    ap.add_argument("--weekly", action="store_true", help="일요일 주간 결산")
    ap.add_argument("--if-not-sent", action="store_true",
                    help="오늘 이미 발송했으면 조용히 종료 (예비 알람용)")
    ap.add_argument("--data", default=str(DATA_PATH))
    args = ap.parse_args()

    mode = "weekly" if args.weekly else "evening" if args.evening else "morning"
    if args.if_not_sent and already_sent(mode):
        print(f"오늘 {mode} 발송 완료 기록 있음 - 예비 알람 조용히 종료")
        return

    try:
        data = json.loads(Path(args.data).read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"data.json 읽기 실패: {exc}")
        sys.exit(1)

    if data.get("sample"):
        print("샘플 데이터 상태 - 발송 생략 (첫 수집 후 발송됩니다)")
        return

    # 휴장일 달력: 저녁 요약은 쉬고, 아침 브리핑엔 안내 한 줄 (모듈 없으면 기존 동작)
    holiday = None
    try:
        import holidays_kr
        holiday = holidays_kr.closed_reason()
    except ImportError:
        pass
    if holiday and holiday != "주말" and mode == "evening":
        print(f"휴장일({holiday}): 저녁 요약 발송 생략")
        return

    msg = (build_weekly_message(data) if args.weekly
           else build_evening_message(data) if args.evening
           else build_message(data))
    if holiday and holiday != "주말" and mode == "morning":
        msg = f"📅 오늘은 휴장일입니다 ({holiday}). 국내장 알림은 다음 거래일에 재개됩니다.\n\n" + msg
    late = late_notice(mode)          # 크론 지연 시 "지연 발송" 머리말 (V6.1)
    if late:
        msg = late + msg

    if args.dry_run:
        print(msg)
        return

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 시크릿이 없어 발송 생략")
        return

    if send(token, chat_id, msg):
        mark_sent(mode)
        print("브리핑 발송 완료")
    else:
        sys.exit(1)


if __name__ == "__main__":
    main()
