#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
국내장 투자 아이디어 대시보드 - 데이터 수집 파이프라인

데이터 소스 (모두 무료, 로그인 불필요):
  1. 네이버 증권 모바일 JSON API  - 시세/시가총액/PER/PBR/배당 (m.stock.naver.com)
  2. 네이버 증권 투자자별 매매동향 - 외국인/기관 순매매 (m.stock.naver.com/api/stock/{code}/trend)
     (2026-09-11까지는 finance.naver.com/item/frgn.naver 표를 긁었으나 그날 저녁부터 네이버가
      PC 금융 페이지를 stock.naver.com으로 리다이렉트해 표가 사라졌다. 사고 10, V6.6)
  2b. 네이버 일봉 차트 API         - 차트 카드용 120일 시가·고가·저가·종가·거래량
     (api.stock.naver.com/chart/domestic/item/{code}/day)
  2c. 네이버 리서치 목록 API       - 증권사 종목분석 리포트 (m.stock.naver.com/api/research/company)
  3. DART RSS                     - 당일 공시 (dart.fss.or.kr/api/todayRSS.xml)
  4. OpenDART API (선택)          - DART_API_KEY 환경변수 설정 시 최근 3일 공시로 확장

실행:
  python collect.py                 # 전체 수집 → docs/data.json
  python collect.py --sample        # 오프라인 샘플 데이터 생성 (테스트용)
  python collect.py --max-universe 30   # 소규모 테스트 실행

