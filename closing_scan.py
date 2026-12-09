#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""종가매매 후보 스캐너 - 장 마감 전(14:50 KST) 실행.

data.json의 유니버스를 실시간 시세로 스캔해 '종가 부근까지 강한 종목'을
선별하고 텔레그램으로 발송한다.

시그널 (CONFIG_SCAN에서 튜닝):
  1) 당일 등락률 +3% ~ +15% (과열 상한가권 제외)
  2) 현재가가 당일 고가의 98% 이상 (막판까지 안 밀림)
  3) 당일 거래대금이 전일 대비 급증 (기본 2.5배 이상)
  4) 시총·거래대금 하한 필터
  가점) 외국인 연속 순매수(전일까지) / 52주 신고가 근접

실행:
  python closing_scan.py            # 스캔 + 텔레그램 발송
  python closing_scan.py --dry-run  # 발송 없이 결과 출력
"""

import argparse
import html
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

try:   # V7.4: 종목 이름 링크와 서식 거부 대비는 notify와 같은 함수를 쓴다. 못 읽으면 링크 없이 이름만 (스캔은 계속)
    from notify import stock_link, tg_post, mask_bot_token
except Exception as _exc:
    print(f"notify.py를 읽지 못해 종목 링크·서식 거부 대비 없이 보냅니다: {_exc}")
    stock_link = lambda name, code=None, index=None: html.escape(str(name or ""))
    tg_post = lambda url, payload: requests.post(url, json=payload, timeout=20)
    mask_bot_token = lambda text, token=None: str(text).replace(token, "***") if token else str(text)

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent
DATA_PATH = ROOT / "data.json"
SITE_URL = "https://km-jang.github.io/kr-idea/"

# --- 튜닝 파라미터 --------------------------------------------------------
CONFIG_SCAN = {
    "chg_min": 3.0,          # 최소 등락률 (%)
    "chg_max": 15.0,         # 최대 등락률 (%) - 그 이상은 과열로 제외
    "near_high": 0.98,       # 현재가 / 당일고가 최소 비율
    "turnover_mult": 2.5,    # 거래대금 전일 대비 최소 배수
    "min_mktcap": 1000,      # 최소 시총 (억)
    "min_turnover": 50,      # 최소 당일 거래대금 (억)
    "top_n": 5,              # 후보 개수
}

# --- 지각 실행 가드 (V6.1, 2026-08-27 실사고) -------------------------------
# GitHub 예약 크론이 하루 통째로 5~11시간 밀린 날, 종가 스캔이 다음날 01:49에
# 실행돼 "이미 확정된 종가"를 보고 후보를 뽑았다. 이건 두 가지로 해롭다:
#   ① 알림이 장 마감 한참 뒤에 도착 = 행동 불가
#   ② 답을 알고 찍은 셈이라(look-ahead) 성적 통계가 부풀려진다
# 그래서 창 밖 실행은 조용히 건너뛴다. 예비 알람이 다음 창에서 다시 시도한다.
LATE_NIGHT_UNTIL = 6          # ops_log.base_day와 같은 규칙 (00~06시 = 전날 몫)
SCAN_LAST = "16:30"           # 종가 스캔이 유의미한 마지막 시각
PULSE_LAST = "15:00"          # 장중 맥박이 유의미한 마지막 시각


def base_day(now):
    """기록 기준일 (ops_log.base_day와 동일 규칙: 새벽 실행은 전날 몫)."""
    if now.hour < LATE_NIGHT_UNTIL:
        now = now - timedelta(days=1)
    return now.strftime("%Y-%m-%d")


def in_window(now, last_hhmm):
    """지금이 그 작업이 의미 있는 시간 창 안인가. 순수 함수."""
    if now.hour < LATE_NIGHT_UNTIL:
        return False                       # 새벽 실행 = 그날 장이 이미 끝났다
    return f"{now:%H:%M}" <= last_hhmm


# --- 마감 투매 눌림 (V6.0) -------------------------------------------------
# 눌림매매 변형 ④: 재료가 살아있는 주도주가 장 막판 데이트레이더 청산 물량에
# 밀리는 구간을 관찰한다. 이 스캔은 실제로 15:00 전후에 실행되므로(크론 14:48 +
# 지연 실측 15:01~15:04) 전략이 노리는 창과 겹친다. 실시간 시세에 당일 고가가
# 실려오므로 "고가 대비 얼마나 밀렸나"를 그 자리에서 판정할 수 있다.
# 강한 마감(scan_candidates)의 정반대 조건이라 같은 데이터로 역방향만 보면 된다.
CONFIG_DUMP = {
    "from_high": 0.94,       # 당일 고가 대비 이 비율 이하로 밀렸을 때 (= -6%↓)
    "chg_floor": -12.0,      # 당일 등락률 하한 (그 아래는 재료 붕괴로 보고 제외)
    "chg_cap": 12.0,         # 당일 등락률 상한 (아직 크게 오른 상태면 눌림이 아님)
    "min_mktcap": 1000,      # 최소 시총 (억)
    "min_turnover": 100,     # 최소 당일 거래대금 (억) - 관심이 살아있어야 한다
    "lead_chg": 5.0,         # 재료 판정 ①: 전일 등락률 이 값 이상
    "lead_near52": 90.0,     # 재료 판정 ②: 52주 고점 대비 이 % 이상
    "lead_fstreak": 3,       # 재료 판정 ③: 외국인 연속 순매수 일수
    "top_n": 5,
}

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

# 종가매매도 개별 종목 발굴 도구: ETF 제외 (2026-08-21 소유자 절충안).
# 목록은 collect.py의 ETF_NAME_PREFIXES와 같은 내용을 유지할 것 (새 브랜드 추가 시 양쪽 함께).
ETF_NAME_PREFIXES = ("KODEX", "TIGER", "RISE", "PLUS", "ACE", "SOL", "KIWOOM",
                     "HANARO", "ARIRANG", "KOSEF", "KoAct", "TIMEFOLIO", "WON",
                     "BNK", "FOCUS", "KCGI", "히어로즈", "마이다스", "에셋플러스")


def is_index_product(name):
    """ETF 등 지수 상품 이름 판별 (collect.py와 동일 규칙: 접두사 + 공백, ETN 포함.
    BNK금융지주 같은 일반 종목 오탐 방지, 2026-08-21)."""
    n = (name or "").strip()
    if "ETN" in n:
        return True
    return n.startswith(tuple(p + " " for p in ETF_NAME_PREFIXES))


def fetch_realtime(codes, chunk=20):
    """네이버 실시간 API - 여러 종목 묶음 조회 → {코드: {price, high, volume, chg}}"""
    out = {}
    for i in range(0, len(codes), chunk):
        batch = ",".join(codes[i:i + chunk])
        url = f"https://polling.finance.naver.com/api/realtime/domestic/stock/{batch}"
        try:
            r = requests.get(url, timeout=12, headers=UA)
            if r.status_code != 200:
                continue
            out.update(parse_realtime(r.json()))
        except Exception:
            continue
        time.sleep(0.1)
    return out


def _num(v):
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


def parse_realtime(data):
    """실시간 API 응답 → {코드: 시세 dict}"""
    out = {}
    for d in (data or {}).get("datas") or []:
        code = str(d.get("itemCode") or "").zfill(6)
        if not code.strip("0"):
            continue
        chg = _num(d.get("fluctuationsRatio"))
        crt = str((d.get("compareToPreviousPrice") or {}).get("code", ""))
        if chg is not None and chg > 0 and crt in ("5", "4"):
            chg = -chg
        out[code] = {
            "price": _num(d.get("closePrice")),
            "high": _num(d.get("highPrice")),
            # 시가·저가는 V6.3(2026-09-03)에 추가. 필드가 없으면 None으로 남고
            # 저장 단계에서 조용히 빠진다 (collect.fetch_daily_hl 참조).
            "open": _num(d.get("openPrice")),
            "low": _num(d.get("lowPrice")),
            "volume": _num(d.get("accumulatedTradingVolume")),
            "chg": chg,
        }
    return out


def scan_candidates(universe, quotes, cfg=None):
    """유니버스(전일 데이터) x 실시간 시세 → 종가매매 후보 목록 (점수순)."""
    cfg = cfg or CONFIG_SCAN
    cands = []
    for s in universe:
        q = quotes.get(s.get("code"))
        if not q or not q.get("price"):
            continue
        if is_index_product(s.get("name")):
            continue                     # ETF 제외 (개별 종목 발굴 목적)
        chg, price, high = q.get("chg"), q["price"], q.get("high")
        if chg is None or not (cfg["chg_min"] <= chg <= cfg["chg_max"]):
            continue
        if not high or price / high < cfg["near_high"]:
            continue
        if (s.get("mktcap_100m") or 0) < cfg["min_mktcap"]:
            continue
        to_today = price * (q.get("volume") or 0) / 1e8
        if to_today < cfg["min_turnover"]:
            continue
        prev_to = (s.get("price") or 0) * (s.get("volume") or 0) / 1e8
        mult = round(to_today / prev_to, 1) if prev_to > 20 else None
        if mult is not None and mult < cfg["turnover_mult"]:
            continue
        # 점수: 등락률 강도 + 고가유지 + 거래대금 배수 + 보조(수급/신고가)
        pts = chg + (price / high) * 10 + min(mult or 0, 10)
        notes = [f"+{chg:.1f}%", f"고가유지 {price/high*100:.0f}%"]
        if mult:
            notes.append(f"대금 {mult}배")
        if (s.get("f_streak") or 0) >= 3:
            pts += 3
            notes.append(f"외인 {s['f_streak']}일 연속")
        if (s.get("near_52w_pct") or 0) >= 90:
            pts += 2
            notes.append("52주 고점권")
        cands.append({"code": s["code"], "name": s["name"], "price": price,
                      "chg": chg, "score": round(pts, 1), "notes": notes})
    cands.sort(key=lambda c: -c["score"])
    return cands[:cfg["top_n"]]


def scan_dump_candidates(universe, quotes, cfg=None):
    """마감 투매 눌림 후보 (V6.0): 재료 살아있는 주도주 x 당일 고가 대비 큰 밀림.

    scan_candidates가 "막판까지 안 밀린 종목"을 뽑는다면 이쪽은 정반대로
    "밀렸는데 재료는 살아있는 종목"을 뽑는다. 관찰용이며 매수 신호가 아니다.
    반환: [{code,name,price,chg,from_high,score,notes}] (밀린 폭이 큰 순)."""
    cfg = cfg or CONFIG_DUMP
    out = []
    for s in universe:
        q = quotes.get(s.get("code"))
        if not q or not q.get("price") or not q.get("high"):
            continue
        if is_index_product(s.get("name")):
            continue
        if not str(s.get("code") or "").endswith("0"):
            continue                       # 우선주·ETN 제외 (본주의 그림자라 중복 신호)
        price, high, chg = q["price"], q["high"], q.get("chg")
        if chg is None or not (cfg["chg_floor"] <= chg <= cfg["chg_cap"]):
            continue
        ratio = price / high
        if ratio > cfg["from_high"]:
            continue                       # 아직 고가 근처 = 투매 눌림이 아니다
        if (s.get("mktcap_100m") or 0) < cfg["min_mktcap"]:
            continue
        turnover = price * (q.get("volume") or 0) / 1e8
        if turnover < cfg["min_turnover"]:
            continue
        # 재료 판정: 전일까지의 주도주 흔적이 하나라도 있어야 한다
        reasons = []
        if (s.get("change_pct") or 0) >= cfg["lead_chg"]:
            reasons.append(f"전일 +{s['change_pct']:.1f}%")
        if (s.get("near_52w_pct") or 0) >= cfg["lead_near52"]:
            reasons.append(f"52주 고점의 {s['near_52w_pct']:.0f}%")
        if (s.get("f_streak") or 0) >= cfg["lead_fstreak"]:
            reasons.append(f"외인 {s['f_streak']}일 연속")
        if not reasons:
            continue
        drop = (1 - ratio) * 100
        notes = [f"고가 대비 -{drop:.1f}%", f"당일 {chg:+.1f}%",
                 f"대금 {turnover:,.0f}억"] + reasons
        out.append({"code": s["code"], "name": s["name"], "price": price,
                    "chg": chg, "from_high": round(drop, 1),
                    "score": round(drop + len(reasons) * 2, 1), "notes": notes})
    out.sort(key=lambda c: -c["score"])
    return out[:cfg["top_n"]]


def build_scan_message(cands, now=None, dumps=None, show_dumps=True):
    """show_dumps=False면 🩸 투매 눌림 블록을 싣지 않는다 (V6.8 벤치: 기록·채점은 계속, 표시는 부활 시만)."""
    e = html.escape
    now = now or datetime.now(KST)
    lines = [f"🔔 <b>종가매매 후보 스캔</b>  <i>({now:%H:%M} 기준)</i>", ""]
    if not cands:
        lines.append("오늘은 조건을 만족하는 종목이 없습니다. (무리한 진입 금지 신호로 해석)")
    else:
        for i, c in enumerate(cands, 1):
            lines.append(f"{i}. <b>{stock_link(c['name'], c.get('code'))}</b> {c['price']:,.0f}원")
            lines.append(f"   {e(' · '.join(c['notes']))}")
    if dumps and show_dumps:
        lines.append("")
        lines.append("🩸 <b>마감 투매 눌림</b> <i>(재료는 살아있는데 막판에 밀린 종목 · 관찰용)</i>")
        for c in dumps:
            lines.append(f"· <b>{stock_link(c['name'], c.get('code'))}</b> {c['price']:,.0f}원 · {e(' · '.join(c['notes']))}")
        lines.append("<i>투매 구간은 반등도 크지만 재료 소멸이면 더 밀립니다. 성적은 대시보드에 자동 집계됩니다.</i>")
    lines.append("")
    lines.append(f'📈 <a href="{SITE_URL}">대시보드</a>')
    lines.append("<i>단기 트레이딩은 위험이 큽니다. 스크리닝 결과일 뿐 매수 신호가 아닙니다.</i>")
    return "\n".join(lines)


def retry_after(payload, default=0):
    """텔레그램 429 응답에서 "몇 초 뒤에 다시 오라"는 값을 뽑는다. 순수 함수.

    2026-09-08 실사고: 429(Too Many Requests, retry after 576)를 한 번 맞고
    재시도 없이 죽는 바람에 종가 스캔 알림과 기록이 통째로 날아갔다.
    """
    try:
        return int((payload or {}).get("parameters", {}).get("retry_after") or default)
    except (TypeError, ValueError, AttributeError):
        return default


def send_telegram(text, retries=3, wait_s=4, max_wait=600):
    """텔레그램 발송. notify.send와 같은 재시도 정책 + 429는 서버가 알려준 만큼 기다린다.

    max_wait는 대기 시간의 총 상한(초)이다. 러너 제한(V7.3b부터 50분) 안에 반드시 끝나야 한다.
    V7.4: 서식 거부면 notify.tg_post가 보통 글로 한 번 더 보낸다.
    """
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("텔레그램 시크릿 없음 - 발송 생략")
        return True
    last, budget = "", max_wait
    for attempt in range(1, retries + 1):
        wait = wait_s
        try:
            r = tg_post(f"https://api.telegram.org/bot{token}/sendMessage",
                        {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                         "disable_web_page_preview": True})
            if r.status_code == 200 and r.json().get("ok"):
                print("발송 완료")
                return True
            last = mask_bot_token(f"{r.status_code} {r.text[:200]}", token)
            if r.status_code == 429:
                try:
                    wait = retry_after(r.json(), wait_s) or wait_s
                except Exception:
                    wait = wait_s
            elif 400 <= r.status_code < 500:
                break                      # 토큰·챗ID 오류는 재시도해도 소용없음
        except Exception as exc:
            last = mask_bot_token(f"{type(exc).__name__}: {exc}", token)
        if attempt >= retries or wait > budget:
            break
        print(f"발송 실패({attempt}/{retries}) - {wait}초 후 재시도: {last}")
        time.sleep(wait)
        budget -= wait
    print(f"텔레그램 발송 실패: {last}")
    return False


def build_pulse_message(data, quotes, now=None):
    """☀️ 장중 시황 요약 (12시대 점심 맥박) - 저장 없이 메시지만."""
    now = now or datetime.now(KST)
    lines = [f"☀️ <b>장중 시황</b>  <i>({now.strftime('%H:%M')})</i>", ""]
    # 지수 (실시간 API의 지수 코드 시도, 실패하면 생략)
    try:
        idx = fetch_realtime(["KOSPI", "KOSDAQ"])
        parts = []
        for name in ("KOSPI", "KOSDAQ"):
            q = idx.get(name)
            if q and q.get("chg") is not None:
                arrow = "▲" if q["chg"] > 0 else ("▼" if q["chg"] < 0 else "-")
                parts.append(f"{name} {arrow}{abs(q['chg']):.2f}%")
        if parts:
            lines.append(" · ".join(parts))
            lines.append("")
    except Exception:
        pass
    # 오늘 5선 장중 성적
    ideas = data.get("ideas") or []
    perf = []
    for s in ideas:
        q = quotes.get(s.get("code"))
        if q and q.get("chg") is not None:
            perf.append((stock_link(s["name"], s.get("code")), q["chg"]))   # V7.4 링크 (이스케이프 포함)
    if perf:
        avg = sum(p[1] for p in perf) / len(perf)
        head = " · ".join(f"{n} {'+' if c > 0 else ''}{c:.1f}%" for n, c in perf[:5])
        lines.append(f"5선 장중 평균 {'+' if avg > 0 else ''}{avg:.1f}%")
        lines.append(f"  {head}")
        lines.append("")
    # 장중 급등 (유니버스 기준 상위)
    universe = {s["code"]: s for s in data.get("all_stocks") or []}
    movers = sorted(
        ((stock_link(universe[c]["name"], c), q["chg"]) for c, q in quotes.items()
         if c in universe and q.get("chg") is not None and q["chg"] >= 5),
        key=lambda x: -x[1])[:3]
    if movers:
        lines.append("🚀 장중 급등: " +
                     " · ".join(f"{n} +{c:.1f}%" for n, c in movers))
    # 관심종목 특이 (±3% 이상)
    try:
        sys.path.insert(0, str(ROOT))
        from notify import parse_watchlist, WATCHLIST_PATH
        # 아침·저녁 관심종목 줄과 같이 1군(상위 15)만 본다
        watch = parse_watchlist(WATCHLIST_PATH.read_text(encoding="utf-8"))[:15]
    except Exception:
        watch = []
    wl = []
    for code in watch:
        q = quotes.get(code)
        if q and q.get("chg") is not None and abs(q["chg"]) >= 3:
            nm = stock_link(universe.get(code, {}).get("name", code), code)
            wl.append(f"{nm} {'+' if q['chg'] > 0 else ''}{q['chg']:.1f}%")
    if wl:
        lines.append("⭐ 관심종목 특이: " + " · ".join(wl[:4]))
    lines.append("")
    lines.append("<i>장중 참고용 · 마감 집계는 저녁 요약에서</i>")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--pulse", action="store_true", help="장중 시황 요약만 발송 (기록 없음)")
    ap.add_argument("--if-not-sent", action="store_true",
                    help="오늘 이미 발송했으면 조용히 종료 (예비 알람용)")
    ap.add_argument("--data", default=str(DATA_PATH))
    args = ap.parse_args()

    try:                               # 휴장일 달력 게이트 (모듈 없으면 기존 동작)
        import holidays_kr
        _reason = holidays_kr.closed_reason()
        if _reason:
            print(f"휴장일({_reason}): 스캔·맥박 생략")
            return
    except ImportError:
        pass

    try:
        data = json.loads(Path(args.data).read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"data.json 읽기 실패: {exc}")
        sys.exit(1)
    if data.get("sample"):
        print("샘플 데이터 상태 - 스캔 생략")
        return
    universe = data.get("all_stocks") or []
    if not universe:
        print("유니버스 없음 (구버전 data.json) - 다음 수집 후 활성화")
        return

    print(f"[1/2] 실시간 시세 조회 ({len(universe)}종목)...")
    quotes = fetch_realtime([s["code"] for s in universe])
    print(f"  → {len(quotes)}종목 수신")
    if len(quotes) < len(universe) * 0.5:
        print("실시간 수신율 저조 - 발송 생략 (장중이 아닐 수 있음)")
        return

    if args.pulse:
        if not in_window(datetime.now(KST), PULSE_LAST):
            print(f"장중 맥박 시간 창({PULSE_LAST}) 초과 - 발송 생략 (크론 지연)")
            return
        try:
            sys.path.insert(0, str(ROOT))
            import notify
        except Exception:
            notify = None
        if args.if_not_sent and notify and notify.already_sent("pulse"):
            print("오늘 점심 맥박 발송 기록 있음 - 예비 조용히 종료")
            return
        msg = build_pulse_message(data, quotes)
        print("[2/2] 장중 시황 요약")
        if args.dry_run:
            print(msg)
            return
        if not send_telegram(msg):
            sys.exit(1)
        if notify:
            notify.mark_sent("pulse")
        return

    if not in_window(datetime.now(KST), SCAN_LAST):
        # 종가를 이미 알고 뽑는 셈이 되어 알림도 통계도 못 쓴다 (V6.1, 2026-08-27 실사고)
        print(f"종가 스캔 시간 창({SCAN_LAST}) 초과 - 스캔·기록 생략 (크론 지연)")
        return
    cands = scan_candidates(universe, quotes)
    try:                                  # 부가 기능 - 실패해도 본 스캔은 나간다
        dumps = scan_dump_candidates(universe, quotes)
    except Exception as exc:
        print(f"투매 눌림 스캔 실패(무시): {exc}")
        dumps = []
    # V6.8 벤치: 투매 눌림은 누적 성적이 나쁘면 기록만 남기고 메시지엔 안 싣는다 (부활 판정은 collect.py)
    ds = data.get("dump_stats") or {}
    show_dumps = (not ds.get("benched")) or bool(ds.get("revived"))
    msg = build_scan_message(cands, dumps=dumps, show_dumps=show_dumps)
    print(f"[2/2] 후보 {len(cands)}건 · 투매 눌림 {len(dumps)}건"
          + ("" if show_dumps else " (벤치 · 기록만, 발송 제외)"))
    if args.dry_run:
        print(msg)
        return
    save_scan_record(cands, dumps=dumps)  # 다음날 성적 채점용 기록
    if not send_telegram(msg):
        sys.exit(1)


SCANS_PATH = ROOT / "scans.json"


def save_scan_record(cands, path=None, keep=30, dumps=None):
    """스캔 결과를 scans.json에 누적 저장 (성과 검증 루프의 재료).
    V6.0부터 마감 투매 눌림 후보를 "dumps" 키로 함께 남긴다 (키 추가만, 규칙 1 무해)."""
    path = Path(path or SCANS_PATH)
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(records, list):
            records = []
    except Exception:
        records = []
    now = datetime.now(KST)
    day = base_day(now)                    # 새벽 실행은 전날 몫 (V6.1 보정)
    records = [r for r in records if r.get("date") != day]
    slim = lambda c: {"code": c["code"], "name": c["name"],
                      "price": c["price"], "chg": c["chg"]}
    rec = {
        "date": day,
        "time": now.strftime("%H:%M"),
        "candidates": [slim(c) for c in cands],
    }
    if dumps:
        rec["dumps"] = [dict(slim(c), from_high=c.get("from_high")) for c in dumps]
    records.append(rec)
    path.write_text(json.dumps(records[-keep:], ensure_ascii=False, indent=1),
                    encoding="utf-8")
    print(f"스캔 기록 저장: {len(cands)}건" + (f" · 투매 눌림 {len(dumps)}건" if dumps else ""))


if __name__ == "__main__":
    main()