주의: GitHub Actions 등 자유로운 네트워크 환경에서 실행해야 합니다.
"""

import argparse
import json
import os
import random
import re
import sys
import time
import traceback
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path

import requests

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent
OUT_PATH = ROOT / "data.json"

# ===========================================================================
# 튜닝 파라미터 - 점수 산식과 필터를 조절하려면 여기만 수정하면 됩니다.
# (자세한 설명은 README.md의 '튜닝 가이드' 참고)
# ===========================================================================
CONFIG = {
    # 유니버스
    "kospi_n": 400,             # 코스피 시총 상위 몇 종목 (2026-08-21 300→400, 소유자 확정)
    "kosdaq_n": 300,            # 코스닥 시총 상위 몇 종목 (2026-08-21 200→300, 소유자 확정)
    # 아이디어 선정
    "idea_count": 5,            # 오늘의 아이디어 개수
    "idea_min_mktcap": 3000,    # 최소 시가총액 (억원)
    "min_turnover_100m": 30,    # 최소 일 거래대금 (억원) - 미달 종목은 5선/스캐너 제외
    # 심리 시그널 (네이버 개발자 키 있을 때만 동작: NAVER_CLIENT_ID/SECRET)
    "senti_top_n": 100,         # 점수 상위 몇 종목에 대해 심리 조회
    "senti_trend_hot": 3.0,     # 검색량 오늘/30일평균 이 배수 이상이면 급증
    "senti_news_hot": 10,       # 24시간 기사 수 이 값 이상이면 뉴스 급증
    # 수급 점수 (최대 40)
    "flow_f_streak_cap": 10,    # 외국인 연속일 상한 (x2점 = 최대 20)
    "flow_i_streak_cap": 5,     # 기관 연속일 상한 (x2점 = 최대 10)
    "flow_both_bonus": 5,       # 외인+기관 동반(각 3일↑) 보너스
    "flow_big_amt_100m": 100,   # 외인 5일 순매수 이 금액(억)↑이면 +5
    # 밸류 점수 (최대 40)
    "value_pbr_pts": 15,        # 저PBR 백분위 배점
    "value_dvr_pts": 15,        # 고배당 백분위 배점
    "value_per_max": 12,        # PER 이 값 미만이면 +10
    # 모멘텀 점수 (최대 10): 52주 최고가 대비 현재가 비율 구간
    "mom_tiers": [(0.95, 10.0), (0.90, 7.0), (0.85, 4.0)],
    # 뉴스 나침반
    "compass_debut_prev_max": 1.0,   # 데뷔: 최근 평균 기사 이 값 이하였다가
    "compass_debut_today_min": 3,    # 데뷔: 오늘 기사 이 값 이상 (보수적)
    "compass_theme_hot_mult": 3.0,   # 테마 점화: 7일 평균 대비 배수
    "compass_react_chg": 3.0,        # '주가 반응' 판정 등락률(%)
    # 침묵 레이더 (무관심 바닥 탐지)
    "insider_min_count": 2,     # 내부자/5%룰 보고 몇 건 이상이면 "몰림"으로 표시
    "silence_vol_max": 0.5,     # 거래량이 평소 평균의 이 비율 이하
    "silence_chg_max": 1.5,     # 당일 등락률 절대값 상한 (횡보 조건)
    "silence_news_max": 2,      # 24시간 기사 수 상한
    "silence_trend_max": 0.8,   # 검색량 배수 상한 (평소보다 조용)
    "silence_min_turnover": 30, # 평소 거래대금 하한 (억) - 원래 유동성 있던 종목만
    # 품질 가드
    "guard_min_universe": 150,
    "guard_min_flow_ratio": 0.5,
    "guard_min_fund_ratio": 0.4,
}

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
HEADERS = {"User-Agent": UA, "Accept": "application/json, text/html;q=0.9,*/*;q=0.8",
           "Referer": "https://m.stock.naver.com/"}

SESSION = requests.Session()
SESSION.headers.update(HEADERS)

REQUEST_DELAY = 0.12          # 서버 예의용 딜레이(초)
TIMEOUT = 15

# ---------------------------------------------------------------------------
# 공통 유틸
# ---------------------------------------------------------------------------

def to_num(v, default=None):
    """'74,300' / '2.15%' / '12.34배' / 1234 → float. 실패 시 default."""
    if v is None:
        return default
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "").replace("%", "").replace("배", "")
    s = s.replace("원", "").replace("+", "").replace("배", "").strip()
    if s in ("", "-", "N/A", "None", "null"):
        return default
    try:
        return float(s)
    except ValueError:
        return default


_SECRET_RE = re.compile(r"(crtfc_key=)[^&\s'\")]+", re.I)


def mask_secrets(text):
    """오류 문구 속 DART 인증키를 가린다. 공개 저장소(data.json·history·Actions 로그)로
    키가 새지 않게 errors에 넣거나 출력하기 전에 반드시 거친다 (2026-11-06 노출 사고)."""
    return _SECRET_RE.sub(r"\1***", str(text))


def uniq_by_code(rows):
    """같은 종목번호는 처음 한 번만 둔다. 종목번호가 없는 줄은 그대로 둔다.
    옛 history에는 전 종목·5선에 같은 종목이 두 번 든 날이 있다(2026-10-06~12-09 7일,
    유니버스 페이지 경계 중복). 성과를 셀 때 그 종목이 두 배로 실리지 않게 읽는 쪽에서 거른다
    (소유자 결정 2026-12-10, 옛 기록 파일은 고치지 않는다)."""
    seen, out = set(), []
    for s in rows or []:
        c = s.get("code") if isinstance(s, dict) else None
        if c:
            if c in seen:
                continue
            seen.add(c)
        out.append(s)
    return out


def get_json(url, retries=3, delay=1.0):
    for i in range(retries):
        try:
            r = SESSION.get(url, timeout=TIMEOUT)
            if r.status_code == 200:
                return r.json()
        except Exception:
            if i == retries - 1:
                raise
        time.sleep(delay * (i + 1))
    raise RuntimeError(f"failed: {mask_secrets(url)}")


def get_text(url, retries=3, delay=1.0, encoding=None):
    for i in range(retries):
        try:
            r = SESSION.get(url, timeout=TIMEOUT)
            if r.status_code == 200:
                if encoding:
                    r.encoding = encoding
                elif r.apparent_encoding and "euc" in (r.apparent_encoding or "").lower():
                    r.encoding = r.apparent_encoding
                return r.text
        except Exception:
            if i == retries - 1:
                raise
        time.sleep(delay * (i + 1))
    raise RuntimeError(f"failed: {url}")


# ---------------------------------------------------------------------------
# 1) 유니버스: 시가총액 상위 종목 (KOSPI + KOSDAQ)
# ---------------------------------------------------------------------------

def fetch_universe(kospi_n=None, kosdaq_n=None):
    """네이버 모바일 API에서 시총 상위 종목 목록. 실패 시 데스크톱 페이지 폴백.
    같은 종목번호는 처음 받은 한 번만 둔다. 페이지 경계 종목이 앞 페이지 끝과 다음 페이지
    첫 줄에 두 번 오는 날이 있었다 (2026-10-06~12-09 history 7일, 모두 99·100, 199·200,
    299·300번째 자리, 두 줄 값은 같음. API가 왜 겹쳐 주는지는 확인 못 함).
    빈자리는 다음 순위로 채워 개수는 그대로다."""
    kospi_n = kospi_n or CONFIG["kospi_n"]
    kosdaq_n = kosdaq_n or CONFIG["kosdaq_n"]
    stocks = []
    seen = set()
    for market, want in (("KOSPI", kospi_n), ("KOSDAQ", kosdaq_n)):
        got = 0
        for page in range(1, (want // 100) + 2):
            if got >= want:
                break
            url = (f"https://m.stock.naver.com/api/stocks/marketValue/"
                   f"{market}?page={page}&pageSize=100")
            try:
                data = get_json(url)
            except Exception:
                break
            items = data.get("stocks") or data.get("result", {}).get("stocks") or []
            if not items:
                break
            for it in items:
                s = parse_market_value_item(it, market)
                if s and s["code"] not in seen:
                    seen.add(s["code"])
                    stocks.append(s)
                    got += 1
                    if got >= want:
                        break
            time.sleep(REQUEST_DELAY)
        if got == 0:
            # 폴백: 데스크톱 시가총액 페이지 크롤링
            for s in fetch_universe_fallback(market, want):
                if s["code"] not in seen:
                    seen.add(s["code"])
                    stocks.append(s)
    return stocks


def parse_market_value_item(it, market):
    """marketValue API의 종목 항목 → 표준 dict."""
    code = it.get("itemCode") or it.get("cd") or it.get("code")
    name = it.get("stockName") or it.get("nm") or it.get("name")
    if not code or not name:
        return None
    price = to_num(it.get("closePrice") or it.get("nv"))
    rate = to_num(it.get("fluctuationsRatio") or it.get("cr"))
    # compareDirection: 하락이면 등락률 부호 보정 (API가 부호 없이 줄 때 대비)
    crt = str(it.get("compareToPreviousPrice", {}).get("code", "")
              if isinstance(it.get("compareToPreviousPrice"), dict)
              else it.get("compareToPreviousPrice", ""))
    if rate is not None and rate > 0 and crt in ("5", "4"):   # 5=하락, 4=하한
        rate = -rate
    mv = to_num(it.get("marketValue") or it.get("marketSum"))  # 단위: 억원
    vol = to_num(it.get("accumulatedTradingVolume") or it.get("aq"))
    out = {"code": str(code).zfill(6), "name": name, "market": market,
           "price": price, "change_pct": rate, "mktcap_100m": mv, "volume": vol}
    # V7.1: 기준가(= 전일 정규장 종가) = 현재가 - 전일대비. 애프터마켓 중에도 기준가는
    # 정규장 종가라서 정규장 등락률을 다시 계산할 때 쓴다. 밑줄 키는 내부용이라
    # data.json에는 실리지 않는다 (compact·slim이 허용 목록 방식).
    cmp_ = to_num(it.get("compareToPreviousClosePrice"))
    if price and cmp_ is not None:
        if cmp_ > 0 and crt in ("5", "4"):
            cmp_ = -cmp_
        out["_base"] = price - cmp_
    return out


def fetch_universe_fallback(market, want):
    """데스크톱 sise_market_sum 페이지 크롤링 폴백 (pandas 필요)."""
    try:
        import pandas as pd
    except ImportError:
        return []
    from io import StringIO
    sosok = 0 if market == "KOSPI" else 1
    out = []
    for page in range(1, (want // 50) + 2):
        if len(out) >= want:
            break
        url = (f"https://finance.naver.com/sise/sise_market_sum.naver"
               f"?sosok={sosok}&page={page}")
        try:
            html = get_text(url, encoding="euc-kr")
            tables = pd.read_html(StringIO(html))
        except Exception:
            break
        best = max(tables, key=lambda t: t.shape[0] * t.shape[1])
        best = best.dropna(subset=["종목명"]) if "종목명" in best.columns else best.dropna(how="all")
        codes = dict(re.findall(r'href="/item/main\.naver\?code=(\d{6})"[^>]*>([^<]+)</a>', html))
        name2code = {v: k for k, v in codes.items()}
        for _, row in best.iterrows():
            name = str(row.get("종목명", "")).strip()
            if not name or name == "nan" or name not in name2code:
                continue
            out.append({"code": name2code[name], "name": name, "market": market,
                        "price": to_num(row.get("현재가")),
                        "change_pct": to_num(str(row.get("등락률", "")).replace("%", "")),
                        "mktcap_100m": to_num(row.get("시가총액")),
                        "volume": to_num(row.get("거래량"))})
            if len(out) >= want:
                break
        time.sleep(REQUEST_DELAY)
    return out


# ---------------------------------------------------------------------------
# 2) 펀더멘털: PER / PBR / 배당수익률 (종목별 integration API)
# ---------------------------------------------------------------------------

def fetch_fundamentals(code):
    """m.stock.naver.com/api/stock/{code}/integration → dict(per, pbr, dvr, eps, bps)"""
    url = f"https://m.stock.naver.com/api/stock/{code}/integration"
    data = get_json(url)
    return parse_integration(data)


def parse_integration(data):
    infos = data.get("totalInfos") or []
    m = {}
    for info in infos:
        c = (info.get("code") or "").lower()
        key = (info.get("key") or "")
        val = info.get("value")
        if c:
            m[c] = val
        # 키 이름 기반 폴백
        if "PER" in key and "per" not in m:
            m["per"] = val
        if "PBR" in key and "pbr" not in m:
            m["pbr"] = val
        if ("배당수익" in key or "배당" in key) and "dvr" not in m:
            m["dvr"] = val
        if "EPS" in key and "eps" not in m:
            m["eps"] = val
        if "BPS" in key and "bps" not in m:
            m["bps"] = val
        if "52주 최고" in key or "52주최고" in key:
            m["h52"] = val
        if "52주 최저" in key or "52주최저" in key:
            m["l52"] = val
    dvr = m.get("dvr") or m.get("dividend") or m.get("dividendrate")
    h52 = m.get("h52") or m.get("highpriceof52weeks")
    l52 = m.get("l52") or m.get("lowpriceof52weeks")     # V7.0: 같은 응답에 이미 오던 값 (요청 증가 0)
    return {"per": to_num(m.get("per")), "pbr": to_num(m.get("pbr")),
            "dvr": to_num(dvr), "eps": to_num(m.get("eps")),
            "bps": to_num(m.get("bps")), "h52": to_num(h52), "l52": to_num(l52)}


# ---------------------------------------------------------------------------
# 2.5) 분기 실적 (V7.0): 네이버 모바일 finance/quarter API (키 불필요)
#      최근 5개 확정 분기의 매출액·영업이익·순이익. 분기 실적은 3개월에 한 번 바뀌므로
#      종목별 refresh_days 간격으로 나눠 받고 earnings.json에 캐시한다 (봇이 커밋).
#      태그는 표시·기록·채점만 한다. 점수 반영 여부는 표본이 쌓인 뒤 결정 (벤치 제도 절차).
# ---------------------------------------------------------------------------

CONFIG_EARN = {
    "refresh_days": 7,      # 종목별 재수집 간격(일). 분기 실적은 분기에 한 번 바뀐다
    "daily_cap": 250,       # 하루 최대 수집 종목 수 (요청 예의. 첫 3일에 700종목이 채워지고 이후 하루 100건 안팎)
    "growth_min_pct": 0.0,  # 실적 성장 태그: 매출·영업이익의 YoY·QoQ 넷 다 이 값(%) 초과
}
EARN_URL = "https://m.stock.naver.com/api/stock/{code}/finance/quarter"
EARN_PATH = ROOT / "earnings.json"
EARN_TAG_LABEL = {"growth": "실적 성장", "turn_profit": "흑자 전환",
                  "turn_loss": "적자 전환", "loss": "연속 적자"}


def parse_finance_quarter(data):
    """finance/quarter 응답 → {"periods": ["2025.06", ...], "sales": [...], "op": [...], "net": [...]}
    확정 분기만(isConsensus != "Y"), 오래된 것 → 최신 순. 값 단위 억원, "-"는 None.
    아직 발표 안 된 꼬리 분기(매출·영업이익 둘 다 None)는 잘라낸다. 매출액 행이 없으면 None (ETF·리츠 등)."""
    info = (data or {}).get("financeInfo") or {}
    keys = sorted(t.get("key") for t in (info.get("trTitleList") or [])
                  if t.get("key") and (t.get("isConsensus") or "N") != "Y")
    rows = {(r.get("title") or ""): (r.get("columns") or {}) for r in (info.get("rowList") or [])}
    if not keys or "매출액" not in rows:
        return None

    def series(title):
        cols = rows.get(title) or {}
        return [to_num((cols.get(k) or {}).get("value")) for k in keys]

    sales, op, net = series("매출액"), series("영업이익"), series("당기순이익")
    while keys and sales[-1] is None and op[-1] is None:
        keys, sales, op, net = keys[:-1], sales[:-1], op[:-1], net[:-1]
    if not keys:
        return None
    return {"periods": [f"{k[:4]}.{k[4:6]}" for k in keys],
            "sales": sales, "op": op, "net": net}


def _growth_pct(now, base):
    """기준값이 0 이하이거나 없으면 성장률을 정의하지 않는다 (적자 기준 YoY는 의미가 없다)."""
    if now is None or base is None or base <= 0:
        return None
    return round((now / base - 1) * 100, 1)


def earnings_tag(q, cfg=None):
    """5분기 시계열 → 최신 확정 분기의 성장률과 태그 하나.
    growth: 매출·영업이익 YoY·QoQ 넷 다 양수 / turn_profit: 적자→흑자 / turn_loss: 흑자→적자 /
    loss: 두 분기 연속 적자 / 그 밖엔 None. 5분기 미만이면 YoY는 None이라 growth가 나올 수 없다."""
    cfg = cfg or CONFIG_EARN
    if not q or not q.get("periods"):
        return None
    sales, op = q.get("sales") or [], q.get("op") or []
    n = len(sales)
    if n == 0 or len(op) != n:
        return None
    s_now, o_now = sales[-1], op[-1]
    s_q, o_q = (sales[-2], op[-2]) if n >= 2 else (None, None)
    s_y, o_y = (sales[-5], op[-5]) if n >= 5 else (None, None)
    out = {"q": q["periods"][-1], "sales": s_now, "op": o_now,
           "sales_qoq": _growth_pct(s_now, s_q), "op_qoq": _growth_pct(o_now, o_q),
           "sales_yoy": _growth_pct(s_now, s_y), "op_yoy": _growth_pct(o_now, o_y),
           "tag": None}
    if o_now is not None and o_q is not None:
        if o_now < 0 and o_q < 0:
            out["tag"] = "loss"
        elif o_now < 0 <= o_q:
            out["tag"] = "turn_loss"
        elif o_now > 0 > o_q:
            out["tag"] = "turn_profit"
    m = cfg["growth_min_pct"]
    if out["tag"] is None and all(v is not None and v > m for v in
                                  (out["sales_qoq"], out["op_qoq"], out["sales_yoy"], out["op_yoy"])):
        out["tag"] = "growth"
    return out


def load_earnings(path=EARN_PATH):
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def update_earnings(stocks, cache, today, cfg=None, fetch=None, sleep=None):
    """캐시(earnings.json 내용)를 갱신하고 각 종목에 earn 필드(earnings_tag 결과)를 단다.
    refresh_days가 지났거나 없는 종목만, 오래된 순으로 daily_cap개까지 받는다.
    유니버스를 떠난 종목은 캐시에서 지운다. 반환: (수신 수, 실패 수, 태그 붙은 종목 수)"""
    cfg = cfg or CONFIG_EARN
    if fetch is None:
        fetch = lambda code: parse_finance_quarter(get_json(EARN_URL.format(code=code)))
    if sleep is None:
        sleep = time.sleep
    items = cache.setdefault("items", {})
    codes = [s["code"] for s in stocks if s.get("code")]
    keep = set(codes)
    for c in [c for c in items if c not in keep]:
        items.pop(c, None)
    t0 = datetime.strptime(today, "%Y-%m-%d")

    def asof(code):
        return (items.get(code) or {}).get("asof") or "0000-00-00"

    def fresh(code):
        try:
            return (t0 - datetime.strptime(asof(code), "%Y-%m-%d")).days < cfg["refresh_days"]
        except ValueError:
            return False

    due = sorted([c for c in codes if not fresh(c)], key=asof)[:cfg["daily_cap"]]
    n_ok = n_fail = 0
    for code in due:
        try:
            q = fetch(code)
            items[code] = {"asof": today, **(q or {})}   # q None(재무 없음)이면 asof만 → 7일 뒤 재시도
            n_ok += 1
        except Exception:
            n_fail += 1
        sleep(REQUEST_DELAY)
    cache["asof"] = today
    n_tag = 0
    for s in stocks:
        e = items.get(s.get("code"))
        t = earnings_tag(e, cfg) if e and e.get("periods") else None
        if t:
            s["earn"] = t
            n_tag += 1
    return n_ok, n_fail, n_tag


def build_earnings_stats(hist_dir, max_days=60):
    """실적 태그별 다음날 성적 (V7.0 · 통지표 표시용). 히스토리 all_stocks의 earn.tag와
    다음 기록일 종가로 센다. 반환: {tag: {"n1","win1","avg1"}, "base": 전 종목 기준선}.
    태그를 점수에 반영할지는 이 표본으로 결정한다 (벤치 제도 절차). 실패해도 빈 dict."""
    try:
        files = sorted(Path(hist_dir).glob("*.json"))[-(max_days + 1):]
    except Exception:
        return {}
    days = []
    for f in files:
        try:
            days.append(json.loads(f.read_text(encoding="utf-8")))
        except Exception:
            continue
    if len(days) < 2:
        return {}
    acc = {}

    def bump(key, r):
        b = acc.setdefault(key, {"n1": 0, "win1": 0, "_sum": 0.0})
        b["n1"] += 1
        b["_sum"] += r
        if r > 0:
            b["win1"] += 1

    for i in range(len(days) - 1):
        px1 = {s.get("code"): s.get("price") for s in days[i + 1].get("all_stocks") or []}
        for s in uniq_by_code(days[i].get("all_stocks")):
            p0, p1 = s.get("price"), px1.get(s.get("code"))
            if not p0 or not p1:
                continue
            r = (p1 / p0 - 1) * 100
            bump("base", r)
            tag = (s.get("earn") or {}).get("tag")
            if tag:
                bump(tag, r)
    for b in acc.values():
        b["avg1"] = round(b.pop("_sum") / b["n1"], 2) if b["n1"] else None
    return acc if len(acc) > 1 else {}


# ---------------------------------------------------------------------------
# 3) 수급: 외국인/기관 순매매 (모바일 trend API. 옛 frgn 표 파서는 비상용으로 보존)
# ---------------------------------------------------------------------------

FRGN_ROW_RE = re.compile(
    r"(\d{4}\.\d{2}\.\d{2})"      # 날짜
)

TREND_URL = "https://m.stock.naver.com/api/stock/{code}/trend?pageSize={n}&page=1"
FRGN_URL = "https://finance.naver.com/item/frgn.naver?code={code}"


def fetch_investor_flows(code, days=21, fetch_json=None):
    """최근 거래일별 기관/외국인 순매매량 리스트. 반환: [{date, close, vol, inst, frgn}] (최신순).

    1순위: m.stock.naver.com/api/stock/{code}/trend (JSON, 요청 1건. 옛 frgn 표와 같은 내용)
    2순위: finance.naver.com/item/frgn.naver 표 파싱 (2026-09-11 저녁부터 stock.naver.com으로
           리다이렉트돼 0건이 나오지만, 되돌아올 가능성과 비용 0을 감안해 비상용으로 남긴다)
    사고 10 (2026-09-11~14): 수급 0/700 → 품질 가드가 수집을 막아 사흘치 마감 데이터가 비었다."""
    try:
        data = (fetch_json or get_json)(TREND_URL.format(code=code, n=days))
        rows = parse_trend_api(data)
        if rows:
            return rows
    except Exception:
        pass
    html = get_text(FRGN_URL.format(code=code), encoding="euc-kr")
    return parse_frgn_html(html)


def parse_trend_api(data):
    """trend API 응답(리스트) → frgn 표 파서와 같은 행 형식 (최신순).
    숫자는 "+3,643,746" / "-2,208,594" / "259,500" 같은 부호·쉼표 문자열로 온다."""
    items = data if isinstance(data, list) else ((data or {}).get("trends") or [])
    rows = []
    for it in items:
        if not isinstance(it, dict):
            continue
        bd = str(it.get("bizdate") or "")
        if not re.match(r"\d{8}$", bd):
            continue
        close = to_num(it.get("closePrice"))
        inst = to_num(it.get("organPureBuyQuant"))
        frgn = to_num(it.get("foreignerPureBuyQuant"))
        if close is None or (inst is None and frgn is None):
            continue
        row = {"date": f"{bd[:4]}.{bd[4:6]}.{bd[6:]}", "close": close,
               "vol": to_num(it.get("accumulatedTradingVolume")) or 0,
               "inst": inst or 0.0, "frgn": frgn or 0.0}
        # V7.1: 전일대비. close - cmp = 전날 정규장 종가 (derive_regular_closes 참조)
        cmp_ = to_num(it.get("compareToPreviousClosePrice"))
        if cmp_ is not None:
            cpp = it.get("compareToPreviousPrice")
            crt = str(cpp.get("code", "") if isinstance(cpp, dict) else (cpp or ""))
            if cmp_ > 0 and crt in ("5", "4"):          # 부호 없이 올 때 대비 (5=하락, 4=하한)
                cmp_ = -cmp_
            row["cmp"] = cmp_
        rows.append(row)
    rows.sort(key=lambda r: r["date"], reverse=True)   # 최신순 보장
    return rows


def parse_frgn_html(html):
    """frgn 페이지의 일별 매매 테이블 파싱 (pandas 미의존, 정규식/문자열 기반)."""
    rows = []
    # 테이블 행 단위로 자르기: 날짜가 포함된 <tr> 블록
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
        if "20" not in tr:
            continue
        tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
        if len(tds) < 7:
            continue
        cells = [re.sub(r"<[^>]+>", "", td).strip() for td in tds]
        if not re.match(r"\d{4}\.\d{2}\.\d{2}$", cells[0]):
            continue
        date = cells[0]
        close = to_num(cells[1])
        # 열 구성: 날짜/종가/전일비/등락률/거래량/기관순매매/외국인순매매/보유주수/보유율
        inst = to_num(cells[5])
        frgn = to_num(cells[6])
        if close is None or (inst is None and frgn is None):
            continue
        rows.append({"date": date, "close": close, "vol": to_num(cells[4]) or 0,
                     "inst": inst or 0.0, "frgn": frgn or 0.0})
    return rows  # 페이지 특성상 최신순


CHART_URL = ("https://api.stock.naver.com/chart/domestic/item/{code}/day"
             "?startDateTime={start}0000&endDateTime={end}0000")


def fetch_price_history(code, days=120, fetch_page=None, delay=None, fetch_json=None, today=None):
    """장기 시가·고가·저가·종가·거래량 이력. 반환: [{date, close, vol, open, high, low}] 과거→현재.
    차트 카드(chart_pack) 전용.

    기본 경로 (V6.6): 일봉 차트 API 1건 (옛 frgn 표 6장 이어붙이기 대비 요청 1/6).
    고가·저가가 함께 오므로 V6.3이 '구조적 불가'로 묶어둔 정통 일목·윗꼬리의 재료가 된다
    (아직 chart_pack엔 종가·거래량만 싣는다. 스키마 추가는 별도 결정).
    fetch_page가 주어지면 옛 frgn 표 경로로 동작한다 (테스트·비상용)."""
    if fetch_page is not None:
        rows, page = [], 1
        while len(rows) < days and page <= 10:
            prows = parse_frgn_html(fetch_page(page))
            seen = {r["date"] for r in rows}
            fresh = [r for r in prows if r["date"] not in seen]
            if not fresh:
                break                  # 마지막 페이지 도달(반복 시작) → 종료
            rows.extend(fresh)
            page += 1
            time.sleep(delay if delay is not None else REQUEST_DELAY)
        rows = rows[:days]
        rows.reverse()                 # 과거→현재
        return rows
    end = today or datetime.now(KST)
    start = end - timedelta(days=int(days * 1.6) + 14)   # 거래일 → 달력일 여유 (휴장 포함)
    data = (fetch_json or get_json)(CHART_URL.format(
        code=code, start=start.strftime("%Y%m%d"), end=end.strftime("%Y%m%d")))
    rows = parse_chart_api(data)
    return rows[-days:]


def parse_chart_api(data):
    """일봉 차트 API 응답(리스트) → [{date, close, vol, open, high, low}] 과거→현재.
    맨 끝 행이 거래량 0이면 장 시작 전 자리표시 행(전일 종가 복사)이므로 뺀다.
    옛 frgn 표는 장 전엔 당일 행이 없었으므로 그 동작을 그대로 따른다."""
    items = data if isinstance(data, list) else ((data or {}).get("items") or [])
    rows = []
    for it in items:
        if not isinstance(it, dict):
            continue
        d = str(it.get("localDate") or "")
        close = to_num(it.get("closePrice"))
        if not re.match(r"\d{8}$", d) or close is None:
            continue
        rows.append({"date": f"{d[:4]}.{d[4:6]}.{d[6:]}", "close": close,
                     "vol": to_num(it.get("accumulatedTradingVolume")) or 0,
                     "open": to_num(it.get("openPrice")), "high": to_num(it.get("highPrice")),
                     "low": to_num(it.get("lowPrice"))})
    rows.sort(key=lambda r: r["date"])
    if rows and not rows[-1]["vol"]:
        rows.pop()
    return rows


def chart_targets(ideas, swing, watch_codes, limit=35):
    """차트 카드 대상 종목: 오늘의 5선 + 스윙 후보 + 워치리스트 (중복 제거, 상한)."""
    codes = []
    for src in (ideas or [], swing or []):
        for s in src:
            c = s.get("code")
            if c and c not in codes:
                codes.append(c)
    for c in watch_codes or []:
        if c and c not in codes:
            codes.append(c)
    return codes[:limit]


def read_watchlist_codes(path=None):
    """watchlist.txt → 6자리 종목코드 리스트 ('#' 주석·빈 줄 무시)."""
    p = Path(path) if path else (ROOT / "watchlist.txt")
    try:
        text = p.read_text(encoding="utf-8")
    except Exception:
        return []
    codes = []
    for line in text.splitlines():
        line = line.split("#")[0].strip()
        m = re.match(r"(\d{6})", line)
        if m and m.group(1) not in codes:
            codes.append(m.group(1))
    return codes


def history_price_ledger(hist_dir, codes, since=None):
    """history/의 since 이후 기록에서 종목별 {날짜(YYYY.MM.DD): 가격}. 차트 카드 보정용 (V7.1).
    수급 자료 유도값(최근 20거래일)이 닿지 않는 오래된 날의 정규장 종가를 우리 기록에서 찾는다.
    기록은 backfill_history가 먼저 정규장 값으로 고쳐 둔다."""
    since = since or CONFIG_REGULAR["since"]
    want = set(codes or [])
    out = {}
    files = sorted(f for f in Path(hist_dir).glob("*.json") if f.stem >= since)
    for f in files[-CONFIG_REGULAR["ledger_files"]:] if want else []:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        key = f.stem.replace("-", ".")
        for r in d.get("all_stocks") or []:
            if r.get("code") in want and r.get("price"):
                out.setdefault(r["code"], {})[key] = r["price"]
    return out


def build_chart_pack(codes, name_of, fetch_hist=None, days=120, regular=None):
    """대상 종목의 장기 이력 팩 조립. 실패 종목은 건너뜀 (부가 기능 — 수집 전체를 막지 않음).
    regular = {코드: {날짜: 정규장 종가}} (V7.1). 일봉 API의 since 이후 종가는 애프터마켓
    마지막 체결가라서, 이 표에 있는 날은 정규장 종가로 바꿔 싣는다."""
    since = CONFIG_REGULAR["since"].replace("-", ".")
    pack = {}
    for c in codes:
        try:
            rows = (fetch_hist or fetch_price_history)(c, days)
            if len(rows) >= 40:        # 최소 60일선 근처는 그릴 수 있어야 수록
                reg = (regular or {}).get(c) or {}
                closes = [round(reg.get(r["date"], r["close"]) if r["date"] >= since else r["close"])
                          for r in rows]
                item = {
                    "name": name_of.get(c, ""),
                    "closes": closes,
                    "vols": [int(r.get("vol") or 0) for r in rows],
                }
                ich = ichimoku_state(closes)   # 일목 근사 (78일 미만이면 None)
                if ich:
                    item["ichimoku"] = ich
                pack[c] = item
        except Exception:
            continue
    return pack


def ichimoku_state(closes, tenkan=9, kijun=26, span_b=52, shift=26):
    """일목 근사 상태 (V6.3, 2026-09-03). closes: 과거→현재 순.

    주의: 일별 고가·저가를 수집하지 않으므로 정통 일목의 (최고가+최저가)/2 를
    (최고종가+최저종가)/2 로 근사한다. 사용자에게 보이는 문구는 반드시
    '일목 근사'로 쓴다 ('일목균형표'라고 쓰면 거짓말이 된다).
    표본 25일이 쌓이기 전에는 표시·기록만 하고 점수·손절에 반영하지 않는다.

    반환: {pos, bull, thick, bot, chikou, fut_bot} 또는 None(이력 부족).
      pos     구름 대비 주가 위치 (above / inside / below)
      bull    양운 여부 (선행스팬1 > 선행스팬2)
      thick   구름 두께 % (지지·저항의 세기. 얇으면 가짜 돌파 위험)
      bot     구름 하단 = 추세 이탈 판정선 (손절선이 아니다. 실측 중앙값 -19.5%)
      chikou  후행스팬 우위 = 26일 전 종가보다 위 (5선 중 유일하게 근사가 아님)
      fut_bot 26일 뒤 구름 하단 (이미 확정돼 있어 손절선 이동을 미리 알 수 있다)
    """
    if not closes or len(closes) < span_b + shift:
        return None

    def mid(seq):
        return (max(seq) + min(seq)) / 2

    px, past = closes[-1], closes[:-shift]          # past = 26일 전까지의 이력
    a_now = (mid(past[-tenkan:]) + mid(past[-kijun:])) / 2   # 오늘 자리의 선행스팬 1
    b_now = mid(past[-span_b:])                              # 오늘 자리의 선행스팬 2
    top, bot = max(a_now, b_now), min(a_now, b_now)
    a_fut = (mid(closes[-tenkan:]) + mid(closes[-kijun:])) / 2   # 26일 뒤 구름
    b_fut = mid(closes[-span_b:])
    return {
        "pos": "above" if px > top else ("below" if px < bot else "inside"),
        "bull": a_now > b_now,
        "thick": round(abs(a_now - b_now) / px * 100, 1),
        "bot": round(bot),
        "chikou": px > closes[-(shift + 1)],
        "fut_bot": round(min(a_fut, b_fut)),
    }


def fetch_daily_hl(codes, fetch=None):
    """당일 시가·고가·저가 수집 (V6.3, 2026-09-03).

    일별 고가·저가는 수집원(네이버 frgn 페이지)에 컬럼이 아예 없어서 그동안
    못 쌓았고, 그래서 윗꼬리·도지·정통 일목이 '구조적 불가'로 묶여 있었다.
    저녁 수집은 장 마감 뒤에 돌므로, 이때 실시간 API가 주는 값이 그날 확정치다.
    여기서 쌓인 이력이 history/에 남아 나중에 근사를 실측으로 바꿔준다.

    부가 기능이므로 실패해도 수집 전체를 막지 않는다 (호출부에서 try로 감싼다).
    반환: {코드: {"day_open"/"day_high"/"day_low": 값}} (없는 필드는 빠진다)."""
    if fetch is None:
        import closing_scan                       # 실시간 묶음 조회 재사용
        fetch = closing_scan.fetch_realtime
    out = {}
    for code, q in (fetch(list(codes)) or {}).items():
        rec = {}
        for src, dst in (("open", "day_open"), ("high", "day_high"), ("low", "day_low")):
            if q.get(src):
                rec[dst] = q[src]
        if rec:
            out[code] = rec
    return out


# ---------------------------------------------------------------------------
# 2.9) 정규장 기준 보정 (V7.1): KRX 애프터마켓(16:00~20:00) 대응
#      2026-09-14부터 19:13 저녁 수집 시점의 현재가·거래량·고저, 그리고 네이버 일봉·수급
#      자료의 지난날 종가까지 애프터마켓 가격으로 바뀌었다 (REVIEW-AFTERMARKET-260915.md).
#      우리 등락률·채점·과거 기록은 전부 정규장 종가 기준이라 세 갈래로 되돌린다.
#      ① 오늘 값: 30분봉 1건/종목 (15:30 봉 = 마감 단일가 = 정규장 종가)
#      ② 지난날 종가: 수급 자료의 '종가 - 전일대비' = 전날 정규장 종가 (요청 증가 0)
#      ③ 지난 기록(history/): ②로 가격·등락률, ①로 거래량·시고저
#      30분봉은 오늘 포함 7거래일치만 남는다 (2026-09-18 실측: 9/10 있음, 9/9 없음).
# ---------------------------------------------------------------------------

CONFIG_REGULAR = {
    "since": "2026-09-14",        # 애프터마켓 시작일. 이 날부터의 종가만 보정한다
    "guard_pct": 8.0,             # 유도한 정규장 종가가 원래 종가와 이만큼(%) 넘게 다르면 버린다
                                  # (권리락·액면분할로 기준가가 조정된 날 방어)
    "abort_after": 20,            # 30분봉이 처음 이만큼 연속 실패하면 나머지를 건너뛴다 (API 장애 시 헛요청 방지)
    "fail_warn_ratio": 0.3,       # 30분봉 실패 비율이 이 이상이면 errors에 한 줄
    "backfill_bars_per_run": 7,   # 지난 기록 거래량·시고저 보정: 한 번에 고칠 날짜 수 (날짜당 요청 약 570건).
                                  # 30분봉 보관이 7거래일뿐이라 첫 실행에서 밀린 날을 한꺼번에 처리한다
    "backfill_scan_files": 30,    # 지난 기록 보정이 살펴볼 최근 기록 수 (수급 자료 유도값이 약 20거래일까지라 그 너머는 못 고친다)
    "ledger_files": 130,          # 차트 카드 보정용 장부가 읽을 최근 기록 수 (차트 120거래일 + 여유)
    "check_tol_pct": 0.3,         # 어제 기록 자가 대조: 이 오차(%) 넘게 다르면 불일치로 센다
    "check_warn_ratio": 0.05,     # 불일치 종목이 이 비율 이상이면 errors에 한 줄
    "late_close": {"2026-11-19": "1630"},   # 장이 한 시간 늦게 열고 닫는 날(수능일)의 마감 봉 시각.
                                  # 2026-11-19에 마감 봉(16:30)을 못 보고 15:30 봉을 종가로 써서 406/693종목이
                                  # 틀렸다 (실사고). 해마다 수능일이 정해지면 여기에 날짜를 더할 것
}

MIN30_URL = ("https://api.stock.naver.com/chart/domestic/item/{code}/minute30"
             "?startDateTime={ymd}0900&endDateTime={ymd}1530")


def close_bar_hhmm(ymd):
    """그날 마감 단일가 봉의 시각 (기본 1530). 수능일처럼 장이 한 시간 늦게 열고 닫는 날은
    CONFIG_REGULAR['late_close']에 적은 시각(1630)이다. ymd는 YYYYMMDD 또는 YYYY-MM-DD."""
    s = str(ymd).replace("-", "")
    day = f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return CONFIG_REGULAR["late_close"].get(day, "1530")


def parse_minute30(data, ymd, close_hhmm=None):
    """30분봉 응답 → 그날 정규장 {close, open, high, low, vol} 또는 None.
    봉 시각은 시작 시각이다 (0900 = 09:00~09:30 · 1530 = 마감 단일가). 거래량은 봉별 값이라
    합하면 정규장 거래량이다 (시간외 종가매매 15:40~16:00은 빠진다). 1530 봉이 없으면
    (거래정지·자료 미완성) 정규장 종가를 확정할 수 없으므로 None을 돌려 원래 값을 두게 한다.
    마감 봉 시각은 close_hhmm으로 바꾼다 (지연 마감일 1630, 2026-11-19 수능일 사고)."""
    last = close_hhmm or close_bar_hhmm(ymd)
    bars = []
    for b in data if isinstance(data, list) else []:
        if not isinstance(b, dict):
            continue
        t = str(b.get("localDateTime") or "")
        if len(t) >= 12 and t.startswith(ymd) and t[8:12] <= last:
            bars.append((t, b))
    bars.sort(key=lambda x: x[0])
    if not bars or bars[-1][0][8:12] != last:
        return None
    close = to_num(bars[-1][1].get("currentPrice"))
    if not close:
        return None
    highs = [h for h in (to_num(b.get("highPrice")) for _, b in bars) if h]
    lows = [x for x in (to_num(b.get("lowPrice")) for _, b in bars) if x]
    return {"close": close,
            "open": to_num(bars[0][1].get("openPrice")),
            "high": max(highs) if highs else None,
            "low": min(lows) if lows else None,
            "vol": int(sum(to_num(b.get("accumulatedTradingVolume"), 0) for _, b in bars))}


def fetch_regular_session(codes, ymd, fetch_json=None, delay=None):
    """종목별 30분봉 1건으로 그날 정규장 값을 모은다. 반환: ({코드: 값}, 실패 수, 중단 여부).
    처음 abort_after건이 연속으로 실패하면 API 장애로 보고 나머지를 요청하지 않는다."""
    out, fail = {}, 0
    last = close_bar_hhmm(ymd)
    url_t = MIN30_URL.replace("}1530", "}" + last)      # 지연 마감일은 요청 종료 시각도 늦춘다
    for i, c in enumerate(codes):
        if i >= CONFIG_REGULAR["abort_after"] and not out:
            return out, fail + (len(codes) - i), True
        try:
            sess = parse_minute30((fetch_json or get_json)(url_t.format(code=c, ymd=ymd)), ymd, last)
        except Exception:
            sess = None
        if sess:
            out[c] = sess
        else:
            fail += 1
        time.sleep(REQUEST_DELAY if delay is None else delay)
    return out, fail, False


def derive_regular_closes(rows, guard_pct=None):
    """수급 자료 행(최신순) → {날짜(YYYY.MM.DD): 정규장 종가}.
    D일 행의 '종가 - 전일대비' = D 전날의 기준가 = 전날 정규장 종가다 (애프터마켓이 있어도
    다음 날 기준가는 정규장 종가. 2026-09-18 삼성전자 9/14~9/16 실측 일치). 그래서 가장 최근
    날은 여기서 나오지 않는다 (오늘 값은 30분봉이 채운다). 유도값이 원래 종가와 guard_pct 넘게
    다르면 권리락·액면분할로 기준가가 조정된 날이므로 버린다."""
    g = CONFIG_REGULAR["guard_pct"] if guard_pct is None else guard_pct
    out = {}
    for newer, older in zip(rows, rows[1:]):
        cmp_ = newer.get("cmp")
        if cmp_ is None or not newer.get("close") or not older.get("close"):
            continue
        reg = newer["close"] - cmp_
        if reg > 0 and abs(reg / older["close"] - 1) * 100 <= g:
            out[older["date"]] = reg
    return out


def add_base_close(reg, rows, base, market_date, guard_pct=None):
    """수급 자료에 오늘 행이 아직 없으면(가장 최근 행이 어제) 어제 정규장 종가는 유도되지 않는다.
    그때는 유니버스 자료의 기준가(_base = 전일 정규장 종가)로 그 칸을 채운다.
    오늘 행이 있으면 derive_regular_closes가 이미 채웠으므로 아무것도 안 한다
    (아침 자가복구처럼 프리마켓 시간에 돌 때 기준가가 엉뚱한 날을 가리키는 것도 이걸로 피한다)."""
    if not rows or not base or not market_date:
        return reg
    top = rows[0]
    if top["date"] >= market_date.replace("-", ".") or not top.get("close"):
        return reg
    g = CONFIG_REGULAR["guard_pct"] if guard_pct is None else guard_pct
    if abs(base / top["close"] - 1) * 100 <= g:
        reg.setdefault(top["date"], base)
    return reg


def regular_closes_series(rows, reg, since=None):
    """수급 자료 행(최신순) → 과거→현재 종가 리스트. since 이후 날짜는 정규장 종가로 바꾼다
    (유도값이 없는 날은 원래 값). 스윙 5일선·20일선의 재료."""
    since = (since or CONFIG_REGULAR["since"]).replace("-", ".")
    return [reg.get(r["date"], r["close"]) if r["date"] >= since else r["close"]
            for r in reversed(rows)]


def apply_regular_session(stocks, sess_map, market_date, reg_by_code=None):
    """오늘 값(현재가·등락률·거래량·시고저, 종가 이력의 오늘 칸)을 정규장 값으로 덮어쓴다.
    등락률 기준 = 전 거래일 정규장 종가: 수급 자료 유도값이 있으면 그것, 없으면 유니버스 자료의
    기준가(_base). 반환: 적용 종목 수."""
    today = market_date.replace("-", ".")
    n = 0
    for s in stocks:
        sess = sess_map.get(s.get("code"))
        if not sess:
            continue
        px = sess["close"]
        s["price"] = px
        reg = (reg_by_code or {}).get(s.get("code")) or {}
        prevs = [k for k in reg if k < today]
        base = reg[max(prevs)] if prevs else s.get("_base")
        if base:
            s["change_pct"] = round((px / base - 1) * 100, 2)
        if sess.get("vol"):
            s["volume"] = sess["vol"]
        for src, dst in (("open", "day_open"), ("high", "day_high"), ("low", "day_low")):
            if sess.get(src):
                s[dst] = sess[src]
        closes = s.get("closes")
        if closes and s.get("_last_close_date") == today:
            closes[-1] = px
        n += 1
    return n


def _fix_record_prices(d, reg_by_code, key, only=None):
    """기록 하나(history 파일 내용)의 가격 필드를 정규장 종가로 고친다. 반환: 고친 all_stocks 종목 코드 집합.
    읽는 쪽이 쓰는 자리만 고친다: all_stocks·ideas·flow_scan·value_screen의 price·change_pct
    (성과 트래킹 진입가 = ideas.price), swing의 entry·chg (스윙 성적표 진입가).
    only가 주어지면 그 종목만 고친다 (그날 30분봉을 못 받은 종목)."""
    def pair(code):
        reg = reg_by_code.get(code) or {}
        px = reg.get(key)
        if not px:
            return None, None
        prevs = [k for k in reg if k < key]
        pv = reg[max(prevs)] if prevs else None
        return px, (round((px / pv - 1) * 100, 2) if pv else None)

    done = set()
    for sec in ("all_stocks", "ideas", "flow_scan", "value_screen", "swing"):
        for r in d.get(sec) or []:
            code = r.get("code")
            if only is not None and code not in only:
                continue
            px, chg = pair(code)
            if px is None:
                continue
            if sec == "swing":
                r["entry"] = round(px)
                if chg is not None:
                    r["chg"] = chg
                continue
            r["price"] = px
            if chg is not None:
                r["change_pct"] = chg
            if sec == "all_stocks":
                done.add(code)
    return done


def _redo_late_close(f, d, rs, day, reg_by_code, fetch_json=None, delay=None):
    """지연 마감일(late_close) 기록 하나를 정규장 값으로 다시 쓴다. 반환: 로그 한 줄.
    ① 가격·등락률: 다음 날 수급 자료에서 유도한 정규장 종가(reg_by_code)로 전 종목, 요청 0건
       (유도값이 없는 종목은 30분봉 마감 봉 값으로 가격만 채운다)
    ② 거래량·시고저: 올바른 마감 봉(1630)까지 다시 받은 30분봉으로. 보관 7거래일 안에서만 된다.
       봉을 못 받으면 2회까지 다시 시도하고 포기한다. 가격은 첫 실행에서 이미 고쳐진다."""
    key = day.replace("-", ".")
    fix = rs.get("late_fix") or {}
    done_px = _fix_record_prices(d, reg_by_code, key)
    rows = d.get("all_stocks") or []
    codes = [r["code"] for r in rows if r.get("code") and not is_index_product(r.get("name"))]
    ymd = day.replace("-", "")
    # 봉이 하나도 안 받아지면 fetch_regular_session이 처음 abort_after건에서 스스로 멈춘다
    sess, _, _ = fetch_regular_session(codes, ymd, fetch_json, delay) if codes else ({}, 0, False)
    for r in rows:
        v = sess.get(r.get("code"))
        if not v:
            continue
        if r.get("code") not in done_px and v.get("close"):
            # 수급 유도값이 없는 종목: 가격은 마감 봉으로, 등락률은 옛 값에서 전일 종가를 되짚어 다시 계산
            old_px, old_chg = r.get("price"), r.get("change_pct")
            if old_px and old_chg is not None and old_chg > -100:
                r["change_pct"] = round((v["close"] / (old_px / (1 + old_chg / 100)) - 1) * 100, 2)
            r["price"] = v["close"]
        if v.get("vol"):
            r["volume"] = v["vol"]
        for src, dst in (("open", "day_open"), ("high", "day_high"), ("low", "day_low")):
            if v.get(src):
                r[dst] = v[src]
    tries = int(fix.get("tries", 0)) + 1
    ok = 1 - CONFIG_REGULAR["fail_warn_ratio"]
    enough = (len(sess) >= len(codes) * ok and len(set(codes) & done_px) >= len(codes) * ok) if codes else True
    # 가격(수급 유도값)과 봉이 둘 다 충분해야 끝낸다. 아니면 다음 실행에 다시 하고 2회째에 포기
    d["regular_session"] = {**rs, "close_bar": close_bar_hhmm(day),
                            "failed_codes": [c for c in rs.get("failed_codes") or [] if c not in sess],
                            "late_fix": {"price": len(done_px), "bars": len(sess),
                                         "tries": tries, "done": bool(enough or tries >= 2)}}
    f.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    return f"{day} 지연 마감일 재보정 가격 {len(done_px)}종목 · 거래량·고저 {len(sess)}/{len(codes)}종목"


def backfill_history(hist_dir, reg_by_code, market_date, fetch_json=None, bars_cap=None, delay=None):
    """애프터마켓에 오염된 채 저장된 기록(since ~ 어제)을 정규장 값으로 고친다. 반환: 로그 줄 목록.
    ① 가격·등락률: reg_by_code(수급 자료에서 유도한 정규장 종가)로. 요청 0건
    ② 거래량·시고저(all_stocks): 30분봉으로. 날짜당 약 700건이라 bars_cap개 날짜까지.
       먼저 한 종목으로 찔러 보고 자료가 없으면(보관 기간 7거래일 경과) 그 날짜는 건너뛴다.
    V7.1 이후 저녁 수집이 쓴 기록(regular_session 키가 있음)은 이미 정규장 값이라 건드리지 않는다.
    파일에 regular_fix 표시를 남겨 같은 일을 두 번 하지 않는다 (소유자 결정 2026-09-18: 보정해서 다시 씀)."""
    cap = CONFIG_REGULAR["backfill_bars_per_run"] if bars_cap is None else bars_cap
    since = CONFIG_REGULAR["since"]
    logs = []
    files = sorted(f for f in Path(hist_dir).glob("*.json") if since <= f.stem < market_date)
    for f in files[-CONFIG_REGULAR["backfill_scan_files"]:]:
        day = f.stem
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if d.get("sample"):
            continue
        key = day.replace("-", ".")
        rs = d.get("regular_session") or {}
        if rs.get("applied") and day in CONFIG_REGULAR["late_close"] \
                and not (rs.get("late_fix") or {}).get("done") \
                and not (rs.get("close_bar") == close_bar_hhmm(day) and "late_fix" not in rs):
            # 지연 마감일 기록: 마감 봉을 잘못 읽은 채 저장됐으므로 전 종목을 다시 고친다
            logs.append(_redo_late_close(f, d, rs, day, reg_by_code, fetch_json, delay))
            continue
        if rs.get("applied"):
            # V7.1 이후 기록: 그날 30분봉을 못 받은 종목만 가격·등락률을 고친다 (거래량·고저는 둔다)
            todo = set(rs.get("failed_codes") or [])
            done = _fix_record_prices(d, reg_by_code, key, only=todo) if todo else set()
            if done:
                rs["failed_codes"] = sorted(todo - done)
                d["regular_session"] = rs
                f.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
                logs.append(f"{day} 실패분 가격 {len(done)}종목")
            continue
        fix = d.get("regular_fix") or {}
        changed = False
        if not fix.get("price"):
            n = len(_fix_record_prices(d, reg_by_code, key))
            if n:
                fix["price"] = True
                changed = True
                logs.append(f"{day} 가격 {n}종목")
        if fix.get("bars") is None and cap > 0:
            rows = d.get("all_stocks") or []
            codes = [r["code"] for r in rows
                     if r.get("code") and not is_index_product(r.get("name"))]
            ymd = day.replace("-", "")
            probe, _, _ = fetch_regular_session(codes[:1], ymd, fetch_json, delay)
            if codes and not probe:
                tries = int(fix.get("bars_tries", 0)) + 1
                fix["bars_tries"] = tries
                if tries >= 2:
                    fix["bars"] = "unavailable"     # 보관 기간 경과. 다시 시도하지 않는다
                changed = True
                logs.append(f"{day} 30분봉 없음 ({tries}회째)")
            elif codes:
                cap -= 1
                sess, fail, _ = fetch_regular_session(codes[1:], ymd, fetch_json, delay)
                sess.update(probe)
                for r in rows:
                    v = sess.get(r.get("code"))
                    if not v:
                        continue
                    if v.get("vol"):
                        r["volume"] = v["vol"]
                    for src, dst in (("open", "day_open"), ("high", "day_high"), ("low", "day_low")):
                        if v.get(src):
                            r[dst] = v[src]
                if len(sess) >= len(codes) * (1 - CONFIG_REGULAR["fail_warn_ratio"]):
                    fix["bars"] = True
                changed = changed or bool(sess)
                logs.append(f"{day} 거래량·고저 {len(sess)}/{len(codes)}종목")
        if changed:
            d["regular_fix"] = fix
            f.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    return logs


def regular_check(hist_dir, reg_by_code, market_date):
    """자가 대조: 직전 기록의 all_stocks 가격이 정규장 종가(수급 자료에서 유도)와 맞는지.
    반환: (대조 종목 수, 불일치 수, 날짜). 오염이 다시 생겨도 조용히 묻히지 않게 하는 장치."""
    files = sorted(f for f in Path(hist_dir).glob("*.json")
                   if CONFIG_REGULAR["since"] <= f.stem < market_date)
    if not files:
        return 0, 0, None
    f = files[-1]
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return 0, 0, f.stem
    key = f.stem.replace("-", ".")
    tol = CONFIG_REGULAR["check_tol_pct"]
    n = bad = 0
    for r in d.get("all_stocks") or []:
        reg = (reg_by_code.get(r.get("code")) or {}).get(key)
        px = r.get("price")
        if not reg or not px:
            continue
        n += 1
        if abs(px / reg - 1) * 100 > tol:
            bad += 1
    return n, bad, f.stem


def flow_metrics(rows, price=None):
    """일별 순매매 리스트(최신순) → 수급 지표 계산."""
    if not rows:
        return None
    px = price or rows[0]["close"]

    def streak(key):
        n = 0
        for r in rows:
            if r[key] > 0:
                n += 1
            else:
                break
        return n

    def cum(key, days):
        return sum(r[key] for r in rows[:days])

    f5, f20 = cum("frgn", 5), cum("frgn", 20)
    i5, i20 = cum("inst", 5), cum("inst", 20)
    return {
        "f_streak": streak("frgn"), "i_streak": streak("inst"),
        "f_5d": f5, "f_20d": f20, "i_5d": i5, "i_20d": i20,
        "f_5d_amt_100m": round(f5 * px / 1e8, 1),    # 억원 환산
        "i_5d_amt_100m": round(i5 * px / 1e8, 1),
        "f_20d_amt_100m": round(f20 * px / 1e8, 1),
        "i_20d_amt_100m": round(i20 * px / 1e8, 1),
        "f_1d_amt_100m": round(rows[0]["frgn"] * px / 1e8, 1),   # 최신일 순매수 대금
        "i_1d_amt_100m": round(rows[0]["inst"] * px / 1e8, 1),
        "d1_date": rows[0]["date"].replace(".", "-"),            # 최신일 날짜
        "days": len(rows),
    }


# ---------------------------------------------------------------------------
# 3.5) 업종 매핑 (WICS 대분류, wiseindex.com)
# ---------------------------------------------------------------------------

WICS_SECTORS = {
    "G10": "에너지", "G15": "소재", "G20": "산업재", "G25": "경기소비재",
    "G30": "필수소비재", "G35": "건강관리", "G40": "금융", "G45": "IT",
    "G50": "커뮤니케이션", "G55": "유틸리티",
}


def fetch_sector_map(market_date=None, max_back_days=7):
    """WICS 업종 구성종목 → {종목코드: 업종명}. 실패해도 빈 dict (선택 기능)."""
    base_day = None
    if market_date:
        try:
            base_day = datetime.strptime(market_date, "%Y-%m-%d")
        except ValueError:
            pass
    if base_day is None:
        base_day = datetime.now(KST).replace(tzinfo=None)
    out = {}
    for back in range(max_back_days):
        dt = (base_day - timedelta(days=back)).strftime("%Y%m%d")
        got_any = False
        for sec_cd, sec_nm in WICS_SECTORS.items():
            url = (f"https://www.wiseindex.com/Index/GetIndexComponets"
                   f"?ceil_yn=0&dt={dt}&sec_cd={sec_cd}")
            try:
                data = get_json(url, retries=1)
            except Exception:
                continue
            for it in parse_sector_items(data, sec_nm):
                out[it[0]] = it[1]
                got_any = True
            time.sleep(REQUEST_DELAY)
        if got_any:
            break   # 해당 날짜에 데이터가 있으면 종료 (휴장일이면 하루씩 과거로)
        out = {}
    return out


def parse_sector_items(data, sec_nm_fallback):
    """wiseindex 응답 → [(종목코드, 업종명)]"""
    out = []
    for it in (data or {}).get("list") or []:
        code = str(it.get("CMP_CD") or "").zfill(6)
        if not code.strip("0"):
            continue
        name = it.get("SEC_NM_KOR") or sec_nm_fallback
        out.append((code, name))
    return out


# ---------------------------------------------------------------------------
# 4) DART 공시 시그널
# ---------------------------------------------------------------------------

POSITIVE_KW = [
    ("자기주식취득", "자사주 매입", 10),
    ("자기주식 취득", "자사주 매입", 10),
    ("주식소각", "자사주 소각", 15),
    ("소각결정", "자사주 소각", 15),
    ("무상증자", "무상증자", 10),
    ("주식분할", "액면분할", 5),
    ("단일판매ㆍ공급계약체결", "공급계약", 8),
    ("공급계약체결", "공급계약", 8),
    ("현금ㆍ현물배당결정", "배당결정", 5),
    ("자기주식취득신탁계약체결", "자사주 신탁", 8),
]
NEGATIVE_KW = [
    ("유상증자결정", "유상증자", -10),
    ("전환사채권발행결정", "CB 발행", -8),
    ("신주인수권부사채권발행결정", "BW 발행", -8),
    ("감자결정", "감자", -10),
    ("관리종목", "관리종목", -15),
    ("상장폐지", "상폐 위험", -20),
    ("자기주식처분결정", "자사주 처분", -5),
    ("소송등의제기", "소송 제기", -8),
    ("횡령ㆍ배임", "횡령·배임", -20),
    ("영업정지", "영업정지", -15),
    ("전환가액의조정", "전환가 조정", -3),
]
WATCH_KW = [
    ("임원ㆍ주요주주특정증권등소유상황보고서", "내부자 지분변동", 0),
    ("최대주주변경", "최대주주 변경", 0),
    ("주식등의대량보유상황보고서", "5%룰 보고", 0),
    ("회사합병결정", "합병", 0),
    ("영업양수결정", "영업양수", 0),
    ("타법인주식및출자증권취득결정", "타법인 취득", 0),
    ("유형자산취득결정", "자산 취득", 0),
]


def classify_disclosure(title):
    """공시 제목 → (태그, 감성, 점수) 또는 None(관심 없음)."""
    for kw, tag, score in POSITIVE_KW:
        if kw in title:
            return tag, "positive", score
    for kw, tag, score in NEGATIVE_KW:
        if kw in title:
            return tag, "negative", score
    for kw, tag, score in WATCH_KW:
        if kw in title:
            return tag, "watch", score
    return None


def fetch_dart_rss():
    """DART 당일 공시 RSS → [{time, company, title, url, market}]"""
    url = "https://dart.fss.or.kr/api/todayRSS.xml"
    xml_text = get_text(url)
    return parse_dart_rss(xml_text)


def parse_dart_rss(xml_text):
    out = []
    try:
        root = ET.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text)
    except ET.ParseError:
        # 선언부 인코딩 불일치 등 → 관대한 재시도
        xml_text = re.sub(r"encoding=\"[^\"]+\"", 'encoding="utf-8"', xml_text)
        root = ET.fromstring(xml_text.encode("utf-8"))
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        # 제목 형식: "(유가)회사명 - 보고서명" 또는 "(코스닥)..."
        m = re.match(r"\((유가|코스닥|코넥스|기타)\)\s*(.+?)\s*-\s*(.+)", title)
        if not m:
            company, report, market = title, title, ""
        else:
            market = {"유가": "KOSPI", "코스닥": "KOSDAQ"}.get(m.group(1), m.group(1))
            company, report = m.group(2).strip(), m.group(3).strip()
        out.append({"time": pub, "company": company, "title": report,
                    "url": link, "market": market})
    return out


def fetch_dart_openapi(api_key, days=3):
    """OpenDART list.json · 키가 있으면 최근 N일 공시로 확장."""
    end = datetime.now(KST)
    bgn = end - timedelta(days=days)
    out, page = [], 1
    while page <= 10:
        url = ("https://opendart.fss.or.kr/api/list.json"
               f"?crtfc_key={api_key}&bgn_de={bgn:%Y%m%d}&end_de={end:%Y%m%d}"
               f"&page_no={page}&page_count=100")
        data = get_json(url)
        if data.get("status") != "000":
            break
        for it in data.get("list", []):
            out.append({
                "time": it.get("rcept_dt", ""),
                "company": it.get("corp_name", ""),
                "title": it.get("report_nm", ""),
                "url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={it.get('rcept_no','')}",
                "market": {"Y": "KOSPI", "K": "KOSDAQ"}.get(it.get("corp_cls"), ""),
                "code": (it.get("stock_code") or "").strip(),   # 2026-10-08 키 추가 (텔레그램 링크용, 비상장은 "")
            })
        if page >= int(data.get("total_page", 1)):
            break
        page += 1
        time.sleep(REQUEST_DELAY)
    return out


def build_disclosure_signals(raw_items):
    """공시 원본 → 시그널만 필터링 + 태그."""
    signals = []
    for it in raw_items:
        cls = classify_disclosure(it["title"])
        if not cls:
            continue
        tag, senti, score = cls
        signals.append({**it, "tag": tag, "sentiment": senti, "score": score})
    return signals


# ---------------------------------------------------------------------------
# 📑 리포트 레이더 (V5.9, IDEAS K3 1단계): 네이버 리서치 종목분석 목록 일배치 수집
#   목표가·의견 파싱(상세 페이지)은 이 목록 파서가 실전 검증된 뒤 2단계로 확장한다.
# ---------------------------------------------------------------------------

def parse_research_html(html_text):
    """리서치 종목분석 목록 HTML → [{code,name,title,broker,date,nid}].
    표 구조가 조금 바뀌어도 견디게 <tr> 단위로 느슨하게 뽑는다 (고정 픽스처 테스트 있음)."""
    out = []
    for tr in re.split(r"<tr[^>]*>", html_text or ""):
        m_code = re.search(r'/item/main\.naver\?code=(\d{6})[^>]*>([^<]+)</a>', tr)
        m_read = re.search(r'company_read\.naver\?nid=(\d+)[^"]*"[^>]*>([^<]+)</a>', tr)
        if not m_code or not m_read:
            continue
        m_date = re.search(r'>(\d{2}\.\d{2}\.\d{2})<', tr)
        broker = ""
        for m_td in re.finditer(r'<td[^>]*>([^<>]+)</td>', tr[m_read.end():]):
            t = m_td.group(1).strip()
            if t and not re.match(r'^[\d,.]+$', t) and "." not in t:
                broker = t
                break
        out.append({"code": m_code.group(1), "name": unescape(m_code.group(2)).strip(),
                    "title": unescape(m_read.group(2)).strip(), "broker": broker,
                    "date": m_date.group(1) if m_date else "", "nid": m_read.group(1)})
    return out


RESEARCH_URL = "https://m.stock.naver.com/api/research/company?pageSize={n}&page={page}"


def fetch_research_reports(pages=2, page_size=30, fetch_json=None):
    """네이버 리서치 종목분석 최근 목록 (기본 2쪽 × 30건 = 약 60건).
    V6.6: 목록 페이지가 stock.naver.com으로 리다이렉트돼 HTML 파서가 0건이 됐다. 같은 목록을
    주는 모바일 JSON API로 교체. API가 비면 옛 HTML 경로를 한 번 시도한다 (비상용)."""
    out, seen = [], set()
    for page in range(1, pages + 1):
        try:
            rows = parse_research_api((fetch_json or get_json)(
                RESEARCH_URL.format(n=page_size, page=page)))
        except Exception:
            break
        if not rows:
            break
        for r in rows:
            if r["nid"] not in seen:
                seen.add(r["nid"])
                out.append(r)
        time.sleep(REQUEST_DELAY)
    if out:
        return out
    try:
        txt = get_text("https://finance.naver.com/research/company_list.naver?&page=1",
                       encoding="euc-kr")
        return parse_research_html(txt)
    except Exception:
        return []


def parse_research_api(data):
    """리서치 API 응답(리스트) → HTML 파서와 같은 형식 [{code,name,title,broker,date,nid}].
    날짜는 옛 표 형식(yy.mm.dd)으로 맞춘다 (build_reports·화면 표시 호환)."""
    items = data if isinstance(data, list) else ((data or {}).get("researchs") or [])
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        code = str(it.get("itemCode") or "").strip()
        nid = str(it.get("researchId") or "").strip()
        if not re.match(r"\d{6}$", code) or not nid:
            continue
        m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(it.get("writeDate") or ""))
        date = f"{m.group(1)[2:]}.{m.group(2)}.{m.group(3)}" if m else str(it.get("writeDate") or "")
        out.append({"code": code, "name": unescape(str(it.get("itemName") or "")).strip(),
                    "title": unescape(str(it.get("title") or "")).strip(),
                    "broker": str(it.get("brokerName") or "").strip(),
                    "date": date, "nid": nid})
    return out


def build_reports(raw_reports, stocks, cap=40):
    """유니버스 종목의 최신일 리포트만 추린다. 날짜 형식이 바뀌어도 동작하도록
    '목록에 존재하는 가장 최신 날짜'를 기준일로 삼는다 (자기 적응형)."""
    if not raw_reports:
        return []
    codes = {s.get("code") for s in stocks}
    mine = [r for r in raw_reports if r["code"] in codes]
    if not mine:
        return []
    latest = max((r["date"] for r in mine if r["date"]), default="")
    if latest:
        mine = [r for r in mine if r["date"] == latest]
    return mine[:cap]


# ---------------------------------------------------------------------------
# 4.5) 심리 시그널 (선택: 네이버 개발자센터 키 필요)
#   Secrets: NAVER_CLIENT_ID, NAVER_CLIENT_SECRET (developers.naver.com 무료)
#   키가 없으면 이 단계 전체가 조용히 생략된다.
# ---------------------------------------------------------------------------

def naver_api_keys():
    cid = os.environ.get("NAVER_CLIENT_ID", "").strip()
    sec = os.environ.get("NAVER_CLIENT_SECRET", "").strip()
    return (cid, sec) if cid and sec else None


def fetch_trend_ratios(names, keys, now=None):
    """데이터랩 검색어 트렌드 → {종목명: 오늘/30일평균 배수}. 5개씩 묶어 조회."""
    cid, sec = keys
    now = now or datetime.now(KST)
    end = now - timedelta(days=1)            # 데이터랩은 전일까지 집계
    start = end - timedelta(days=30)
    out = {}
    for i in range(0, len(names), 5):
        batch = names[i:i + 5]
        body = {
            "startDate": start.strftime("%Y-%m-%d"),
            "endDate": end.strftime("%Y-%m-%d"),
            "timeUnit": "date",
            "keywordGroups": [{"groupName": n, "keywords": [n]} for n in batch],
        }
        try:
            r = requests.post(
                "https://openapi.naver.com/v1/datalab/search",
                json=body, timeout=TIMEOUT,
                headers={"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": sec})
            if r.status_code != 200:
                continue
            out.update(parse_datalab(r.json()))
        except Exception:
            continue
        time.sleep(REQUEST_DELAY)
    return out


def parse_datalab(data):
    """데이터랩 응답 → {그룹명: 마지막날/기간평균 배수}"""
    out = {}
    for g in (data or {}).get("results", []):
        pts = [p.get("ratio") for p in g.get("data", []) if p.get("ratio") is not None]
        if len(pts) < 8:
            continue
        avg = sum(pts[:-1]) / max(1, len(pts) - 1)
        if avg > 0:
            out[g.get("title")] = round(pts[-1] / avg, 2)
    return out


def fetch_news_count(name, keys, now=None):
    """뉴스 검색 API → 최근 24시간 기사 수 (최대 100)."""
    cid, sec = keys
    now = now or datetime.now(KST)
    try:
        r = requests.get(
            "https://openapi.naver.com/v1/search/news.json",
            params={"query": name, "display": 100, "sort": "date"},
            timeout=TIMEOUT,
            headers={"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": sec})
        if r.status_code != 200:
            return None
        return count_recent_news(r.json(), now)
    except Exception:
        return None


def count_recent_news(data, now):
    """뉴스 API 응답 → 24시간 내 기사 수"""
    from email.utils import parsedate_to_datetime
    n = 0
    for it in (data or {}).get("items", []):
        try:
            dt = parsedate_to_datetime(it.get("pubDate", ""))
            if (now - dt).total_seconds() <= 86400:
                n += 1
        except Exception:
            continue
    return n


def apply_sentiment(stocks, errors, extra=None):
    """점수 상위 + 지정 종목에 검색 트렌드·뉴스 빈도 부여. 키 없으면 no-op."""
    keys = naver_api_keys()
    if not keys:
        print("  → 네이버 개발자 키 없음 - 심리 시그널 생략")
        return stocks, False
    top = sorted(stocks, key=lambda s: -(s.get("score") or 0))[:CONFIG["senti_top_n"]]
    if extra:
        seen = {s["code"] for s in top}
        top += [s for s in extra if s["code"] not in seen]
    names = [s["name"] for s in top]
    try:
        ratios = fetch_trend_ratios(names, keys)
        for s in top:
            if s["name"] in ratios:
                s["trend_ratio"] = ratios[s["name"]]
    except Exception as e:
        errors.append(f"datalab: {e}")
    hot = 0
    for s in stocks:                          # 뉴스는 전 종목 (데뷔 감지 재료)
        d = fetch_news_detail(s["name"], keys)
        if d is not None:
            s["news_24h"] = d["count"]
            s["news_pos"], s["news_neg"] = d["pos"], d["neg"]
            s["news_heads"] = d["heads"]
            hot += 1 if d["count"] >= CONFIG["senti_news_hot"] else 0
        time.sleep(REQUEST_DELAY)
    print(f"  → 트렌드 {len(top)}종목 + 뉴스 {len(stocks)}종목 (뉴스 급증 {hot}건)")
    return stocks, True


# ---------------------------------------------------------------------------
# 5) 지수 스냅샷
# ---------------------------------------------------------------------------

def fetch_indices():
    """지수 스냅샷. 반환: (지수dict, 최근거래일 'YYYY-MM-DD' 또는 None)"""
    out, traded = {}, None
    for idx in ("KOSPI", "KOSDAQ"):
        try:
            data = get_json(
                f"https://polling.finance.naver.com/api/realtime/domestic/index/{idx}")
            d = (data.get("datas") or [{}])[0]
            val = to_num(d.get("closePrice"))
            rate = to_num(d.get("fluctuationsRatio"))
            crt = str(d.get("compareToPreviousPrice", {}).get("code", "")
                      if isinstance(d.get("compareToPreviousPrice"), dict) else "")
            if rate and rate > 0 and crt in ("5", "4"):
                rate = -rate
            out[idx] = {"value": val, "change_pct": rate}
            lta = str(d.get("localTradedAt") or "")   # 예: 2026-07-10T18:01:33+09:00
            m = re.match(r"(\d{4}-\d{2}-\d{2})", lta)
            if m and not traded:
                traded = m.group(1)
        except Exception:
            out[idx] = {"value": None, "change_pct": None}
        time.sleep(REQUEST_DELAY)
    return out, traded


# ---------------------------------------------------------------------------
# 품질 가드 & 휴장일 판정
# ---------------------------------------------------------------------------

def validate_collection(stocks, min_universe=None, min_flow=None, min_fund=None):
    """수집 결과 품질 검증. 치명적 문제 리스트 반환 (비어 있으면 통과).

    소스 장애로 데이터가 반쪽짜리일 때 엉터리 대시보드가 배포되는 것을 막는다.
    """
    min_universe = min_universe or CONFIG["guard_min_universe"]
    min_flow = min_flow or CONFIG["guard_min_flow_ratio"]
    min_fund = min_fund or CONFIG["guard_min_fund_ratio"]
    fatal = []
    n = len(stocks)
    if n < min_universe:
        fatal.append(f"유니버스 {n}종목 (기준 {min_universe} 미만) - 소스 장애 의심")
        return fatal
    priced = sum(1 for s in stocks if s.get("price"))
    if priced < n * 0.7:
        fatal.append(f"가격 수집 {priced}/{n} (70% 미만)")
    flows = sum(1 for s in stocks if s.get("days"))
    if flows < n * min_flow:
        fatal.append(f"수급 수집 {flows}/{n} ({int(min_flow*100)}% 미만)")
    funds = sum(1 for s in stocks if s.get("pbr") is not None or s.get("per") is not None)
    if funds < n * min_fund:
        fatal.append(f"펀더멘털 수집 {funds}/{n} ({int(min_fund*100)}% 미만)")
    return fatal


def load_previous(path):
    """기존 data.json 로드 (없거나 샘플이면 None)."""
    try:
        prev = json.loads(Path(path).read_text(encoding="utf-8"))
        return None if prev.get("sample") else prev
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 전일 대비 변화 (히스토리 기반) - 데이터가 쌓이면 자동 활성화
# ---------------------------------------------------------------------------

def apply_flow_delta(stocks, prev):
    """전일 데이터 대비 수급점수 변화량(flow_delta)을 각 종목에 기록."""
    if not prev:
        return stocks
    pool = prev.get("all_stocks") or (prev.get("flow_scan") or []) + (prev.get("ideas") or [])
    prev_map = {p["code"]: p.get("flow_score") for p in pool if p.get("code")}
    for s in stocks:
        pf = prev_map.get(s["code"])
        if pf is not None and s.get("flow_score") is not None:
            s["flow_delta"] = round(s["flow_score"] - pf, 1)
    return stocks


def load_history_idea_codes(hist_dir, before_date, limit=15):
    """히스토리 폴더에서 before_date 이전 날짜들의 '아이디어 코드 집합' 리스트 (최신순)."""
    out = []
    try:
        files = sorted(Path(hist_dir).glob("*.json"), reverse=True)
    except Exception:
        return out
    for f in files[:limit * 2]:
        day = f.stem                      # YYYY-MM-DD
        if before_date and day >= before_date:
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            out.append(set(s["code"] for s in d.get("ideas", [])))
        except Exception:
            continue
        if len(out) >= limit:
            break
    return out


def build_performance(hist_dir, stocks, indices, market_date, max_days=30):
    """과거 '아이디어 5선'의 현재까지 수익률 추적 (히스토리 기반).

    각 과거 날짜의 5선을 그날 가격 → 오늘 가격으로 평가하고,
    같은 기간 KOSPI 수익률과 비교한다.
    """
    price_map = {s["code"]: s.get("price") for s in stocks if s.get("price")}
    kospi_now = ((indices or {}).get("KOSPI") or {}).get("value")
    records = []
    try:
        files = sorted(Path(hist_dir).glob("*.json"), reverse=True)[:max_days]
    except Exception:
        files = []
    for f in files:
        day = f.stem
        if market_date and day >= market_date:
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        items, rets = [], []
        for s in uniq_by_code(d.get("ideas")):
            p0, p1 = s.get("price"), price_map.get(s.get("code"))
            if p0 and p1:
                r = round((p1 / p0 - 1) * 100, 2)
                rets.append(r)
                items.append({"code": s["code"], "name": s["name"],
                              "entry": p0, "ret_pct": r})
        if not rets:
            continue
        k0 = ((d.get("indices") or {}).get("KOSPI") or {}).get("value")
        kret = round((kospi_now / k0 - 1) * 100, 2) if (k0 and kospi_now) else None
        records.append({"date": day,
                        "avg_ret_pct": round(sum(rets) / len(rets), 2),
                        "kospi_ret_pct": kret, "ideas": items})
    if not records:
        return {"days": 0, "records": []}
    wins = sum(1 for r in records if r["avg_ret_pct"] > 0)
    vs = [r for r in records if r["kospi_ret_pct"] is not None]
    beat = sum(1 for r in vs if r["avg_ret_pct"] > r["kospi_ret_pct"])
    return {
        "days": len(records),
        "summary": {
            "avg_ret_pct": round(sum(r["avg_ret_pct"] for r in records) / len(records), 2),
            "win_rate_pct": round(wins / len(records) * 100),
            "beat_kospi_pct": round(beat / len(vs) * 100) if vs else None,
        },
        "records": records[:10],
    }


def build_index_trend(hist_dir, indices, market_date, key="KOSPI", days=20):
    """히스토리에서 지수 추이 추출 (스파크라인용). [{d, v}] 날짜 오름차순."""
    pts = []
    try:
        files = sorted(Path(hist_dir).glob("*.json"))
    except Exception:
        files = []
    for f in files:
        if market_date and f.stem >= market_date:
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        v = ((d.get("indices") or {}).get(key) or {}).get("value")
        if v:
            pts.append({"d": f.stem, "v": v})
    now_v = ((indices or {}).get(key) or {}).get("value")
    if now_v and market_date:
        pts.append({"d": market_date, "v": now_v})
    return pts[-days:]


def build_perf_curve(hist_dir, data_today, max_days=60):
    """일별 리밸런싱 누적 수익률 곡선: 전일 5선을 다음날 가격으로 평가해 체인.

    반환: [{d, port, kospi}] - 100에서 시작하는 누적 지수 (데이터 부족 구간은 건너뜀)
    """
    days = []
    try:
        files = sorted(Path(hist_dir).glob("*.json"))[-max_days:]
        for f in files:
            try:
                days.append((f.stem, json.loads(f.read_text(encoding="utf-8"))))
            except Exception:
                continue
    except Exception:
        pass
    if data_today and data_today.get("market_date"):
        if not days or days[-1][0] != data_today["market_date"]:
            days.append((data_today["market_date"], data_today))
    if len(days) < 2:
        return []

    def price_map(d):
        pool = d.get("all_stocks") or (d.get("flow_scan") or []) + (d.get("ideas") or [])
        return {s["code"]: s.get("price") for s in pool if s.get("price")}

    curve = [{"d": days[0][0], "port": 100.0, "kospi": 100.0}]
    port, kospi = 100.0, 100.0
    for (d0, prev), (d1, cur) in zip(days, days[1:]):
        ideas = uniq_by_code(prev.get("ideas"))
        pm = price_map(cur)
        rets = []
        for s in ideas:
            p0, p1 = s.get("price"), pm.get(s.get("code"))
            if p0 and p1:
                rets.append(p1 / p0 - 1)
        k0 = ((prev.get("indices") or {}).get("KOSPI") or {}).get("value")
        k1 = ((cur.get("indices") or {}).get("KOSPI") or {}).get("value")
        if not rets or not k0 or not k1:
            continue                      # 매칭 불가한 날은 건너뜀 (구버전 히스토리)
        port *= 1 + sum(rets) / len(rets)
        kospi *= k1 / k0
        curve.append({"d": d1, "port": round(port, 2), "kospi": round(kospi, 2)})
    return curve if len(curve) >= 2 else []


# ---------------------------------------------------------------------------
# 전략 실험실: 4개 가중치 프리셋의 가상 리그전
# ---------------------------------------------------------------------------

STRATEGY_PRESETS = {
    "기본형":   {"f": 1.0, "v": 1.0, "m": 1.0, "d": 1.0},
    "수급형":   {"f": 1.5, "v": 0.7, "m": 1.2, "d": 1.0},
    "가치형":   {"f": 0.7, "v": 1.6, "m": 0.6, "d": 1.2},
    "모멘텀형": {"f": 1.1, "v": 0.6, "m": 2.0, "d": 0.8},
    # 전환형 (2026-09-21 소유자 승인, REVIEW-SCORE-260921.md): 가중치는 기본형과 같고
    # 수급 점수의 외국인 연속일 배점만 바꾼 시험 선수. 본 점수(score)에는 영향 없음.
    "전환형":   {"f": 1.0, "v": 1.0, "m": 1.0, "d": 1.0, "flow": "turn"},
}

# 전환형의 외국인 연속 순매수일 배점. 현행은 길수록 가점(일당 2점, 10일 상한)인데
# 44일 기록에서 7일 이상은 5일 뒤 시장 평균 대비 -0.99%p(이긴 날 28%)로 거꾸로였다.
# 그래서 막 사기 시작한 1~3일차에 가점을 몰고 7일부터는 0점. 기관·동반·대금 가점은 현행 그대로.
# since = 리그 합류일. 그 전 구간은 과거 기록으로 다시 계산한 값이라 판단은 since 이후 성적으로 한다.
CONFIG_TURN = {"f_pts": {1: 8, 2: 14, 3: 18}, "f_mid": 8, "f_mid_max": 6,
               "since": "2026-09-22"}


def turn_flow_score(s, cfg=None):
    """전환형 수급 점수. all_stocks에 이미 있는 필드만 쓴다 (요청 0). 순수 함수."""
    cfg = cfg or CONFIG_TURN
    def days_of(v):                       # 기록이 깨져 있어도 리그 계산을 죽이지 않는다
        try:
            return max(int(v or 0), 0)
        except (TypeError, ValueError):
            return 0
    fs, ist = days_of(s.get("f_streak")), days_of(s.get("i_streak"))
    pts = cfg["f_pts"].get(fs, cfg["f_mid"] if 3 < fs <= cfg["f_mid_max"] else 0)
    pts += min(ist, CONFIG["flow_i_streak_cap"]) * 2.0
    if fs >= 3 and ist >= 3:
        pts += CONFIG["flow_both_bonus"]
    if (s.get("f_5d_amt_100m") or 0) >= CONFIG["flow_big_amt_100m"]:
        pts += 5
    return pts


def pick_ideas_weighted(stocks, w, n=None):
    """가중치 프리셋으로 5선 선정 (대시보드 슬라이더와 같은 산식)."""
    n = n or CONFIG["idea_count"]
    min_mc = CONFIG["idea_min_mktcap"]
    min_to = CONFIG.get("min_turnover_100m", 0)
    cands = []
    for s in stocks:
        if (s.get("mktcap_100m") or 0) < min_mc or (s.get("disc_score") or 0) < 0:
            continue
        to = turnover_100m(s)
        if to is not None and to < min_to:
            continue
        flow = turn_flow_score(s) if w.get("flow") == "turn" else (s.get("flow_score") or 0)
        adj = (flow * w["f"] + (s.get("value_score") or 0) * w["v"]
               + (s.get("mom_score") or 0) * w["m"] + (s.get("disc_score") or 0) * w["d"])
        if adj > 0:
            cands.append((adj, s))
    cands.sort(key=lambda x: -x[0])
    return [{"code": s["code"], "name": s["name"], "price": s.get("price")}
            for _, s in cands[:n]]


def build_strategies(stocks):
    """전략별 오늘의 가상 5선 (히스토리에 저장돼 리그전의 재료가 됨)."""
    return {k: pick_ideas_weighted(stocks, w) for k, w in STRATEGY_PRESETS.items()}


def build_strategy_race(hist_dir, today_stub, max_days=60):
    """전략 리그전: 각 전략의 일별 리밸런싱 누적 수익률 곡선 + 순위."""
    days = []
    try:
        for f in sorted(Path(hist_dir).glob("*.json"))[-max_days:]:
            try:
                days.append((f.stem, json.loads(f.read_text(encoding="utf-8"))))
            except Exception:
                continue
    except Exception:
        pass
    if today_stub and today_stub.get("market_date"):
        if not days or days[-1][0] != today_stub["market_date"]:
            days.append((today_stub["market_date"], today_stub))
    if len(days) < 2:
        return None

    def pmap(d):
        pool = d.get("all_stocks") or []
        return {s["code"]: s.get("price") for s in pool if s.get("price")}

    curves = {k: [{"d": days[0][0], "v": 100.0}] for k in STRATEGY_PRESETS}
    vals = {k: 100.0 for k in STRATEGY_PRESETS}
    moved = False
    since = CONFIG_TURN["since"]
    duel = {"전환형": 100.0, "기본형": 100.0}     # 합류일 이후만 따로 잰 맞대결
    duel_days = 0
    for (d0, prev), (d1, cur) in zip(days, days[1:]):
        strat = prev.get("strategies") or {}
        pm = pmap(cur)
        for k, w in STRATEGY_PRESETS.items():
            picks = strat.get(k)
            if picks is None and prev.get("all_stocks"):
                # 나중에 합류한 선수: 그날 기록만으로 그날의 5선을 다시 뽑는다 (미래 값 안 씀)
                picks = pick_ideas_weighted(uniq_by_code(prev["all_stocks"]), w)
            rets = []
            for s in uniq_by_code(picks):
                p0, p1 = s.get("price"), pm.get(s.get("code"))
                if p0 and p1:
                    rets.append(p1 / p0 - 1)
            if rets:
                vals[k] *= 1 + sum(rets) / len(rets)
                moved = True
                if k in duel and d0 >= since:
                    duel[k] *= 1 + sum(rets) / len(rets)
            curves[k].append({"d": d1, "v": round(vals[k], 2)})
        if d0 >= since:
            duel_days += 1
    if not moved:
        return None
    rank = sorted(({"name": k, "total_pct": round(vals[k] - 100, 2)}
                   for k in STRATEGY_PRESETS), key=lambda r: -r["total_pct"])
    return {"curves": curves, "rank": rank,
            "duel": {"name": "전환형", "since": since, "days": duel_days,
                     "pct": round(duel["전환형"] - 100, 2),
                     "base_pct": round(duel["기본형"] - 100, 2)}}


# ---------------------------------------------------------------------------
# 뉴스 나침반: 테마 점화 + 뉴스 데뷔 + 뉴스x수급 4분면 발굴
# ---------------------------------------------------------------------------

POS_NEWS_KW = ["수주", "계약 체결", "공급 계약", "승인", "허가", "특허", "흑자",
               "최대 실적", "호실적", "돌파", "상향", "인수", "협력", "선정"]
NEG_NEWS_KW = ["소송", "적자", "리콜", "유출", "중단", "하향", "취소",
               "압수수색", "횡령", "파산", "경고", "연기", "결함"]

THEME_PATH = ROOT / "theme_map.json"


def load_themes():
    try:
        return json.loads(THEME_PATH.read_text(encoding="utf-8")).get("themes", [])
    except Exception:
        return []


def analyze_news_items(data, now):
    """뉴스 API 응답 → {count, pos, neg, heads}: 24시간 내 기사 수·톤·대표 헤드라인."""
    from email.utils import parsedate_to_datetime
    import html as _html
    count = pos = neg = 0
    heads, seen = [], set()
    for it in (data or {}).get("items", []):
        try:
            dt = parsedate_to_datetime(it.get("pubDate", ""))
            if (now - dt).total_seconds() > 86400:
                continue
        except Exception:
            continue
        title = _html.unescape(re.sub(r"<[^>]+>", "", it.get("title", ""))).strip()
        key = title[:25]
        if key in seen:                # 보도자료 중복 압축
            continue
        seen.add(key)
        count += 1
        if any(k in title for k in POS_NEWS_KW):
            pos += 1
        if any(k in title for k in NEG_NEWS_KW):
            neg += 1
        if len(heads) < 3:
            heads.append(title[:60])
    return {"count": count, "pos": pos, "neg": neg, "heads": heads}


def fetch_news_detail(query, keys, now=None):
    """뉴스 검색 → analyze_news_items 결과. 실패 시 None."""
    cid, sec = keys
    now = now or datetime.now(KST)
    try:
        r = requests.get("https://openapi.naver.com/v1/search/news.json",
                         params={"query": query, "display": 100, "sort": "date"},
                         timeout=TIMEOUT,
                         headers={"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": sec})
        if r.status_code != 200:
            return None
        return analyze_news_items(r.json(), now)
    except Exception:
        return None


def news_baselines(hist_dir, days=7):
    """히스토리에서 종목별 뉴스 수 평균 → {code: avg}. (데뷔 판정 기준선)"""
    acc = {}
    try:
        files = sorted(Path(hist_dir).glob("*.json"))[-days:]
    except Exception:
        return {}
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        for s in d.get("all_stocks") or []:
            if s.get("news_24h") is not None:
                acc.setdefault(s["code"], []).append(s["news_24h"])
    return {c: sum(v) / len(v) for c, v in acc.items() if len(v) >= 3}


def detect_debuts(stocks, baselines):
    """뉴스 데뷔: 평소 조용하던 종목이 오늘 기사화 시작 (보수적 기준)."""
    out = []
    for s in stocks:
        n = s.get("news_24h")
        base = baselines.get(s["code"])
        if n is None or base is None:
            continue
        if is_index_product(s.get("name")):
            continue                     # 뉴스 데뷔도 개별 종목 발굴 도구: ETF 제외 (V5.7 절충안)
        if base <= CONFIG["compass_debut_prev_max"] and n >= CONFIG["compass_debut_today_min"]:
            out.append({"code": s["code"], "name": s["name"], "news_24h": n,
                        "news_pos": s.get("news_pos"), "news_neg": s.get("news_neg"),
                        "heads": s.get("news_heads") or [],
                        "price": s.get("price"), "change_pct": s.get("change_pct"),
                        "f_streak": s.get("f_streak")})
    out.sort(key=lambda x: -(x["news_24h"] or 0))
    return out[:8]


def theme_baselines(hist_dir, days=7):
    """히스토리의 테마별 언급량 평균 → {테마명: avg}"""
    acc = {}
    try:
        files = sorted(Path(hist_dir).glob("*.json"))[-days:]
    except Exception:
        return {}
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        for t in ((d.get("news_compass") or {}).get("theme_counts") or {}).items():
            acc.setdefault(t[0], []).append(t[1])
    return {k: sum(v) / len(v) for k, v in acc.items() if len(v) >= 3}


def quadrant_verdict(s):
    """뉴스x수급 4분면 판정문."""
    reacted = (s.get("change_pct") or 0) >= CONFIG["compass_react_chg"]
    flow_ok = (s.get("f_streak") or 0) >= 3 or (s.get("f_5d_amt_100m") or 0) > 0
    if flow_ok and not reacted:
        return "🎯 발굴 후보 · 수급 유입 + 아직 미반응"
    if flow_ok and reacted:
        return "주도주 · 추격은 신중"
    if not flow_ok and reacted:
        return "테마 편승 급등 · 위험"
    return "관망 · 뉴스뿐, 자금 유입 없음"


def build_news_compass(stocks, hist_dir, keys):
    """테마 점화 감지 + 데뷔 + 4분면. 키 없으면 None."""
    if not keys:
        return None
    themes = load_themes()
    by_name = {s["name"]: s for s in stocks}
    theme_counts, hot = {}, []
    t_base = theme_baselines(hist_dir)
    for t in themes:
        kw = (t.get("keywords") or [None])[0]
        if not kw:
            continue
        d = fetch_news_detail(kw, keys)
        time.sleep(REQUEST_DELAY)
        if d is None:
            continue
        theme_counts[t["name"]] = d["count"]
        base = t_base.get(t["name"])
        mult = round(d["count"] / base, 1) if base and base >= 1 else None
        is_hot = (mult is not None and mult >= CONFIG["compass_theme_hot_mult"]
                  and d["count"] >= 5)
        if is_hot:
            quad = []
            for nm in t.get("kr", []):
                s = by_name.get(nm)
                if s:
                    quad.append({"name": nm, "code": s["code"],
                                 "change_pct": s.get("change_pct"),
                                 "f_streak": s.get("f_streak"),
                                 "verdict": quadrant_verdict(s)})
            hot.append({"name": t["name"], "count": d["count"], "mult": mult,
                        "heads": d["heads"], "stocks": quad})
    debuts = detect_debuts(stocks, news_baselines(hist_dir))
    return {"theme_counts": theme_counts, "hot_themes": hot, "debuts": debuts,
            "themes_total": len(themes)}


# ---------------------------------------------------------------------------
# 침묵 레이더: 거래량·뉴스·검색이 동시에 조용해진 "무관심 바닥" 탐지
# ---------------------------------------------------------------------------

def volume_baselines(hist_dir, days=10):
    """히스토리에서 종목별 평소 거래량·가격 평균 → {code: (avg_vol, avg_price)}"""
    acc = {}
    try:
        files = sorted(Path(hist_dir).glob("*.json"))[-days:]
    except Exception:
        return {}
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        for s in d.get("all_stocks") or []:
            if s.get("volume") and s.get("price"):
                acc.setdefault(s["code"], []).append((s["volume"], s["price"]))
    return {c: (sum(v for v, _ in xs) / len(xs), sum(p for _, p in xs) / len(xs))
            for c, xs in acc.items() if len(xs) >= 3}


def silence_candidates(stocks, baselines):
    """거래량 급감 + 횡보 조건을 만족하는 1차 후보 (심리 조회 대상에 포함시키기 위함)."""
    out = []
    for s in stocks:
        base = baselines.get(s["code"])
        if not base or not s.get("volume"):
            continue
        avg_vol, avg_price = base
        if avg_vol * avg_price / 1e8 < CONFIG["silence_min_turnover"]:
            continue                                   # 원래부터 유동성 없던 종목 제외
        vr = s["volume"] / avg_vol
        if vr > CONFIG["silence_vol_max"]:
            continue
        if abs(s.get("change_pct") or 0) > CONFIG["silence_chg_max"]:
            continue
        s["vol_ratio"] = round(vr, 2)
        out.append(s)
    out.sort(key=lambda x: x["vol_ratio"])
    return out[:30]


def build_silence(candidates, top_n=10):
    """후보 중 뉴스·검색까지 조용한 종목 확정 → 침묵 랭킹."""
    out = []
    for s in candidates:
        news, tr = s.get("news_24h"), s.get("trend_ratio")
        if news is not None and news > CONFIG["silence_news_max"]:
            continue
        if tr is not None and tr > CONFIG["silence_trend_max"]:
            continue
        out.append({k: s.get(k) for k in (
            "code", "name", "market", "price", "change_pct", "mktcap_100m",
            "pbr", "per", "dvr", "vol_ratio", "news_24h", "trend_ratio",
            "f_streak", "sector", "score")})
    return out[:top_n]


SCAN_WINDOW = ("09:00", "16:30")   # 종가 스캔이 유의미한 시간 창 (closing_scan.SCAN_LAST와 짝)


def scan_record_usable(rec):
    """이 스캔 기록을 성적 채점에 써도 되는가 (V6.1, 2026-08-27 실사고).

    크론이 크게 밀려 장 마감 한참 뒤(심하면 다음날 새벽)에 돈 스캔은 '이미 확정된
    종가'를 보고 후보를 뽑은 셈이라, 통계에 섞으면 성적이 실제보다 좋게 부풀려진다
    (look-ahead). 시간 창을 벗어난 기록은 장부를 고치지 않고 채점에서만 제외한다.
    time 필드가 없는 옛 기록은 하위호환으로 통과시킨다."""
    t = (rec or {}).get("time")
    if not t:
        return True
    return SCAN_WINDOW[0] <= t <= SCAN_WINDOW[1]


def build_scan_review(scans_path, stocks, market_date):
    """종가매매 스캔 성적 채점: 직전 스캔 후보를 오늘 종가로 평가."""
    try:
        records = json.loads(Path(scans_path).read_text(encoding="utf-8"))
    except Exception:
        return None
    past = [r for r in records
            if r.get("date") and (not market_date or r["date"] < market_date)
            and r.get("candidates") and scan_record_usable(r)]
    if not past:
        return None
    last = past[-1]
    price_map = {s["code"]: s.get("price") for s in stocks if s.get("price")}
    items = []
    for c in last["candidates"]:
        p0, p1 = c.get("price"), price_map.get(c.get("code"))
        if p0 and p1:
            items.append({"name": c["name"], "code": c.get("code"), "scan_price": p0,
                          "ret_pct": round((p1 / p0 - 1) * 100, 2)})
    if not items:
        return None
    return {"date": last["date"],
            "avg_ret_pct": round(sum(i["ret_pct"] for i in items) / len(items), 2),
            "items": items}


def build_chase_stats(scans_path, hist_dir, max_records=60):
    """S4 추격 통계 (V5.6): 종가매매 스캔이 잡은 '급등 마감' 후보를 그날 확정 종가에
    추격매수했다고 가정하고, 다음 기록일 종가로 채점한 누적 통계.
    반환: {"n": 표본, "win": 다음날 상승 건수, "avg_pct": 평균 수익률} 또는 {}.
    data.json엔 "chase_stats" 키 추가만 (절대 규칙 1 무해). 부가 기능이므로
    어떤 실패에도 빈 dict를 돌려주고 수집을 막지 않는다."""
    try:
        records = json.loads(Path(scans_path).read_text(encoding="utf-8"))
        files = sorted(Path(hist_dir).glob("*.json"))
    except Exception:
        return {}
    days = []
    for f in files:
        try:
            days.append(json.loads(f.read_text(encoding="utf-8")))
        except Exception:
            continue
    dates = [d.get("market_date") for d in days]
    px = [{s.get("code"): s.get("price")
           for s in d.get("all_stocks") or [] if s.get("code")} for d in days]
    rets = []
    for r in records[-max_records:]:
        dt = r.get("date")
        if dt not in dates or not scan_record_usable(r):
            continue
        i = dates.index(dt)
        if i + 1 >= len(days):
            continue                     # 다음 종가가 아직 없는 최신 스캔
        for c in r.get("candidates") or []:
            p0, p1 = px[i].get(c.get("code")), px[i + 1].get(c.get("code"))
            if p0 and p1:
                rets.append((p1 / p0 - 1) * 100)
    if not rets:
        return {}
    return {"n": len(rets), "win": sum(1 for x in rets if x > 0),
            "avg_pct": round(sum(rets) / len(rets), 2)}


def build_dump_stats(scans_path, hist_dir, max_records=60):
    """마감 투매 눌림 성적 (V6.0): 종가 스캔이 남긴 dumps 후보를 그날 확정 종가에
    샀다고 가정하고 다음 기록일 종가로 채점한 누적 통계 (chase_stats와 같은 방식).
    반환: {"n","win","avg_pct"} 또는 {}. 부가 기능이므로 실패 시 빈 dict."""
    try:
        records = json.loads(Path(scans_path).read_text(encoding="utf-8"))
        files = sorted(Path(hist_dir).glob("*.json"))
    except Exception:
        return {}
    days = []
    for f in files:
        try:
            days.append(json.loads(f.read_text(encoding="utf-8")))
        except Exception:
            continue
    dates = [d.get("market_date") for d in days]
    px = [{s.get("code"): s.get("price")
           for s in d.get("all_stocks") or [] if s.get("code")} for d in days]
    rets = []
    for r in records[-max_records:]:
        dt = r.get("date")
        if dt not in dates or not scan_record_usable(r):
            continue
        i = dates.index(dt)
        if i + 1 >= len(days):
            continue
        for c in r.get("dumps") or []:
            p0, p1 = px[i].get(c.get("code")), px[i + 1].get(c.get("code"))
            if p0 and p1:
                rets.append((p1 / p0 - 1) * 100)
    if not rets:
        return {}
    return {"n": len(rets), "win": sum(1 for x in rets if x > 0),
            "avg_pct": round(sum(rets) / len(rets), 2)}


def build_swing_stats(hist_dir, today_review=None):
    """스윙 누적 통계 (V5.7): history에 남은 일별 swing_review(회차별 채점)를 회차 날짜
    기준으로 중복 없이 모아 전체 표본의 승률·평균을 집계. 최신 1회차만 보이던 스윙 성적을
    신뢰도 통지표에서 누적으로 볼 수 있게 한다.
    반환: {"n": 표본, "win": 상승 건수, "avg_pct": 평균 수익률, "days": 회차 수} 또는 {}.
    data.json엔 "swing_stats" 키 추가만 (절대 규칙 1 무해). 부가 기능이므로
    어떤 실패에도 빈 dict를 돌려주고 수집을 막지 않는다."""
    try:
        files = sorted(Path(hist_dir).glob("*.json"))
    except Exception:
        return {}
    cohorts = {}
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        rv = d.get("swing_review")
        if rv and rv.get("date") and rv.get("items"):
            cohorts[rv["date"]] = rv["items"]
    if today_review and today_review.get("date") and today_review.get("items"):
        cohorts[today_review["date"]] = today_review["items"]
    rets = [it["ret_pct"] for items in cohorts.values() for it in items
            if it.get("ret_pct") is not None]
    if not rets:
        return {}
    return {"n": len(rets), "win": sum(1 for x in rets if x > 0),
            "avg_pct": round(sum(rets) / len(rets), 2), "days": len(cohorts)}


def apply_idea_streaks(ideas, past_idea_sets):
    """아이디어 종목별 연속 선정일수(idea_days) 계산. 오늘 포함 1부터 시작."""
    for s in ideas:
        days = 1
        for past in past_idea_sets:       # 최신순으로 연속 여부 확인
            if s["code"] in past:
                days += 1
            else:
                break
        s["idea_days"] = days
    return ideas


def is_holiday_rerun(prev, market_date, now=None):
    """직전 발행분과 장 기준일이 같으면 휴장일 재실행 → 갱신 생략.
    예외: 직전 수집이 같은 날 '장중 스냅샷'(15:40 이전 생성)이고 지금은 그 장의 마감 후라면,
    확정치(수급·종가)로 덮어쓰기 위해 재수집을 허용한다. '마감 후'에는 다음날 이후도 포함
    (다음날 아침 자가복구가 어제 장중 스냅샷을 확정치로 덮어쓸 수 있게).
    (실사례 2026-07-15: 아침 수동 실행이 저녁 정기 수집을 막았던 문제 /
     실사례 2026-07-16: 장중 수동 스냅샷이 이튿날 아침까지 남았던 문제의 수정)"""
    if not (prev and market_date and prev.get("market_date") == market_date):
        return False
    now = now or datetime.now(KST)
    gen = str(prev.get("generated_at") or "")
    try:
        gen_dt = datetime.strptime(gen[:16], "%Y-%m-%d %H:%M")
    except ValueError:
        return True    # 생성 시각 불명 → 기존 동작(생략) 유지
    intraday_prev = (gen_dt.strftime("%Y-%m-%d") == market_date
                     and gen_dt.hour * 60 + gen_dt.minute < 15 * 60 + 40)
    after_close = (now.strftime("%Y-%m-%d") > gen_dt.strftime("%Y-%m-%d")
                   or now.hour * 60 + now.minute >= 15 * 60 + 40)
    if intraday_prev and after_close:
        return False   # 장중 스냅샷 → 마감 확정치로 덮어쓰기 (당일 저녁 또는 익일)
    return True


# ---------------------------------------------------------------------------
# 6) 점수화 & 아이디어 브리핑
# ---------------------------------------------------------------------------

def percentile_rank(sorted_vals, v):
    """v가 sorted_vals에서 갖는 백분위 (0~1, 낮을수록 0)."""
    if not sorted_vals or v is None:
        return None
    import bisect
    i = bisect.bisect_left(sorted_vals, v)
    return i / max(1, len(sorted_vals) - 1) if len(sorted_vals) > 1 else 0.5


def score_stocks(stocks, disclosure_signals):
    """수급(40) + 밸류(40) + 모멘텀(10) + 공시(±20) = 종합점수."""
    pbrs = sorted(s["pbr"] for s in stocks if s.get("pbr"))
    dvrs = sorted(s["dvr"] for s in stocks if s.get("dvr") is not None)

    disc_by_company = {}
    for d in disclosure_signals:
        disc_by_company.setdefault(d["company"], []).append(d)

    for s in stocks:
        flow_pts, val_pts, disc_pts = 0.0, 0.0, 0.0
        reasons = []

        # --- 수급 (40) ---
        fs, ist = s.get("f_streak", 0) or 0, s.get("i_streak", 0) or 0
        f5amt = s.get("f_5d_amt_100m") or 0
        flow_pts += min(fs, CONFIG["flow_f_streak_cap"]) * 2.0   # 외국인 연속 순매수
        flow_pts += min(ist, CONFIG["flow_i_streak_cap"]) * 2.0  # 기관 연속 순매수
        if fs >= 3 and ist >= 3:
            flow_pts += CONFIG["flow_both_bonus"]  # 쌍끌이 매수
            reasons.append(f"외국인·기관 동반 순매수 ({fs}일/{ist}일)")
        elif fs >= 3:
            reasons.append(f"외국인 {fs}일 연속 순매수")
        elif ist >= 3:
            reasons.append(f"기관 {ist}일 연속 순매수")
        if f5amt >= CONFIG["flow_big_amt_100m"]:  # 5일 순매수 대금 기준
            flow_pts += 5
            reasons.append(f"외국인 5일 순매수 {f5amt:,.0f}억")

        # --- 밸류 (40) ---
        pbr, per, dvr = s.get("pbr"), s.get("per"), s.get("dvr")
        p_pbr = percentile_rank(pbrs, pbr)
        if p_pbr is not None:
            val_pts += (1 - p_pbr) * CONFIG["value_pbr_pts"]   # 저PBR일수록 ↑
            if pbr is not None and pbr < 0.8:
                reasons.append(f"PBR {pbr:.2f}배 (저평가)")
        p_dvr = percentile_rank(dvrs, dvr) if dvr is not None else None
        if p_dvr is not None:
            val_pts += p_dvr * CONFIG["value_dvr_pts"]         # 고배당일수록 ↑
            if dvr and dvr >= 3.0:
                reasons.append(f"배당수익률 {dvr:.1f}%")
        if per is not None and 0 < per < CONFIG["value_per_max"]:
            val_pts += 10
            if per < 8:
                reasons.append(f"PER {per:.1f}배")

        # --- 모멘텀 (10): 52주 신고가 근접 ---
        mom_pts = 0.0
        h52, price = s.get("h52"), s.get("price")
        if h52 and price and h52 > 0:
            near = price / h52
            s["near_52w_pct"] = round(near * 100, 1)
            for th, pts in CONFIG["mom_tiers"]:
                if near >= th:
                    mom_pts = pts
                    break
            if near >= 0.95 and fs >= 3:
                reasons.append(f"52주 신고가 근접({near*100:.0f}%) + 외인 매집")
            elif near >= 0.97:
                reasons.append(f"52주 신고가 근접 ({near*100:.0f}%)")
        l52 = s.get("l52")
        if l52 and price and l52 > 0:            # V7.0: 52주 최저 대비 몇 % 위인지 (표시·기록용, 점수 미반영)
            s["above_low52_pct"] = round((price / l52 - 1) * 100, 1)

        # --- 공시 (20) ---
        for d in disc_by_company.get(s["name"], []):
            disc_pts += max(-20, min(20, d["score"]))
            arrow = {"positive": "+", "negative": "-", "watch": "·"}[d["sentiment"]]
            reasons.append(f"공시: {d['tag']} ({arrow})")
            s.setdefault("disclosures", []).append(
                {"tag": d["tag"], "sentiment": d["sentiment"], "title": d["title"]})
        disc_pts = max(-20.0, min(20.0, disc_pts))

        s["flow_score"] = round(flow_pts, 1)
        s["value_score"] = round(val_pts, 1)
        s["mom_score"] = round(mom_pts, 1)
        s["disc_score"] = round(disc_pts, 1)
        s["score"] = round(max(0.0, flow_pts + val_pts + mom_pts + disc_pts), 1)
        s["reasons"] = reasons
    return stocks


def turnover_100m(s):
    """당일 거래대금 (억원). 가격x거래량 / 1e8."""
    p, v = s.get("price"), s.get("volume")
    if not p or not v:
        return None
    return round(p * v / 1e8, 1)


def pick_ideas(stocks, n=None, min_mktcap_100m=None):
    """종합점수 상위 n개 (시총·거래대금 필터, 마이너스 공시 종목 제외)."""
    n = n or CONFIG["idea_count"]
    min_mktcap_100m = min_mktcap_100m or CONFIG["idea_min_mktcap"]
    min_to = CONFIG.get("min_turnover_100m", 0)
    cands = [s for s in stocks
             if (s.get("mktcap_100m") or 0) >= min_mktcap_100m
             and (turnover_100m(s) is None or turnover_100m(s) >= min_to)
             and s.get("disc_score", 0) >= 0
             and s.get("score", 0) > 0]
    cands.sort(key=lambda s: -s["score"])
    return cands[:n]


# ---------------------------------------------------------------------------
# 샘플 데이터 (오프라인 테스트/최초 미리보기용)
# ---------------------------------------------------------------------------

SAMPLE_STOCKS = [
    # (코드, 종목명, 시장, 가격, 등락률, 시총(억), PBR, PER, 배당, 외인연속, 기관연속, 외인5일억, 기관5일억)
    ("005930", "삼성전자", "KOSPI", 87400, 1.63, 5218000, 1.45, 13.2, 1.7, 6, 2, 4820, 310),
    ("000660", "SK하이닉스", "KOSPI", 292500, 2.81, 2129000, 2.31, 9.8, 0.5, 8, 4, 6120, 1840),
    ("005380", "현대차", "KOSPI", 264000, -0.38, 552000, 0.71, 5.4, 4.4, 4, 5, 890, 1120),
    ("000270", "기아", "KOSPI", 118500, 0.42, 471000, 0.78, 4.6, 5.5, 3, 4, 620, 480),
    ("105560", "KB금융", "KOSPI", 118200, 1.11, 462000, 0.62, 7.8, 4.1, 7, 3, 1340, 220),
    ("055550", "신한지주", "KOSPI", 66800, 0.75, 335000, 0.55, 6.9, 4.5, 5, 1, 760, 90),
    ("035420", "NAVER", "KOSPI", 231500, -1.07, 371000, 1.32, 21.4, 0.6, 0, 2, -410, 350),
    ("051910", "LG화학", "KOSPI", 342500, 3.16, 241000, 0.98, 28.1, 1.0, 2, 6, 380, 940),
    ("005490", "POSCO홀딩스", "KOSPI", 298000, 1.19, 252000, 0.51, 11.2, 3.4, 3, 0, 450, -120),
    ("015760", "한국전력", "KOSPI", 24950, 0.81, 160000, 0.42, 4.1, 0.0, 9, 2, 980, 150),
    ("034020", "두산에너빌리티", "KOSPI", 44800, 4.19, 287000, 3.10, 45.2, 0.0, 5, 5, 2210, 1650),
    ("012450", "한화에어로스페이스", "KOSPI", 912000, 2.53, 415000, 4.85, 22.7, 0.3, 4, 3, 1870, 890),
    ("086790", "하나금융지주", "KOSPI", 89100, 0.34, 251000, 0.58, 6.2, 4.8, 6, 4, 890, 410),
    ("096770", "SK이노베이션", "KOSPI", 128700, -0.62, 123000, 0.61, 0.0, 1.2, 1, 0, 120, -80),
    ("003550", "LG", "KOSPI", 82300, 0.24, 129000, 0.51, 6.8, 3.8, 2, 1, 180, 60),
    ("017670", "SK텔레콤", "KOSPI", 57200, 0.53, 122000, 0.95, 9.1, 6.2, 3, 2, 340, 120),
    ("030200", "KT", "KOSPI", 51900, 1.17, 129000, 0.68, 8.4, 4.3, 8, 5, 720, 380),
    ("035720", "카카오", "KOSPI", 48350, -0.92, 215000, 1.61, 38.5, 0.1, 0, 0, -230, -150),
    ("032830", "삼성생명", "KOSPI", 108500, 0.46, 217000, 0.41, 8.9, 4.2, 4, 2, 410, 130),
    ("009540", "HD한국조선해양", "KOSPI", 268500, 1.89, 190000, 1.72, 14.3, 0.7, 5, 3, 980, 520),
    ("247540", "에코프로비엠", "KOSDAQ", 108200, -1.55, 105800, 4.20, 0.0, 0.0, 0, 1, -310, 90),
    ("086520", "에코프로", "KOSDAQ", 62100, -0.80, 82700, 3.85, 19.8, 0.0, 1, 0, 110, -60),
    ("028300", "HLB", "KOSDAQ", 71400, 2.14, 93400, 8.91, 0.0, 0.0, 2, 1, 260, 70),
    ("196170", "알테오젠", "KOSDAQ", 342000, 1.03, 182000, 22.40, 88.0, 0.0, 3, 2, 520, 240),
    ("035760", "CJ ENM", "KOSDAQ", 71200, 0.71, 15600, 0.48, 0.0, 0.8, 4, 3, 90, 60),
]

SAMPLE_DISCLOSURES = [
    ("18:12", "KB금융", "주요사항보고서(자기주식취득결정)", "KOSPI", "자사주 매입", "positive", 10),
    ("17:48", "현대차", "주요사항보고서(자기주식소각결정)", "KOSPI", "자사주 소각", "positive", 15),
    ("17:05", "두산에너빌리티", "단일판매ㆍ공급계약체결", "KOSPI", "공급계약", "positive", 8),
    ("16:44", "샘플바이오", "유상증자결정", "KOSDAQ", "유상증자", "negative", -10),
    ("16:20", "CJ ENM", "임원ㆍ주요주주특정증권등소유상황보고서", "KOSDAQ", "내부자 지분변동", "watch", 0),
    ("15:58", "한국전력", "현금ㆍ현물배당결정", "KOSPI", "배당결정", "positive", 5),
]


def build_sample():
    random.seed(20260710)
    stocks = []
    for (code, name, mkt, price, chg, mv, pbr, per, dvr, fst, ist, f5, i5) in SAMPLE_STOCKS:
        stocks.append({
            "code": code, "name": name, "market": mkt, "price": price,
            "change_pct": chg, "mktcap_100m": mv, "volume": None,
            "pbr": pbr or None, "per": per or None, "dvr": dvr,
            "f_streak": fst, "i_streak": ist,
            "f_5d_amt_100m": f5, "i_5d_amt_100m": i5,
            "f_20d_amt_100m": round(f5 * random.uniform(1.5, 3.2), 0),
            "i_20d_amt_100m": round(i5 * random.uniform(1.2, 2.8), 0),
        })
    disclosures = [
        {"time": t, "company": c, "title": ti, "market": mk,
         "tag": tag, "sentiment": senti, "score": sc,
         "url": "https://dart.fss.or.kr/"}
        for (t, c, ti, mk, tag, senti, sc) in SAMPLE_DISCLOSURES
    ]
    _sects = ["IT", "금융", "산업재", "경기소비재", "건강관리", "소재",
              "커뮤니케이션", "유틸리티", "에너지", "필수소비재"]
    for i, s in enumerate(stocks):         # 미리보기용 업종
        s["sector"] = _sects[i % len(_sects)]
    for s in stocks:                       # 미리보기용 52주 최고가·최저가
        s["h52"] = round(s["price"] / random.choice((0.72, 0.85, 0.93, 0.96, 0.99)))
        s["l52"] = round(s["price"] / random.choice((1.15, 1.4, 1.8, 2.3)))
    _earn = [("growth", 12.4, 31.0, 4.1, 9.8), ("turn_loss", -8.2, None, -15.0, None),
             ("turn_profit", 6.0, None, 3.3, None), ("loss", -3.1, None, -1.2, None),
             (None, 2.0, -4.5, 0.8, -12.0)]
    for i, s in enumerate(stocks):         # 미리보기용 분기 실적 태그 (V7.0)
        tag, sy, oy, sq, oq = _earn[i % len(_earn)]
        s["earn"] = {"q": "2026.06", "tag": tag, "sales": 12345.0,
                     "op": -120.0 if tag in ("loss", "turn_loss") else 987.0,
                     "sales_yoy": sy, "op_yoy": oy, "sales_qoq": sq, "op_qoq": oq}
    stocks = score_stocks(stocks, disclosures)
    for i, s in enumerate(stocks):         # 미리보기용 심리 시그널
        s["trend_ratio"] = round(random.uniform(0.5, 5.0), 1)
        s["news_24h"] = random.randint(0, 25)
    for s in stocks:                       # 미리보기용 전일 대비 변화량
        s["flow_delta"] = round(random.uniform(-6, 12), 1)
    ideas = pick_ideas(stocks, 5)
    for i, s in enumerate(ideas):          # 미리보기용 연속 선정일수
        s["idea_days"] = (1, 3, 1, 2, 5)[i % 5]
    # 미리보기용 성과 트래킹
    perf_records = []
    for i, day in enumerate(("2026-07-09", "2026-07-08", "2026-07-07",
                             "2026-07-06", "2026-07-03")):
        rets = [round(random.uniform(-2.5, 5.5), 2) for _ in range(5)]
        perf_records.append({
            "date": day, "avg_ret_pct": round(sum(rets) / 5, 2),
            "kospi_ret_pct": round(random.uniform(-1.0, 2.5), 2),
            "ideas": [{"code": s["code"], "name": s["name"], "entry": s["price"],
                       "ret_pct": rets[j]} for j, s in enumerate(ideas)]})
    wins = sum(1 for r in perf_records if r["avg_ret_pct"] > 0)
    beat = sum(1 for r in perf_records if r["avg_ret_pct"] > r["kospi_ret_pct"])
    performance = {"days": len(perf_records), "records": perf_records,
                   "summary": {"avg_ret_pct": round(sum(r["avg_ret_pct"] for r in perf_records) / len(perf_records), 2),
                               "win_rate_pct": round(wins / len(perf_records) * 100),
                               "beat_kospi_pct": round(beat / len(perf_records) * 100)}}
    for s in stocks:                       # 미리보기용 21일 종가 + 거래량 (완만한 상승 랜덤워크)
        base = s["price"] / random.uniform(1.02, 1.15)
        closes, v = [], base
        for _ in range(21):
            v *= random.uniform(0.985, 1.02)
            closes.append(round(v))
        closes[-1] = s["price"]
        s["closes"] = closes
        s["volume"] = round(random.uniform(40, 600) * 1e8 / s["price"])  # 거래대금 40~600억
    # 미리보기용 누적 수익률 곡선
    curve, port, kospi = [], 100.0, 100.0
    for i in range(10):
        port *= random.uniform(0.995, 1.025)
        kospi *= random.uniform(0.995, 1.015)
        curve.append({"d": f"2026-06-{20+i:02d}", "port": round(port, 2),
                      "kospi": round(kospi, 2)})
    silence = [{"code": s["code"], "name": s["name"], "market": s["market"],
                "price": s["price"], "change_pct": round(random.uniform(-1.2, 1.2), 2),
                "mktcap_100m": s["mktcap_100m"], "pbr": s.get("pbr"), "per": s.get("per"),
                "dvr": s.get("dvr"), "vol_ratio": round(random.uniform(0.15, 0.5), 2),
                "news_24h": random.randint(0, 2), "trend_ratio": round(random.uniform(0.2, 0.8), 2),
                "f_streak": s.get("f_streak"), "sector": s.get("sector"), "score": s.get("score")}
               for s in stocks[14:20]]
    news_compass = {
        "theme_counts": {"원전·SMR": 14, "반도체·HBM": 22, "조선": 6},
        "hot_themes": [{
            "name": "원전·SMR", "count": 14, "mult": 4.7,
            "heads": ["체코 이어 폴란드 원전 수주 근접…한국형 원전 경쟁력 부각",
                      "SMR 상용화 로드맵 발표…두산에너빌리티 수혜 전망"],
            "stocks": [
                {"name": "두산에너빌리티", "code": "034020", "change_pct": 4.19,
                 "f_streak": 5, "verdict": "주도주 · 추격은 신중"},
                {"name": "한전기술", "code": "052690", "change_pct": 0.8,
                 "f_streak": 4, "verdict": "🎯 발굴 후보 · 수급 유입 + 아직 미반응"}]}],
        "debuts": [{"code": "035760", "name": "CJ ENM", "news_24h": 5,
                    "news_pos": 3, "news_neg": 0, "price": 71200, "change_pct": 0.71,
                    "f_streak": 4,
                    "heads": ["CJ ENM, 글로벌 OTT와 대형 콘텐츠 공급 계약 체결"]}],
        "themes_total": 15}
    strategies = build_strategies(stocks)
    race_curves, race_vals = {}, {}
    for k in STRATEGY_PRESETS:
        v, pts = 100.0, []
        for i in range(10):
            v *= random.uniform(0.99, 1.028)
            pts.append({"d": f"2026-06-{20+i:02d}", "v": round(v, 2)})
        race_curves[k] = pts; race_vals[k] = v
    strategy_race = {"curves": race_curves,
                     "rank": sorted(({"name": k, "total_pct": round(race_vals[k]-100, 2)}
                                     for k in race_vals), key=lambda r: -r["total_pct"])}
    scan_review = {"date": "2026-07-10", "avg_ret_pct": 1.85, "items": [
        {"name": "두산에너빌리티", "scan_price": 43000, "ret_pct": 4.19},
        {"name": "한화에어로스페이스", "scan_price": 890000, "ret_pct": 2.47},
        {"name": "HD한국조선해양", "scan_price": 263500, "ret_pct": -1.12}]}
    # 미리보기용 지수 추이 (완만한 랜덤워크)
    trend, v = [], 3280.0
    for i in range(20):
        v = round(v * random.uniform(0.995, 1.012), 2)
        trend.append({"d": f"2026-06-{10+i:02d}", "v": v})
    trend.append({"d": "2026-07-10", "v": 3412.68})
    screens_sample = {"vacancy": [{"code": "010140", "name": "삼성중공업",
                                   "why": "기관 45억+외인 18억 · 20일선 돌파"}],
                      "pullback": [], "hotmoney": [],
                      "stealth": [{"code": "000810", "name": "삼성화재",
                                   "why": "외인 5일·기관 4일 연속 · 주가 5일 1.2% 변동뿐"}],
                      "gate52": []}
    mines_sample = [
        {"code": "900001", "name": "샘플바이오", "score": 47,
         "price": 3120, "change_pct": -2.1,
         "reasons": ["유상증자 2회", "CB 발행", "52주 고점 대비 -55%",
                     "이익 지표 부재 + 무배당"]},
        {"code": "900002", "name": "샘플테크", "score": 30,
         "price": 8900, "change_pct": -0.8,
         "reasons": ["전환가 조정 2회", "외인·기관 동반 이탈 (5일 -42억)",
                     "일 거래대금 7억 (저유동성)"]}]
    swing_sample = build_swing(stocks, screens_sample, mines_sample, "2026-07-10")
    swing_review_sample = {"date": "2026-07-03", "hold_days": 5, "avg_ret_pct": 3.4,
                           "hit_rate": 67, "items": [
                               {"name": "두산에너빌리티", "entry": 43000, "ret_pct": 8.2},
                               {"name": "한화에어로스페이스", "entry": 890000, "ret_pct": 4.1},
                               {"name": "HD한국조선해양", "entry": 263500, "ret_pct": -2.1}]}
    chart_pack_sample = {}
    for s in stocks[:3]:               # 미리보기용 차트 카드 120일 이력
        base = s["price"] / random.uniform(1.10, 1.35)
        cs, v = [], base
        for _ in range(120):
            v *= random.uniform(0.985, 1.022)
            cs.append(round(v))
        cs[-1] = s["price"]
        item = {"name": s["name"], "closes": cs,
                "vols": [random.randint(80000, 900000) for _ in range(120)]}
        ich = ichimoku_state(cs)
        if ich:
            item["ichimoku"] = ich
        chart_pack_sample[s["code"]] = item
    now = datetime.now(KST)
    return assemble(stocks, disclosures, ideas,
                    {"KOSPI": {"value": 3412.68, "change_pct": 0.87},
                     "KOSDAQ": {"value": 812.45, "change_pct": -0.21}},
                    now, sample=True, errors=[], performance=performance,
                    chart_pack=chart_pack_sample,
                    kospi_trend=trend, sentiment_enabled=True, perf_curve=curve,
                    scan_review=scan_review, strategies=strategies,
                    strategy_race=strategy_race, silence=silence,
                    news_compass=news_compass,
                    swing=swing_sample, swing_review=swing_review_sample,
                    insider_watch=[{"company": "CJ ENM", "count": 3},
                                   {"company": "한미반도체", "count": 2}],
                    graduates=[{"code": "005490", "name": "POSCO홀딩스",
                                "exit_date": "2026-07-06", "ret_pct": 6.8},
                               {"code": "035720", "name": "카카오",
                                "exit_date": "2026-07-08", "ret_pct": -4.2}],
                    screens=screens_sample,
                    screen_stats={"vacancy": {"days": 9, "hits": 16,
                                              "win1": 10, "n1": 15},
                                  "gate52": {"days": 13, "hits": 24,
                                             "win1": 9, "n1": 23}},
                    chase_stats={"n": 26, "win": 11, "avg_pct": -0.82},
                    swing_stats={"n": 48, "win": 26, "avg_pct": 0.94, "days": 6},
                    kill_watch=[{"code": "005380", "name": "현대차", "picked": "2026-07-03",
                                 "days": 5, "ret_pct": 0.4, "vol_ratio": 0.31,
                                 "flags": ["time", "volume"]}],
                    phase_track={"watch": [{"code": "012450", "name": "한화에어로스페이스",
                                            "bdays": 3, "adj": 1, "price": 912000,
                                            "change_pct": -1.2}],
                                 "pullback": {"n": 6, "win": 3, "avg_pct": 0.8},
                                 "chase": {"n": 17, "win": 15, "avg_pct": -0.89}},
                    wave_pullback={"watch": [{"code": "247540", "name": "가상소재",
                                              "adj": 1, "ratio": 0.24, "band": "tight",
                                              "surge_chg": 11.2, "change_pct": -2.4,
                                              "price": 41300}],
                                   "stats": {"tight": {"n": 19, "win": 11, "avg_pct": 1.94},
                                             "mid": {"n": 83, "win": 39, "avg_pct": -0.47},
                                             "loose": {"n": 290, "win": 133, "avg_pct": -1.18}}},
                    dump_stats={"n": 12, "win": 7, "avg_pct": 1.1},
                    rebound={"since": "2026-10-27", "date": "2026-07-10",
                             "regime": {"key": "decline", "m5": -6.2},
                             "today": [{"variant": "A", "code": "005930", "name": "삼성전자", "dd": -21.4,
                                       "chg": 3.4, "price": 71200, "resignal": False}],
                             "today_n": {"A": 1, "B": 0},
                             "stats": {"A": {"backfill": {"signal_days": 27, "decline_days": 15, "n": 123,
                                                          "all": {"d1": {"days": 26, "n": 121, "avg": 0.64, "ex": 0.19,
                                                                         "win": 9, "open_days": 13, "avg_open": -0.74}},
                                                          "decline": {"d1": {"days": 7, "n": 40, "avg": -4.27, "ex": -2.49,
                                                                             "win": 1, "open_days": 3, "avg_open": -5.0}}}},
                                       "B": {}},
                             "judge": {"A": {"signal_days": 0, "decline_days": 0, "ready": False, "pass": None,
                                             "checks": {}},
                                       "B": {"signal_days": 0, "decline_days": 0, "ready": False, "pass": None,
                                             "checks": {}}},
                             "defs": {"A": {"dd": 20.0, "up": 3.0, "foreign": False},
                                      "B": {"dd": 15.0, "up": 2.0, "foreign": True}}},
                    reports=[{"code": "005930", "name": "삼성전자", "broker": "미리내증권",
                              "title": "HBM 사이클의 두 번째 파도", "date": "26.07.10",
                              "nid": "sample"},
                             {"code": "012450", "name": "한화에어로스페이스",
                              "broker": "가온투자증권", "title": "수주 잔고가 말해주는 것",
                              "date": "26.07.10", "nid": "sample2"}],
                    insider_trades=[
                        {"code": "035760", "name": "CJ ENM", "price": 71200,
                         "change_pct": 0.71, "mktcap_100m": 15600,
                         "buys": 3, "sells": 0, "net_shares": 15000,
                         "net_amt_100m": 10.7,
                         "people": ["김대표(대표이사) +10,000주", "이사내(사내이사) +3,000주",
                                    "박전무(전무) +2,000주"]},
                        {"code": "051910", "name": "LG화학", "price": 82300,
                         "change_pct": 3.16, "mktcap_100m": 58000,
                         "buys": 0, "sells": 2, "net_shares": -8000,
                         "net_amt_100m": -6.6,
                         "people": ["최부사장(부사장) -5,000주", "정상무(상무) -3,000주"]}],
                    mines=mines_sample)


# ---------------------------------------------------------------------------
# 조립 & 메인
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 내부자 매매 트래커 (K1 풀버전) - OpenDART elestock API
# ---------------------------------------------------------------------------

def fetch_corp_codes(api_key, universe_codes):
    """OpenDART 고유번호 zip 다운로드 → {종목코드: corp_code} (유니버스만)."""
    import io
    import zipfile
    import xml.etree.ElementTree as ET
    r = requests.get("https://opendart.fss.or.kr/api/corpCode.xml",
                     params={"crtfc_key": api_key}, timeout=30)
    r.raise_for_status()
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    xml_data = zf.read(zf.namelist()[0])
    want = set(universe_codes)
    out = {}
    for el in ET.fromstring(xml_data).iter("list"):
        sc = (el.findtext("stock_code") or "").strip()
        if sc in want:
            out[sc] = (el.findtext("corp_code") or "").strip()
    return out


def fetch_elestock(api_key, corp_code):
    r = requests.get("https://opendart.fss.or.kr/api/elestock.json",
                     params={"crtfc_key": api_key, "corp_code": corp_code},
                     timeout=15)
    r.raise_for_status()
    return r.json()


def parse_elestock(js, days=14, today=None):
    """elestock 응답 → 최근 N일 보고 [{date, reporter, position, delta}]."""
    if not js or js.get("status") not in ("000", None):
        return []
    try:
        base = datetime.strptime(today, "%Y-%m-%d") if today else datetime.now(KST).replace(tzinfo=None)
    except Exception:
        base = datetime.now(KST).replace(tzinfo=None)
    out = []
    for row in js.get("list") or []:
        dt = (row.get("rcept_dt") or "").replace(".", "-").strip()
        try:
            d = datetime.strptime(dt, "%Y-%m-%d")
        except Exception:
            continue
        if (base - d).days > days:
            continue
        delta = to_num(str(row.get("sp_stock_lmp_irds_cnt", "")).replace(",", ""))
        if delta is None or delta == 0:
            continue
        pos = (row.get("isu_exctv_ofcps") or "").strip() or               (row.get("isu_main_shrholdr") or "").strip() or "주요주주"
        out.append({"date": dt, "reporter": (row.get("repror") or "").strip(),
                    "position": pos, "delta": delta})
    return out


def aggregate_insider(reports, price):
    """보고 목록 → 집계 {buys, sells, net_shares, net_amt_100m, people}."""
    if not reports:
        return None
    buys = [r for r in reports if r["delta"] > 0]
    sells = [r for r in reports if r["delta"] < 0]
    net = sum(r["delta"] for r in reports)
    people = []
    for r in sorted(reports, key=lambda x: -abs(x["delta"]))[:3]:
        sign = "+" if r["delta"] > 0 else ""
        people.append(f"{r['reporter']}({r['position']}) {sign}{r['delta']:,.0f}주")
    return {"buys": len(buys), "sells": len(sells),
            "net_shares": net,
            "net_amt_100m": round(net * (price or 0) / 1e8, 1),
            "people": people}


def build_insider_trades(stocks, api_key, disclosures, today=None,
                         fetch_codes=None, fetch_stock=None):
    """내부자 보고가 뜬 회사만 상세 조회 → 방향·금액 집계 (K1 풀버전).
    키가 없거나 실패하면 [] (경량판 insider_watch가 대신 표시됨)."""
    if not api_key:
        return []
    fetch_codes = fetch_codes or fetch_corp_codes
    fetch_stock = fetch_stock or fetch_elestock
    tags = {"내부자 지분변동", "5%룰 보고"}
    names = {d.get("company") for d in disclosures or [] if d.get("tag") in tags}
    targets = [s for s in stocks if s.get("name") in names][:40]
    if not targets:
        return []
    try:
        cmap = fetch_codes(api_key, [s["code"] for s in targets])
    except Exception as e:
        print(f"  내부자: corp_code 매핑 실패 ({mask_secrets(e)}) - 경량판만 표시")
        return []
    out = []
    for s in targets:
        cc = cmap.get(s["code"])
        if not cc:
            continue
        try:
            reports = parse_elestock(fetch_stock(api_key, cc), today=today)
            agg = aggregate_insider(reports, s.get("price"))
            if agg and (agg["buys"] or agg["sells"]):
                out.append({"code": s["code"], "name": s["name"],
                            "price": s.get("price"), "change_pct": s.get("change_pct"),
                            "mktcap_100m": s.get("mktcap_100m"), **agg})
        except Exception as e:
            print(f"  내부자 {s['name']}: {mask_secrets(e)}")
        time.sleep(REQUEST_DELAY)
    out.sort(key=lambda x: -abs(x["net_amt_100m"]))
    return out[:15]


# ---------------------------------------------------------------------------
# 지뢰탐지기 (E) - 위험 신호 누적 점수 → 피해야 할 종목
# ---------------------------------------------------------------------------

CONFIG_MINES = {
    "window_days": 30,   # 며칠치 공시 이력을 누적할지
    "min_score": 20,     # 이 점수 이상만 지뢰 목록에 표시
    "top_n": 12,
}

RISK_WEIGHTS = {   # 공시 태그 → 위험 점수 (반복되면 합산)
    "유상증자": 15, "CB 발행": 12, "BW 발행": 12, "감자": 15,
    "관리종목": 22, "상폐 위험": 30, "자사주 처분": 7,
    "소송 제기": 12, "횡령·배임": 30, "영업정지": 22, "전환가 조정": 8,
}


def collect_risk_events(hist_dir, today_disclosures, window_days=30):
    """최근 N일 공시 이력(히스토리+오늘)에서 위험 태그 이벤트 누적 {회사: [(태그, 날짜)]}."""
    events = {}
    def add(discs, day):
        for x in discs or []:
            tag = x.get("tag")
            if tag in RISK_WEIGHTS and x.get("company"):
                events.setdefault(x["company"], []).append((tag, day))
    try:
        files = sorted(Path(hist_dir).glob("*.json"))[-window_days:]
    except Exception:
        files = []
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        add(d.get("disclosures"), f.stem)
    add(today_disclosures, "today")
    # 같은 날 같은 태그 중복 제거
    return {c: sorted(set(evs)) for c, evs in events.items()}


def build_mines(stocks, hist_dir, disclosures, insider_trades=None, cfg=None):
    """위험 신호 누적 점수화 → 지뢰 목록 [{code,name,score,reasons}]."""
    cfg = cfg or CONFIG_MINES
    by_name = {s["name"]: s for s in stocks if s.get("name")}
    events = collect_risk_events(hist_dir, disclosures, cfg["window_days"])
    ins_sell = {x["name"]: x for x in (insider_trades or []) if x.get("net_amt_100m", 0) < -1}
    out = []
    for s in stocks:
        name = s.get("name")
        score, reasons = 0, []
        # ① 공시 위험 누적
        evs = events.get(name) or []
        tag_cnt = {}
        for tag, _ in evs:
            tag_cnt[tag] = tag_cnt.get(tag, 0) + 1
        for tag, n in sorted(tag_cnt.items(), key=lambda x: -RISK_WEIGHTS[x[0]]):
            score += RISK_WEIGHTS[tag] * n
            reasons.append(f"{tag} {n}회" if n > 1 else tag)
        has_disc_risk = bool(evs)
        # ② 수급 동반 이탈
        f5, i5 = s.get("f_5d_amt_100m") or 0, s.get("i_5d_amt_100m") or 0
        if f5 < 0 and i5 < 0 and (f5 + i5) <= -30:
            score += 10
            reasons.append(f"외인·기관 동반 이탈 (5일 {f5+i5:.0f}억)")
        # ③ 추세 붕괴
        near = s.get("near_52w_pct")
        if near is not None and near < 60:
            score += 10
            reasons.append(f"52주 고점 대비 -{100-near:.0f}%")
        # ④ 적자 추정 + 무배당
        if s.get("per") is None and not (s.get("dvr") or 0):
            score += 8
            reasons.append("이익 지표 부재 + 무배당")
        # ⑤ 내부자 매도 우세
        if name in ins_sell:
            score += 10
            reasons.append(f"내부자 매도 우세 ({ins_sell[name]['net_amt_100m']}억)")
        # ⑥ 저유동성
        to = (s.get("price") or 0) * (s.get("volume") or 0) / 1e8
        if s.get("volume") and to < 10:
            score += 5
            reasons.append(f"일 거래대금 {to:.0f}억 (저유동성)")
        # 공시 위험이 하나도 없으면 시장 신호만으로는 30점 이상일 때만
        if score >= cfg["min_score"] and (has_disc_risk or score >= 30):
            out.append({"code": s["code"], "name": name, "score": round(score),
                        "price": s.get("price"), "change_pct": s.get("change_pct"),
                        "reasons": reasons[:5]})
    out.sort(key=lambda x: -x["score"])
    return out[:cfg["top_n"]]


# 조건 검색 5종 임계값 (전부 여기서 튜닝)
CONFIG_SCREENS = {
    "vacancy":  {"min_mktcap": 3000, "min_price": 10000, "i_1d": 30, "f_1d": 10,
                 "min_turnover": 300, "vol_mult": 1.3},     # 빈집털이·숏커버링
    "pullback": {"min_mktcap": 5000, "big_turnover": 1500, "vol_ratio_max": 0.35,
                 "gap_lo": 0.98, "gap_hi": 1.02, "chg_abs_max": 2.0},  # 대장주 눌림목
    "hotmoney": {"min_mktcap": 1500, "min_turnover": 300, "turnover_mult": 5.0,
                 "chg_lo": 7.0, "chg_hi": 20.0},            # 종합 수급 포착 (20일 신고가)
    "stealth":  {"min_mktcap": 2000, "f_streak": 4, "i_streak": 3,
                 "px_drift_max": 2.0, "vol_mult_max": 1.3}, # 몰래 매집 (제안)
    "gate52":   {"near_lo": 97.0, "near_hi": 99.9, "min_f5": 0},  # 신고가 문앞 (제안)
    "turnflow": {"min_mktcap": 1000, "min_turnover": 30, "sell5": -50,
                 "buy1": 30, "chg_min": -5.0},              # 수급 물꼬 (V5.9)
}

SCREEN_LABELS = {"vacancy": "🏦 빈집털이", "pullback": "🎯 대장주 눌림목",
                 "hotmoney": "🔥 종합 수급", "stealth": "🤫 몰래 매집",
                 "gate52": "🚪 신고가 문앞", "turnflow": "🚰 수급 물꼬"}

# ---------------------------------------------------------------------------
# 벤치 제도 (V6.8, 소유자 결정 2026-09-14): 개시 이후 누적 성적이 나쁜 신호는 화면·브리핑에서
# 숨기되 채점은 계속한다. 최근 성적이 살아나거나 연속으로 좋으면 자동 부활, 다시 나빠지면 자동 복귀.
# 판정은 매일 저녁 수집이 하고 data.json에 benched/revived 플래그로 실린다 (키 추가만, 규칙 1 무해).
# 화면(index·swing)·저녁 요약(notify)·종가 스캔(closing_scan)은 플래그만 읽는다 = 기준은 여기 한 곳.
# 벤치 목록을 바꿀 때는 index.html BENCHED_DEFAULT · notify.py BENCHED_DEFAULT(구 데이터 폴백)도 함께.
# ---------------------------------------------------------------------------
CONFIG_BENCH = {
    "screens": ("gate52", "hotmoney"),       # 검색식 벤치: 신고가 문앞(1차 복기) · 종합 수급(2차 복기)
    "signals": ("dump", "phase_pullback"),   # 그 밖의 벤치: 🩸 마감 투매 눌림 · 🪜 조정 대기 매수
    # 연속 조건: 최근 10거래일 창과 그 앞 10거래일 창이 둘 다 표본 5건↑ · 승률 55%↑ · 다음날 평균 +
    "win_days": 10, "win_min_n": 5, "win_min_rate": 0.55,
    # 살아남 조건: 최근 20거래일 누적 표본 10건↑ · 승률 60%↑ · 다음날 평균 +1% 초과
    "alive_min_n": 10, "alive_min_rate": 0.60, "alive_min_avg": 1.0,
    # 창이 없는 신호(투매·조정대기는 누적만 있음): 누적 표본 10건↑ · 승률 50%↑ · 평균 +
    "cum_min_n": 10, "cum_min_rate": 0.50, "cum_min_avg": 0.0,
    # 5선 벤치 (2026-09-21 소유자 승인, REVIEW-SCORE-260921.md): 최근 20거래일 동안 5선의
    # 다음날 수익이 전 종목 평균을 이긴 날이 절반 미만이거나 평균 초과수익이 0 이하면
    # 화면·브리핑에서 "관찰 목록"으로 낮춰 표시. 표본 15일 미만이면 판정 안 함. 회복하면 자동 복귀.
    "ideas_days": 20, "ideas_min_n": 15, "ideas_min_rate": 0.50, "ideas_min_avg": 0.0,
}


def _good(n, win, avg, min_n, min_rate, min_avg):
    """성적 한 묶음이 기준을 넘는지 (표본 · 승률 · 평균 셋 다)."""
    try:
        return bool(n and n >= min_n and win / n >= min_rate
                    and avg is not None and avg > min_avg)
    except (TypeError, ZeroDivisionError):
        return False


def screen_revival(st, cfg=None):
    """검색식 하나의 성적 dict(build_screen_stats 산출)로 부활 여부 판정. 순수 함수.
    연속(최근 10일 창 w1 · 그 앞 10일 창 w2 둘 다 좋음) 또는 살아남(최근 20일 누적) 중 하나면 True."""
    cfg = cfg or CONFIG_BENCH
    st = st or {}
    w1, w2 = st.get("w1") or {}, st.get("w2") or {}
    both = all(_good(w.get("n1", 0), w.get("win1", 0), w.get("avg1"),
                     cfg["win_min_n"], cfg["win_min_rate"], 0.0) for w in (w1, w2))
    alive = _good(st.get("n1", 0), st.get("win1", 0), st.get("avg1"),
                  cfg["alive_min_n"], cfg["alive_min_rate"], cfg["alive_min_avg"])
    return both or alive


def bench_flags(stat, benched, cfg=None):
    """누적형 성적 dict({"n","win","avg_pct"})에 benched/revived 플래그를 덧붙여 돌려준다 (키 추가만).
    벤치가 아니면 revived도 False (부활 개념이 없다). 빈 dict도 플래그만 붙어 나간다."""
    cfg = cfg or CONFIG_BENCH
    out = dict(stat or {})
    out["benched"] = bool(benched)
    out["revived"] = bool(benched) and _good(out.get("n", 0), out.get("win", 0), out.get("avg_pct"),
                                             cfg["cum_min_n"], cfg["cum_min_rate"], cfg["cum_min_avg"])
    return out


def build_ideas_bench(hist_dir, cfg=None, today=None):
    """5선 벤치 판정 → {"n","win","avg_pct","days","benched"} (data.json `ideas_bench`, 키 추가만).
    날짜마다 한 번씩만 센다: 그날 5선의 다음 거래일 수익 평균 - 그날 전 종목 평균(%p).
    today = {"market_date", "all_stocks"}: 오늘 시세. 주면 어제 5선의 오늘 결과까지 센다
    (build_strategy_race와 같은 방식). 오늘 5선은 아직 다음날이 없으므로 재료가 아니다.
    "다음 거래일"은 history의 다음 파일이다. 수집이 빈 날이 끼면 그 구간은 여러 날치지만
    5선과 시장 평균을 같은 구간으로 재므로 비교는 성립한다."""
    cfg = cfg or CONFIG_BENCH
    days = []
    md = (today or {}).get("market_date")
    try:
        files = [f for f in sorted(Path(hist_dir).glob("*.json")) if not md or f.stem < md]
        for f in files[-(cfg["ideas_days"] + (0 if md else 1)):]:
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            px = {s["code"]: s["price"] for s in d.get("all_stocks") or []
                  if s.get("code") and s.get("price")}
            days.append((px, [s for s in uniq_by_code(d.get("ideas"))
                              if s.get("code") and s.get("price")]))
    except Exception:
        pass
    if md:
        days.append(({s["code"]: s["price"] for s in today.get("all_stocks") or []
                      if s.get("code") and s.get("price")}, []))
    ex = []
    for (px, ideas), (nxt, _) in zip(days, days[1:]):
        uni = [nxt[c] / p - 1 for c, p in px.items() if c in nxt]
        mine = [nxt[s["code"]] / s["price"] - 1 for s in ideas if s["code"] in nxt]
        if len(uni) >= 50 and mine:
            ex.append((sum(mine) / len(mine) - sum(uni) / len(uni)) * 100)
    n, win = len(ex), sum(1 for x in ex if x > 0)
    avg = round(sum(ex) / n, 2) if n else None
    benched = n >= cfg["ideas_min_n"] and not _good(
        n, win, avg, cfg["ideas_min_n"], cfg["ideas_min_rate"], cfg["ideas_min_avg"])
    return {"n": n, "win": win, "avg_pct": avg, "days": cfg["ideas_days"], "benched": benched}

# 검색식 공통 ETF 제외 (V5.4): 검색식은 개별 종목 발굴이 목적인데 지수 상품이 섞이면
# 잡음이 된다 (2026-08-06 신고가 문앞에 채권 ETF가 실제로 잡힌 사례).
# 이름 앞머리(운용사 브랜드) 기준으로 거른다. 새 브랜드가 생기면 여기에 추가.
ETF_NAME_PREFIXES = ("KODEX", "TIGER", "RISE", "PLUS", "ACE", "SOL", "KIWOOM",
                     "HANARO", "ARIRANG", "KOSEF", "KoAct", "TIMEFOLIO", "WON",
                     "BNK", "FOCUS", "KCGI", "히어로즈", "마이다스", "에셋플러스")


def is_index_product(name):
    """ETF 등 지수 상품 이름 판별. 개별 종목 발굴 도구에서 사용:
    검색식(build_screens)·뉴스 데뷔(detect_debuts). 종가 스캔(closing_scan.py)과
    수급 스캐너 표(index.html)는 같은 접두사 목록을 복제해 쓴다.
    자금 흐름 막대(외인 순매수)는 ETF 유지 (2026-08-21 소유자 절충안 확정).
    판별은 '접두사 + 공백'이다: ETF 상품명은 "KODEX 200"처럼 브랜드 뒤에 공백이 오고,
    BNK금융지주 같은 일반 종목은 공백이 없다 (2026-08-21 오탐 실사례로 정밀화,
    유니버스 500종목 전수 검증: 공백 규칙이 ETF 74개와 일반주를 정확히 가른다).
    'ETN'이 든 이름(CD금리 ETN 등)도 지수 상품이다 (브랜드가 증권사명이라 접두사로 못 잡음)."""
    n = (name or "").strip()
    if "ETN" in n:
        return True
    return n.startswith(tuple(p + " " for p in ETF_NAME_PREFIXES))


def history_turnovers(hist_dir, days=5):
    """히스토리에서 종목별 최근 일별 거래대금(억) 목록 {code: [..]}."""
    acc = {}
    try:
        files = sorted(Path(hist_dir).glob("*.json"))[-days:]
    except Exception:
        return {}
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        for s in d.get("all_stocks") or []:
            if s.get("volume") and s.get("price"):
                acc.setdefault(s["code"], []).append(s["price"] * s["volume"] / 1e8)
    return acc


def build_screens(stocks, hist_dir, market_date, cfg=None):
    """조건 검색 5종. 반환: {screen: [{code,name,why}]} (각 최대 5종목).
    주의: 시가·고가 미수집이라 '도지 캔들'은 |등락률|로 근사, '윗꼬리 비율'은 미적용.
    신고가는 20일 기준 (60일은 히스토리 축적 후 확장 여지)."""
    cfg = cfg or CONFIG_SCREENS
    vols = history_turnovers(hist_dir)          # 일별 거래대금(억) 이력
    vb = volume_baselines(hist_dir, days=5)     # (평균 거래량, 평균 가격)
    out = {k: [] for k in cfg}

    def ma(closes, n):
        return sum(closes[-n:]) / n if closes and len(closes) >= n else None

    for s in stocks:
        code, px = s.get("code"), s.get("price")
        if not code or not px:
            continue
        if is_index_product(s.get("name")):
            continue                     # 검색식 5종 공통: ETF 제외 (V5.4)
        mkt = s.get("mktcap_100m") or 0
        chg = s.get("change_pct")
        vol = s.get("volume") or 0
        turnover = px * vol / 1e8
        closes = s.get("closes") or []
        avg_vol = vb.get(code, (None, None))[0]
        tos = vols.get(code) or []
        fresh = s.get("d1_date") == market_date   # 당일 수급 확정 여부

        # ① 빈집털이·숏커버링: 당일 기관+외인 동반 매수 + 20일선 거래량 동반 돌파
        c = cfg["vacancy"]
        ma20, ma20p = ma(closes, 20), ma(closes[:-1], 19) if len(closes) >= 20 else (None)
        if (mkt >= c["min_mktcap"] and px >= c["min_price"] and fresh
                and (s.get("i_1d_amt_100m") or 0) >= c["i_1d"]
                and (s.get("f_1d_amt_100m") or 0) >= c["f_1d"]
                and turnover >= c["min_turnover"]
                and ma20 and ma20p and closes[-1] > ma20 and closes[-2] <= ma20p
                and avg_vol and vol >= avg_vol * c["vol_mult"]):
            out["vacancy"].append({"code": code, "name": s["name"],
                "why": f"기관 {s['i_1d_amt_100m']:.0f}억+외인 {s['f_1d_amt_100m']:.0f}억 · 20일선 돌파"})

        # ② 대장주 눌림목: 주도주가 거래량 급감 + 이평선 지지 + 단봉
        c = cfg["pullback"]
        ma10 = ma(closes, 10)
        gap_ok = any(m and c["gap_lo"] <= px / m <= c["gap_hi"] for m in (ma10, ma(closes, 20)))
        if (mkt >= c["min_mktcap"] and tos and max(tos) >= c["big_turnover"]
                and avg_vol and vol <= avg_vol * c["vol_ratio_max"]
                and gap_ok and chg is not None and abs(chg) <= c["chg_abs_max"]):
            out["pullback"].append({"code": code, "name": s["name"],
                "why": f"거래량 평소의 {vol/avg_vol*100:.0f}% · 이평선 지지 (등락 {chg:+.1f}%)"})

        # ③ 종합 수급 포착: 거래대금 폭증 + 강한 상승 초입 + 20일 신고가
        c = cfg["hotmoney"]
        avg_to = sum(tos) / len(tos) if tos else None
        if (mkt >= c["min_mktcap"] and turnover >= c["min_turnover"]
                and avg_to and turnover >= avg_to * c["turnover_mult"]
                and chg is not None and c["chg_lo"] <= chg <= c["chg_hi"]
                and closes and closes[-1] >= max(closes[-20:])):   # 20일 신고가 (21일치라도 최근 20일)
            out["hotmoney"].append({"code": code, "name": s["name"],
                "why": f"+{chg:.1f}% · 대금 평소 {turnover/avg_to:.1f}배 · 20일 신고가"})

        # ④ 몰래 매집(제안): 주가·거래량 조용 + 외인·기관 연속 순매수
        c = cfg["stealth"]
        drift = abs(closes[-1] / closes[-6] - 1) * 100 if len(closes) >= 6 else None
        if (mkt >= c["min_mktcap"]
                and (s.get("f_streak") or 0) >= c["f_streak"]
                and (s.get("i_streak") or 0) >= c["i_streak"]
                and drift is not None and drift <= c["px_drift_max"]
                and avg_vol and vol <= avg_vol * c["vol_mult_max"]):
            out["stealth"].append({"code": code, "name": s["name"],
                "why": f"외인 {s['f_streak']}일·기관 {s['i_streak']}일 연속 · 주가 5일 {drift:.1f}% 변동뿐"})

        # ⑤ 신고가 문앞(제안): 52주 고점 직전 + 수급 양호
        c = cfg["gate52"]
        near = s.get("near_52w_pct")
        if (near is not None and c["near_lo"] <= near <= c["near_hi"]
                and (s.get("f_5d_amt_100m") or 0) > c["min_f5"]
                and (chg or 0) >= 0):
            out["gate52"].append({"code": code, "name": s["name"],
                "why": f"52주 고점의 {near:.1f}% · 외인 5일 +{s['f_5d_amt_100m']:.0f}억"})

        # ⑥ 수급 물꼬 (V5.9): 5일 내내 팔던 큰손이 오늘 처음 크게 사기 시작
        c = cfg["turnflow"]
        if "turnflow" in out and mkt >= c["min_mktcap"] and turnover >= c["min_turnover"] \
                and fresh and (chg is None or chg >= c["chg_min"]):
            f5, f1 = s.get("f_5d_amt_100m") or 0, s.get("f_1d_amt_100m") or 0
            i5, i1 = s.get("i_5d_amt_100m") or 0, s.get("i_1d_amt_100m") or 0
            who = None
            if f5 <= c["sell5"] and f1 >= c["buy1"]:
                who = ("외인", f5, f1)
            elif i5 <= c["sell5"] and i1 >= c["buy1"]:
                who = ("기관", i5, i1)
            if who:
                out["turnflow"].append({"code": code, "name": s["name"],
                    "why": f"{who[0]} 5일 {who[1]:.0f}억 팔다 오늘 +{who[2]:.0f}억 유턴"})

    for k in out:
        out[k] = out[k][:5]
    return out


def build_screen_stats(hist_dir, max_days=20):
    """검색식별 최근 성적 요약 (V5.4, 대시보드 ⚙ 설정 표시용).
    히스토리의 screens 기록과 다음 기록일 종가(all_stocks)로 다음날 승률을 센다.
    반환: {screen: {"days": 표시일수, "hits": 적중건수,
                    "win1": 다음날 상승 건수, "n1": 판정 가능 표본}}
    data.json에는 "screen_stats" 키로 추가만 된다 (절대 규칙 1 무해).
    부가 기능이므로 어떤 실패에도 빈 dict를 돌려주고 수집을 막지 않는다."""
    try:
        files = sorted(Path(hist_dir).glob("*.json"))[-(max_days + 1):]
    except Exception:
        return {}
    days = []
    for f in files:
        try:
            days.append(json.loads(f.read_text(encoding="utf-8")))
        except Exception:
            continue
    if len(days) < 2:
        return {}
    px = [{s.get("code"): s.get("price")
           for s in d.get("all_stocks") or [] if s.get("code")} for d in days]
    # V6.8 벤치 제도: 누적(n1·win1)에 avg1과 최근 10일 창(w1) · 그 앞 10일 창(w2)을 덧붙이고
    # 벤치 검색식엔 benched/revived 플래그를 단다 (키 추가만). 창 경계는 "다음날 종가가 있는 신호일" 기준.
    stats = {}
    n_sig = len(days) - 1                     # 판정 가능한 신호일 수 (마지막 날은 다음날이 없다)
    wd = CONFIG_BENCH["win_days"]
    fresh = lambda: {"n1": 0, "win1": 0, "_sum": 0.0}
    for i, d in enumerate(days):
        for key, items in (d.get("screens") or {}).items():
            st = stats.setdefault(key, {"days": 0, "hits": 0, "win1": 0, "n1": 0, "_sum": 0.0,
                                        "w1": fresh(), "w2": fresh()})
            if not items:
                continue
            st["days"] += 1
            st["hits"] += len(items)
            if i + 1 >= len(days):
                continue                 # 마지막 날은 다음날 종가가 아직 없다
            buckets = [st]
            if i >= n_sig - wd:
                buckets.append(st["w1"])
            elif i >= n_sig - 2 * wd:
                buckets.append(st["w2"])
            for it in items:
                p0, p1 = px[i].get(it.get("code")), px[i + 1].get(it.get("code"))
                if p0 and p1:
                    r = (p1 / p0 - 1) * 100
                    for b in buckets:
                        b["n1"] += 1
                        b["_sum"] += r
                        if p1 > p0:
                            b["win1"] += 1
    for key, st in stats.items():
        for b in (st, st["w1"], st["w2"]):
            b["avg1"] = round(b.pop("_sum") / b["n1"], 2) if b["n1"] else None
        st["benched"] = key in CONFIG_BENCH["screens"]
        st["revived"] = st["benched"] and screen_revival(st)
    return stats


def build_insider_watch(disclosures, min_count=None):
    """K1 경량판: 임원·주요주주/5%룰 보고가 짧은 기간에 몰린 회사 감지.
    보고의 매수/매도 방향까지는 구분하지 않으므로 '주목' 신호로만 사용한다.
    (방향 판별 포함 풀버전은 ROADMAP 마일스톤 M3)"""
    if min_count is None:
        min_count = CONFIG.get("insider_min_count", 2)
    tags = {"내부자 지분변동", "5%룰 보고"}
    cnt, codes = {}, {}
    for d in disclosures or []:
        if d.get("tag") in tags and d.get("company"):
            cnt[d["company"]] = cnt.get(d["company"], 0) + 1
            if d.get("code"):
                codes[d["company"]] = d["code"]
    out = [{"company": c, "count": n, **({"code": codes[c]} if c in codes else {})}
           for c, n in cnt.items() if n >= min_count]
    out.sort(key=lambda x: (-x["count"], x["company"]))
    return out[:8]


def build_graduates(hist_dir, stocks, current_codes, market_date, lookback=21):
    """S12: 5선에서 제외된(졸업한) 종목의 이후 성과 복기.
    반환: [{code,name,exit_date,ret_pct}] · ret 내림차순 (양수=내보낸 뒤 올라서 아쉬움)."""
    price_map = {s["code"]: s.get("price") for s in stocks if s.get("price")}
    hist = Path(hist_dir)
    if not hist.exists():
        return []
    last_seen = {}
    for f in sorted(hist.glob("*.json"))[-lookback:]:
        day = f.stem
        if market_date and day >= market_date:
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        for s in d.get("ideas") or []:
            if s.get("code") and s.get("price"):
                last_seen[s["code"]] = {"name": s.get("name"), "date": day,
                                        "price": s["price"]}
    out = []
    for code, info in last_seen.items():
        if code in (current_codes or set()):
            continue
        p1 = price_map.get(code)
        if not p1 or not info["price"]:
            continue
        out.append({"code": code, "name": info["name"], "exit_date": info["date"],
                    "ret_pct": round((p1 / info["price"] - 1) * 100, 2)})
    out.sort(key=lambda x: -x["ret_pct"])
    return out


# ---------------------------------------------------------------------------
# 🌊 파동 에너지 눌림 (V6.0): 눌림의 "질"을 거래대금 비율로 등급화
#   눌림매매 변형 ③에서 착안. 주가가 몇 % 밀렸는지가 아니라 "상승할 때 터진
#   거래대금 대비 조정 때 나온 거래대금의 비율"을 본다. 비율이 낮을수록 팔 사람이
#   안 팔고 있다는 뜻이고, 우리는 종가·거래량만으로 이 비율을 정확히 계산할 수 있다.
#   (시가·고가가 없어 장대양봉 중심값·윗꼬리는 못 보지만, 이 비율은 온전히 가능)
# ---------------------------------------------------------------------------

CONFIG_WAVE = {
    "surge_chg": 7.0,        # 파동 시작 판정: 이 % 이상 급등한 날
    "surge_turnover": 300,   # 파동 시작 판정: 그날 거래대금(억) 하한
    "adj_max": 3,            # 조정 며칠차까지 관찰할지 (연속 음봉)
    "min_mktcap": 1000,      # 최소 시총 (억)
    "min_turnover": 30,      # 오늘 관찰 대상의 최소 거래대금 (억)
    "band_tight": 0.30,      # 이 비율 미만이면 "거래 실종" (최상급 눌림)
    "band_mid": 0.60,        # 이 비율 미만이면 "잘 식음", 이상이면 "아직 활발"
}


def wave_band(ratio, cfg=None):
    """에너지 비율 → 등급 키 (tight=거래 실종 · mid=잘 식음 · loose=아직 활발)."""
    cfg = cfg or CONFIG_WAVE
    if ratio is None:
        return None
    if ratio < cfg["band_tight"]:
        return "tight"
    return "mid" if ratio < cfg["band_mid"] else "loose"


def build_wave_pullback(hist_dir, stocks, market_date, cfg=None):
    """파동 에너지 눌림. 반환 dict (실패 시 {}):
      watch: 오늘 조정 중인 급등 종목 [{code,name,adj,ratio,band,surge_chg,change_pct,price}]
      stats: 등급별 성적 {"tight"/"mid"/"loose": {"n","win","avg_pct"}}
    조정 구간 종가 매수 → 다음날 종가로 채점하며, 히스토리 전체를 매일 다시 센다.
    부가 기능이므로 어떤 실패에도 {}를 돌려주고 수집을 막지 않는다."""
    cfg = cfg or CONFIG_WAVE
    try:
        files = sorted(Path(hist_dir).glob("*.json"))
    except Exception:
        return {}
    days = []                                  # [(date, {code: (price, volume, chg)})]
    for f in files:
        if market_date and f.stem >= market_date:
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        m = {s["code"]: (s.get("price"), s.get("volume") or 0, s.get("change_pct"))
             for s in d.get("all_stocks") or [] if s.get("code") and s.get("price")}
        if m:
            days.append((f.stem, m))
    today = {s["code"]: (s.get("price"), s.get("volume") or 0, s.get("change_pct"))
             for s in stocks if s.get("code")}
    metas = {s["code"]: s for s in stocks if s.get("code")}
    if today:
        days.append((market_date or "today", today))
    if len(days) < 3:
        return {}

    def turn(i, c):
        v = days[i][1].get(c)
        return (v[0] or 0) * (v[1] or 0) / 1e8 if v else 0

    def is_surge(i, c):
        v = days[i][1].get(c)
        return bool(v and v[2] is not None and v[2] >= cfg["surge_chg"]
                    and turn(i, c) >= cfg["surge_turnover"])

    # ① 등급별 성적 누적 (히스토리 전체)
    acc = {}
    for i in range(len(days) - 1):
        for c in days[i][1]:
            if not is_surge(i, c):
                continue
            up = turn(i, c)
            adj_sum = 0.0
            for j in range(i + 1, min(i + 1 + cfg["adj_max"], len(days) - 1)):
                v = days[j][1].get(c)
                if not v or v[2] is None or not v[0] or v[2] >= 0:
                    break                      # 조정 구간 종료
                adj_sum += turn(j, c)
                nx = days[j + 1][1].get(c)
                if not (nx and nx[0]):
                    continue
                band = wave_band(adj_sum / up if up else None, cfg)
                if not band:
                    continue
                acc.setdefault(band, []).append((nx[0] / v[0] - 1) * 100)
    stats = {k: {"n": len(v), "win": sum(1 for x in v if x > 0),
                 "avg_pct": round(sum(v) / len(v), 2)} for k, v in acc.items()}

    # ② 오늘의 관찰: 조정 중인 급등 종목 + 현재까지의 에너지 비율
    watch, t = [], len(days) - 1
    for c, v in today.items():
        if v[2] is None or v[2] >= 0 or not v[0]:
            continue                           # 오늘이 음봉이어야 조정 중
        s = metas.get(c) or {}
        if is_index_product(s.get("name")):
            continue
        if (s.get("mktcap_100m") or 0) < cfg["min_mktcap"]:
            continue
        if turn(t, c) < cfg["min_turnover"]:
            continue
        run, k = 0, t                          # 오늘 포함 연속 음봉 수
        while k >= 0:
            vv = days[k][1].get(c)
            if vv and vv[2] is not None and vv[2] < 0:
                run += 1
                k -= 1
            else:
                break
        if not (1 <= run <= cfg["adj_max"]):
            continue
        si = t - run                           # 조정 직전 일 = 파동 시작 후보
        if si < 0 or not is_surge(si, c):
            continue
        up = turn(si, c)
        adj_sum = sum(turn(j, c) for j in range(si + 1, t + 1))
        ratio = adj_sum / up if up else None
        band = wave_band(ratio, cfg)
        if not band:
            continue
        watch.append({"code": c, "name": s.get("name"), "adj": run,
                      "ratio": round(ratio, 2), "band": band,
                      "surge_chg": days[si][1][c][2], "change_pct": v[2],
                      "price": v[0]})
    order = {"tight": 0, "mid": 1, "loose": 2}
    watch.sort(key=lambda x: (order.get(x["band"], 9), x["ratio"]))
    return {"watch": watch[:12], "stats": stats}


# ---------------------------------------------------------------------------
# 반등 관찰 후보 (V7.5, 소유자 승인 2026-10-26, 근거 PLAN-REBOUND-261026.md)
#   며칠간 크게 빠진 뒤 오늘 오른 종목을 "관찰용"으로만 기록·채점한다. 사라는 뜻이 아니다.
#   점수·5선·텔레그램에는 반영하지 않고 화면은 기본 숨김이다. 후보 정의와 합격 기준은
#   계획 문서 5.2절·6절에서 결과를 보기 전에 정했으므로 배포 뒤 바꾸지 않는다.
#   장세 구간 문턱도 같다(10월 폭락장을 보고 정한 사후 설정이라 첫 판정 전까지 고정).
# ---------------------------------------------------------------------------

CONFIG_REBOUND = {
    "since": "2026-10-27",        # 이 날 이후 신호만 forward(증거), 그 전은 backfill(소급, 증거 아님)
    "look": 10,                   # 고점을 보는 거래일 수 (오늘 포함 11개 기록 중 10개 이상 있어야 함)
    "min_mktcap": 1000, "min_turnover": 30,
    "variants": {"A": {"dd": 20.0, "up": 3.0, "foreign": False},
                 "B": {"dd": 15.0, "up": 2.0, "foreign": True}},
    "resignal_days": 5,           # 직전 N거래일 안에 같은 변형이 잡은 종목은 재신호(채점은 처음 한 번만)
    "ks": (1, 5, 10),
    "today_cap": 40,              # 변형별 하루 표시 상한 (낙폭 큰 순)
    # 장세 구간: 하락 진행 = 시장 5일 -4% 이하 또는 최근 5일 안 하루 -3% 이하
    #            반등 시도 = 그 밖이지만 최근 10일 안 시장 5일 -8% 이하가 있었음, 나머지 평온
    "decline_m5": -4.0, "decline_m1": -3.0, "decline_look": 5,
    "attempt_m5": -8.0, "attempt_look": 10,
    # 합격 기준 (계획 6절)
    "min_signal_days": 15, "min_decline_days": 3, "decline_d1_floor": -1.0,
}


def _rebound_days(hist_dir, stocks, market_date):
    """[(날짜, {코드: 필드 dict})]. 기록(history) 전체 + 오늘. 실패한 파일은 건너뛴다."""
    try:
        files = sorted(Path(hist_dir).glob("*.json"))
    except Exception:
        return []
    pick = lambda s: {"p": s.get("price"), "chg": s.get("change_pct"),
                      "vol": s.get("volume") or 0, "cap": s.get("mktcap_100m") or 0,
                      "fs": s.get("f_streak") or 0, "op": s.get("day_open"),
                      "name": s.get("name") or ""}
    days = []
    for f in files:
        if market_date and f.stem >= market_date:
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        m = {s["code"]: pick(s) for s in d.get("all_stocks") or [] if s.get("code") and s.get("price")}
        if m:
            days.append((f.stem, m))
    today = {s["code"]: pick(s) for s in stocks if s.get("code") and s.get("price")}
    if today:
        days.append((market_date or "today", today))
    return days


def rebound_market(days, etf):
    """시장 동일가중 일 수익률(%) 목록. ETF·ETN 제외, 이틀 모두 있는 종목만. 첫날은 0."""
    out = [0.0]
    for i in range(1, len(days)):
        prev = days[i - 1][1]
        rs = [days[i][1][c]["p"] / prev[c]["p"] - 1 for c in days[i][1]
              if c in prev and c not in etf and prev[c]["p"]]
        out.append(sum(rs) / len(rs) * 100 if rs else 0.0)
    return out


def _five_day(m1, j):
    """j번째 날까지 5거래일 복리 수익률(%). 5일치가 안 되면 0."""
    if j < 5:
        return 0.0
    v = 1.0
    for k in range(j - 4, j + 1):
        v *= 1 + m1[k] / 100
    return (v - 1) * 100


def rebound_regime(m1, i, cfg=None):
    """i번째 날의 장세 구간 키 (decline · attempt · calm)와 5일 수익률."""
    cfg = cfg or CONFIG_REBOUND
    five = _five_day(m1, i)
    recent = range(max(1, i - cfg["decline_look"] + 1), i + 1)
    if five <= cfg["decline_m5"] or any(m1[j] <= cfg["decline_m1"] for j in recent):
        return "decline", five
    wide = range(max(5, i - cfg["attempt_look"] + 1), i + 1)
    if any(_five_day(m1, j) <= cfg["attempt_m5"] for j in wide):
        return "attempt", five
    return "calm", five


def rebound_signals(days, etf, cfg=None):
    """변형별 일별 신호 {변형: {날짜 위치: [{code,name,dd,chg,price,resignal}]}}. 재신호도 포함."""
    cfg = cfg or CONFIG_REBOUND
    look = cfg["look"]
    sigs = {v: {} for v in cfg["variants"]}
    min_up = min(v["up"] for v in cfg["variants"].values())
    for i in range(look, len(days)):
        for c, s in days[i][1].items():
            if c in etf or s["chg"] is None or s["chg"] < min_up:
                continue
            if s["cap"] < cfg["min_mktcap"] or s["p"] * s["vol"] / 1e8 < cfg["min_turnover"]:
                continue
            hist = [days[j][1][c]["p"] for j in range(i - look, i + 1) if c in days[j][1]]
            if len(hist) < look:
                continue
            dd = round((s["p"] / max(hist) - 1) * 100, 4)      # 경계값(정확히 -20.0)이 부동소수 오차로 빗나가지 않게
            for v, vc in cfg["variants"].items():
                if dd <= -vc["dd"] and s["chg"] >= vc["up"] and (not vc["foreign"] or s["fs"] >= 1):
                    prior = {e["code"] for j in range(max(look, i - cfg["resignal_days"]), i)
                             for e in sigs[v].get(j, [])}
                    sigs[v].setdefault(i, []).append({
                        "code": c, "name": s["name"], "dd": round(dd, 1), "chg": round(s["chg"], 1),
                        "price": s["p"], "resignal": c in prior})
    return sigs


def _mean(xs):
    return sum(xs) / len(xs) if xs else None


def rebound_score(days, etf, sigs, regimes, cfg=None):
    """처음 잡힌 신호만 채점. 하루를 표본 하나로 친다(그날 무리 평균 - 그날 시장 평균).
    반환 {변형: {"forward"|"backfill": {"signal_days", "decline_days", "n",
              구간키("all","decline","attempt","calm"): {"d1": {...}, "d5": {...}, "d10": {...}}}}}"""
    cfg = cfg or CONFIG_REBOUND
    n = len(days)
    mk = {}

    def market(i, k):
        if (i, k) not in mk:
            rs = [days[i + k][1][c]["p"] / days[i][1][c]["p"] - 1 for c in days[i][1]
                  if c not in etf and i + k < n and c in days[i + k][1]]
            mk[(i, k)] = sum(rs) / len(rs) * 100 if rs else None
        return mk[(i, k)]

    # 하락 진행 에피소드: 5거래일 넘게 끊겼다가 다시 하락 진행이 되면 새 폭락장으로 센다.
    # 폭락장마다 결과가 갈렸으므로(7월 말 급반등, 10월 연속 하락) 구간 평균을 하나로 합치지 않고 따로 보여준다.
    ep_of, ep_no, last_decl = {}, 0, None
    for i in range(n):
        if regimes[i] == "decline":
            if last_decl is None or i - last_decl > 5:
                ep_no += 1
            ep_of[i], last_decl = ep_no, i
    out = {}
    for v in cfg["variants"]:
        acc = {}                                  # (그룹, 구간, k) -> [(절대, 초과, 시가진입 or None, 건수)]
        res = {}
        eps = {}                                  # 에피소드 -> [(날짜, 1일 뒤 절대, 1일 뒤 초과, 건수)]
        for i, entries in sigs[v].items():
            fresh = [e for e in entries if not e["resignal"]]
            if not fresh:
                continue
            grp = "forward" if days[i][0] >= cfg["since"] else "backfill"
            reg = regimes[i]
            g = res.setdefault(grp, {"signal_days": 0, "decline_days": 0, "n": 0})
            g["signal_days"] += 1
            g["decline_days"] += 1 if reg == "decline" else 0
            g["n"] += len(fresh)
            for k in cfg["ks"]:
                if i + k >= n:
                    continue
                m = market(i, k)
                rs, ops = [], []
                for e in fresh:
                    c = e["code"]
                    nxt = days[i + k][1].get(c)
                    if not nxt:
                        continue
                    rs.append((nxt["p"] / e["price"] - 1) * 100)
                    op = (days[i + 1][1].get(c) or {}).get("op")
                    if op and op > 0:
                        ops.append((nxt["p"] / op - 1) * 100)
                if not rs or m is None:
                    continue
                # 시가 진입의 시장 대비는 같은 날짜의 종가 기준 시장 평균을 뺀다(시장의 시가 자료가 없다)
                row = (_mean(rs), _mean(rs) - m, _mean(ops), len(rs),
                       (_mean(ops) - m) if ops else None)
                for key in ("all", reg):
                    acc.setdefault((grp, key, k), []).append(row)
                if k == 1 and i in ep_of:
                    eps.setdefault(ep_of[i], []).append((days[i][0], row[0], row[1], row[3]))
        for (grp, key, k), rows in acc.items():
            ops = [r[2] for r in rows if r[2] is not None]
            exo = [r[4] for r in rows if r[4] is not None]
            res[grp].setdefault(key, {})[f"d{k}"] = {
                "days": len(rows), "n": sum(r[3] for r in rows),
                "avg": round(_mean([r[0] for r in rows]), 2),
                "ex": round(_mean([r[1] for r in rows]), 2),
                "win": sum(1 for r in rows if r[1] > 0),
                "open_days": len(ops),
                "avg_open": round(_mean(ops), 2) if ops else None,
                "ex_open": round(_mean(exo), 2) if exo else None}
        res["episodes"] = [
            {"from": r[0][0], "to": r[-1][0], "signal_days": len(r), "n": sum(x[3] for x in r),
             "d1": round(_mean([x[1] for x in r]), 2), "d1ex": round(_mean([x[2] for x in r]), 2)}
            for _, r in sorted(eps.items())]
        out[v] = res
    return out


def rebound_judge(stats, cfg=None):
    """합격 기준(계획 6절)을 forward 표본으로만 판정. 표본 조건이 모자라면 pass는 None(판정 안 함)."""
    cfg = cfg or CONFIG_REBOUND
    out = {}
    for v, st in stats.items():
        fw = st.get("forward") or {}
        sd, dd = fw.get("signal_days", 0), fw.get("decline_days", 0)
        al = fw.get("all") or {}
        d1 = (fw.get("decline") or {}).get("d1") or {}
        # 신호일 수만이 아니라 결과가 나온 날도 모자라지 않아야 한다(10일 뒤 값이 아직 없는 표본으로 미달 판정이 나지 않게)
        matured = ((al.get("d10") or {}).get("days", 0) >= cfg["min_signal_days"]
                   and d1.get("days", 0) >= cfg["min_decline_days"])
        ready = sd >= cfg["min_signal_days"] and dd >= cfg["min_decline_days"] and matured
        checks = {
            "abs_plus": all((al.get(f"d{k}") or {}).get("avg", -1) > 0 for k in cfg["ks"]),
            "ex_plus": all((al.get(f"d{k}") or {}).get("ex", -1) > 0 for k in (5, 10)),
            "decline_d1": d1.get("avg") is not None and d1["avg"] >= cfg["decline_d1_floor"],
            "open_plus": all((al.get(f"d{k}") or {}).get("avg_open") is not None
                             and al[f"d{k}"]["avg_open"] > 0 for k in cfg["ks"])
                         and all((al.get(f"d{k}") or {}).get("ex_open") is not None
                                 and al[f"d{k}"]["ex_open"] > 0 for k in (5, 10)),
        }
        out[v] = {"signal_days": sd, "decline_days": dd, "ready": ready,
                  "pass": (all(checks.values()) if ready else None), "checks": checks}
    return out


def build_rebound(hist_dir, stocks, market_date, cfg=None):
    """반등 관찰 후보. 반환 dict (실패 시 {}):
      today: 오늘 후보 [{variant,code,name,dd,chg,price,resignal}] (변형별 낙폭 큰 순, 상한 있음)
      today_n: 변형별 오늘 후보 수 (상한 전)
      regime: {"key","m5"} 오늘 장세 구간
      stats: 변형별 forward/backfill 채점, judge: 합격 판정, defs: 후보 정의
    부가 기능이므로 어떤 실패에도 {}를 돌려주고 수집을 막지 않는다."""
    cfg = cfg or CONFIG_REBOUND
    if not market_date:                   # 오늘 날짜를 모르면 history의 오늘 기록과 겹칠 수 있다
        return {}
    days = _rebound_days(hist_dir, stocks, market_date)
    if len(days) <= cfg["look"] or not stocks:
        return {}
    etf = {c for _, m in days for c, s in m.items() if is_index_product(s["name"])}
    m1 = rebound_market(days, etf)
    regimes = [rebound_regime(m1, i, cfg)[0] for i in range(len(days))]
    sigs = rebound_signals(days, etf, cfg)
    stats = rebound_score(days, etf, sigs, regimes, cfg)
    last = len(days) - 1
    today, today_n = [], {}
    for v, per_day in sigs.items():
        rows = sorted(per_day.get(last, []), key=lambda e: e["dd"])
        today_n[v] = len(rows)
        today += [dict(e, variant=v) for e in rows[:cfg["today_cap"]]]
    return {"since": cfg["since"], "date": days[last][0],
            "regime": {"key": regimes[last], "m5": round(rebound_regime(m1, last, cfg)[1], 1)},
            "today": today, "today_n": today_n,
            "stats": stats, "judge": rebound_judge(stats, cfg),
            "defs": {v: dict(vc) for v, vc in cfg["variants"].items()}}


# ---------------------------------------------------------------------------
# 🪜 돌파 국면 추적기 (V5.9): 신고가 돌파 후 "첫 조정" 관찰 + 성적 자동 채점
#   마켓스타PRO의 국면 프레임에서 착안하되, 실시간 알람이 아니라 일배치 관찰과
#   통계 검증으로 번역했다 (안티 FOMO: 돌파 당일 추격의 실제 성적을 함께 보여줌).
# ---------------------------------------------------------------------------

CONFIG_PHASE = {
    "near_hi": 99.9,        # 52주 고점 대비 이 % 이상이면 신고가권 진입(돌파)으로 판정
    "look_days": 7,         # 돌파 후 이 영업일 안의 조정만 "첫 조정"으로 관찰
    "adj_max": 2,           # 조정 1~2일차까지만 관찰 (3일 이상 밀리면 추세 훼손 의심)
    "min_mktcap": 1000,     # 최소 시총(억) — 잡주 제외
    "min_turnover": 30,     # 최소 당일 거래대금(억)
}


def build_phase_track(hist_dir, stocks, market_date, cfg=None):
    """신고가 돌파 국면 추적. 반환 dict (실패 시 {}):
      watch: 오늘 '돌파 후 첫 조정 1~2일차'인 종목 [{code,name,bdays,adj,price,change_pct}]
      pullback: 조정 1~2일차 종가 매수 → 다음날 성적 누적 {"n","win","avg_pct"}
      chase:    돌파 당일 종가 추격 → 다음날 성적 누적 (비교 기준)
    돌파 = 전일까지 신고가권 밖이던 종목이 당일 52주 고점의 near_hi% 이상 진입.
    부가 기능: 어떤 실패에도 {}를 돌려주고 수집을 막지 않는다."""
    cfg = cfg or CONFIG_PHASE
    try:
        files = sorted(Path(hist_dir).glob("*.json"))
    except Exception:
        return {}
    days = []                                     # [(date, {code: (near,chg,price)})]
    for f in files:
        if market_date and f.stem >= market_date:
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        m = {s["code"]: (s.get("near_52w_pct"), s.get("change_pct"), s.get("price"))
             for s in d.get("all_stocks") or [] if s.get("code") and s.get("price")}
        if m:
            days.append((f.stem, m))
    today = {s["code"]: (s.get("near_52w_pct"), s.get("change_pct"), s.get("price"))
             for s in stocks if s.get("code")}
    names = {s["code"]: s.get("name") for s in stocks if s.get("code")}
    metas = {s["code"]: s for s in stocks if s.get("code")}
    if today:
        days.append((market_date or "today", today))
    if len(days) < 3:
        return {}
    hi = cfg["near_hi"]

    def is_bk(i, c):
        """i일이 c의 돌파일(신고가권 첫 진입)인가."""
        v = days[i][1].get(c)
        if not v or v[0] is None or v[0] < hi:
            return False
        p = days[i - 1][1].get(c) if i > 0 else None
        return not (p and p[0] is not None and p[0] >= hi)

    # ① 성적 누적 (히스토리 전체) — 돌파 당일 추격 vs 첫 조정 1~2일차 매수
    chase, pull = [], []
    for i in range(len(days) - 1):
        for c in days[i][1]:
            if not is_bk(i, c):
                continue
            v0, v1 = days[i][1].get(c), days[i + 1][1].get(c)
            if v0 and v1 and v0[2] and v1[2]:
                chase.append((v1[2] / v0[2] - 1) * 100)
            run = 0
            for j in range(i + 1, min(i + 1 + cfg["look_days"], len(days) - 1)):
                v = days[j][1].get(c)
                if not v or v[1] is None or not v[2]:
                    break
                if v[1] < 0:
                    run += 1
                    if run <= cfg["adj_max"]:
                        nx = days[j + 1][1].get(c)
                        if nx and nx[2]:
                            pull.append((nx[2] / v[2] - 1) * 100)
                elif run > 0:
                    break                        # 첫 조정 구간 종료
    def stat(rets):
        if not rets:
            return {}
        return {"n": len(rets), "win": sum(1 for x in rets if x > 0),
                "avg_pct": round(sum(rets) / len(rets), 2)}

    # ② 오늘의 관찰: 돌파 후 첫 조정 1~2일차인 종목 (유동성 필터 + ETF 제외)
    watch = []
    t = len(days) - 1
    for c, v in today.items():
        if v[1] is None or v[1] >= 0:            # 오늘이 음봉이어야 조정 중
            continue
        s = metas.get(c) or {}
        if is_index_product(s.get("name")):
            continue
        if (s.get("mktcap_100m") or 0) < cfg["min_mktcap"]:
            continue
        if (s.get("price") or 0) * (s.get("volume") or 0) / 1e8 < cfg["min_turnover"]:
            continue
        run = 0                                   # 오늘 포함 연속 음봉 수
        k = t
        while k >= 0:
            vv = days[k][1].get(c)
            if vv and vv[1] is not None and vv[1] < 0:
                run += 1
                k -= 1
            else:
                break
        if not (1 <= run <= cfg["adj_max"]):
            continue
        start = t - run                           # 조정 시작 직전 일
        bk_i = None
        for i in range(start, max(start - cfg["look_days"], -1), -1):
            if is_bk(i, c):
                bk_i = i
                break
        if bk_i is None:
            continue
        # 첫 조정인지: 돌파일과 조정 시작 사이에 음봉이 없어야 함
        first = all((days[i][1].get(c) or (None, None, None))[1] is not None
                    and days[i][1][c][1] >= 0
                    for i in range(bk_i + 1, t - run + 1) if days[i][1].get(c))
        if not first:
            continue
        watch.append({"code": c, "name": names.get(c), "bdays": t - bk_i,
                      "adj": run, "price": v[2], "change_pct": v[1]})
    watch.sort(key=lambda x: (x["adj"], x["bdays"]))
    return {"watch": watch[:15], "pullback": stat(pull), "chase": stat(chase)}


# ---------------------------------------------------------------------------
# 5일선 스윙 레이더 (단기 스윙 · 조건검색 5종 흡수)
# ---------------------------------------------------------------------------

CONFIG_SWING = {
    "min_mktcap": 3000,      # 최소 시가총액 (억) — 5선과 동일 하한
    "liq_full": 100,         # 유동성 만점 거래대금 (억)
    "liq_floor": 30,         # 최소 거래대금 (억) — 미달은 후보 제외
    "overheat_chg": 15.0,    # 당일 급등 과열 경고 기준 (%)
    "gate_chg": 24.0,        # 당일 상한가 임박 — 추격 금지 (%)
    "stop_vol_mult": 1.5,    # 손절 = 최근 5일 평균 변동폭 × 배수
    "target_rr": 2.0,        # 목표 = 손절폭 × 배수 (손익비 2:1)
    "min_score": 45,         # 후보 최소 스윙 점수
    "top_n": 8,              # 최대 후보 수
    # 킬 스위치 (S16, V5.7): 스윙 규율 — 걸린 종목만 kill_watch로 표시
    "kill_window": 10,       # 최근 몇 개 스냅샷의 스윙 후보를 추적할지
    "kill_days": 4,          # ⏱ 시간 스위치: 포착 후 이 영업일 이상 지났는데
    "kill_flat_pct": 2.0,    #    등락이 이 % 미만(무반응)이면 회수 경고
    "kill_vol_drop": 0.40,   # 🔇 대금 스위치: 오늘 거래대금이 포착일의 이 비율 이하면 경고
}


def build_kill_watch(hist_dir, stocks, market_date, cfg=None):
    """S16 킬 스위치 ①시간 ②거래대금 (V5.7): 최근 스윙 후보의 규율 판정.

    최근 kill_window개 스냅샷의 swing 목록에서 종목별 최초 포착(날짜·진입가·그날 거래대금)을
    찾고 오늘 종가·거래대금과 비교한다. 현행 청산 도우미(이평선 이탈만 점검)에 없는
    시간·관심 축을 보강한다 (IDEAS S16, Gemini 4차 검수에서 프레임만 채택).
      ⏱ time: 포착 후 kill_days영업일 이상 지났는데 등락 |kill_flat_pct|% 미만 (무반응)
      🔇 volume: 오늘 거래대금이 포착일의 kill_vol_drop 이하 (관심 식음)
    걸린 종목만 반환 (조건부 표시 · 0픽셀). 반환:
    [{code,name,picked,days,ret_pct,vol_ratio,flags}] · 부가 기능이므로 실패 시 []."""
    cfg = cfg or CONFIG_SWING
    try:
        files = sorted(Path(hist_dir).glob("*.json"))
    except Exception:
        return []
    if market_date:
        files = [f for f in files if f.stem < market_date]
    files = files[-cfg["kill_window"]:]
    first = {}                                   # code → 최초 포착 정보
    for f in files:                              # 날짜 오름차순
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        turn = {s.get("code"): (s.get("price") or 0) * (s.get("volume") or 0) / 1e8
                for s in d.get("all_stocks") or []}
        for p in d.get("swing") or []:
            c = p.get("code")
            if not c or c in first:
                continue
            if is_index_product(p.get("name")):
                continue                 # 과거 포착분에 남은 ETF는 추적 제외 (V5.7부터 후보 자체 제외)
            first[c] = {"name": p.get("name"), "picked": f.stem,
                        "entry": p.get("entry"), "turn0": turn.get(c) or 0,
                        "after": 0}
    if not first:
        return []
    for f in files:                              # 포착 이후 경과 영업일 수
        for c, info in first.items():
            if f.stem > info["picked"]:
                info["after"] += 1
    today = {s.get("code"): s for s in stocks if s.get("code")}
    out = []
    for c, info in first.items():
        s = today.get(c)
        if not s or not s.get("price") or not info.get("entry"):
            continue
        days = info["after"] + 1                 # 오늘 포함 경과 영업일
        ret = (s["price"] / info["entry"] - 1) * 100
        turn_now = s["price"] * (s.get("volume") or 0) / 1e8
        vol_ratio = round(turn_now / info["turn0"], 2) if info["turn0"] >= 10 else None
        flags = []
        if days >= cfg["kill_days"] and abs(ret) < cfg["kill_flat_pct"]:
            flags.append("time")
        if vol_ratio is not None and vol_ratio <= cfg["kill_vol_drop"]:
            flags.append("volume")
        if flags:
            out.append({"code": c, "name": info["name"], "picked": info["picked"],
                        "days": days, "ret_pct": round(ret, 2),
                        "vol_ratio": vol_ratio, "flags": flags})
    out.sort(key=lambda x: (-len(x["flags"]), -x["days"]))
    return out[:12]


def _swing_ma(closes, n, back=0):
    seq = closes[:len(closes) - back] if back else closes
    return sum(seq[-n:]) / n if seq and len(seq) >= n else None


def build_swing(stocks, screens, mines, market_date, cfg=None):
    """5일 이동평균선 중심 단기 스윙 레이더.
    점수(0~100) = 이평선 배열·추세(30) + 수급 연속(25) + 진입 위치(20)
                 + 유동성(15) + 촉매(10). 리스크 게이트로 지뢰·악재공시·과열 제외.
    조건검색 5종(빈집털이·눌림목·종합수급·몰래매집·신고가문앞)을 셋업 태그로 흡수한다.
    반환: [{code,name,swing,parts,setups,entry,stop,target,ma5,ma20,closes,...}] (점수 내림차순)."""
    cfg = cfg or CONFIG_SWING
    setup_of = {}
    for scr, items in (screens or {}).items():
        lbl = SCREEN_LABELS.get(scr, scr)
        for it in items:
            setup_of.setdefault(it["code"], []).append(lbl)
    mine_codes = {m.get("code") for m in (mines or [])}
    out = []
    for s in stocks:
        code, px = s.get("code"), s.get("price")
        closes = s.get("closes") or []
        if not code or not px or len(closes) < 20:
            continue
        mkt = s.get("mktcap_100m") or 0
        chg = s.get("change_pct")
        vol = s.get("volume") or 0
        turnover = px * vol / 1e8
        # --- 리스크 게이트 (하나라도 걸리면 후보 제외) ---
        if is_index_product(s.get("name")):
            continue                                 # ETF·ETN 제외 (2026-08-21 소유자 확정.
            # CD금리 ETN이 변동 없는 우상향이라 스윙 74점을 받는 구조적 잡음 실사례)
        if mkt < cfg["min_mktcap"]:
            continue
        if turnover < cfg["liq_floor"]:
            continue
        if code in mine_codes:                       # 💣 지뢰 종목 제외
            continue
        if (s.get("disc_score") or 0) < 0:           # 악재 공시 제외
            continue
        if chg is not None and chg >= cfg["gate_chg"]:   # 상한가 임박 추격 금지
            continue
        ma5, ma20 = _swing_ma(closes, 5), _swing_ma(closes, 20)
        ma5p, ma20p = _swing_ma(closes, 5, back=1), _swing_ma(closes, 20, back=1)
        if not (ma5 and ma20 and ma5p):              # ma20p는 21일치 있을 때만 (골든크로스용)
            continue

        parts, tags = {}, []
        # ① 이평선 배열·추세 (30)
        t = 0
        if px > ma5 > ma20:
            t += 15; tags.append("정배열")
        elif px > ma5:
            t += 8
        if ma5 > ma5p:                               # 5일선 상승 기울기
            t += 8
        if ma20p and ma5 > ma20 and ma5p <= ma20p:   # 골든크로스 (오늘 갓 돌파)
            t += 7; tags.append("골든크로스")
        parts["trend"] = t
        # ② 수급 연속 (25): 외인 최대 15(5일) + 기관 최대 10(3일)
        fst, ist = s.get("f_streak") or 0, s.get("i_streak") or 0
        parts["flow"] = round(min(min(fst, 5) * 3, 15) + min(min(ist, 3) * 3.34, 10))
        if fst >= 2 and ist >= 2:
            tags.append(f"외인{fst}·기관{ist}일")
        elif fst >= 2:
            tags.append(f"외인 {fst}일")
        elif ist >= 2:
            tags.append(f"기관 {ist}일")
        # ③ 진입 위치 (20): 5일선 밀착이 이상적, 추격 배제
        dist = px / ma5
        if 0.98 <= dist <= 1.03:
            e = 20; tags.append("5일선 지지")
        elif 1.03 < dist <= 1.08:
            e = 12
        elif 0.94 <= dist < 0.98:
            e = 10; tags.append("5일선 눌림")
        elif dist > 1.12:
            e = 2
        else:
            e = 5
        if chg is not None and chg >= cfg["overheat_chg"]:
            e = min(e, 5)
            if "과열주의" not in tags:
                tags.append("과열주의")
        parts["entry_pos"] = e
        # ④ 유동성 (15)
        parts["liq"] = round(min(turnover / cfg["liq_full"], 1) * 15)
        # ⑤ 촉매 (10): 뉴스·검색·호재공시
        cpts = 0
        if (s.get("news_24h") or 0) >= CONFIG["senti_news_hot"]:
            cpts += 4; tags.append("뉴스")
        if (s.get("trend_ratio") or 0) >= CONFIG["senti_trend_hot"]:
            cpts += 3; tags.append("검색")
        if (s.get("disc_score") or 0) > 0:
            cpts += 3; tags.append("호재공시")
        parts["catalyst"] = min(cpts, 10)

        score = sum(parts.values())
        if score < cfg["min_score"]:
            continue
        # --- 청산 계획: 손절 = 20일선(생명선)·변동성 중 가까운(높은) 쪽, 목표 = 손절폭 × 2 ---
        rets = [abs(closes[i] / closes[i - 1] - 1)
                for i in range(len(closes) - 5, len(closes)) if i >= 1]
        atr_pct = (sum(rets) / len(rets) * 100) if rets else 2.5
        stop_by_vol = px * (1 - atr_pct * cfg["stop_vol_mult"] / 100)
        stop = max(ma20, stop_by_vol)                # 진입가에 더 가까운(높은) 손절
        stop = min(stop, px * 0.99)                  # 최소 -1%는 확보 (진입가 위로 못 감)
        target = px + (px - stop) * cfg["target_rr"]
        setups = []
        for x in setup_of.get(code, []) + tags:      # 조건검색 태그 우선, 중복 제거
            if x not in setups:
                setups.append(x)
        out.append({
            "code": code, "name": s.get("name"), "market": s.get("market"),
            "swing": score, "parts": parts, "setups": setups[:4],
            "entry": round(px), "chg": chg,
            "stop": round(stop), "stop_pct": round((stop / px - 1) * 100, 1),
            "target": round(target), "target_pct": round((target / px - 1) * 100, 1),
            "ma5": round(ma5), "ma20": round(ma20),
            "closes": [round(c) for c in closes[-20:]],
        })
    out.sort(key=lambda x: -x["swing"])
    return out[:cfg["top_n"]]


def build_swing_review(hist_dir, stocks, market_date, hold_days=5):
    """스윙 후보 성적 채점: hold_days(영업일) 전 스냅샷의 스윙 후보를 오늘 종가로 평가.
    스윙 데이터가 쌓인 스냅샷이 hold_days개 미만이면 None (초기 검증 대기)."""
    hist = Path(hist_dir)
    if not hist.exists():
        return None
    swing_days = []
    for f in sorted(hist.glob("*.json")):
        if market_date and f.stem >= market_date:
            continue
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if d.get("swing"):
            swing_days.append((f.stem, d["swing"]))
    if len(swing_days) < hold_days:
        return None
    day, picks = swing_days[-hold_days]
    price_map = {s["code"]: s.get("price") for s in stocks if s.get("price")}
    items, hit = [], 0
    for p in picks:
        e, p1 = p.get("entry"), price_map.get(p.get("code"))
        if e and p1:
            ret = round((p1 / e - 1) * 100, 2)
            if ret > 0:
                hit += 1
            items.append({"name": p.get("name"), "code": p.get("code"),
                          "entry": e, "ret_pct": ret})
    if not items:
        return None
    return {"date": day, "hold_days": hold_days,
            "avg_ret_pct": round(sum(i["ret_pct"] for i in items) / len(items), 2),
            "hit_rate": round(hit / len(items) * 100),
            "items": items}


def assemble(stocks, disclosures, ideas, indices, now, sample=False, errors=None,
             market_date=None, performance=None, kospi_trend=None,
             sentiment_enabled=False, perf_curve=None, scan_review=None,
             strategies=None, strategy_race=None, silence=None, news_compass=None,
             insider_watch=None, graduates=None, screens=None, insider_trades=None,
             mines=None, swing=None, swing_review=None, chart_pack=None,
             screen_stats=None, chase_stats=None, swing_stats=None, kill_watch=None,
             phase_track=None, reports=None, wave_pullback=None, dump_stats=None,
             earnings=None, regular_session=None, ideas_bench=None, rebound=None):
    def slim(s, with_closes=False):
        out = {k: s.get(k) for k in (
            "code", "name", "market", "price", "change_pct", "mktcap_100m",
            "pbr", "per", "dvr", "f_streak", "i_streak",
            "f_5d_amt_100m", "i_5d_amt_100m", "f_20d_amt_100m", "i_20d_amt_100m",
            "flow_score", "value_score", "mom_score", "disc_score", "score",
            "reasons", "flow_delta", "idea_days", "near_52w_pct", "sector",
            "trend_ratio", "news_24h",
            "disclosures")}
        if with_closes:
            out["closes"] = s.get("closes")
        for k in ("earn", "above_low52_pct"):   # V7.0 — 있을 때만 싣는다
            if s.get(k) is not None:
                out[k] = s[k]
        return out

    def compact(s):
        """전체 종목 목록용 축약 레코드 (검색·워치리스트·청산 신호에 사용)."""
        r = {k: s.get(k) for k in (
            "code", "name", "market", "price", "change_pct", "mktcap_100m",
            "pbr", "per", "dvr", "f_streak", "i_streak", "f_5d_amt_100m",
            "i_5d_amt_100m",
            "flow_score", "value_score", "mom_score", "disc_score", "score",
            "flow_delta", "near_52w_pct", "reasons", "sector",
            "volume", "trend_ratio", "news_24h")}
        closes = s.get("closes")
        m5, m20 = _swing_ma(closes, 5), _swing_ma(closes, 20)   # 청산 신호용 이평선
        if m5:
            r["ma5"] = round(m5)
        if m20:
            r["ma20"] = round(m20)
        for k in ("day_open", "day_high", "day_low"):   # V6.3 — 있을 때만 싣는다
            if s.get(k):
                r[k] = s[k]
        for k in ("earn", "above_low52_pct"):          # V7.0 — 있을 때만 싣는다
            if s.get(k) is not None:
                r[k] = s[k]
        return r

    flow_rank = sorted(stocks, key=lambda s: -(s.get("flow_score") or 0))[:30]
    value_rank = sorted(stocks, key=lambda s: -(s.get("value_score") or 0))[:30]
    if not market_date:               # 지수 응답에 거래일이 없을 때만. 새벽 실행은 전날 몫 (B안)
        import holidays_kr
        market_date = holidays_kr.base_day()
    return {
        "generated_at": now.strftime("%Y-%m-%d %H:%M KST"),   # 실제 수집 시각 그대로 (성적표 수집시각 열)
        "market_date": market_date,
        "sample": sample,
        "indices": indices,
        "ideas": [slim(s, with_closes=True) for s in ideas],
        "flow_scan": [slim(s) for s in flow_rank],
        "value_screen": [slim(s) for s in value_rank],
        "disclosures": disclosures[:60],
        "performance": performance or {"days": 0, "records": []},
        "kospi_trend": kospi_trend or [],
        "sentiment_enabled": sentiment_enabled,
        "perf_curve": perf_curve or [],
        "scan_review": scan_review,
        "strategies": strategies or {},
        "strategy_race": strategy_race,
        "silence": silence or [],
        "news_compass": news_compass,
        "insider_watch": insider_watch or [],
        "graduates": graduates or [],
        "screens": screens or {},
        "screen_stats": screen_stats or {},
        "chase_stats": chase_stats or {},
        "swing_stats": swing_stats or {},
        "kill_watch": kill_watch or [],
        "phase_track": phase_track or {},
        "reports": reports or [],
        "wave_pullback": wave_pullback or {},
        "dump_stats": dump_stats or {},
        "rebound": rebound or {},
        "earnings": earnings or {},
        # V7.1: 정규장 기준 보정 기록. applied가 있으면 이 기록의 가격은 정규장 값이다
        # (backfill_history가 이걸 보고 다시 고치지 않는다)
        "regular_session": regular_session or {},
        # 5선 벤치 판정 (2026-09-21). benched면 화면·브리핑이 "관찰 목록"으로 낮춰 부른다
        "ideas_bench": ideas_bench or {},
        "insider_trades": insider_trades or [],
        "mines": mines or [],
        "swing": swing or [],
        "swing_review": swing_review,
        "chart_pack": chart_pack or {},
        "all_stocks": [compact(s) for s in
                       sorted(stocks, key=lambda s: -(s.get("mktcap_100m") or 0))],
        "universe_size": len(stocks),
        "errors": [mask_secrets(e) for e in (errors or [])],
    }


def run_full(max_universe=None, out_path=None):
    errors = []
    now = datetime.now(KST)

    print("[0/5] 장 기준일 확인...")
    indices, market_date = fetch_indices()
    prev = load_previous(out_path or OUT_PATH)
    if is_holiday_rerun(prev, market_date):
        print(f"휴장일/중복 실행 감지 (장 기준일 {market_date} 동일) - 갱신 생략")
        return None

    print("[1/5] 유니버스 수집...")
    stocks = fetch_universe()
    if max_universe:
        stocks = stocks[:max_universe]
    if not stocks:
        raise SystemExit("유니버스 수집 실패 - 네트워크 환경을 확인하세요.")
    print(f"  → {len(stocks)}종목")

    print("[2/5] 펀더멘털 (PER/PBR/배당)...")
    for i, s in enumerate(stocks):
        try:
            s.update(fetch_fundamentals(s["code"]))
        except Exception as e:
            errors.append(f"fund {s['code']}: {e}")
        if i % 50 == 0:
            print(f"  ... {i}/{len(stocks)}")
        time.sleep(REQUEST_DELAY)

    print("[3/5] 수급 (외국인/기관)...")
    reg_by_code = {}      # V7.1: {코드: {날짜: 정규장 종가}} (수급 자료의 '종가 - 전일대비'에서 유도)
    for i, s in enumerate(stocks):
        try:
            rows = fetch_investor_flows(s["code"])
            m = flow_metrics(rows, s.get("price"))
            if m:
                s.update(m)
                reg = add_base_close(derive_regular_closes(rows), rows, s.get("_base"), market_date)
                if reg:
                    reg_by_code[s["code"]] = reg
                # 21일치(과거→현재): 어제 기준 20일선 계산용 1일 여유 (스윙 골든크로스).
                # V7.1: 2026-09-14 이후 날짜는 정규장 종가로 (수급 자료 종가는 애프터마켓 마지막 체결가)
                s["closes"] = regular_closes_series(rows[:21], reg)
                s["_last_close_date"] = rows[0]["date"]
        except Exception as e:
            errors.append(f"flow {s['code']}: {e}")
        if i % 50 == 0:
            print(f"  ... {i}/{len(stocks)}")
        time.sleep(REQUEST_DELAY)

    # V7.1 정규장 기준 보정 — 점수화 전에 해야 등락률·검색식·스윙이 정규장 값으로 계산된다.
    # 실패해도 수집은 계속한다 (그 종목은 애프터마켓 기준으로 남고 errors에 한 줄).
    print("[3.2/5] 정규장 기준 보정 (애프터마켓 대응)...")
    hist_dir_reg = Path(out_path or OUT_PATH).parent / "history"
    regular_session = {}
    try:
        if not market_date:
            raise ValueError("장 기준일 없음")
        targets = [s["code"] for s in stocks if not is_index_product(s.get("name"))]
        sess, n_fail, aborted = fetch_regular_session(targets, market_date.replace("-", ""))
        n_ok = apply_regular_session(stocks, sess, market_date, reg_by_code)
        regular_session = {"applied": n_ok, "failed": n_fail,
                           "etf_skipped": len(stocks) - len(targets),
                           "close_bar": close_bar_hhmm(market_date)}   # 이 기록이 읽은 마감 봉 시각 (재보정 판정용)
        if n_ok and n_fail:
            # 30분봉을 못 받은 종목 (15:30 봉 지연 등). 다음 날 수집이 수급 자료 유도값으로 고친다
            regular_session["failed_codes"] = [c for c in targets if c not in sess]
        print(f"  → 정규장 값 {n_ok}종목 적용 (실패 {n_fail} · ETF·ETN {len(stocks) - len(targets)} 제외)")
        if aborted:
            errors.append(f"regular_session: 30분봉 처음 {CONFIG_REGULAR['abort_after']}건 연속 실패로 "
                          f"중단 (API 변경 의심). 오늘 값은 애프터마켓 기준")
        elif targets and n_fail >= len(targets) * CONFIG_REGULAR["fail_warn_ratio"]:
            errors.append(f"regular_session: 30분봉 {n_fail}/{len(targets)}종목 실패 "
                          f"(그 종목은 애프터마켓 기준)")
    except Exception as e:
        errors.append(f"regular_session: {e}")
    try:
        if market_date:
            logs = backfill_history(hist_dir_reg, reg_by_code, market_date)
            if logs:
                regular_session["backfill"] = logs
                print("  → 지난 기록 보정:", " · ".join(logs))
    except Exception as e:
        errors.append(f"backfill: {e}")
    try:
        if market_date:
            n_chk, n_bad, chk_day = regular_check(hist_dir_reg, reg_by_code, market_date)
            if chk_day:
                regular_session["check"] = {"day": chk_day, "n": n_chk, "bad": n_bad}
                print(f"  → 자가 대조 {chk_day}: {n_chk}종목 중 불일치 {n_bad}")
            if n_chk and n_bad >= n_chk * CONFIG_REGULAR["check_warn_ratio"]:
                errors.append(f"regular_check: {chk_day} 기록 {n_bad}/{n_chk}종목이 정규장 종가와 "
                              f"다름 (애프터마켓 오염 재발 의심)")
    except Exception as e:
        errors.append(f"regular_check: {e}")

    print("[3.5/5] 업종 매핑...")
    try:
        sector_map = fetch_sector_map(market_date)
        for s in stocks:
            if s["code"] in sector_map:
                s["sector"] = sector_map[s["code"]]
        print(f"  → {sum(1 for s in stocks if s.get('sector'))}종목 매핑")
    except Exception as e:
        errors.append(f"sector: {e}")

    print("[4/5] DART 공시...")
    raw = []
    api_key = os.environ.get("DART_API_KEY", "").strip()
    try:
        if api_key:
            raw = fetch_dart_openapi(api_key, days=3)
        if not raw:
            raw = fetch_dart_rss()
    except Exception as e:
        errors.append(f"dart: {e}")
    disclosures = build_disclosure_signals(raw)
    print(f"  → 공시 {len(raw)}건 중 시그널 {len(disclosures)}건")

    # 리포트 레이더 (V5.9) — 부가 기능, 실패해도 수집을 막지 않는다
    reports = []
    try:
        reports = build_reports(fetch_research_reports(), stocks)
        if reports:
            print(f"  → 오늘의 리포트 {len(reports)}건")
    except Exception as e:
        errors.append(f"reports: {e}")

    print("[5/5] 품질 검증/점수화...")
    # 가격 0짜리 불량 레코드 제거 (2026-08-25 실사고: 수집 실패한 ETN 몇 종이
    # price 0·등락 -100%로 실려 들어와 파생 계산을 터뜨렸다. 소스 장애로 전체가
    # 0이 되는 경우엔 아래 품질 가드가 유니버스 급감으로 그대로 잡아낸다)
    junk = [s for s in stocks if not s.get("price")]
    if junk:
        stocks = [s for s in stocks if s.get("price")]
        print(f"  → 가격 없는 불량 레코드 {len(junk)}건 제외 "
              f"({', '.join((s.get('name') or '?') for s in junk[:3])})")
    fatal = validate_collection(stocks)
    if fatal:
        print("수집 품질 미달 - 갱신 중단 (직전 데이터 유지):", *fatal, sep="\n  ")
        sys.exit(2)

    stocks = score_stocks(stocks, disclosures)
    hist_dir_early = Path(out_path or OUT_PATH).parent / "history"
    sil_cands = silence_candidates(stocks, volume_baselines(hist_dir_early))
    print(f"[4.5/5] 심리 시그널 (검색 트렌드·뉴스)... (침묵 후보 {len(sil_cands)}건 포함)")
    stocks, senti_on = apply_sentiment(stocks, errors, extra=sil_cands)
    stocks = apply_flow_delta(stocks, prev)
    ideas = pick_ideas(stocks, 5)
    hist_dir = Path(out_path or OUT_PATH).parent / "history"
    ideas = apply_idea_streaks(ideas, load_history_idea_codes(hist_dir, market_date))
    performance = build_performance(hist_dir, stocks, indices, market_date)
    kospi_trend = build_index_trend(hist_dir, indices, market_date)
    scan_review = build_scan_review(ROOT / "scans.json", stocks, market_date)
    silence = build_silence(sil_cands)
    print("[4.7/5] 뉴스 나침반 (테마 점화·데뷔)...")
    news_compass = build_news_compass(stocks, hist_dir_early, naver_api_keys())
    if news_compass:
        print(f"  → 점화 테마 {len(news_compass['hot_themes'])} · 데뷔 {len(news_compass['debuts'])}")
    strategies = build_strategies(stocks)
    ideas_bench = build_ideas_bench(hist_dir, today={
        "market_date": market_date,
        "all_stocks": [{"code": s["code"], "price": s.get("price")} for s in stocks]})
    if ideas_bench.get("benched"):
        print(f"  → 5선 벤치: 최근 {ideas_bench['n']}일 중 {ideas_bench['win']}일만 시장 평균 상회 "
              f"(평균 {ideas_bench['avg_pct']}%p)")
    strategy_race = build_strategy_race(
        hist_dir, {"market_date": market_date,
                   "all_stocks": [{"code": s["code"], "price": s.get("price")} for s in stocks]})
    perf_curve = build_perf_curve(
        hist_dir, {"market_date": market_date, "ideas": [],
                   "all_stocks": [{"code": s["code"], "price": s.get("price")} for s in stocks],
                   "indices": indices})

    insider_watch = build_insider_watch(disclosures)
    if insider_watch:
        print(f"  → 내부자 신고 몰림 {len(insider_watch)}곳")
    insider_trades = build_insider_trades(stocks, api_key, disclosures,
                                          today=market_date)
    if insider_trades:
        print(f"  → 내부자 매매 방향 판별 {len(insider_trades)}곳")
    mines = build_mines(stocks, hist_dir, disclosures, insider_trades)
    if mines:
        print(f"  → 지뢰 감지 {len(mines)}종목")
    graduates = build_graduates(hist_dir, stocks,
                                {s["code"] for s in ideas}, market_date)
    screens = build_screens(stocks, hist_dir, market_date)
    hits = sum(len(v) for v in screens.values())
    if hits:
        print(f"  → 조건 검색 적중 {hits}건")
    # 검색식 성적 요약 — 부가 기능이므로 실패해도 핵심 수집을 막지 않는다 (V5.4)
    try:
        screen_stats = build_screen_stats(hist_dir)
    except Exception as e:
        errors.append(f"screen_stats: {e}")
        screen_stats = {}
    # 추격 통계 (S4) — 부가 기능, 실패해도 수집을 막지 않는다 (V5.6)
    try:
        chase_stats = build_chase_stats(ROOT / "scans.json", hist_dir)
    except Exception as e:
        errors.append(f"chase_stats: {e}")
        chase_stats = {}
    # 스윙은 부가 기능 — 버그가 나도 핵심 대시보드 수집을 막지 않도록 방어
    try:
        swing = build_swing(stocks, screens, mines, market_date)
        if swing:
            print(f"  → 스윙 후보 {len(swing)}종목")
    except Exception as e:
        errors.append(f"swing: {e}")
        swing = []
    try:
        swing_review = build_swing_review(hist_dir, stocks, market_date)
    except Exception as e:
        errors.append(f"swing_review: {e}")
        swing_review = None
    # 스윙 누적 통계 (V5.7) — 부가 기능, 실패해도 수집을 막지 않는다
    try:
        swing_stats = build_swing_stats(hist_dir, swing_review)
    except Exception as e:
        errors.append(f"swing_stats: {e}")
        swing_stats = {}
    # 킬 스위치 (S16, V5.7) — 부가 기능, 실패해도 수집을 막지 않는다
    try:
        kill_watch = build_kill_watch(hist_dir, stocks, market_date)
        if kill_watch:
            print(f"  → 킬 스위치 경고 {len(kill_watch)}종목")
    except Exception as e:
        errors.append(f"kill_watch: {e}")
        kill_watch = []
    # 돌파 국면 추적 (V5.9) — 부가 기능, 실패해도 수집을 막지 않는다
    try:
        phase_track = build_phase_track(hist_dir, stocks, market_date)
        # V6.8 벤치: 조정 대기 매수 성적에 benched/revived 플래그 (swing.html이 섹션 표시 여부를 이걸로 정함)
        phase_track["pullback"] = bench_flags(phase_track.get("pullback"),
                                              "phase_pullback" in CONFIG_BENCH["signals"])
        if phase_track.get("watch"):
            print(f"  → 돌파 후 조정 관찰 {len(phase_track['watch'])}종목")
    except Exception as e:
        errors.append(f"phase_track: {e}")
        phase_track = {}
    # 파동 에너지 눌림 (V6.0) — 부가 기능, 실패해도 수집을 막지 않는다
    try:
        wave_pullback = build_wave_pullback(hist_dir, stocks, market_date)
        if wave_pullback.get("watch"):
            print(f"  → 파동 에너지 눌림 관찰 {len(wave_pullback['watch'])}종목")
    except Exception as e:
        errors.append(f"wave_pullback: {e}")
        wave_pullback = {}
    # 마감 투매 눌림 성적 (V6.0) — 부가 기능, 실패해도 수집을 막지 않는다
    try:
        dump_stats = build_dump_stats(ROOT / "scans.json", hist_dir)
        # V6.8 벤치: 종가 스캔 텔레그램이 이 플래그로 🩸 블록 표시 여부를 정한다 (기록·채점은 계속)
        dump_stats = bench_flags(dump_stats, "dump" in CONFIG_BENCH["signals"])
    except Exception as e:
        errors.append(f"dump_stats: {e}")
        dump_stats = {}
    # 반등 관찰 후보 (V7.5) — 부가 기능, 실패해도 수집을 막지 않는다
    try:
        rebound = build_rebound(hist_dir, stocks, market_date)
        if rebound.get("today"):
            print(f"  · 반등 관찰 후보 {rebound['today_n']} 장세 {rebound['regime']['key']}")
    except Exception as e:
        errors.append(f"rebound: {e}")
        rebound = {}
    # 차트 카드 팩 — 부가 기능이므로 실패해도 핵심 수집을 막지 않는다
    try:
        targets = chart_targets(ideas, swing, read_watchlist_codes())
        name_of = {s["code"]: s.get("name", "") for s in stocks}
        # V7.1: 차트 종가의 2026-09-14 이후 날짜를 정규장 종가로. 우선순위는 수급 자료 유도값,
        # 그다음 우리 기록(history, 위에서 보정됨), 오늘은 방금 적용한 정규장 값
        regular = {c: dict(reg_by_code.get(c) or {}) for c in targets}
        ledger = history_price_ledger(hist_dir, targets)
        px_of = {s["code"]: s.get("price") for s in stocks}
        today_key = (market_date or "").replace("-", ".")
        for c in targets:
            for k, v in (ledger.get(c) or {}).items():
                regular[c].setdefault(k, v)
            if today_key and px_of.get(c):
                regular[c][today_key] = px_of[c]
        chart_pack = build_chart_pack(targets, name_of, regular=regular)
        if chart_pack:
            print(f"  → 차트 카드 이력 {len(chart_pack)}종목 (120일)")
    except Exception as e:
        errors.append(f"chart_pack: {e}")
        chart_pack = {}
    # 분기 실적 (V7.0) — 부가 기능이므로 실패해도 수집을 막지 않는다.
    # earnings.json 캐시를 읽어 오래된 종목만 daily_cap개까지 받고, 캐시를 다시 쓴다 (update.yml이 커밋).
    earnings = {}
    try:
        cache = load_earnings()
        n_ok, n_fail, n_tag = update_earnings(stocks, cache, market_date)
        EARN_PATH.write_text(json.dumps(cache, ensure_ascii=False, separators=(",", ":")),
                             encoding="utf-8")
        counts = {}
        for s in stocks:
            t = (s.get("earn") or {}).get("tag")
            if t:
                counts[t] = counts.get(t, 0) + 1
        earnings = {"asof": cache.get("asof"), "cached": len(cache.get("items") or {}),
                    "tagged": n_tag, "counts": counts, "labels": EARN_TAG_LABEL,
                    "stats": build_earnings_stats(hist_dir)}
        print(f"  → 분기 실적 수신 {n_ok}종목 (실패 {n_fail}) · 캐시 {earnings['cached']}종목 · "
              f"판정 {n_tag}종목 {counts}")
        if n_fail and not n_ok:
            errors.append(f"earnings: {n_fail}종목 전부 실패 (API 구조 변경 의심)")
    except Exception as e:
        errors.append(f"earnings: {e}")
    # 당일 시가·고가·저가 (V6.3) — 부가 기능이므로 실패해도 수집을 막지 않는다.
    # 첫 실행 로그의 수신 종목 수로 실시간 API에 저가 필드가 있는지 바로 확인된다.
    try:
        hl = fetch_daily_hl([s["code"] for s in stocks])
        for s in stocks:
            # V7.1: 30분봉 정규장 값이 이미 있으면 그대로 둔다 (실시간 값은 애프터마켓 체결 포함).
            # ETF·ETN과 30분봉 실패 종목만 여기서 채워진다
            for k, v in (hl.get(s["code"]) or {}).items():
                s.setdefault(k, v)
        n_hi = sum(1 for s in stocks if s.get("day_high"))
        n_lo = sum(1 for s in stocks if s.get("day_low"))
        n_op = sum(1 for s in stocks if s.get("day_open"))
        print(f"  → 당일 고가 {n_hi}종목 · 저가 {n_lo}종목 · 시가 {n_op}종목 수신")
        if n_hi and not n_lo:
            # 고가는 오는데 저가가 하나도 없으면 실시간 API의 필드명이 다르다는 뜻.
            # errors에 남겨야 1절 체크리스트 0번에서 발견된다 (조용히 못 쌓이는 것 방지).
            errors.append("daily_hl: 저가 필드 미수신 (lowPrice 필드명 확인 필요)")
    except Exception as e:
        errors.append(f"daily_hl: {e}")

    if errors[:5]:
        print("경고:", *[mask_secrets(e) for e in errors[:5]], sep="\n  ")
    return assemble(stocks, disclosures, ideas, indices, now, errors=errors[:20],
                    market_date=market_date, performance=performance,
                    kospi_trend=kospi_trend, sentiment_enabled=senti_on,
                    perf_curve=perf_curve, scan_review=scan_review,
                    strategies=strategies, strategy_race=strategy_race,
                    silence=silence, news_compass=news_compass,
                    insider_watch=insider_watch, graduates=graduates,
                    screens=screens, insider_trades=insider_trades, mines=mines,
                    swing=swing, swing_review=swing_review, chart_pack=chart_pack,
                    screen_stats=screen_stats, chase_stats=chase_stats,
                    swing_stats=swing_stats, kill_watch=kill_watch,
                    phase_track=phase_track, reports=reports,
                    wave_pullback=wave_pullback, dump_stats=dump_stats,
                    earnings=earnings, regular_session=regular_session,
                    ideas_bench=ideas_bench, rebound=rebound)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", action="store_true", help="오프라인 샘플 데이터 생성")
    ap.add_argument("--max-universe", type=int, default=None)
    ap.add_argument("--out", default=str(OUT_PATH))
    args = ap.parse_args()

    out = Path(args.out)
    if not args.sample:                # 휴장일 달력 게이트 (없으면 기존 자동 감지로 동작)
        try:
            import holidays_kr
            reason = holidays_kr.closed_reason()
            if reason:
                print(f"오늘은 휴장일({reason}) · 수집을 쉽니다.")
                return
        except ImportError:
            pass
    data = build_sample() if args.sample else run_full(args.max_universe, out_path=out)
    if data is None:          # 휴장일 → 갱신 없음 (정상 종료)
        return

    out.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=1)
    out.write_text(payload, encoding="utf-8")

    # 히스토리 축적 (실데이터만): history/YYYY-MM-DD.json
    if not data.get("sample"):
        hist = out.parent / "history" / f"{data['market_date']}.json"
        hist.parent.mkdir(parents=True, exist_ok=True)
        hist.write_text(payload, encoding="utf-8")
        print(f"히스토리 저장: {hist}")

    print(f"저장 완료: {out}  (장 기준일 {data['market_date']}, "
          f"아이디어 {len(data['ideas'])}건, 공시 시그널 {len(data['disclosures'])}건)")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print(mask_secrets(traceback.format_exc()), file=sys.stderr)
        sys.exit(1)
