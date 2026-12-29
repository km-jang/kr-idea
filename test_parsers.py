# -*- coding: utf-8 -*-
"""파서/점수화 로직 오프라인 테스트 (네트워크 불필요).

실제 응답 구조를 본뜬 픽스처로 검증한다.
실행: python test_parsers.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import collect  # noqa: E402


# ---------------------------------------------------------------------------
# 1) marketValue API 항목 파싱
# ---------------------------------------------------------------------------

def test_parse_market_value_item():
    it = {
        "itemCode": "005930", "stockName": "삼성전자",
        "closePrice": "87,400", "compareToPreviousClosePrice": "1,400",
        "fluctuationsRatio": "1.63",
        "compareToPreviousPrice": {"code": "2", "text": "상승"},
        "marketValue": "5,218,000", "accumulatedTradingVolume": "12,345,678",
    }
    s = collect.parse_market_value_item(it, "KOSPI")
    assert s["code"] == "005930"
    assert s["name"] == "삼성전자"
    assert s["price"] == 87400.0
    assert s["change_pct"] == 1.63
    assert s["mktcap_100m"] == 5218000.0


def test_parse_market_value_item_down_sign():
    it = {"itemCode": "035420", "stockName": "NAVER", "closePrice": "231,500",
          "fluctuationsRatio": "1.07",
          "compareToPreviousPrice": {"code": "5", "text": "하락"},
          "marketValue": "371,000"}
    s = collect.parse_market_value_item(it, "KOSPI")
    assert s["change_pct"] == -1.07  # 하락코드(5)면 부호 보정


def test_parse_market_value_item_missing():
    assert collect.parse_market_value_item({}, "KOSPI") is None


# ---------------------------------------------------------------------------
# 2) integration API (PER/PBR/배당) 파싱
# ---------------------------------------------------------------------------

def test_parse_integration():
    data = {"totalInfos": [
        {"code": "marketValue", "key": "시가총액", "value": "521조 8,000억"},
        {"code": "per", "key": "PER", "value": "13.20배"},
        {"code": "pbr", "key": "PBR", "value": "1.45배"},
        {"code": "eps", "key": "EPS", "value": "6,621원"},
        {"code": "bps", "key": "BPS", "value": "60,276원"},
        {"code": "dvr", "key": "배당수익률", "value": "1.66%"},
    ]}
    f = collect.parse_integration(data)
    assert f["per"] == 13.20
    assert f["pbr"] == 1.45
    assert f["dvr"] == 1.66
    assert f["eps"] == 6621.0


def test_parse_integration_key_fallback():
    # code 필드가 낯선 값이어도 key 텍스트로 복원
    data = {"totalInfos": [
        {"code": "xx1", "key": "PER(배)", "value": "9.87"},
        {"code": "xx2", "key": "PBR(배)", "value": "0.71"},
        {"code": "xx3", "key": "배당수익률", "value": "4.40%"},
    ]}
    f = collect.parse_integration(data)
    assert f["per"] == 9.87
    assert f["pbr"] == 0.71
    assert f["dvr"] == 4.40


def test_parse_integration_empty():
    f = collect.parse_integration({})
    assert f["per"] is None and f["pbr"] is None


# ---------------------------------------------------------------------------
# 3) frgn 페이지 (외국인/기관 순매매) 파싱
# ---------------------------------------------------------------------------

FRGN_HTML = """
<html><body>
<table summary="외국인 기관 순매매 거래량에 관한표이며 날짜별로 정보를 제공합니다.">
<tr><th>날짜</th><th>종가</th><th>전일비</th><th>등락률</th><th>거래량</th>
<th>기관</th><th>외국인</th><th>보유주수</th><th>보유율</th></tr>
<tr><td class="tc">2026.07.09</td><td class="num">87,400</td>
<td class="num"><img src="up.gif">1,400</td><td class="num">+1.63%</td>
<td class="num">12,345,678</td><td class="num">+120,000</td>
<td class="num">+1,530,000</td><td class="num">3,700,000,000</td>
<td class="num">62.01%</td></tr>
<tr><td class="tc">2026.07.08</td><td class="num">86,000</td>
<td class="num">500</td><td class="num">+0.58%</td>
<td class="num">10,000,000</td><td class="num">-50,000</td>
<td class="num">+900,000</td><td class="num">3,698,470,000</td>
<td class="num">61.98%</td></tr>
<tr><td class="tc">2026.07.07</td><td class="num">85,500</td>
<td class="num">300</td><td class="num">-0.35%</td>
<td class="num">9,000,000</td><td class="num">+70,000</td>
<td class="num">+400,000</td><td class="num">3,697,570,000</td>
<td class="num">61.97%</td></tr>
<tr><td class="tc">2026.07.04</td><td class="num">85,800</td>
<td class="num">200</td><td class="num">+0.23%</td>
<td class="num">8,000,000</td><td class="num">+10,000</td>
<td class="num">-200,000</td><td class="num">3,697,170,000</td>
<td class="num">61.96%</td></tr>
</table>
</body></html>
"""


def test_parse_frgn_html():
    rows = collect.parse_frgn_html(FRGN_HTML)
    assert len(rows) == 4
    assert rows[0]["date"] == "2026.07.09"
    assert rows[0]["close"] == 87400.0
    assert rows[0]["inst"] == 120000.0
    assert rows[0]["frgn"] == 1530000.0
    assert rows[1]["inst"] == -50000.0


def test_flow_metrics_streak():
    rows = collect.parse_frgn_html(FRGN_HTML)
    m = collect.flow_metrics(rows, price=87400)
    assert m["f_streak"] == 3          # 외국인 3일 연속 순매수 후 4일째 매도
    assert m["i_streak"] == 1          # 기관 1일 순매수 후 매도
    assert m["f_5d"] == 1530000 + 900000 + 400000 - 200000
    # 금액(억): 순매수량 × 가격 / 1e8
    assert abs(m["f_5d_amt_100m"] - (m["f_5d"] * 87400 / 1e8)) < 0.11


def test_flow_metrics_empty():
    assert collect.flow_metrics([]) is None


# ---------------------------------------------------------------------------
# 4) DART RSS 파싱 & 공시 분류
# ---------------------------------------------------------------------------

DART_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<title>DART</title>
<item><title>(유가)현대차 - 주요사항보고서(자기주식소각결정)</title>
<link>https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20260709000123</link>
<pubDate>Thu, 09 Jul 2026 17:48:00 +0900</pubDate></item>
<item><title>(코스닥)샘플바이오 - 유상증자결정</title>
<link>https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20260709000456</link>
<pubDate>Thu, 09 Jul 2026 16:44:00 +0900</pubDate></item>
<item><title>(유가)신한지주 - 기업설명회(IR)개최(안내공시)</title>
<link>https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20260709000789</link>
<pubDate>Thu, 09 Jul 2026 15:00:00 +0900</pubDate></item>
</channel></rss>"""


def test_parse_dart_rss():
    items = collect.parse_dart_rss(DART_RSS)
    assert len(items) == 3
    assert items[0]["company"] == "현대차"
    assert items[0]["market"] == "KOSPI"
    assert "자기주식소각결정" in items[0]["title"]
    assert items[1]["market"] == "KOSDAQ"


def test_classify_disclosure():
    assert collect.classify_disclosure("주요사항보고서(자기주식소각결정)")[1] == "positive"
    assert collect.classify_disclosure("유상증자결정")[1] == "negative"
    assert collect.classify_disclosure("임원ㆍ주요주주특정증권등소유상황보고서")[1] == "watch"
    assert collect.classify_disclosure("기업설명회(IR)개최") is None


def test_build_disclosure_signals():
    items = collect.parse_dart_rss(DART_RSS)
    sig = collect.build_disclosure_signals(items)
    assert len(sig) == 2                      # IR 공시는 제외
    assert sig[0]["tag"] == "자사주 소각"
    assert sig[1]["sentiment"] == "negative"


# ---------------------------------------------------------------------------
# 5) 점수화 & 아이디어 선정
# ---------------------------------------------------------------------------

def _mk(code, name, **kw):
    base = {"code": code, "name": name, "market": "KOSPI", "price": 10000,
            "change_pct": 0.0, "mktcap_100m": 50000, "pbr": 1.0, "per": 10.0,
            "dvr": 2.0, "f_streak": 0, "i_streak": 0, "f_5d_amt_100m": 0,
            "i_5d_amt_100m": 0, "h52": None, "volume": 1_000_000}
    base.update(kw)
    return base


def test_score_and_pick():
    stocks = [
        _mk("A00001", "좋은수급", f_streak=8, i_streak=4, f_5d_amt_100m=500),
        _mk("A00002", "좋은밸류", pbr=0.4, per=4.0, dvr=5.5),
        _mk("A00003", "평범주식"),
        _mk("A00004", "작은종목", f_streak=9, mktcap_100m=500),   # 시총 미달
        _mk("A00005", "악재공시", pbr=0.3, per=3.0, dvr=6.0),
    ]
    disc = [{"company": "악재공시", "title": "유상증자결정", "tag": "유상증자",
             "sentiment": "negative", "score": -10, "time": "", "url": "", "market": ""}]
    scored = collect.score_stocks(stocks, disc)
    by = {s["name"]: s for s in scored}

    assert by["좋은수급"]["flow_score"] > by["평범주식"]["flow_score"]
    assert by["좋은밸류"]["value_score"] > by["평범주식"]["value_score"]
    assert by["악재공시"]["disc_score"] < 0
    assert any("연속 순매수" in r or "동반 순매수" in r for r in by["좋은수급"]["reasons"])

    ideas = collect.pick_ideas(scored, n=3)
    names = [s["name"] for s in ideas]
    assert "작은종목" not in names          # 시총 필터
    assert "악재공시" not in names          # 마이너스 공시 제외
    assert names[0] in ("좋은수급", "좋은밸류")


def test_sample_build_schema():
    data = collect.build_sample()
    for key in ("generated_at", "indices", "ideas", "flow_scan",
                "value_screen", "disclosures", "universe_size", "all_stocks"):
        assert key in data, key
    assert data["sample"] is True
    assert 1 <= len(data["ideas"]) <= 5
    assert len(data["flow_scan"]) > 0
    assert all(s.get("score") is not None for s in data["ideas"])
    # JSON 직렬화 가능해야 함
    json.dumps(data, ensure_ascii=False)


# ---------------------------------------------------------------------------

def test_to_num():
    assert collect.to_num("74,300") == 74300.0
    assert collect.to_num("2.15%") == 2.15
    assert collect.to_num("13.2배") == 13.2
    assert collect.to_num("-") is None
    assert collect.to_num(None, 0) == 0
    assert collect.to_num("+1,400") == 1400.0



# ---------------------------------------------------------------------------
# 6) 품질 가드 & 휴장일 스킵
# ---------------------------------------------------------------------------

def _universe(n, price=True, days=True, pbr=True):
    out = []
    for i in range(n):
        s = {"code": f"{i:06d}", "name": f"종목{i}", "price": 10000 if price else None}
        if days: s["days"] = 20
        if pbr: s["pbr"] = 1.0
        out.append(s)
    return out


def test_validate_ok():
    assert collect.validate_collection(_universe(300)) == []


def test_validate_small_universe():
    fatal = collect.validate_collection(_universe(50))
    assert fatal and "유니버스" in fatal[0]


def test_validate_missing_flows():
    stocks = _universe(300, days=False)
    fatal = collect.validate_collection(stocks)
    assert any("수급" in f for f in fatal)


def test_validate_missing_fundamentals():
    stocks = _universe(300, pbr=False)
    fatal = collect.validate_collection(stocks)
    assert any("펀더멘털" in f for f in fatal)


def test_holiday_skip():
    from datetime import datetime
    evening = datetime(2026, 7, 10, 19, 10)
    prev = {"sample": False, "market_date": "2026-07-10",
            "generated_at": "2026-07-10 19:05 KST"}   # 마감 후 정상 수집분
    assert collect.is_holiday_rerun(prev, "2026-07-10", now=evening) is True   # 같은 기준일 → 스킵
    assert collect.is_holiday_rerun(prev, "2026-07-11", now=evening) is False  # 새 거래일 → 진행
    assert collect.is_holiday_rerun(None, "2026-07-10", now=evening) is False  # 이전 없음 → 진행
    assert collect.is_holiday_rerun(prev, None, now=evening) is False          # 기준일 미확인 → 진행
    # 생성 시각 없는 구버전 데이터 → 기존 동작(스킵) 유지
    assert collect.is_holiday_rerun({"market_date": "2026-07-10"}, "2026-07-10",
                                    now=evening) is True


def test_intraday_snapshot_overwrite():
    """아침 수동 실행(장중 스냅샷)이 저녁 정기 수집을 막지 않아야 한다 (2026-07-15 실장애)."""
    from datetime import datetime
    snap = {"market_date": "2026-07-14", "generated_at": "2026-07-14 09:01 KST"}
    evening = datetime(2026, 7, 14, 19, 10)
    midday = datetime(2026, 7, 14, 11, 0)
    # 장중 스냅샷 + 마감 후 → 재수집 허용 (덮어쓰기)
    assert collect.is_holiday_rerun(snap, "2026-07-14", now=evening) is False
    # 장중 스냅샷 + 아직 장중 → 중복 실행 방지 (스킵)
    assert collect.is_holiday_rerun(snap, "2026-07-14", now=midday) is True
    # 마감 후 수집분 + 마감 후 재실행(진짜 휴장일 패턴) → 스킵
    done = {"market_date": "2026-07-14", "generated_at": "2026-07-14 19:20 KST"}
    assert collect.is_holiday_rerun(done, "2026-07-14", now=evening) is True


def test_intraday_snapshot_next_morning_overwrite():
    """어제 장중 스냅샷이 남았으면 이튿날 아침 자가복구가 확정치로 덮어써야 한다 (2026-07-16 실장애)."""
    from datetime import datetime
    snap = {"market_date": "2026-07-16", "generated_at": "2026-07-16 15:28 KST"}
    next_morning = datetime(2026, 7, 17, 8, 3)   # 개장 전이라 최근거래일은 여전히 7/16
    assert collect.is_holiday_rerun(snap, "2026-07-16", now=next_morning) is False
    # 어제 '마감 후 정상 수집분'이면 다음날 아침에는 재수집 불필요 → 스킵
    done = {"market_date": "2026-07-16", "generated_at": "2026-07-16 19:15 KST"}
    assert collect.is_holiday_rerun(done, "2026-07-16", now=next_morning) is True
    # 주말을 건너뛴 월요일 아침에도 금요일 장중 스냅샷은 덮어쓰기 허용
    fri_snap = {"market_date": "2026-07-10", "generated_at": "2026-07-10 10:00 KST"}
    mon_morning = datetime(2026, 7, 13, 8, 3)
    assert collect.is_holiday_rerun(fri_snap, "2026-07-10", now=mon_morning) is False


def test_ops_log_record():
    """실행 성적표(ops.json) 레코드 조립 — 고정 픽스처만 사용."""
    import ops_log
    data = {"generated_at": "2026-07-17 19:15 KST"}
    sent = {"morning": "2026-07-17", "evening": "2026-07-17", "pulse": "2026-07-16"}
    scans = [{"date": "2026-07-17"}, {"date": "2026-07-16"}]
    r = ops_log.build_record(data, sent, scans, "2026-07-17", recover="none")
    assert r["data_final"] is True and r["morning"] is True and r["evening"] is True
    assert r["pulse"] is False and r["scan"] is True and r["recover"] == "none"
    # 장중 스냅샷(15:40 이전)은 확정 수집으로 치지 않는다
    r2 = ops_log.build_record({"generated_at": "2026-07-17 15:28 KST"}, {}, [], "2026-07-17")
    assert r2["data_final"] is False and r2["morning"] is False and r2["scan"] is False
    # 빈 입력도 안전
    r3 = ops_log.build_record({}, None, None, "2026-07-17", recover="fail")
    assert r3["data_final"] is False and r3["recover"] == "fail"


def test_ops_log_missing_sends():
    """무발송 감시(2026-09-08): 성적표 레코드에서 누락 항목명을 뽑는다."""
    import ops_log
    full = {"morning": True, "pulse": True, "scan": True, "evening": True}
    assert ops_log.missing_sends(full) == []                       # 정상일엔 조용
    part = {"morning": True, "pulse": False, "scan": False, "evening": True}
    assert ops_log.missing_sends(part) == ["점심맥박", "종가스캔"]   # 스케줄러 사망 전형
    assert ops_log.missing_sends({}) == ["아침브리핑", "점심맥박", "종가스캔", "저녁요약"]
    # build_record 출력을 그대로 먹여도 동작 (실제 호출 경로)
    rec = ops_log.build_record({"generated_at": "2026-09-07 19:13 KST"},
                               {"morning": "2026-09-07"}, [], "2026-09-07")
    assert ops_log.missing_sends(rec) == ["점심맥박", "종가스캔", "저녁요약"]


def test_ops_log_append():
    """장부 추가: 같은 날짜 교체 + 보존 한도 + 정렬. 순수 함수라 파일 불필요."""
    import ops_log
    log = [{"date": "2026-07-15", "recover": "none"}, {"date": "2026-07-16", "recover": "fail"}]
    rec = {"date": "2026-07-16", "recover": "ok"}
    out = ops_log.append_record(log, rec)
    assert len(out) == 2 and out[-1]["recover"] == "ok"       # 같은 날짜는 교체
    assert out[0]["date"] == "2026-07-15"                      # 날짜순 정렬
    many = [{"date": f"2026-06-{d:02d}"} for d in range(1, 31)]
    out2 = ops_log.append_record(many, {"date": "2026-07-01"}, keep=30)
    assert len(out2) == 30 and out2[-1]["date"] == "2026-07-01"  # 한도 유지, 최신 보존
    assert ops_log.append_record("깨진 장부", {"date": "2026-07-01"}) == [{"date": "2026-07-01"}]


def test_ops_log_merge_keeps_true():
    """11/23 실사고: 늦게 도는 예약 사본이 지난 날 행을 다시 쓰며 아침을 false로 내리고 헛경보를 냈다."""
    import ops_log
    old = {"date": "2026-11-23", "data_final": True, "data_gen": "2026-11-23 19:13 KST",
           "morning": True, "pulse": True, "evening": True, "scan": True, "recover": "none"}
    sent_next_day = {"morning": "2026-11-24", "pulse": "2026-11-23", "evening": "2026-11-23"}
    new = ops_log.build_record({"generated_at": "2026-11-23 19:13 KST", "market_date": "2026-11-23"},
                               sent_next_day, [{"date": "2026-11-23"}], "2026-11-23")
    assert new["morning"] is False and ops_log.missing_sends(new) == ["아침브리핑"]   # 재현: 합치기 전
    m = ops_log.merge_record(old, new)
    assert m["morning"] is True and ops_log.missing_sends(m) == []                  # 합친 뒤 헛경보 없음
    assert ops_log.merge_record(None, new) == new                                    # 옛 행이 없으면 그대로
    assert ops_log.merge_record({"date": "2026-11-22", "morning": True}, new) == new  # 다른 날짜는 안 섞음
    # 진짜 누락(처음부터 false)은 그대로 false
    real = {"date": "2026-11-23", "morning": False, "pulse": True, "evening": True, "scan": True,
            "data_final": True}
    assert ops_log.merge_record(real, new)["morning"] is False
    # 복구 결과: 새 값이 none이면 옛 ok·fail 유지, 새 값이 있으면 새 값
    assert ops_log.merge_record({"date": "d", "recover": "ok"}, {"date": "d", "recover": "none"})["recover"] == "ok"
    assert ops_log.merge_record({"date": "d", "recover": "fail"}, {"date": "d", "recover": "ok"})["recover"] == "ok"
    # 마감 수집이 옛 행에만 있으면 수집 시각도 옛 값을 둔다
    m2 = ops_log.merge_record({"date": "d", "data_final": True, "data_gen": "A"},
                              {"date": "d", "data_final": False, "data_gen": "B"})
    assert m2["data_final"] is True and m2["data_gen"] == "A"
    # 12/1 실사고: 예비 점검이 22시간 늦게 돌아 다음 날 마감 수집으로 지난 행을 다시 쓰면서 수집시각을 바꿨다
    m3 = ops_log.merge_record({"date": "2026-12-01", "data_final": True, "data_gen": "2026-12-01 19:13 KST"},
                              {"date": "2026-12-01", "data_final": True, "data_gen": "2026-12-02 19:13 KST"})
    assert m3["data_gen"] == "2026-12-01 19:13 KST"
    # 옛 행이 마감 전이고 새 행이 마감이면 새 수집시각
    m4 = ops_log.merge_record({"date": "d", "data_final": False, "data_gen": "A"},
                              {"date": "d", "data_final": True, "data_gen": "B"})
    assert m4["data_gen"] == "B"


def test_holidays_calendar():
    """KRX 휴장일 달력 — 제헌절(2026 재지정)·주말·거래일 판정."""
    import holidays_kr as hk
    assert hk.closed_reason("2026-07-17") == "제헌절"          # 금요일이지만 휴장
    assert hk.closed_reason("2026-07-16") is None              # 정상 거래일
    assert hk.closed_reason("2026-07-18") == "주말"            # 토요일
    assert hk.closed_reason("2026-12-31") == "연말 휴장"
    assert hk.closed_reason("2027-03-05") is None              # 미등록 연도 → 거래일 취급(자동 감지 폴백)
    assert hk.is_trading_day("2026-07-20") is True             # 다음 거래일(월)


def _frgn_page_html(days):
    """frgn 페이지 픽스처: [{date, close, vol, inst, frgn}] → 테이블 HTML."""
    rows = "".join(
        f"<tr><td>{d['date']}</td><td>{d['close']:,}</td><td>10</td><td>+0.1%</td>"
        f"<td>{d['vol']:,}</td><td>{d['inst']}</td><td>{d['frgn']}</td>"
        f"<td>1,000</td><td>10%</td></tr>" for d in days)
    return f"<table>{rows}</table>"


def test_fetch_price_history_multi_page():
    """차트 카드용 장기 이력: 여러 페이지 이어붙임 + 중복 제거 + 과거→현재 정렬."""
    def make(dates):
        return [{"date": dt, "close": 10000 + i, "vol": 1000 + i, "inst": 1, "frgn": 2}
                for i, dt in enumerate(dates)]
    pages = {
        1: _frgn_page_html(make(["2026.07.16", "2026.07.15", "2026.07.14"])),
        2: _frgn_page_html(make(["2026.07.14", "2026.07.13"])),   # 첫 행 중복(경계) 포함
        3: _frgn_page_html(make(["2026.07.13", "2026.07.10"])),
        4: _frgn_page_html(make(["2026.07.10"])),                 # 새 날짜 없음 → 종료
    }
    rows = collect.fetch_price_history("005930", days=10,
                                       fetch_page=lambda p: pages.get(p, ""), delay=0)
    dates = [r["date"] for r in rows]
    assert dates == sorted(dates)                                  # 과거→현재
    assert len(dates) == len(set(dates)) == 5                      # 중복 제거 (고유 날짜 5개)
    assert all("vol" in r and "close" in r for r in rows)


def test_chart_pack_build():
    """chart_pack 조립: 대상 선정(중복 제거·상한) + 짧은 이력 제외 + 실패 격리."""
    ideas = [{"code": "005930"}, {"code": "000660"}]
    swing = [{"code": "000660"}, {"code": "035420"}]
    targets = collect.chart_targets(ideas, swing, ["005930", "051910"], limit=3)
    assert targets == ["005930", "000660", "035420"]               # 순서 유지·중복 제거·상한 3

    def fake_hist(code, days=120):
        if code == "000660":
            raise RuntimeError("네트워크 실패 흉내")
        n = 20 if code == "035420" else 120
        return [{"date": f"d{i}", "close": 1000 + i, "vol": 10} for i in range(n)]
    pack = collect.build_chart_pack(["005930", "000660", "035420"],
                                    {"005930": "삼성전자"}, fetch_hist=fake_hist)
    assert "005930" in pack and pack["005930"]["name"] == "삼성전자"
    assert len(pack["005930"]["closes"]) == 120 and len(pack["005930"]["vols"]) == 120
    assert "000660" not in pack                                    # 실패 종목 격리
    assert "035420" not in pack                                    # 40일 미만 제외


def test_chart_pack_in_sample_schema():
    """샘플 데이터에 chart_pack 키가 있고 구조가 올바른지."""
    data = collect.build_sample()
    assert "chart_pack" in data and len(data["chart_pack"]) >= 1
    for code, p in data["chart_pack"].items():
        assert len(code) == 6 and len(p["closes"]) == 120 and len(p["vols"]) == 120
        break
    json.dumps(data, ensure_ascii=False)


def test_load_previous(tmp_path=None):
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "data.json")
        # 샘플 데이터는 None 취급
        open(p, "w").write(json.dumps({"sample": True, "market_date": "2026-07-09"}))
        assert collect.load_previous(p) is None
        open(p, "w").write(json.dumps({"sample": False, "market_date": "2026-07-09"}))
        assert collect.load_previous(p)["market_date"] == "2026-07-09"
        assert collect.load_previous(os.path.join(td, "없는파일.json")) is None


def test_assemble_market_date():
    data = collect.build_sample()
    assert "market_date" in data


def test_classify_new_keywords():
    assert collect.classify_disclosure("주요사항보고서(자기주식처분결정)")[1] == "negative"
    assert collect.classify_disclosure("소송등의제기ㆍ신청")[1] == "negative"
    assert collect.classify_disclosure("회사합병결정")[1] == "watch"
    assert collect.classify_disclosure("타법인주식및출자증권취득결정")[1] == "watch"


def test_flow_delta():
    stocks = [{"code": "A", "flow_score": 30.0}, {"code": "B", "flow_score": 10.0},
              {"code": "C", "flow_score": 5.0}]
    prev = {"all_stocks": [{"code": "A", "flow_score": 18.0}, {"code": "B", "flow_score": 12.0}]}
    out = collect.apply_flow_delta(stocks, prev)
    assert out[0]["flow_delta"] == 12.0      # 급등
    assert out[1]["flow_delta"] == -2.0
    assert "flow_delta" not in out[2]        # 전일 데이터 없는 신규 종목
    assert collect.apply_flow_delta(stocks, None) == stocks  # 이전 데이터 없으면 그대로


def test_flow_delta_old_format():
    # 구버전 data.json (all_stocks 없음) → flow_scan 폴백
    stocks = [{"code": "A", "flow_score": 20.0}]
    prev = {"flow_scan": [{"code": "A", "flow_score": 15.0}], "ideas": []}
    assert collect.apply_flow_delta(stocks, prev)[0]["flow_delta"] == 5.0


def test_idea_streaks():
    ideas = [{"code": "A"}, {"code": "B"}, {"code": "C"}]
    past = [{"A", "B"}, {"A"}, {"A", "C"}]   # 최신순: 어제, 그제, 그끄제
    out = collect.apply_idea_streaks(ideas, past)
    by = {s["code"]: s["idea_days"] for s in out}
    assert by["A"] == 4                       # 오늘 포함 4일 연속
    assert by["B"] == 2                       # 어제부터
    assert by["C"] == 1                       # 그끄제엔 있었지만 연속 아님 → NEW
    assert collect.apply_idea_streaks([{"code":"X"}], [])[0]["idea_days"] == 1


def test_history_loader():
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        for day, codes in (("2026-07-08", ["A"]), ("2026-07-09", ["A","B"]),
                           ("2026-07-10", ["B"])):
            open(os.path.join(td, day+".json"), "w").write(
                json.dumps({"ideas": [{"code": c} for c in codes]}))
        # 오늘(7/10) 이전 것만, 최신순
        sets = collect.load_history_idea_codes(td, "2026-07-10")
        assert sets == [{"A","B"}, {"A"}]
        assert collect.load_history_idea_codes(td, None) or True  # 예외 없이 동작
        assert collect.load_history_idea_codes("/없는폴더", "2026-07-10") == []


def test_parse_integration_h52():
    data = {"totalInfos": [
        {"code": "highPriceOf52Weeks", "key": "52주 최고", "value": "89,000"},
        {"code": "per", "key": "PER", "value": "10배"}]}
    assert collect.parse_integration(data)["h52"] == 89000.0


def test_momentum_score():
    near = _mk("M00001", "신고가주", h52=10200)     # 10000/10200 = 98%
    far = _mk("M00002", "저점주", h52=20000)        # 50%
    scored = collect.score_stocks([near, far], [])
    by = {s["name"]: s for s in scored}
    assert by["신고가주"]["mom_score"] == 10.0
    assert by["저점주"]["mom_score"] == 0.0
    assert by["신고가주"]["score"] > by["저점주"]["score"]
    assert any("신고가" in r for r in by["신고가주"]["reasons"])
    assert by["신고가주"]["near_52w_pct"] == 98.0


def test_build_performance():
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        # 이틀 전: A를 10000원에 선정 / KOSPI 7000
        open(os.path.join(td, "2026-07-08.json"), "w").write(json.dumps({
            "ideas": [{"code": "A", "name": "가", "price": 10000}],
            "indices": {"KOSPI": {"value": 7000.0}}}))
        # 어제: A(10500), B(20000) 선정 / KOSPI 7100
        open(os.path.join(td, "2026-07-09.json"), "w").write(json.dumps({
            "ideas": [{"code": "A", "name": "가", "price": 10500},
                      {"code": "B", "name": "나", "price": 20000}],
            "indices": {"KOSPI": {"value": 7100.0}}}))
        # 오늘 가격: A=11000(+10%/+4.76%), B=19000(-5%)
        stocks = [{"code": "A", "price": 11000}, {"code": "B", "price": 19000}]
        indices = {"KOSPI": {"value": 7200.0}}
        perf = collect.build_performance(td, stocks, indices, "2026-07-10")
        assert perf["days"] == 2
        r_by = {r["date"]: r for r in perf["records"]}
        assert r_by["2026-07-08"]["avg_ret_pct"] == 10.0
        assert abs(r_by["2026-07-09"]["avg_ret_pct"] - (-0.12)) < 0.02  # (4.76-5)/2
        assert abs(r_by["2026-07-08"]["kospi_ret_pct"] - 2.86) < 0.01
        assert perf["summary"]["win_rate_pct"] == 50
        # 오늘 날짜 파일은 제외되는지
        open(os.path.join(td, "2026-07-10.json"), "w").write(json.dumps({
            "ideas": [{"code": "A", "name": "가", "price": 11000}],
            "indices": {"KOSPI": {"value": 7200.0}}}))
        perf2 = collect.build_performance(td, stocks, indices, "2026-07-10")
        assert perf2["days"] == 2


def test_build_performance_empty():
    perf = collect.build_performance("/없는폴더", [], {}, "2026-07-10")
    assert perf["days"] == 0


def test_index_trend():
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        for day, v in (("2026-07-08", 7000.0), ("2026-07-09", 7100.0),
                       ("2026-07-10", 7200.0)):
            open(os.path.join(td, day+".json"), "w").write(json.dumps(
                {"indices": {"KOSPI": {"value": v}}}))
        pts = collect.build_index_trend(td, {"KOSPI": {"value": 7300.0}}, "2026-07-10")
        assert [p["v"] for p in pts] == [7000.0, 7100.0, 7300.0]  # 오늘 파일 제외 + 현재값 추가
        assert pts[-1]["d"] == "2026-07-10"
        assert collect.build_index_trend("/없는폴더", {}, None) == []


def test_watchlist_parse_and_lines():
    import notify
    txt = """# 주석
005930 삼성전자
000660  # 하이닉스
잘못된줄
005930  # 중복
"""
    codes = notify.parse_watchlist(txt)
    assert codes == ["005930", "000660"]
    data = {"all_stocks": [
        {"code": "005930", "name": "삼성전자", "price": 87400, "change_pct": 1.6, "f_streak": 6},
        {"code": "000660", "name": "SK하이닉스", "price": 292500, "change_pct": -0.5, "f_streak": 0}]}
    lines = notify.watchlist_lines(data, codes)
    assert len(lines) == 2
    assert "삼성전자" in lines[0] and "외인6일" in lines[0]
    assert "▼0.5%" in lines[1]
    assert notify.watchlist_lines(data, []) == []


def test_evening_message():
    import notify
    data = {"market_date": "2026-07-10", "sample": False,
            "indices": {"KOSPI": {"value": 7475.94, "change_pct": 2.52},
                        "KOSDAQ": {"value": 837.43, "change_pct": 5.47}},
            "ideas": [{"code": "A", "name": "기업은행", "idea_days": 1, "score": 60,
                       "reasons": []}],
            "all_stocks": []}
    msg = notify.build_evening_message(data)
    assert "마감 요약" in msg and "기업은행" in msg and "🆕" in msg
    assert len(msg) < 4096


def test_config_wiring():
    # CONFIG 값이 실제로 산식에 반영되는지 (idea_count)
    old = collect.CONFIG["idea_count"]
    try:
        collect.CONFIG["idea_count"] = 2
        stocks = collect.score_stocks(
            [_mk(f"C{i:05d}", f"주식{i}", f_streak=i) for i in range(6)], [])
        assert len(collect.pick_ideas(stocks)) == 2
    finally:
        collect.CONFIG["idea_count"] = old


def test_parse_sector_items():
    data = {"list": [
        {"CMP_CD": "005930", "CMP_KOR": "삼성전자", "SEC_NM_KOR": "IT"},
        {"CMP_CD": "105560", "CMP_KOR": "KB금융"},          # SEC 누락 → 폴백
        {"CMP_CD": "", "CMP_KOR": "빈코드"}]}
    items = collect.parse_sector_items(data, "금융")
    assert ("005930", "IT") in items
    assert ("105560", "금융") in items
    assert len(items) == 2
    assert collect.parse_sector_items({}, "x") == []
    assert collect.parse_sector_items(None, "x") == []


def test_weekly_message():
    import notify
    data = {"kospi_trend": [{"d": "2026-07-07", "v": 7300.0},
                            {"d": "2026-07-10", "v": 7475.94}],
            "performance": {"days": 3, "summary": {
                "avg_ret_pct": 1.58, "win_rate_pct": 100, "beat_kospi_pct": 60},
                "records": [
                  {"date": "2026-07-09", "avg_ret_pct": 0.75, "kospi_ret_pct": 2.22,
                   "ideas": [{"name": "현대차", "ret_pct": 1.6}]},
                  {"date": "2026-07-08", "avg_ret_pct": 3.04, "kospi_ret_pct": 0.47,
                   "ideas": [{"name": "현대차", "ret_pct": 3.6}]}]}}
    msg = notify.build_weekly_message(data)
    assert "주간 결산" in msg and "성적표" in msg
    assert "1.58" in msg and "최다 선정: 현대차(2회)" in msg
    assert len(msg) < 4096
    # 데이터 없을 때도 안전
    msg2 = notify.build_weekly_message({"performance": {"days": 0}})
    assert "쌓이는 중" in msg2
    # 최고의 날이 마이너스여도 "+-"로 찍히지 않는다 (2026-09-20 실제 발송분)
    data["performance"]["records"] = [
        {"date": "2026-09-04", "avg_ret_pct": -0.37, "ideas": []},
        {"date": "2026-09-07", "avg_ret_pct": -5.68, "ideas": []}]
    msg3 = notify.build_weekly_message(data)
    assert "+-" not in msg3 and "(-0.37%)" in msg3


def test_week_span_uses_prev_week_close():
    import notify
    trend = [{"d": "2026-09-10", "v": 7033.92}, {"d": "2026-09-14", "v": 6684.37},
             {"d": "2026-09-15", "v": 6627.26}, {"d": "2026-09-18", "v": 6894.23}]
    span = notify.week_span(trend)
    assert [t["d"] for t in span] == ["2026-09-10", "2026-09-18"]   # 월요일 등락 포함
    # 지난주 기록이 없으면 옛 방식, 점이 하나면 빈 목록
    assert notify.week_span(trend[1:])[0]["d"] == "2026-09-14"
    assert notify.week_span(trend[:1]) == []
    assert notify.week_span([{"v": 1}, {"v": 2}]) == [{"v": 1}, {"v": 2}]


def test_ideas_vs_market():
    import notify, tempfile
    from pathlib import Path as P
    with tempfile.TemporaryDirectory() as td:
        # 60종목이 매일 +1%, 5선(코드 0·1)만 매일 +3% → 매일 시장을 이긴다
        # (2026-12-10: 같은 종목 두 줄은 이제 한 번만 세므로 서로 다른 두 종목으로 바꿈)
        for i in range(8):
            stocks = [{"code": f"{c:06d}", "price": 100 * (1.03 if c in (0, 1) else 1.01) ** i}
                      for c in range(60)]
            ideas = [{"code": f"{c:06d}", "name": "가나"[c], "price": stocks[c]["price"],
                      "sector": "금융"} for c in (0, 1)]
            P(td, f"2026-09-{i + 1:02d}.json").write_text(
                json.dumps({"all_stocks": stocks, "ideas": ideas}), encoding="utf-8")
        vm = notify.ideas_vs_market(td)
        assert vm["d1"]["n"] == 7 and vm["d1"]["win_pct"] == 100
        assert 1.9 < vm["d1"]["avg"] < 2.0
        assert "d5" not in vm                      # 표본 3일뿐이라 표시 안 함
        assert vm["crowd"] == {"sector": "금융", "pct": 100}
        msg = notify.build_weekly_message(
            {"performance": {"days": 3, "summary": {}, "records": []}}, hist_dir=td)
        assert "다음 거래일 시장 평균을 이긴 날: 100%" in msg and "쏠림" in msg
        assert "—" not in msg
    with tempfile.TemporaryDirectory() as td:      # 기록이 없으면 조용히 생략
        assert notify.ideas_vs_market(td) is None


def test_stooq_csv_parse():
    import notify
    csv = """Date,Open,High,Low,Close,Volume
2026-07-08,6100,6150,6080,6120,0
2026-07-09,6120,6200,6110,6180,0
2026-07-10,6180,6260,6170,6250,0"""
    val, chg = notify.parse_stooq_csv(csv)
    assert val == 6250.0
    assert abs(chg - 1.13) < 0.01
    assert notify.parse_stooq_csv("Date,Open\n") == (None, None)
    assert notify.parse_stooq_csv("") == (None, None)


def test_us_mood_wording():
    import notify
    assert "강세" in notify.us_mood_line({"나스닥": 2.1})
    assert "보수적" in notify.us_mood_line({"나스닥": -2.0})
    assert "원화 약세" in notify.us_mood_line({"환율": 0.8})
    assert "반도체" in notify.us_mood_line({"나스닥": 0.2, "반도체SOX": 3.5})
    assert notify.us_mood_line({"나스닥": 0.3}) == ""     # 평온한 날은 침묵


def test_gap_signals():
    import notify
    fake = {"nvda.us": (900, 5.2), "tsla.us": (300, -4.1), "aapl.us": (230, 0.5),
            "mu.us": (None, None), "amd.us": (150, 1.0), "lly.us": (800, 2.9),
            "avgo.us": (1700, 0.1)}
    lines = notify.gap_signal_lines(fetch=lambda s: fake.get(s, (None, None)))
    assert len(lines) == 2                     # ±3% 이상만 (엔비디아, 테슬라)
    assert any("엔비디아" in l and "▲5.2%" in l and "주목" in l for l in lines)
    assert any("테슬라" in l and "약세 주의" in l for l in lines)
    assert len(notify.gap_signal_lines(fetch=lambda s: fake.get(s, (None, None)),
                                       threshold=5.0)) == 1


def test_us_block_failsafe():
    import notify
    old = notify.fetch_stooq_change
    try:
        notify.fetch_stooq_change = lambda s, days=10: (None, None)
        assert notify.us_market_block() == []
        data = {"market_date": "2026-07-10", "sample": False,
                "indices": {"KOSPI": {"value": 7475.94, "change_pct": 2.52},
                            "KOSDAQ": {"value": 837.43, "change_pct": 5.47}},
                "ideas": [], "disclosures": [], "all_stocks": []}
        msg = notify.build_message(data)
        assert "아이디어 브리핑" in msg and "미국장" not in msg
    finally:
        notify.fetch_stooq_change = old


def test_yahoo_chart_parse():
    import notify
    data = {"chart": {"result": [{"indicators": {"quote": [{
        "close": [6100.0, None, 6180.0, 6250.0]}]}}]}}
    val, chg = notify.parse_yahoo_chart(data)
    assert val == 6250.0
    assert abs(chg - 1.13) < 0.01
    assert notify.parse_yahoo_chart({}) == (None, None)
    assert notify.parse_yahoo_chart({"chart": {"result": []}}) == (None, None)


def test_us_fetch_fallback_chain():
    import notify
    old_s, old_y = notify._stooq, notify._yahoo
    try:
        notify._stooq = lambda s, days=10: (None, None)
        notify._yahoo = lambda s: (6250.0, 1.1) if s == "^GSPC" else (None, None)
        assert notify.fetch_stooq_change("^spx") == (6250.0, 1.1)
        notify._yahoo = lambda s: (None, None)
        assert notify.fetch_stooq_change("^spx") == (None, None)
    finally:
        notify._stooq, notify._yahoo = old_s, old_y


def test_closing_scan_logic():
    import closing_scan as cs
    universe = [
        {"code": "A00001", "name": "강한종목", "price": 10000, "volume": 100000,
         "mktcap_100m": 5000, "f_streak": 4, "near_52w_pct": 95},
        {"code": "A00002", "name": "고가이탈", "price": 10000, "volume": 100000,
         "mktcap_100m": 5000},
        {"code": "A00003", "name": "과열종목", "price": 10000, "volume": 100000,
         "mktcap_100m": 5000},
        {"code": "A00004", "name": "소형종목", "price": 10000, "volume": 100000,
         "mktcap_100m": 500},
        {"code": "A00005", "name": "KODEX 레버리지", "price": 10000, "volume": 100000,
         "mktcap_100m": 5000},
    ]
    quotes = {
        "A00001": {"price": 10700, "high": 10800, "volume": 900000, "chg": 7.0},   # 통과 (대금 96억)
        "A00002": {"price": 10500, "high": 11500, "volume": 900000, "chg": 5.0},   # 고가유지 미달
        "A00003": {"price": 12500, "high": 12600, "volume": 900000, "chg": 25.0},  # 과열 제외
        "A00004": {"price": 10700, "high": 10800, "volume": 900000, "chg": 7.0},   # 시총 미달
        "A00005": {"price": 10700, "high": 10800, "volume": 900000, "chg": 7.0},   # ETF 제외 (V5.7)
    }
    cands = cs.scan_candidates(universe, quotes)
    assert len(cands) == 1 and cands[0]["name"] == "강한종목"
    assert any("외인 4일" in n for n in cands[0]["notes"])
    msg = cs.build_scan_message(cands)
    assert "강한종목" in msg and "매수 신호가 아닙니다" in msg
    assert "조건을 만족하는" in cs.build_scan_message([])


def test_realtime_parse():
    import closing_scan as cs
    data = {"datas": [
        {"itemCode": "005930", "closePrice": "87,400", "highPrice": "88,000",
         "accumulatedTradingVolume": "12,345,678", "fluctuationsRatio": "1.63",
         "compareToPreviousPrice": {"code": "2"}},
        {"itemCode": "035420", "closePrice": "231,500", "highPrice": "235,000",
         "accumulatedTradingVolume": "1,000,000", "fluctuationsRatio": "1.07",
         "compareToPreviousPrice": {"code": "5"}}]}
    q = cs.parse_realtime(data)
    assert q["005930"]["price"] == 87400 and q["005930"]["chg"] == 1.63
    assert q["035420"]["chg"] == -1.07
    assert cs.parse_realtime({}) == {}


def test_datalab_parse():
    data = {"results": [
        {"title": "삼성전자", "data": [{"ratio": 10.0}]*29 + [{"ratio": 45.0}]},
        {"title": "데이터부족", "data": [{"ratio": 5.0}]*3}]}
    out = collect.parse_datalab(data)
    assert abs(out["삼성전자"] - 4.5) < 0.1
    assert "데이터부족" not in out
    assert collect.parse_datalab({}) == {}


def test_news_count():
    from datetime import datetime, timezone, timedelta
    now = datetime(2026, 7, 11, 12, 0, tzinfo=timezone(timedelta(hours=9)))
    data = {"items": [
        {"pubDate": "Sat, 11 Jul 2026 10:00:00 +0900"},   # 2시간 전 → 포함
        {"pubDate": "Fri, 10 Jul 2026 14:00:00 +0900"},   # 22시간 전 → 포함
        {"pubDate": "Thu, 09 Jul 2026 10:00:00 +0900"},   # 이틀 전 → 제외
        {"pubDate": "잘못된 날짜"}]}
    assert collect.count_recent_news(data, now) == 2


def test_turnover_filter():
    stocks = [
        _mk("T00001", "대금충분", f_streak=8, volume=1_000_000),      # 100억
        _mk("T00002", "대금미달", f_streak=9, volume=10_000),         # 1억
    ]
    scored = collect.score_stocks(stocks, [])
    ideas = collect.pick_ideas(scored)
    names = [s["name"] for s in ideas]
    assert "대금충분" in names and "대금미달" not in names


def test_perf_curve():
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        # d0: A를 10000원에 5선 선정, KOSPI 7000
        open(os.path.join(td, "2026-07-08.json"), "w").write(json.dumps({
            "market_date": "2026-07-08",
            "ideas": [{"code": "A", "name": "가", "price": 10000}],
            "all_stocks": [{"code": "A", "price": 10000}],
            "indices": {"KOSPI": {"value": 7000.0}}}))
        # d1: A가 10500 (+5%), KOSPI 7070 (+1%)
        open(os.path.join(td, "2026-07-09.json"), "w").write(json.dumps({
            "market_date": "2026-07-09",
            "ideas": [{"code": "A", "name": "가", "price": 10500}],
            "all_stocks": [{"code": "A", "price": 10500}],
            "indices": {"KOSPI": {"value": 7070.0}}}))
        # 오늘: A가 10500 → 11550 (+10%), KOSPI 7070→7423.5 (+5%)
        today = {"market_date": "2026-07-10", "ideas": [],
                 "all_stocks": [{"code": "A", "price": 11550}],
                 "indices": {"KOSPI": {"value": 7423.5}}}
        curve = collect.build_perf_curve(td, today)
        assert len(curve) == 3
        assert curve[0]["port"] == 100.0
        assert abs(curve[1]["port"] - 105.0) < 0.01     # +5%
        assert abs(curve[2]["port"] - 115.5) < 0.01     # x1.10 누적
        assert abs(curve[2]["kospi"] - 106.05) < 0.01   # 1.01 x 1.05
    assert collect.build_perf_curve("/없는폴더", None) == []


def test_watchlist_events():
    import notify
    data = {
        "all_stocks": [
            {"code": "005930", "name": "삼성전자", "change_pct": 6.2},
            {"code": "000660", "name": "SK하이닉스", "change_pct": 0.5}],
        "ideas": [{"code": "005930", "name": "삼성전자", "idea_days": 1}],
        "disclosures": [{"company": "SK하이닉스", "tag": "자사주 매입",
                         "sentiment": "positive"}]}
    ev = notify.watchlist_events(data, ["005930", "000660"])
    assert any("5선 진입" in x for x in ev)
    assert any("급등" in x and "+6.2%" in x for x in ev)
    assert any("호재성 공시" in x for x in ev)
    assert notify.watchlist_events(data, []) == []


def test_scan_record_and_review():
    import tempfile, os
    import closing_scan as cs
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "scans.json")
        cands = [{"code": "A", "name": "가", "price": 10000, "chg": 5.0, "notes": []},
                 {"code": "B", "name": "나", "price": 20000, "chg": 7.0, "notes": []}]
        cs.save_scan_record(cands, path=p)
        rec = json.loads(open(p, encoding="utf-8").read())
        assert len(rec) == 1 and len(rec[0]["candidates"]) == 2
        # 같은 날 재실행 → 덮어쓰기 (중복 없음)
        cs.save_scan_record(cands[:1], path=p)
        rec = json.loads(open(p, encoding="utf-8").read())
        assert len(rec) == 1 and len(rec[0]["candidates"]) == 1

        # 채점: 스캔일을 과거로 조작 후 오늘 가격으로 평가
        rec[0]["date"] = "2026-07-10"
        rec[0]["time"] = "15:04"   # 정상 시간 창 (V6.1 채점 조건)
        open(p, "w", encoding="utf-8").write(json.dumps(rec))
        stocks = [{"code": "A", "price": 10800}]      # +8%
        rv = collect.build_scan_review(p, stocks, "2026-07-11")
        assert rv and rv["date"] == "2026-07-10"
        assert abs(rv["avg_ret_pct"] - 8.0) < 0.01
        assert rv["items"][0]["code"] == "A"        # V5.7: code 동봉 (종가클릭용)
        # 오늘 날짜 스캔은 채점 제외
        rv2 = collect.build_scan_review(p, stocks, "2026-07-10")
        assert rv2 is None
    assert collect.build_scan_review("/없는파일.json", [], "2026-07-11") is None


def test_strategy_lab():
    stocks = [
        _mk("S00001", "수급왕", f_streak=9, i_streak=5),
        _mk("S00002", "가치왕", pbr=0.3, per=3.5, dvr=6.0),
        _mk("S00003", "모멘텀왕", h52=10100),
        _mk("S00004", "평범이"),
        _mk("S00005", "평범이2"),
        _mk("S00006", "평범이3"),
    ]
    scored = collect.score_stocks(stocks, [])
    strat = collect.build_strategies(scored)
    assert set(strat.keys()) == {"기본형", "수급형", "가치형", "모멘텀형", "전환형"}
    assert all(len(v) == 5 for v in strat.values())
    # 각 전략의 1위가 성향과 일치하는지
    assert strat["수급형"][0]["name"] == "수급왕"
    assert strat["가치형"][0]["name"] == "가치왕"
    # 프리셋은 순위를 "기울인다": 모멘텀형에서 모멘텀왕의 순위가 수급형에서보다 높아야 함
    def pos(k, nm):
        return [x["name"] for x in strat[k]].index(nm)
    assert pos("모멘텀형", "모멘텀왕") <= pos("수급형", "모멘텀왕")


def test_strategy_race():
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        open(os.path.join(td, "2026-07-09.json"), "w").write(json.dumps({
            "market_date": "2026-07-09",
            "strategies": {"기본형": [{"code": "A", "price": 10000}],
                           "수급형": [{"code": "B", "price": 20000}],
                           "가치형": [{"code": "A", "price": 10000}],
                           "모멘텀형": [{"code": "B", "price": 20000}]},
            "all_stocks": [{"code": "A", "price": 10000}, {"code": "B", "price": 20000}]}))
        today = {"market_date": "2026-07-10",
                 "all_stocks": [{"code": "A", "price": 11000},    # +10%
                                {"code": "B", "price": 19000}]}   # -5%
        race = collect.build_strategy_race(td, today)
        assert race is not None
        vals = {r["name"]: r["total_pct"] for r in race["rank"]}
        assert abs(vals["기본형"] - 10.0) < 0.01
        assert abs(vals["수급형"] - (-5.0)) < 0.01
        assert race["rank"][0]["name"] in ("기본형", "가치형")   # +10% 전략이 1위
        assert len(race["curves"]["기본형"]) == 2
        # 전환형: 그날 기록에 없으면 다시 뽑는다. 이 기록엔 점수·시총이 없어 빈 5선 = 100 유지
        assert vals["전환형"] == 0.0 and len(race["curves"]["전환형"]) == 2
        assert race["duel"]["days"] == 0          # 합류일(CONFIG_TURN since) 전
    assert collect.build_strategy_race("/없는폴더", None) is None


def test_turn_preset_and_duel():
    """전환형: 외국인 1~3일차에 가점, 7일부터 0점. 본 점수(flow_score)는 건드리지 않는다."""
    import tempfile, os
    t = collect.turn_flow_score
    assert t({"f_streak": 1}) == 8 and t({"f_streak": 3}) == 18
    assert t({"f_streak": 5}) == 8 and t({"f_streak": 7}) == 0 and t({"f_streak": 12}) == 0
    assert t({"f_streak": -4, "i_streak": None}) == 0            # 순매도 연속·빈 값
    assert t({"f_streak": 3, "i_streak": 3}) == 18 + 6 + collect.CONFIG["flow_both_bonus"]
    assert t({"f_streak": 9, "f_5d_amt_100m": 500}) == 5         # 대금 가점은 현행 그대로
    mk = lambda code, fs, price: {"code": code, "name": code, "price": price, "mktcap_100m": 9000,
                                  "f_streak": fs, "flow_score": min(max(fs, 0), 10) * 2,
                                  "value_score": 10, "mom_score": 0, "disc_score": 0}
    day0 = [mk("OLD", 10, 1000)] + [mk(f"N{i}", 2, 1000) for i in range(5)]
    picks = collect.pick_ideas_weighted(day0, collect.STRATEGY_PRESETS["전환형"])
    assert "OLD" not in [p["code"] for p in picks]               # 오래 산 종목은 전환형에서 밀린다
    assert collect.pick_ideas_weighted(day0, collect.STRATEGY_PRESETS["기본형"])[0]["code"] == "OLD"
    since = collect.CONFIG_TURN["since"]
    with tempfile.TemporaryDirectory() as td:
        open(os.path.join(td, since + ".json"), "w").write(json.dumps({
            "market_date": since, "all_stocks": day0,
            "strategies": {"기본형": [{"code": "OLD", "price": 1000}]}}))   # 전환형 키 없는 옛 기록
        today = {"market_date": "2099-01-01",
                 "all_stocks": [{"code": "OLD", "price": 900}] +
                               [{"code": f"N{i}", "price": 1100} for i in range(5)]}
        race = collect.build_strategy_race(td, today)
        assert race["duel"] == {"name": "전환형", "since": since, "days": 1,
                                "pct": 10.0, "base_pct": -10.0}


def test_ideas_bench():
    import tempfile, os
    def write(td, ideas_gain):
        for i in range(21):
            stocks = [{"code": f"{c:06d}", "price": 100 * (ideas_gain if c == 0 else 1.01) ** i}
                      for c in range(60)]
            open(os.path.join(td, f"2026-08-{i + 1:02d}.json"), "w").write(json.dumps({
                "all_stocks": stocks,
                "ideas": [{"code": "000000", "name": "가", "price": stocks[0]["price"]}]}))
    with tempfile.TemporaryDirectory() as td:
        write(td, 1.00)                       # 5선은 제자리, 시장은 매일 +1% → 벤치
        b = collect.build_ideas_bench(td)
        assert b["n"] == 20 and b["win"] == 0 and b["avg_pct"] < 0 and b["benched"] is True
    with tempfile.TemporaryDirectory() as td:
        write(td, 1.03)                       # 5선이 매일 시장을 이김 → 정상
        b = collect.build_ideas_bench(td)
        assert b["win"] == 20 and b["benched"] is False
    with tempfile.TemporaryDirectory() as td:   # 표본 부족이면 판정 안 함
        assert collect.build_ideas_bench(td)["benched"] is False
    with tempfile.TemporaryDirectory() as td:   # 오늘 시세를 주면 어제 5선의 오늘 결과까지 센다
        write(td, 1.00)
        today = {"market_date": "2026-08-22",
                 "all_stocks": [{"code": f"{c:06d}", "price": 100 * (1.0 if c == 0 else 1.01 ** 21)}
                                for c in range(60)]}
        b = collect.build_ideas_bench(td, today=today)
        assert b["n"] == 20 and b["win"] == 0
        # 같은 날 다시 돌려 오늘 파일이 이미 있어도 값이 같다 (오늘 파일은 재료에서 뺀다)
        today["market_date"] = "2026-08-21"
        assert collect.build_ideas_bench(td, today=today)["n"] == 20
    assert collect.turn_flow_score({"f_streak": "x", "i_streak": float("nan")}) == 0
    # 읽는 쪽: 벤치면 브리핑이 "관찰 목록"으로 낮춰 부르고, 아니면 예전 그대로
    import notify
    old_us = notify.us_market_block
    try:
        notify.us_market_block = lambda *a, **k: []       # 시험이 외부 요청을 하지 않게
        data = {"ideas": [{"code": "000000", "name": "가", "score": 50, "reasons": []}],
                "ideas_bench": {"n": 20, "win": 7, "avg_pct": -0.5, "benched": True}}
        msg = notify.build_message(data)
        assert "관찰 목록 5선" in msg and "오늘의 아이디어 5선" not in msg and "—" not in msg
        assert "관찰 목록 5선: 가" in notify.plain_text(notify.build_evening_message(data))   # V7.4 이름 링크
        data["ideas_bench"]["benched"] = False
        assert "오늘의 아이디어 5선" in notify.build_message(data)
        assert "오늘의 아이디어 5선" in notify.build_message({"ideas": data["ideas"]})   # 옛 데이터
        assert "오늘의 5선: 가" in notify.plain_text(notify.build_evening_message(data))
    finally:
        notify.us_market_block = old_us


def test_silence_radar():
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        # 3일치 히스토리: A는 평소 100만주(대금 100억), B는 평소 1만주(대금 1억=유동성 미달)
        for day in ("2026-07-07", "2026-07-08", "2026-07-09"):
            open(os.path.join(td, day+".json"), "w").write(json.dumps({
                "all_stocks": [
                    {"code": "A", "price": 10000, "volume": 1000000},
                    {"code": "B", "price": 10000, "volume": 10000}]}))
        base = collect.volume_baselines(td)
        assert "A" in base and "B" in base
        stocks = [
            {"code": "A", "name": "조용주", "price": 10000, "volume": 300000,   # 평소의 30%
             "change_pct": 0.5, "mktcap_100m": 9000},
            {"code": "B", "name": "원래한산", "price": 10000, "volume": 3000,
             "change_pct": 0.1, "mktcap_100m": 9000},                          # 유동성 미달 제외
            {"code": "C", "name": "기준없음", "price": 10000, "volume": 500000,
             "change_pct": 0.2, "mktcap_100m": 9000},                          # 히스토리 없음 제외
        ]
        cands = collect.silence_candidates(stocks, base)
        assert [c["name"] for c in cands] == ["조용주"]
        assert cands[0]["vol_ratio"] == 0.3
        # 뉴스·검색 조용 → 확정 / 뉴스 많으면 탈락
        cands[0]["news_24h"], cands[0]["trend_ratio"] = 1, 0.4
        assert len(collect.build_silence(cands)) == 1
        cands[0]["news_24h"] = 15
        assert len(collect.build_silence(cands)) == 0
    assert collect.volume_baselines("/없는폴더") == {}


def test_news_tone_analysis():
    from datetime import datetime, timezone, timedelta
    now = datetime(2026, 7, 11, 18, 0, tzinfo=timezone(timedelta(hours=9)))
    data = {"items": [
        {"title": "A사, 대규모 <b>수주</b> 계약 체결", "pubDate": "Sat, 11 Jul 2026 10:00:00 +0900"},
        {"title": "A사 소송 리스크 부각", "pubDate": "Sat, 11 Jul 2026 09:00:00 +0900"},
        {"title": "A사, 대규모 수주 계약 체결", "pubDate": "Sat, 11 Jul 2026 08:00:00 +0900"},  # 중복
        {"title": "옛날 기사", "pubDate": "Wed, 08 Jul 2026 08:00:00 +0900"}]}
    r = collect.analyze_news_items(data, now)
    assert r["count"] == 2            # 중복·옛 기사 제외
    assert r["pos"] == 1 and r["neg"] == 1
    assert "수주" in r["heads"][0]


def test_debut_detection():
    baselines = {"A": 0.5, "B": 8.0}
    stocks = [
        {"code": "A", "name": "데뷔주", "news_24h": 4, "price": 10000, "change_pct": 1.0,
         "news_pos": 3, "news_neg": 0, "news_heads": ["계약 체결"], "f_streak": 2},
        {"code": "B", "name": "원래유명", "news_24h": 12},   # 평소에도 많음 → 제외
        {"code": "C", "name": "기준없음", "news_24h": 5},    # 기준선 없음 → 제외
        {"code": "D", "name": "여전히조용", "news_24h": 1},  # 오늘도 조용 → 제외
        {"code": "E", "name": "TIGER 2차전지", "news_24h": 6},  # ETF → 제외 (V5.7)
    ]
    baselines["D"] = 0.3
    baselines["E"] = 0.2
    out = collect.detect_debuts(stocks, baselines)
    assert [d["name"] for d in out] == ["데뷔주"]
    assert out[0]["heads"] == ["계약 체결"]


def test_quadrant_verdict():
    assert "🎯" in collect.quadrant_verdict({"change_pct": 1.0, "f_streak": 5})
    assert "주도주" in collect.quadrant_verdict({"change_pct": 5.0, "f_streak": 5})
    assert "편승" in collect.quadrant_verdict({"change_pct": 6.0, "f_streak": 0})
    assert "관망" in collect.quadrant_verdict({"change_pct": 0.5, "f_streak": 0})


def test_theme_map_and_baselines():
    themes = collect.load_themes()
    assert len(themes) >= 15
    assert all(t.get("keywords") and t.get("kr") for t in themes)
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        for i, day in enumerate(("2026-07-07", "2026-07-08", "2026-07-09")):
            open(os.path.join(td, day+".json"), "w").write(json.dumps({
                "news_compass": {"theme_counts": {"원전·SMR": 3 + i}},
                "all_stocks": [{"code": "A", "news_24h": i}]}))
        tb = collect.theme_baselines(td)
        assert abs(tb["원전·SMR"] - 4.0) < 0.01
        nb = collect.news_baselines(td)
        assert abs(nb["A"] - 1.0) < 0.01


def test_compass_message_lines():
    # 주의: 반드시 고정 픽스처만 사용할 것. 실제 data.json을 읽으면
    # 저장소의 데이터 상태에 따라 결과가 달라져 수집이 차단된다 (2026-07-14 장애 원인).
    import notify
    data = {"news_compass": {
        "hot_themes": [{
            "name": "반도체·HBM", "count": 12, "mult": 4.0,
            "stocks": [
                {"name": "한미반도체", "change_pct": 3.2, "verdict": "🎯 발굴 후보"},
                {"name": "SK하이닉스", "change_pct": 1.1, "verdict": "주도주"},
            ],
        }],
        "debuts": [
            {"name": "가온칩스", "news_24h": 6, "news_pos": 3, "news_neg": 0},
            {"name": "이수페타시스", "news_24h": 5, "news_pos": 1, "news_neg": 2},
        ],
    }}
    lines = notify.compass_lines(data)
    joined = "\n".join(lines)
    assert "뉴스 나침반" in joined and "점화" in joined and "데뷔" in joined
    brief = "\n".join(notify.compass_lines(data, brief=True))
    assert "대시보드 확인" in brief
    assert notify.compass_lines({"news_compass": None}) == []
    assert notify.compass_lines({"news_compass": {"hot_themes": [], "debuts": []}}) == []

def test_sent_ledger():
    """발송 장부: 기록 후 당일 재발송 차단, 다른 날짜면 통과."""
    import notify, tempfile, os
    from pathlib import Path
    orig = notify.SENT_LOG
    try:
        with tempfile.TemporaryDirectory() as td:
            notify.SENT_LOG = Path(td) / "sent_log.json"
            assert notify.already_sent("morning") is False   # 장부 없음
            notify.mark_sent("morning")
            assert notify.already_sent("morning") is True    # 오늘 기록됨
            assert notify.already_sent("evening") is False   # 다른 모드는 무관
            # 어제 날짜로 조작하면 재발송 허용
            import json as _j
            log = _j.loads(notify.SENT_LOG.read_text(encoding="utf-8"))
            log["morning"] = "2000-01-01"
            notify.SENT_LOG.write_text(_j.dumps(log), encoding="utf-8")
            assert notify.already_sent("morning") is False
    finally:
        notify.SENT_LOG = orig


def test_send_no_retry_on_client_error():
    """400번대 설정 오류는 재시도 없이 즉시 중단 (429 제외)."""
    import notify
    calls = []
    class FakeResp:
        status_code = 400
        text = "Bad Request: chat not found"
        def json(self): return {"ok": False}
    orig_post = notify.requests.post
    notify.requests.post = lambda *a, **k: (calls.append(1), FakeResp())[1]
    orig_sleep = notify.time.sleep
    notify.time.sleep = lambda s: None
    try:
        ok = notify.send("tok", "chat", "msg", retries=3)
        assert ok is False and len(calls) == 1, f"400 오류인데 {len(calls)}회 호출"
    finally:
        notify.requests.post = orig_post
        notify.time.sleep = orig_sleep


def test_send_retries_on_server_error():
    """500번대·네트워크 오류는 지정 횟수만큼 재시도."""
    import notify
    calls = []
    class FakeResp:
        status_code = 502
        text = "Bad Gateway"
        def json(self): return {"ok": False}
    orig_post = notify.requests.post
    notify.requests.post = lambda *a, **k: (calls.append(1), FakeResp())[1]
    orig_sleep = notify.time.sleep
    notify.time.sleep = lambda s: None
    try:
        ok = notify.send("tok", "chat", "msg", retries=3)
        assert ok is False and len(calls) == 3, f"3회 재시도여야 하는데 {len(calls)}회"
    finally:
        notify.requests.post = orig_post
        notify.time.sleep = orig_sleep


def test_weekly_extra_lines():
    """주간 건강 체크 + 매월 첫 일요일 백업 리마인더."""
    import notify
    data = {"kospi_trend": [{"d": "2026-07-08", "v": 3400}, {"d": "2026-07-09", "v": 3410},
                            {"d": "2026-07-10", "v": 3405}]}
    # 7/12(첫째 주 일요일) → 건강 체크 + 백업의 날 둘 다
    out = "\n".join(notify.weekly_extra_lines(data, today="2026-07-05"))
    assert "백업의 날" in out
    # 둘째 주 이후 일요일 → 건강 체크만
    out2 = "\n".join(notify.weekly_extra_lines(data, today="2026-07-12"))
    assert "🔧 시스템" in out2 and "수집 3일" in out2 and "백업의 날" not in out2
    # 데이터 없음 → 조용히 빈 리스트에 가깝게
    out3 = notify.weekly_extra_lines({}, today="2026-07-12")
    assert all("백업의 날" not in x for x in out3)


def test_insider_watch():
    """K1 경량판: 내부자/5%룰 보고 몰림 감지."""
    discs = [
        {"company": "CJ ENM", "tag": "내부자 지분변동"},
        {"company": "CJ ENM", "tag": "내부자 지분변동"},
        {"company": "CJ ENM", "tag": "5%룰 보고"},
        {"company": "한미반도체", "tag": "내부자 지분변동"},   # 1건 → 제외
        {"company": "KB금융", "tag": "자사주 매입"},          # 다른 태그 → 무관
    ]
    out = collect.build_insider_watch(discs, min_count=2)
    assert len(out) == 1
    assert out[0]["company"] == "CJ ENM" and out[0]["count"] == 3
    assert "code" not in out[0]                       # 번호가 없던 예전 공시는 키도 없다


def test_disclosure_stock_code():
    """공시에 DART 목록의 stock_code를 남기고 (2026-10-08 키 추가), 텔레그램이 그 번호로 링크를 건다.
    예전엔 번호를 버려 그날 all_stocks 이름표에 없는 회사는 링크가 안 걸렸다."""
    import notify
    orig = collect.get_json
    collect.get_json = lambda url, **k: {"status": "000", "total_page": 1, "list": [
        {"rcept_dt": "20261008", "corp_name": "바른손이앤에이", "report_nm": "기타시장안내",
         "rcept_no": "1", "corp_cls": "K", "stock_code": "035620"},
        {"rcept_dt": "20261008", "corp_name": "비상장사", "report_nm": "감사보고서",
         "rcept_no": "2", "corp_cls": "E", "stock_code": " "}]}
    try:
        raw = collect.fetch_dart_openapi("키", days=1)
    finally:
        collect.get_json = orig
    assert raw[0]["code"] == "035620" and raw[1]["code"] == ""
    iw = collect.build_insider_watch(
        [{"company": "CJ ENM", "tag": "5%룰 보고", "code": "035760"},
         {"company": "CJ ENM", "tag": "5%룰 보고", "code": "035760"}], min_count=2)
    assert iw == [{"company": "CJ ENM", "count": 2, "code": "035760"}]
    d = collect.build_sample()
    d["all_stocks"] = []                              # 이름표에 없어도 번호로 링크
    d["disclosures"] = [{"company": "바른손이앤에이", "code": "035620", "tag": "상폐 위험",
                         "sentiment": "negative", "title": "t"}]
    d["insider_trades"], d["insider_watch"] = [], iw
    old_us = notify.us_market_block
    try:
        notify.us_market_block = lambda *a, **k: []   # 외부 요청 막기
        msg = notify.build_message(d)
    finally:
        notify.us_market_block = old_us
    assert notify.NAVER_STOCK.format("035620") in msg
    assert notify.NAVER_STOCK.format("035760") in msg


def test_graduates():
    """S12: 5선 졸업생의 이후 성과 복기."""
    import tempfile, os
    from pathlib import Path
    with tempfile.TemporaryDirectory() as td:
        # 이틀 전 5선에 있었고 지금은 없는 종목 2개
        Path(td, "2026-07-08.json").write_text(json.dumps({
            "ideas": [{"code": "AAA111", "name": "졸업A", "price": 10000},
                      {"code": "BBB222", "name": "졸업B", "price": 20000},
                      {"code": "CCC333", "name": "현역C", "price": 5000}]},
            ensure_ascii=False), encoding="utf-8")
        stocks = [{"code": "AAA111", "price": 11000},   # +10% → 아쉬움
                  {"code": "BBB222", "price": 18000},   # -10% → 잘 내보냄
                  {"code": "CCC333", "price": 5100}]
        out = collect.build_graduates(td, stocks, {"CCC333"}, "2026-07-14")
        assert len(out) == 2
        assert out[0]["code"] == "AAA111" and abs(out[0]["ret_pct"] - 10.0) < 0.01
        assert out[1]["code"] == "BBB222" and abs(out[1]["ret_pct"] + 10.0) < 0.01
        # 현역은 제외
        assert all(g["code"] != "CCC333" for g in out)


def test_weekly_graduates_and_tuning():
    """S12·S13: 주간 결산에 졸업생 복기·튜닝 제안 라인."""
    import notify
    data = {
        "graduates": [{"code": "A", "name": "졸업A", "exit_date": "2026-07-08", "ret_pct": 6.8},
                      {"code": "B", "name": "졸업B", "exit_date": "2026-07-09", "ret_pct": -4.2}],
        "strategy_race": {"rank": [{"name": "가치형", "total_pct": 12.0},
                                   {"name": "기본형", "total_pct": 9.0}]},
    }
    out = "\n".join(notify.weekly_extra_lines(data, today="2026-07-12"))
    assert "졸업생 복기" in out and "졸업A" in out and "졸업B" in out
    assert "튜닝 제안" in out and "가치형" in out and "3.0%p" in out
    # 격차가 작으면 제안 없음
    data2 = {"strategy_race": {"rank": [{"name": "가치형", "total_pct": 10.0},
                                        {"name": "기본형", "total_pct": 9.5}]}}
    out2 = "\n".join(notify.weekly_extra_lines(data2, today="2026-07-12"))
    assert "튜닝 제안" not in out2


def test_insider_briefing_line():
    """내부자 몰림(경량판)은 방향 데이터가 없을 때만 표시."""
    import notify
    d = collect.build_sample()        # 고정 픽스처 (실제 data.json 의존 금지 - 조용한 실패 방지)
    d["insider_trades"] = []          # 방향 데이터 없음 → 경량판 표시
    d["insider_watch"] = [{"company": "CJ ENM", "count": 3}]
    old_us = notify.us_market_block
    try:
        notify.us_market_block = lambda *a, **k: []       # 시험이 외부 요청을 하지 않게 (2026-09-22: stooq 무응답에 수 분씩 걸렸다)
        msg = notify.build_message(d)
        assert "내부자·대주주 신고 몰림" in msg and "CJ ENM(3건)" in notify.plain_text(msg)   # V7.4 이름 링크
        d["insider_watch"] = []
        assert "내부자·대주주" not in notify.build_message(d)
    finally:
        notify.us_market_block = old_us


def test_stale_notice():
    """침묵 정지 방어: 평일 + 데이터 옛날 → 경고 / 주말·최신이면 침묵."""
    import notify
    old = {"market_date": "2026-07-10"}
    # 화요일(2026-07-14)인데 기준일이 옛날 → 경고
    out = notify.stale_notice(old, today="2026-07-14")
    assert out and "수집되지 않았습니다" in out[0]
    # 데이터가 오늘자면 침묵
    fresh = {"market_date": "2026-07-14"}
    assert notify.stale_notice(fresh, today="2026-07-14") == []
    # 주말이면 옛날 데이터여도 침묵 (2026-07-12는 일요일)
    assert notify.stale_notice(old, today="2026-07-12") == []


def test_pulse_message():
    """점심 맥박: 5선 장중 성적·급등·관심종목이 담기고 저장은 안 함."""
    import closing_scan as cs
    orig = cs.fetch_realtime
    cs.fetch_realtime = lambda codes, chunk=20: {
        "KOSPI": {"chg": 0.42}, "KOSDAQ": {"chg": -0.15}}  # 지수 조회 목킹
    try:
        data = {
            "ideas": [{"code": "A1", "name": "아이디어원"},
                      {"code": "B2", "name": "아이디어투"}],
            "all_stocks": [{"code": "A1", "name": "아이디어원"},
                           {"code": "B2", "name": "아이디어투"},
                           {"code": "C3", "name": "급등이"}],
        }
        quotes = {"A1": {"chg": 1.9}, "B2": {"chg": -0.3}, "C3": {"chg": 8.2}}
        msg = cs.build_pulse_message(data, quotes)
        assert "장중 시황" in msg
        assert "KOSPI ▲0.42%" in msg
        assert "아이디어원 +1.9%" in msg and "아이디어투 -0.3%" in msg
        assert "급등이 +8.2%" in msg
        assert "5선 장중 평균 +0.8%" in msg
        assert "마감 집계는 저녁 요약" in msg
    finally:
        cs.fetch_realtime = orig


def test_pulse_watchlist_line():
    """점심 맥박 관심종목 특이 줄: watchlist.txt를 읽어 1군(상위 15) 중 ±3% 이상만 싣는다.
    예전엔 parse_watchlist()를 인자 없이 불러 늘 빈 목록이었다 (2026-10-08 수정)."""
    import closing_scan as cs, notify, tempfile, os
    orig_rt, orig_path = cs.fetch_realtime, notify.WATCHLIST_PATH
    cs.fetch_realtime = lambda codes, chunk=20: {}
    codes = [f"{100000 + i}" for i in range(16)]   # 16번째는 2군
    fd, path = tempfile.mkstemp(suffix=".txt")
    os.close(fd)
    try:
        Path(path).write_text("# 1군\n" + "\n".join(codes) + "\n", encoding="utf-8")
        notify.WATCHLIST_PATH = Path(path)
        data = {"all_stocks": [{"code": c, "name": f"종목{i}"} for i, c in enumerate(codes)]}
        quotes = {codes[0]: {"chg": 3.5}, codes[1]: {"chg": -4.2},
                  codes[2]: {"chg": 2.0}, codes[15]: {"chg": 4.0}}
        msg = cs.build_pulse_message(data, quotes)
        assert "관심종목 특이" in msg
        assert "종목0</a> +3.5%" in msg and "종목1</a> -4.2%" in msg
        assert "종목2<" not in msg            # 3% 미만
        assert "종목15<" not in msg           # 2군은 텔레그램 대상 아님
    finally:
        cs.fetch_realtime, notify.WATCHLIST_PATH = orig_rt, orig_path
        os.remove(path)


def test_screens():
    """조건 검색 5종: 각 검색식이 목표 종목만 잡는지."""
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as td:
        # 5일치 히스토리: 거래량·가격 (기준선용)
        for i, day in enumerate(["2026-07-07", "2026-07-08", "2026-07-09",
                                 "2026-07-10", "2026-07-11"]):
            Path(td, day + ".json").write_text(json.dumps({"all_stocks": [
                {"code": "VAC01", "price": 20000, "volume": 1_000_000},
                {"code": "PUL01", "price": 50000, "volume": 4_000_000},   # 대금 2,000억(주도주)
                {"code": "HOT01", "price": 10000, "volume": 500_000},     # 평소 대금 50억
                {"code": "STL01", "price": 30000, "volume": 300_000},
            ]}, ensure_ascii=False), encoding="utf-8")

        up20 = [10000]*19  # 20일선 아래 횡보 후 오늘 돌파
        stocks = [
            # ① 빈집털이: 당일 기관 45억+외인 18억, 20일선 돌파, 거래량 1.5배
            {"code": "VAC01", "name": "빈집주", "price": 21000, "mktcap_100m": 5000,
             "change_pct": 3.0, "volume": 1_500_000, "closes": [20800]*19 + [21000],
             "i_1d_amt_100m": 45, "f_1d_amt_100m": 18, "d1_date": "2026-07-14"},
            # ② 눌림목: 거래량 30%로 급감, 20일선 지지(이격 100%), 등락 +0.5%
            {"code": "PUL01", "name": "눌림주", "price": 50000, "mktcap_100m": 8000,
             "change_pct": 0.5, "volume": 1_200_000, "closes": [50000]*20},
            # ③ 종합 수급: +9%, 대금 평소 9배, 20일 신고가
            {"code": "HOT01", "name": "핫머니주", "price": 10900, "mktcap_100m": 2000,
             "change_pct": 9.0, "volume": 4_500_000, "closes": [10000]*19 + [10900]},
            # ④ 몰래 매집: 외인5·기관4 연속, 주가 5일 0.5%, 거래량 평소 수준
            {"code": "STL01", "name": "매집주", "price": 30100, "mktcap_100m": 4000,
             "change_pct": 0.2, "volume": 310_000, "f_streak": 5, "i_streak": 4,
             "closes": [30000]*15 + [29950, 30000, 30050, 30080, 30100]},
            # ⑤ 신고가 문앞: 52주 고점의 98.5% + 외인 5일 순매수
            {"code": "GAT01", "name": "문앞주", "price": 98500, "mktcap_100m": 9000,
             "change_pct": 1.0, "volume": 100_000, "near_52w_pct": 98.5,
             "f_5d_amt_100m": 250, "closes": [95000]*20},
            # 미끼: 아무 데도 안 걸려야 함
            {"code": "NON01", "name": "구경꾼", "price": 5000, "mktcap_100m": 800,
             "change_pct": 1.0, "volume": 50_000, "closes": [5000]*20},
        ]
        sc = collect.build_screens(stocks, td, "2026-07-14")
        assert [h["code"] for h in sc["vacancy"]] == ["VAC01"], sc["vacancy"]
        assert [h["code"] for h in sc["pullback"]] == ["PUL01"], sc["pullback"]
        assert [h["code"] for h in sc["hotmoney"]] == ["HOT01"], sc["hotmoney"]
        assert [h["code"] for h in sc["stealth"]] == ["STL01"], sc["stealth"]
        assert [h["code"] for h in sc["gate52"]] == ["GAT01"], sc["gate52"]


def test_screen_message_lines():
    """저녁 요약의 조건 검색 블록: 적중 시 표시, 없으면 침묵."""
    import notify
    data = {"screens": {"vacancy": [{"code": "A", "name": "빈집주", "why": "기관 45억"}],
                        "pullback": [], "hotmoney": [], "stealth": [], "gate52": []}}
    out = "\n".join(notify.screen_lines(data))
    assert "조건 검색 적중" in out and "빈집주" in out
    assert notify.screen_lines({"screens": {}}) == []
    assert notify.screen_lines({}) == []


def test_parse_elestock():
    """elestock 응답 파싱: 최근 N일 필터 + 증감 부호."""
    js = {"status": "000", "list": [
        {"rcept_dt": "2026-07-10", "repror": "김대표", "isu_exctv_ofcps": "대표이사",
         "sp_stock_lmp_irds_cnt": "10,000"},
        {"rcept_dt": "2026-07-08", "repror": "최부사장", "isu_exctv_ofcps": "부사장",
         "sp_stock_lmp_irds_cnt": "-5,000"},
        {"rcept_dt": "2026-05-01", "repror": "옛날사람", "isu_exctv_ofcps": "이사",
         "sp_stock_lmp_irds_cnt": "99,999"},   # 14일 밖 → 제외
        {"rcept_dt": "2026-07-09", "repror": "무변동", "isu_exctv_ofcps": "이사",
         "sp_stock_lmp_irds_cnt": "0"},        # 증감 0 → 제외
    ]}
    out = collect.parse_elestock(js, days=14, today="2026-07-15")
    assert len(out) == 2
    assert out[0]["delta"] == 10000 and out[0]["position"] == "대표이사"
    assert out[1]["delta"] == -5000
    assert collect.parse_elestock({"status": "013"}) == []


def test_aggregate_insider():
    reports = [{"date": "2026-07-10", "reporter": "김대표", "position": "대표이사", "delta": 10000},
               {"date": "2026-07-08", "reporter": "최부사장", "position": "부사장", "delta": -3000}]
    agg = collect.aggregate_insider(reports, price=50000)
    assert agg["buys"] == 1 and agg["sells"] == 1
    assert agg["net_shares"] == 7000
    assert abs(agg["net_amt_100m"] - 3.5) < 0.01
    assert "김대표(대표이사) +10,000주" in agg["people"]
    assert collect.aggregate_insider([], 1000) is None


def test_build_insider_trades():
    """공시에 뜬 회사만 조회 → 방향 집계 (fetch 목킹)."""
    stocks = [{"code": "035760", "name": "CJ ENM", "price": 70000, "change_pct": 1.0,
               "mktcap_100m": 15000},
              {"code": "005930", "name": "삼성전자", "price": 87000, "change_pct": 0.5,
               "mktcap_100m": 5000000}]
    discs = [{"company": "CJ ENM", "tag": "내부자 지분변동"}]
    fake_codes = lambda key, codes: {"035760": "00123456"}
    fake_stock = lambda key, cc: {"status": "000", "list": [
        {"rcept_dt": "2026-07-14", "repror": "김임원", "isu_exctv_ofcps": "이사",
         "sp_stock_lmp_irds_cnt": "2,000"}]}
    out = collect.build_insider_trades(stocks, "fakekey", discs, today="2026-07-15",
                                       fetch_codes=fake_codes, fetch_stock=fake_stock)
    assert len(out) == 1
    assert out[0]["name"] == "CJ ENM" and out[0]["buys"] == 1
    assert abs(out[0]["net_amt_100m"] - 1.4) < 0.01
    # 키 없으면 빈 리스트 (경량판 유지)
    assert collect.build_insider_trades(stocks, "", discs) == []


def test_insider_trades_briefing():
    """방향 데이터가 있으면 매수/매도 우세 라인, 없으면 경량판."""
    import notify
    d = collect.build_sample()        # 고정 픽스처 (실제 data.json 의존 금지 - 조용한 실패 방지)
    d["insider_trades"] = [
        {"name": "CJ ENM", "net_amt_100m": 10.7, "buys": 3, "sells": 0},
        {"name": "LG화학", "net_amt_100m": -6.6, "buys": 0, "sells": 2}]
    old_us = notify.us_market_block
    try:
        notify.us_market_block = lambda *a, **k: []       # 시험이 외부 요청을 하지 않게
        msg = notify.build_message(d)
        assert "내부자 매수 우세" in msg and "CJ ENM" in msg
        assert "내부자 매도 우세" in msg and "LG화학" in msg
        d["insider_trades"] = []
        d["insider_watch"] = [{"company": "한미반도체", "count": 2}]
        msg2 = notify.build_message(d)
        assert "신고 몰림" in msg2 and "매수 우세" not in msg2
    finally:
        notify.us_market_block = old_us


def test_build_mines():
    """지뢰탐지기: 위험 공시 누적 + 시장 신호 합산, 무고한 종목 제외."""
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as td:
        # 이력: 이틀에 걸쳐 유상증자 2회 + CB 1회
        Path(td, "2026-07-10.json").write_text(json.dumps({"disclosures": [
            {"company": "위험회사", "tag": "유상증자"},
            {"company": "위험회사", "tag": "CB 발행"}]}, ensure_ascii=False), encoding="utf-8")
        Path(td, "2026-07-14.json").write_text(json.dumps({"disclosures": [
            {"company": "위험회사", "tag": "유상증자"}]}, ensure_ascii=False), encoding="utf-8")
        stocks = [
            {"code": "BAD001", "name": "위험회사", "price": 3000, "change_pct": -2.0,
             "near_52w_pct": 45, "per": None, "dvr": 0, "volume": 100_000},
            {"code": "OK0001", "name": "건실회사", "price": 50000, "change_pct": 0.5,
             "near_52w_pct": 92, "per": 10.0, "dvr": 3.0, "volume": 2_000_000},
        ]
        today = [{"company": "위험회사", "tag": "소송 제기"}]
        mines = collect.build_mines(stocks, td, today)
        assert len(mines) == 1 and mines[0]["code"] == "BAD001"
        m = mines[0]
        # 유상증자 15×2 + CB 12 + 소송 12 + 추세붕괴 10 + 적자무배당 8 + 저유동성 5
        assert m["score"] >= 60, m
        joined = " ".join(m["reasons"])
        assert "유상증자 2회" in joined and "52주 고점" in joined


def test_mine_message_lines():
    """저녁 요약 지뢰 라인: 감지 시 표시 + 관심종목 겹침 강조."""
    import notify
    data = {"mines": [{"code": "035720", "name": "카카오", "score": 35,
                       "reasons": ["유상증자"]},
                      {"code": "900001", "name": "샘플바이오", "score": 25,
                       "reasons": ["CB 발행"]}]}
    orig = notify.WATCHLIST_PATH
    import tempfile, os
    fd, p = tempfile.mkstemp(suffix=".txt")
    os.write(fd, "035720  # 카카오\n".encode()); os.close(fd)
    notify.WATCHLIST_PATH = notify.Path(p)
    try:
        out = "\n".join(notify.mine_lines(data))
        assert "위험 신호 누적" in out and "카카오" in out
        assert "관심종목 중 지뢰 감지" in out
        assert notify.mine_lines({"mines": []}) == []
    finally:
        notify.WATCHLIST_PATH = orig
        os.unlink(p)


def _mkswing(code, name, base=10000, step=40, **kw):
    """상승 선형 종가 21일치로 정배열 스윙 후보 스텁 생성."""
    closes = [round(base + step * i) for i in range(21)]
    price = closes[-1]
    b = {"code": code, "name": name, "market": "KOSPI", "price": price,
         "change_pct": 1.0, "mktcap_100m": 50000,
         "volume": round(200 * 1e8 / price), "closes": closes,
         "f_streak": 4, "i_streak": 3, "disc_score": 0,
         "news_24h": 0, "trend_ratio": 0.5}
    b.update(kw)
    return b


def test_build_swing_score_and_plan():
    """정배열+수급+진입+유동성 만점 후보의 점수 구성과 청산 계획(손익비 2:1)."""
    s = _mkswing("SW0001", "정배열주")
    out = collect.build_swing([s], {}, [], "2026-07-16")
    assert len(out) == 1
    p = out[0]
    assert p["code"] == "SW0001"
    # 이평선 배열·추세(정배열 15 + 5일선 상승 8 = 23) + 수급(외인12+기관10=22)
    #   + 진입(5일선 밀착 20) + 유동성(200억→15) = 80
    assert p["parts"]["trend"] == 23
    assert p["parts"]["flow"] == 22
    assert p["parts"]["entry_pos"] == 20
    assert p["parts"]["liq"] == 15
    assert p["swing"] == 80
    # 청산 계획: 손절 < 진입 < 목표, 손익비 2:1
    assert p["stop"] < p["entry"] < p["target"]
    assert abs(p["target_pct"] - 2 * abs(p["stop_pct"])) < 0.15
    assert "정배열" in p["setups"] and "5일선 지지" in p["setups"]
    assert len(p["closes"]) == 20     # 미니차트용 20일


def test_build_swing_gates():
    """리스크 게이트: 지뢰·악재공시·시총미달·저유동성·상한가임박·ETF 제외."""
    good = _mkswing("GOOD01", "통과주")
    mine = _mkswing("MINE01", "지뢰주")
    bad_disc = _mkswing("BADD01", "악재주", disc_score=-8)
    small = _mkswing("SMALL1", "소형주", mktcap_100m=1000)
    illiq = _mkswing("ILLIQ1", "저유동", volume=1)          # 거래대금 미달
    limit = _mkswing("LIMIT1", "상한가임박", change_pct=25.0)
    etf = _mkswing("ETF001", "KODEX 200")                    # ETF (V5.7, 소유자 확정)
    etn = _mkswing("ETN001", "하나 CD금리투자 ETN")           # ETN (V5.7)
    bnk = _mkswing("BNK001", "BNK금융지주")                   # 오탐 방지: 일반 종목은 통과
    stocks = [good, mine, bad_disc, small, illiq, limit, etf, etn, bnk]
    out = collect.build_swing(stocks, {}, [{"code": "MINE01"}], "2026-07-16")
    codes = {p["code"] for p in out}
    assert codes == {"GOOD01", "BNK001"}, codes


def test_build_swing_absorbs_screens():
    """조건검색 5종이 셋업 태그로 흡수되는지 (동일 종목 → 스크린 라벨 부착)."""
    s = _mkswing("SW0002", "빈집털이주")
    screens = {"vacancy": [{"code": "SW0002", "name": "빈집털이주", "why": "x"}],
               "pullback": [], "hotmoney": [], "stealth": [], "gate52": []}
    out = collect.build_swing([s], screens, [], "2026-07-16")
    assert out and collect.SCREEN_LABELS["vacancy"] in out[0]["setups"]
    # 스크린 라벨이 태그보다 앞에 온다
    assert out[0]["setups"][0] == collect.SCREEN_LABELS["vacancy"]


def test_build_swing_min_score_and_overheat():
    """점수 미달(45↓)은 제외 · 당일 급등(과열)은 진입점수 감점 + 과열주의 태그."""
    # 수급·촉매 전무 + 진입 이격 큰 종목 → 45 미만
    weak = _mkswing("WEAK01", "약한후보", f_streak=0, i_streak=0)
    # 종가를 5일선에서 크게 띄워 진입 이격 → entry 2점
    weak["price"] = round(weak["closes"][-1] * 1.2)
    out = collect.build_swing([weak], {}, [], "2026-07-16")
    assert out == []
    # 과열: 당일 +18% 급등 → entry ≤5 + 과열주의
    hot = _mkswing("HOT001", "급등주", change_pct=18.0)
    out2 = collect.build_swing([hot], {}, [], "2026-07-16")
    assert out2 and out2[0]["parts"]["entry_pos"] <= 5
    assert "과열주의" in out2[0]["setups"]


def test_build_swing_review():
    """스윙 성적표: hold_days 전 후보를 현재가로 채점, 초기(기록 부족)엔 None."""
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as td:
        # 기록 부족(4일) → None
        for i, day in enumerate(("2026-07-06", "2026-07-07", "2026-07-08", "2026-07-09")):
            Path(td, day + ".json").write_text(json.dumps(
                {"swing": [{"code": "AAA", "name": "가", "entry": 10000}]},
                ensure_ascii=False), encoding="utf-8")
        stocks = [{"code": "AAA", "price": 11000}]
        assert collect.build_swing_review(td, stocks, "2026-07-16", hold_days=5) is None
        # 5일치 채우면 5일 전 후보 채점
        Path(td, "2026-07-10.json").write_text(json.dumps(
            {"swing": [{"code": "AAA", "name": "가", "entry": 10000},
                       {"code": "BBB", "name": "나", "entry": 20000}]},
            ensure_ascii=False), encoding="utf-8")
        stocks = [{"code": "AAA", "price": 11000}, {"code": "BBB", "price": 19000}]
        rv = collect.build_swing_review(td, stocks, "2026-07-16", hold_days=5)
        assert rv and rv["date"] == "2026-07-06"   # 5개 중 가장 오래된 = 5일 전
        # 그 날 후보는 AAA 하나 (entry 10000 → 11000 = +10%)
        assert rv["items"][0]["name"] == "가" and rv["items"][0]["ret_pct"] == 10.0
        assert rv["hit_rate"] == 100


def test_swing_lines():
    """저녁 브리핑 스윙 라인: 후보 있으면 TOP3 + 목표/손절, 없으면 0픽셀."""
    import notify
    data = {"swing": [
        {"name": "정배열주", "swing": 82, "setups": ["정배열", "5일선 지지"],
         "target_pct": 6.0, "stop_pct": -3.0},
        {"name": "골든주", "swing": 71, "setups": ["골든크로스"],
         "target_pct": 4.4, "stop_pct": -2.2},
        {"name": "수급주", "swing": 60, "setups": [], "target_pct": 3.0, "stop_pct": -1.5},
        {"name": "네번째", "swing": 50, "setups": [], "target_pct": 2.0, "stop_pct": -1.0}]}
    out = "\n".join(notify.swing_lines(data))
    assert "스윙 후보" in out and "정배열주" in out and "82점" in out
    assert "목표 +6.0%" in out and "손절 -3.0%" in out
    assert "네번째" not in out            # TOP3만
    assert notify.swing_lines({"swing": []}) == []   # 0픽셀
    assert notify.swing_lines({}) == []


def test_swing_in_evening_message():
    """샘플 데이터의 스윙 후보가 저녁 브리핑에 실제로 들어가고 4096자 미만."""
    import notify
    data = collect.build_sample()
    msg = notify.build_evening_message(data)
    assert "스윙 후보" in msg
    assert len(msg) < 4096


def test_clamp_telegram():
    """4096자 방어: 초과 시 줄 경계에서 잘라 태그 균형 유지 + 안내 라인."""
    import notify
    short = "짧은 메시지\n<b>굵게</b>"
    assert notify.clamp_telegram(short) == short           # 제한 이하 → 그대로
    big = "\n".join(f"<b>줄{i}</b> 내용" for i in range(600))  # 보이는 글자로도 4096 초과
    out = notify.clamp_telegram(big)
    assert len(notify.plain_text(out)) <= 4096               # V7.4: 텔레그램처럼 보이는 글자로 센다
    assert "생략" in out
    assert out.count("<b>") == out.count("</b>")            # 태그 균형 (한 줄 중간 안 끊김)
    # V7.4: 링크 주소 때문에 원문만 길고 보이는 글자는 짧으면 자르지 않는다
    linked = "\n".join(notify.stock_link(f"종목{i}", f"{i:06d}") for i in range(80))
    assert len(linked) > 4096 and notify.clamp_telegram(linked) == linked
    # 한 줄이 너무 길어 줄 경계가 없으면 서식을 빼고 보이는 글자로 자른다 (태그 조각이 남지 않게)
    one = "<b>" + "가" * 5000 + "</b>"
    cut = notify.clamp_telegram(one)
    assert "<b>" not in cut and "생략" in cut and len(notify.plain_text(cut)) <= 4096
    # 이모지는 UTF-16 2단위라 글자 수로는 안 넘어도 단위로는 넘을 수 있다. 더 긴 쪽(UTF-16)으로 센다
    emo = "\n".join(f"📈 <b>줄{i}</b>" for i in range(700))
    out = notify.clamp_telegram(emo)
    assert notify.tg_len(out) <= 4096 and "생략" in out
    one_emo = notify.clamp_telegram("📈" * 3000)
    assert notify.tg_len(one_emo) <= 4096 and "생략" in one_emo


def test_swing_exit_signal():
    """청산 신호 판정: 20일선 이탈=손절, 5일선 이탈=주의, 정배열=신호없음."""
    import notify
    assert notify.swing_exit_signal({"price": 9000, "ma5": 9500, "ma20": 9800})[0] == "stop"
    assert notify.swing_exit_signal({"price": 9600, "ma5": 9800, "ma20": 9400})[0] == "warn"
    assert notify.swing_exit_signal({"price": 10000, "ma5": 9800, "ma20": 9400}) is None
    assert notify.swing_exit_signal({"price": 9000, "ma20": None}) is None   # 데이터 없음


def test_swing_exit_lines():
    """저녁 브리핑 청산 신호: 관심종목만, 손절이 주의보다 먼저, 신호 없으면 0픽셀."""
    import notify, tempfile, os
    data = {"all_stocks": [
        {"code": "000001", "name": "손절주", "price": 9000, "ma5": 9500, "ma20": 9800},
        {"code": "000002", "name": "주의주", "price": 9600, "ma5": 9800, "ma20": 9400},
        {"code": "000003", "name": "순항주", "price": 10000, "ma5": 9800, "ma20": 9400}]}
    orig = notify.WATCHLIST_PATH
    fd, p = tempfile.mkstemp(suffix=".txt")
    os.write(fd, "000001\n000002\n000003\n".encode()); os.close(fd)
    notify.WATCHLIST_PATH = notify.Path(p)
    try:
        out = "\n".join(notify.swing_exit_lines(data))
        assert "청산 신호" in out and "손절주" in out and "주의주" in out
        assert "순항주" not in out                       # 신호 없는 종목 제외
        assert out.index("손절주") < out.index("주의주")  # 손절 먼저
        # 관심종목 비어있으면 0픽셀
        notify.WATCHLIST_PATH = notify.Path(p + "_none")
        assert notify.swing_exit_lines(data) == []
    finally:
        notify.WATCHLIST_PATH = orig
        os.unlink(p)


def test_compact_ma_fields():
    """all_stocks 축약 레코드에 청산 신호용 ma5/ma20가 실리는지."""
    data = collect.build_sample()
    withma = [s for s in data["all_stocks"] if s.get("ma20") is not None]
    assert withma, "ma20 실린 종목이 없음"
    s = withma[0]
    assert isinstance(s["ma5"], (int, float)) and isinstance(s["ma20"], (int, float))


def test_swing_in_sample_schema():
    """샘플 데이터에 스윙 후보·성적표 키가 있고 직렬화 가능."""
    data = collect.build_sample()
    assert "swing" in data and "swing_review" in data
    assert len(data["swing"]) > 0
    p = data["swing"][0]
    for k in ("code", "name", "swing", "setups", "entry", "stop", "target",
              "ma5", "ma20", "closes"):
        assert k in p, k
    assert p["stop"] < p["entry"] < p["target"]
    json.dumps(data, ensure_ascii=False)


def test_ops_log_base_day():
    """기준일 보정: 크론이 밀려 새벽에 실행되면 전날 몫으로 기록한다 (헛경보 차단, 2026-07-30)."""
    import ops_log
    from datetime import datetime, timedelta, timezone
    kst = timezone(timedelta(hours=9))
    # 00~05시 실행은 전날로 되돌린다 (7/28 밤 점검이 7/29 00:26에 실행된 실사고)
    assert ops_log.base_day(datetime(2026, 7, 29, 0, 26, tzinfo=kst)) == "2026-07-28"
    assert ops_log.base_day(datetime(2026, 7, 29, 5, 59, tzinfo=kst)) == "2026-07-28"
    # 06시부터는 그날 그대로
    assert ops_log.base_day(datetime(2026, 7, 29, 6, 0, tzinfo=kst)) == "2026-07-29"
    assert ops_log.base_day(datetime(2026, 7, 29, 21, 33, tzinfo=kst)) == "2026-07-29"
    assert ops_log.base_day(datetime(2026, 7, 29, 23, 50, tzinfo=kst)) == "2026-07-29"
    # 월·연 경계도 넘어간다
    assert ops_log.base_day(datetime(2026, 8, 1, 0, 10, tzinfo=kst)) == "2026-07-31"
    assert ops_log.base_day(datetime(2026, 1, 1, 0, 10, tzinfo=kst)) == "2025-12-31"


def test_ops_log_base_day_fixes_false_alarm():
    """7/28 실사고 재현: 보정 전엔 전부 X, 보정 후엔 전부 O가 된다."""
    import ops_log
    data = {"generated_at": "2026-07-28 21:12 KST"}
    sent = {"morning": "2026-07-28", "pulse": "2026-07-28", "evening": "2026-07-28"}
    scans = [{"date": "2026-07-28"}]
    bad = ops_log.build_record(data, sent, scans, "2026-07-29", recover="fail")
    assert bad["data_final"] is False and bad["morning"] is False and bad["scan"] is False
    good = ops_log.build_record(data, sent, scans, "2026-07-28", recover="none")
    assert good["data_final"] is True and good["morning"] is True and good["scan"] is True
    # 같은 날짜 재기록이면 오점이 정상으로 교체된다
    merged = ops_log.append_record([{"date": "2026-07-28", "recover": "fail"}], good)
    assert len(merged) == 1 and merged[0]["recover"] == "none"


def test_ops_log_valid_date():
    """기준일 인자 검증: 형식이 맞을 때만 쓰고, 아니면 자동 판정으로 돌아간다."""
    import ops_log
    assert ops_log.valid_date("2026-07-28") == "2026-07-28"
    assert ops_log.valid_date("2026-02-30") is None   # 없는 날짜
    assert ops_log.valid_date("20260728") is None
    assert ops_log.valid_date("어제") is None
    assert ops_log.valid_date("") is None
    assert ops_log.valid_date(None) is None


# ---------------------------------------------------------------------------
# V5.4) 검색식 ETF 제외 + 성적 요약
# ---------------------------------------------------------------------------

def test_screens_exclude_index_products():
    """검색식 5종 공통 ETF 제외: 같은 조건이면 개별 종목만 잡히고 ETF는 걸러진다."""
    base = {"price": 50000, "change_pct": 0.5, "mktcap_100m": 50000,
            "near_52w_pct": 98.5, "f_5d_amt_100m": 120.0}
    stocks = [
        dict(base, code="069500", name="KODEX 200"),
        dict(base, code="102110", name="TIGER 200"),
        dict(base, code="005930", name="삼성전자"),
    ]
    out = collect.build_screens(stocks, "__no_such_dir__", "2026-08-14")
    names = [h["name"] for h in out["gate52"]]
    assert "삼성전자" in names, names
    assert "KODEX 200" not in names and "TIGER 200" not in names, names


def test_is_index_product():
    assert collect.is_index_product("KODEX 미국S&P500")
    assert collect.is_index_product("TIGER 단기통안채")
    assert not collect.is_index_product("삼성전자")
    assert not collect.is_index_product("")
    assert not collect.is_index_product(None)
    # V5.7 정밀화: 접두사+공백 규칙. 브랜드로 시작하는 일반 종목은 ETF가 아니다 (오탐 실사례)
    assert not collect.is_index_product("BNK금융지주")
    import closing_scan as cs
    assert cs.is_index_product("KODEX 200") and not cs.is_index_product("BNK금융지주")


def test_screen_stats_from_fixture():
    """검색식 성적 요약: 고정 픽스처 히스토리 2일치로 다음날 승률 계산 검증."""
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        d1 = {"market_date": "2026-08-01",
              "screens": {"vacancy": [{"code": "000001", "name": "가상A"},
                                      {"code": "000002", "name": "가상B"}],
                          "gate52": []},
              "all_stocks": [{"code": "000001", "price": 100},
                             {"code": "000002", "price": 200}]}
        d2 = {"market_date": "2026-08-02", "screens": {},
              "all_stocks": [{"code": "000001", "price": 110},
                             {"code": "000002", "price": 190}]}
        for fname, doc in (("2026-08-01.json", d1), ("2026-08-02.json", d2)):
            (Path(td) / fname).write_text(
                json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        st = collect.build_screen_stats(td)
        v = st["vacancy"]
        assert v["days"] == 1 and v["hits"] == 2, st
        assert v["n1"] == 2 and v["win1"] == 1, st       # 100→110 상승, 200→190 하락
        assert st["gate52"]["hits"] == 0, st             # 빈 기록은 세지 않음
        assert collect.build_screen_stats("__no_such_dir__") == {}


def test_chase_stats_from_fixture():
    """S4 추격 통계: 스캔 급등주를 종가 추격 시 다음날 성적 집계 검증."""
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        scans = [
            {"date": "2026-08-01", "time": "15:01",
             "candidates": [{"code": "000001", "name": "가상A", "price": 99, "chg": 8.0},
                            {"code": "000002", "name": "가상B", "price": 198, "chg": 12.0}]},
            {"date": "2026-08-02", "time": "15:02", "candidates": []},   # 빈 스캔은 무시
        ]
        sp = os.path.join(td, "scans.json")
        with open(sp, "w", encoding="utf-8") as f:
            json.dump(scans, f, ensure_ascii=False)
        hd = os.path.join(td, "hist"); os.makedirs(hd)
        d1 = {"market_date": "2026-08-01",
              "all_stocks": [{"code": "000001", "price": 100},
                             {"code": "000002", "price": 200}]}
        d2 = {"market_date": "2026-08-02",
              "all_stocks": [{"code": "000001", "price": 105},
                             {"code": "000002", "price": 190}]}
        for fname, doc in (("2026-08-01.json", d1), ("2026-08-02.json", d2)):
            (Path(hd) / fname).write_text(
                json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        st = collect.build_chase_stats(sp, hd)
        # 종가 100→105 상승, 200→190 하락: 표본 2, 승 1, 평균 (5% - 5%)/2 = 0
        assert st["n"] == 2 and st["win"] == 1, st
        assert abs(st["avg_pct"] - 0.0) < 0.01, st
        assert collect.build_chase_stats("__no_file__", hd) == {}


def test_swing_stats_from_fixture():
    """V5.7 스윙 누적 통계: 회차(date) 기준 중복 제거 + 오늘 회차 합산 검증."""
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        hd = os.path.join(td, "hist"); os.makedirs(hd)
        rv1 = {"date": "2026-08-01", "hold_days": 5, "items": [
            {"name": "가", "ret_pct": 2.0}, {"name": "나", "ret_pct": -1.0}]}
        d1 = {"market_date": "2026-08-05", "swing_review": rv1}
        d2 = {"market_date": "2026-08-06", "swing_review": rv1}   # 같은 회차 반복 → 1번만
        for fn, doc in (("2026-08-05.json", d1), ("2026-08-06.json", d2)):
            (Path(hd) / fn).write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        today = {"date": "2026-08-07", "items": [{"name": "다", "ret_pct": 3.0}]}
        st = collect.build_swing_stats(hd, today)
        # 회차 2개(8/1, 8/7) · 표본 3 · 승 2 · 평균 (2 - 1 + 3)/3 = 1.33
        assert st["days"] == 2 and st["n"] == 3 and st["win"] == 2, st
        assert abs(st["avg_pct"] - 1.33) < 0.01, st
        assert collect.build_swing_stats(os.path.join(td, "없음")) == {}


def test_kill_watch_from_fixture():
    """S16 킬 스위치: 시간 무반응·거래대금 급감 판정 검증."""
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        hd = os.path.join(td, "hist"); os.makedirs(hd)
        # d1에 두 종목 포착 → d2~d4 경과 → 오늘(d5) 판정
        mk = lambda c, px, vol: {"code": c, "price": px, "volume": vol}
        d1 = {"market_date": "2026-08-03",
              "swing": [{"code": "A", "name": "무반응주", "entry": 10000},
                        {"code": "B", "name": "달린주", "entry": 20000}],
              "all_stocks": [mk("A", 10000, 100000), mk("B", 20000, 100000)]}
        rest = {"market_date": "", "swing": [], "all_stocks": []}
        for i, day in enumerate(("2026-08-03", "2026-08-04", "2026-08-05", "2026-08-06")):
            doc = d1 if i == 0 else dict(rest, market_date=day)
            (Path(hd) / f"{day}.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        today = [mk("A", 10050, 30000),    # +0.5% 무반응 + 대금 30% (양쪽 스위치)
                 mk("B", 22400, 90000)]    # +12% 잘 달림 (무혐의)
        kw = collect.build_kill_watch(hd, today, "2026-08-07")
        assert len(kw) == 1 and kw[0]["code"] == "A", kw
        assert kw[0]["days"] == 4 and set(kw[0]["flags"]) == {"time", "volume"}, kw
        # 포착 이틀째 무반응은 아직 무혐의 (시간 스위치는 4영업일부터)
        kw2 = collect.build_kill_watch(hd, today, "2026-08-05")
        assert all("time" not in k["flags"] for k in kw2), kw2
    assert collect.build_kill_watch("/없는폴더", [], "2026-08-07") == []


def test_turnflow_screen():
    """V5.9 수급 물꼬: 5일 순매도 → 당일 대량 순매수 유턴 감지."""
    import tempfile
    base = {"price": 20000, "volume": 500000, "mktcap_100m": 5000,
            "closes": [20000] * 21, "d1_date": "2026-08-24"}
    hit = dict(base, code="T00001", name="유턴주",
               f_5d_amt_100m=-120, f_1d_amt_100m=45, i_5d_amt_100m=0, i_1d_amt_100m=0)
    still_sell = dict(base, code="T00002", name="계속파는주",
                      f_5d_amt_100m=-120, f_1d_amt_100m=-10)
    always_buy = dict(base, code="T00003", name="원래사는주",
                      f_5d_amt_100m=200, f_1d_amt_100m=45)
    stale = dict(hit, code="T00004", name="수급미확정주", d1_date="2026-08-23")
    inst = dict(base, code="T00005", name="기관유턴주",
                f_5d_amt_100m=0, f_1d_amt_100m=0, i_5d_amt_100m=-80, i_1d_amt_100m=35)
    with tempfile.TemporaryDirectory() as td:
        scr = collect.build_screens([hit, still_sell, always_buy, stale, inst],
                                    td, "2026-08-24")
    codes = {h["code"] for h in scr["turnflow"]}
    assert codes == {"T00001", "T00005"}, scr["turnflow"]
    assert "유턴" in scr["turnflow"][0]["why"]


def test_research_report_parse():
    """V5.9 리포트 레이더: 네이버 리서치 목록 파서 (고정 픽스처)."""
    html_fix = """
    <table class="type_1">
    <tr><th>종목명</th><th>제목</th><th>증권사</th><th>첨부</th><th>작성일</th><th>조회수</th></tr>
    <tr>
      <td style="padding-left:10"><a href="/item/main.naver?code=005930" class="stock_item">삼성전자</a></td>
      <td><a href="company_read.naver?nid=12345&amp;page=1">HBM &amp; 파운드리, 두 개의 엔진</a></td>
      <td>미리내증권</td>
      <td class="file"><a href="x.pdf"></a></td>
      <td class="date">26.08.24</td><td class="date">1,234</td>
    </tr>
    <tr><td colspan="6">광고 배너 행 (파서가 건너뛰어야 함)</td></tr>
    <tr>
      <td><a href="/item/main.naver?code=012450">한화에어로스페이스</a></td>
      <td><a href="company_read.naver?nid=12346&amp;page=1">수주 잔고의 재평가</a></td>
      <td>가온투자증권</td>
      <td class="file"></td>
      <td class="date">26.08.22</td><td class="date">99</td>
    </tr>
    </table>"""
    rows = collect.parse_research_html(html_fix)
    assert len(rows) == 2, rows
    assert rows[0]["code"] == "005930" and rows[0]["name"] == "삼성전자"
    assert rows[0]["title"] == "HBM & 파운드리, 두 개의 엔진"      # HTML 엔티티 복원
    assert rows[0]["broker"] == "미리내증권" and rows[0]["date"] == "26.08.24"
    assert rows[0]["nid"] == "12345"
    assert collect.parse_research_html("") == []
    assert collect.parse_research_html("<html>구조가 전혀 다른 페이지</html>") == []
    # build_reports: 유니버스 필터 + 최신일만 (자기 적응형 날짜 기준)
    stocks = [{"code": "005930"}, {"code": "012450"}]
    out = collect.build_reports(rows, stocks)
    assert len(out) == 1 and out[0]["code"] == "005930", out   # 26.08.24가 최신일
    assert collect.build_reports(rows, [{"code": "000000"}]) == []
    assert collect.build_reports([], stocks) == []


def test_wave_pullback_from_fixture():
    """V6.0 파동 에너지: 급등일 대금 대비 조정 대금 비율·등급·채점 검증."""
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        hd = os.path.join(td, "hist"); os.makedirs(hd)
        # 급등일: +10%, 대금 500억 / 조정일: 대금 100억 → 비율 0.2 = tight
        mk = lambda px, vol, chg: {"code": "A", "name": "파동주", "price": px,
                                   "volume": vol, "change_pct": chg}
        seq = [("2026-08-03", mk(10000, 100000, 1.0)),                 # 평범
               ("2026-08-04", mk(11000, int(500e8/11000), 10.0)),      # 급등일 (대금 500억)
               ("2026-08-05", mk(10800, int(100e8/10800), -1.8)),      # 조정 1일차 (대금 100억)
               ("2026-08-06", mk(11200, 200000, 3.7))]                 # 다음날 +3.7% (채점)
        for day, s in seq:
            (Path(hd) / f"{day}.json").write_text(
                json.dumps({"market_date": day, "all_stocks": [s]}, ensure_ascii=False),
                encoding="utf-8")
        today = [dict(mk(10900, int(80e8/10900), -0.9), mktcap_100m=5000)]
        wp = collect.build_wave_pullback(hd, today, "2026-08-07")
        # 채점: 조정일(10800) → 다음날(11200) = +3.70%, 비율 0.2 → tight
        assert wp["stats"]["tight"]["n"] == 1, wp["stats"]
        assert abs(wp["stats"]["tight"]["avg_pct"] - 3.70) < 0.05, wp["stats"]
        # 오늘 관찰: 8/6이 급등일이 아니므로(+3.7%, 대금 미달) 후보 없음
        assert wp["watch"] == [], wp["watch"]
    # 등급 경계
    assert collect.wave_band(0.10) == "tight"
    assert collect.wave_band(0.45) == "mid"
    assert collect.wave_band(0.90) == "loose"
    assert collect.wave_band(None) is None
    assert collect.build_wave_pullback("/없는폴더", [], "2026-08-07") == {}


def test_dump_scan_and_stats():
    """V6.0 마감 투매 눌림: 역방향 스캔 조건 + scans.json 기록 + 다음날 채점."""
    import tempfile, os
    import closing_scan as cs
    universe = [
        # 재료 있음(전일 +8%) + 고가 대비 -8% 밀림 → 후보
        {"code": "100010", "name": "투매주", "price": 10000, "volume": 100000,
         "mktcap_100m": 5000, "change_pct": 8.0, "near_52w_pct": 80, "f_streak": 0},
        # 재료 없음 → 제외
        {"code": "100020", "name": "무재료주", "price": 10000, "volume": 100000,
         "mktcap_100m": 5000, "change_pct": 0.5, "near_52w_pct": 50, "f_streak": 0},
        # 재료 있으나 고가 근처 유지 → 제외 (이건 기존 강한 마감 스캔의 몫)
        {"code": "100030", "name": "강한마감주", "price": 10000, "volume": 100000,
         "mktcap_100m": 5000, "change_pct": 9.0, "near_52w_pct": 95, "f_streak": 5},
        # ETF → 제외
        {"code": "100040", "name": "KODEX 200", "price": 10000, "volume": 100000,
         "mktcap_100m": 5000, "change_pct": 0, "near_52w_pct": 99, "f_streak": 9},
        # 우선주(코드 끝자리 0 아님) → 제외 (본주의 그림자라 중복 신호)
        {"code": "100015", "name": "투매주우", "price": 10000, "volume": 100000,
         "mktcap_100m": 5000, "change_pct": 8.0, "near_52w_pct": 80, "f_streak": 0},
    ]
    # 거래대금 하한 100억을 넘겨야 한다 (10,120원 x 150만주 = 약 152억)
    quotes = {
        "100010": {"price": 10120, "high": 11000, "volume": 1500000, "chg": 1.2},  # -8.0%
        "100020": {"price": 10120, "high": 11000, "volume": 1500000, "chg": 1.2},
        "100030": {"price": 10900, "high": 11000, "volume": 1500000, "chg": 9.0},  # -0.9%
        "100040": {"price": 10120, "high": 11000, "volume": 1500000, "chg": 1.2},
        "100015": {"price": 10120, "high": 11000, "volume": 1500000, "chg": 1.2},
    }
    dumps = cs.scan_dump_candidates(universe, quotes)
    assert [c["code"] for c in dumps] == ["100010"], dumps
    assert dumps[0]["from_high"] == 8.0, dumps[0]
    assert any("전일 +8.0%" in n for n in dumps[0]["notes"]), dumps[0]["notes"]
    # 메시지에 투매 블록이 붙는지 (없으면 아예 안 붙어야 함)
    msg = cs.build_scan_message([], dumps=dumps)
    assert "마감 투매 눌림" in msg and "투매주" in msg
    assert "마감 투매 눌림" not in cs.build_scan_message([], dumps=[])
    with tempfile.TemporaryDirectory() as td:
        sp = os.path.join(td, "scans.json")
        cs.save_scan_record([], path=sp, dumps=dumps)
        rec = json.loads(open(sp, encoding="utf-8").read())
        assert rec[0]["dumps"][0]["code"] == "100010", rec
        # 채점: 기록일을 과거로 돌리고 히스토리 2일 준비
        rec[0]["date"] = "2026-08-03"
        rec[0]["time"] = "15:04"   # 정상 시간 창 (V6.1 채점 조건)
        open(sp, "w", encoding="utf-8").write(json.dumps(rec, ensure_ascii=False))
        hd = os.path.join(td, "hist"); os.makedirs(hd)
        for day, px in (("2026-08-03", 10120), ("2026-08-04", 10627)):   # +5.01%
            (Path(hd) / f"{day}.json").write_text(json.dumps(
                {"market_date": day, "all_stocks": [{"code": "100010", "price": px}]},
                ensure_ascii=False), encoding="utf-8")
        st = collect.build_dump_stats(sp, hd)
        assert st["n"] == 1 and st["win"] == 1, st
        assert abs(st["avg_pct"] - 5.01) < 0.05, st
    assert collect.build_dump_stats("/없는파일.json", "/없는폴더") == {}


def test_late_run_guards():
    """2026-08-27 실사고 회귀: 크론이 크게 밀린 실행은 스캔·채점에서 배제된다.
    (그날 종가 스캔이 다음날 01:49에 돌아 '종가를 알고 뽑은' 후보가 기록됐다)"""
    import closing_scan as cs
    import datetime as _dt
    KST = _dt.timezone(_dt.timedelta(hours=9))
    mk = lambda h, m: _dt.datetime(2026, 8, 28, h, m, tzinfo=KST)
    # 시간 창: 정상 시각은 통과, 마감 후·새벽은 차단
    assert cs.in_window(mk(15, 4), cs.SCAN_LAST) is True
    assert cs.in_window(mk(16, 40), cs.SCAN_LAST) is False
    assert cs.in_window(mk(1, 49), cs.SCAN_LAST) is False     # 새벽 실행
    assert cs.in_window(mk(12, 30), cs.PULSE_LAST) is True
    assert cs.in_window(mk(23, 5), cs.PULSE_LAST) is False
    # 자정 넘김 보정: 새벽 실행은 전날 몫으로 기록
    assert cs.base_day(mk(1, 49)) == "2026-08-27"
    assert cs.base_day(mk(15, 4)) == "2026-08-28"
    # 채점 배제 (look-ahead 차단) · 옛 기록은 하위호환 통과
    assert collect.scan_record_usable({"time": "15:04"}) is True
    assert collect.scan_record_usable({"time": "01:49"}) is False
    assert collect.scan_record_usable({"time": "17:30"}) is False
    assert collect.scan_record_usable({"date": "2026-07-10"}) is True
    # 지연 발송 머리말
    import notify
    assert notify.late_notice("morning", mk(8, 30)) == ""
    assert "지연 발송" in notify.late_notice("morning", mk(13, 29))
    # 인자 없이(실제 호출 형태로) 불러도 터지지 않아야 한다.
    # 2026-08-31 실사고: 테스트가 항상 now를 넘겨줘서 기본 경로의 NameError(KST 미정의)를
    # 못 잡았고, 그대로 배포돼 브리핑 발송이 전부 죽었다. 기본 인자 경로를 반드시 밟을 것.
    for m in ("morning", "evening", "weekly"):
        assert isinstance(notify.late_notice(m), str)
    assert notify.late_notice("없는모드") == ""


def test_zero_price_records_are_ignored():
    """2026-08-25 실사고 회귀 테스트: 가격 0짜리 불량 레코드(수집 실패한 ETN 등)가
    섞여도 돌파 국면·파동 에너지가 예외 없이 동작해야 한다.
    (당시 phase_track이 ZeroDivisionError로 통째로 죽어 기능이 사라졌음)"""
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        hd = os.path.join(td, "hist"); os.makedirs(hd)
        junk = {"code": "999990", "name": "불량 ETN", "price": 0.0,
                "volume": 0, "change_pct": -100.0, "near_52w_pct": 100.0}
        good = lambda px, vol, chg, near: {"code": "100010", "name": "정상주", "price": px,
                                           "volume": vol, "change_pct": chg,
                                           "near_52w_pct": near}
        seq = [("2026-08-03", good(10000, 100000, 1.0, 90.0)),
               ("2026-08-04", good(11000, int(500e8 / 11000), 10.0, 100.0)),
               ("2026-08-05", good(10800, int(100e8 / 10800), -1.8, 99.0)),
               ("2026-08-06", good(11200, 200000, 3.7, 100.0))]
        for day, s in seq:
            (Path(hd) / f"{day}.json").write_text(json.dumps(
                {"market_date": day, "all_stocks": [s, dict(junk)]}, ensure_ascii=False),
                encoding="utf-8")
        today = [dict(good(10900, 80000, -0.9, 98.0), mktcap_100m=5000), dict(junk)]
        pt = collect.build_phase_track(hd, today, "2026-08-07")   # 예외 없이 돌아야 한다
        wp = collect.build_wave_pullback(hd, today, "2026-08-07")
        assert isinstance(pt, dict) and isinstance(wp, dict)
        assert pt.get("chase", {}).get("n", 0) >= 1, pt          # 정상주는 정상 채점
        assert "999990" not in {w["code"] for w in pt.get("watch", [])}
        assert "999990" not in {w["code"] for w in wp.get("watch", [])}


def test_phase_track_from_fixture():
    """V5.9 돌파 국면 추적: 돌파일 판정·첫 조정 관찰·추격 성적 채점 검증."""
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        hd = os.path.join(td, "hist"); os.makedirs(hd)
        mk = lambda near, chg, px: {"code": "A", "name": "돌파주", "near_52w_pct": near,
                                    "change_pct": chg, "price": px}
        # d1 평범 → d2 돌파(첫 진입) → d3 상승 → 오늘(d4) 음봉 = 첫 조정 1일차
        seq = [("2026-08-03", mk(90.0, 1.0, 10000)),
               ("2026-08-04", mk(100.0, 5.0, 10500)),   # 돌파일
               ("2026-08-05", mk(100.5, 2.0, 10710))]   # 추격 채점: 10500→10710 = +2%
        for day, s in seq:
            (Path(hd) / f"{day}.json").write_text(
                json.dumps({"market_date": day, "all_stocks": [s]}, ensure_ascii=False),
                encoding="utf-8")
        today = [dict(mk(98.0, -1.5, 10550), mktcap_100m=5000,
                      volume=int(60e8 / 10550))]        # 오늘 음봉, 유동성 통과
        pt = collect.build_phase_track(hd, today, "2026-08-06")
        assert pt["chase"]["n"] == 1 and abs(pt["chase"]["avg_pct"] - 2.0) < 0.01, pt
        w = pt["watch"]
        assert len(w) == 1 and w[0]["code"] == "A", pt
        assert w[0]["bdays"] == 2 and w[0]["adj"] == 1, w     # 돌파 2일차 · 조정 1일차
        # ETF는 관찰 제외
        today_etf = [dict(today[0], name="KODEX 200")]
        pt2 = collect.build_phase_track(hd, today_etf, "2026-08-06")
        assert pt2["watch"] == [], pt2
    assert collect.build_phase_track("/없는폴더", [], "2026-08-06") == {}


def test_holidays_2027():
    """2027년 휴장일 선등록 검증 (2026-08-21 월력요항 기준. 12월 KRX 공지 대조 예정)."""
    import holidays_kr as h
    closed = ["2027-01-01", "2027-02-08", "2027-02-09", "2027-03-01",
              "2027-05-03", "2027-05-05", "2027-05-13", "2027-07-19",
              "2027-08-16", "2027-09-14", "2027-09-15", "2027-09-16",
              "2027-10-04", "2027-10-11", "2027-12-27", "2027-12-31"]
    for d in closed:
        assert h.closed_reason(d), f"{d} 휴장이어야 함"
    # 평일 거래일이어야 하는 날 (현충일 6/6은 일요일이라 대체 없음, 6/7 정상 거래)
    open_days = ["2027-01-04", "2027-02-10", "2027-05-04", "2027-06-07",
                 "2027-07-16", "2027-09-17", "2027-10-05", "2027-12-28", "2027-12-30"]
    for d in open_days:
        assert h.closed_reason(d) is None, f"{d} 거래일이어야 함: {h.closed_reason(d)}"
    # 주말 자동 판정 유지
    assert h.closed_reason("2027-02-06") == "주말"


def test_ichimoku_state_history_guard():
    """일목 근사: 78일(52+26) 미만이면 계산하지 않는다."""
    assert collect.ichimoku_state([100] * 77) is None
    assert collect.ichimoku_state([]) is None
    assert collect.ichimoku_state(None) is None
    assert collect.ichimoku_state([100 + i for i in range(78)]) is not None  # 경계 통과


def test_ichimoku_state_trend_direction():
    """단조 상승이면 구름 위·양운, 단조 하락이면 구름 아래·음운."""
    up = collect.ichimoku_state([100 + i for i in range(120)])
    assert up["pos"] == "above" and up["bull"] is True and up["chikou"] is True
    down = collect.ichimoku_state([300 - i for i in range(120)])
    assert down["pos"] == "below" and down["bull"] is False and down["chikou"] is False


def test_ichimoku_state_fields():
    """반환 필드의 값 범위: 두께는 0 이상, 구름 위면 하단이 현재가 아래."""
    cs = [100 + i for i in range(120)]
    s = collect.ichimoku_state(cs)
    assert set(s) == {"pos", "bull", "thick", "bot", "chikou", "fut_bot"}
    assert s["thick"] >= 0
    assert s["bot"] <= cs[-1]           # 구름 위 상태이므로 하단은 현재가 아래
    assert s["fut_bot"] >= s["bot"]     # 상승 추세면 26일 뒤 하단이 더 높다
    flat = collect.ichimoku_state([500] * 120)
    assert flat["thick"] == 0 and flat["pos"] == "inside"   # 횡보는 두께 0·구름 속


def test_ichimoku_in_chart_pack():
    """차트팩에 일목 상태가 실리고, 이력이 짧은 종목엔 안 실린다."""
    def fake_hist(code, days=120):
        n = 50 if code == "000660" else 120
        return [{"date": f"d{i}", "close": 1000 + i, "vol": 10} for i in range(n)]
    pack = collect.build_chart_pack(["005930", "000660"], {"005930": "삼성전자"},
                                    fetch_hist=fake_hist)
    assert pack["005930"]["ichimoku"]["pos"] == "above"
    assert "ichimoku" not in pack["000660"]        # 50일 = 78일 미만이라 미부착
    assert len(pack["000660"]["closes"]) == 50     # 차트는 그대로 그려진다


def test_fetch_daily_hl_maps_fields():
    """당일 시가·고가·저가 수집: 있는 필드만 싣고, 없으면 조용히 뺀다."""
    def fake_fetch(codes):
        return {
            "005930": {"price": 100, "open": 98, "high": 105, "low": 97},
            "000660": {"price": 200, "high": 210, "low": None},   # 저가 결측
            "035420": {"price": 300},                              # 전부 결측
        }
    out = collect.fetch_daily_hl(["005930", "000660", "035420"], fetch=fake_fetch)
    assert out["005930"] == {"day_open": 98, "day_high": 105, "day_low": 97}
    assert out["000660"] == {"day_high": 210}      # 결측 필드는 빠진다
    assert "035420" not in out                     # 실을 게 없으면 종목 자체가 빠진다
    assert collect.fetch_daily_hl([], fetch=lambda c: None) == {}   # 응답 없음 방어


def test_daily_hl_in_all_stocks():
    """수집한 당일 고가·저가가 all_stocks 축약 레코드까지 실려 나가는지."""
    stocks = [{"code": "005930", "name": "삼성전자", "price": 100.0,
               "mktcap_100m": 500.0, "day_open": 98.0, "day_high": 105.0,
               "day_low": 97.0},
              {"code": "000660", "name": "SK하이닉스", "price": 200.0,
               "mktcap_100m": 400.0}]
    out = collect.assemble(stocks, [], [], {}, collect.datetime.now(collect.KST))
    rec = {s["code"]: s for s in out["all_stocks"]}
    assert rec["005930"]["day_high"] == 105.0 and rec["005930"]["day_low"] == 97.0
    assert "day_high" not in rec["000660"]         # 없는 종목엔 키가 안 생긴다
    json.dumps(out, ensure_ascii=False)



def test_scan_retry_after_parse():
    """텔레그램 429 응답에서 대기 초를 뽑는다 (2026-09-08 실사고)."""
    import closing_scan as cs
    body = {"ok": False, "error_code": 429,
            "parameters": {"retry_after": 576}}
    assert cs.retry_after(body) == 576
    assert cs.retry_after({"ok": False}, 4) == 4          # 429가 아니면 기본값
    assert cs.retry_after(None, 4) == 4
    assert cs.retry_after({"parameters": {"retry_after": "x"}}, 4) == 4


def _fake_env(monkey):
    import os
    orig = {k: os.environ.get(k) for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")}
    os.environ["TELEGRAM_BOT_TOKEN"] = "tok"
    os.environ["TELEGRAM_CHAT_ID"] = "chat"
    return orig


def _restore_env(orig):
    import os
    for k, v in orig.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def test_scan_send_retries_on_429():
    """429는 서버가 알려준 초만큼 기다렸다 재시도한다 (기록·알림 유실 방지)."""
    import closing_scan as cs
    calls, slept = [], []
    class Resp429:
        status_code = 429
        text = '{"ok":false,"error_code":429}'
        def json(self): return {"ok": False, "parameters": {"retry_after": 576}}
    class RespOK:
        status_code = 200
        text = "ok"
        def json(self): return {"ok": True}
    def fake_post(*a, **k):
        calls.append(1)
        return Resp429() if len(calls) == 1 else RespOK()
    orig_post, orig_sleep = cs.requests.post, cs.time.sleep
    cs.requests.post = fake_post
    cs.time.sleep = lambda s: slept.append(s)
    env = _fake_env(None)
    try:
        assert cs.send_telegram("msg") is True
        assert len(calls) == 2, f"재시도 1회여야 하는데 호출 {len(calls)}회"
        assert slept == [576], f"576초 대기여야 하는데 {slept}"
    finally:
        cs.requests.post, cs.time.sleep = orig_post, orig_sleep
        _restore_env(env)


def test_scan_send_respects_wait_budget():
    """대기 상한을 넘는 retry_after면 기다리지 않고 포기한다 (러너 30분 제한)."""
    import closing_scan as cs
    calls, slept = [], []
    class Resp429:
        status_code = 429
        text = '{"ok":false,"error_code":429}'
        def json(self): return {"ok": False, "parameters": {"retry_after": 9999}}
    orig_post, orig_sleep = cs.requests.post, cs.time.sleep
    cs.requests.post = lambda *a, **k: (calls.append(1), Resp429())[1]
    cs.time.sleep = lambda s: slept.append(s)
    env = _fake_env(None)
    try:
        assert cs.send_telegram("msg", max_wait=600) is False
        assert len(calls) == 1 and slept == [], f"호출 {len(calls)}회 · 대기 {slept}"
    finally:
        cs.requests.post, cs.time.sleep = orig_post, orig_sleep
        _restore_env(env)


def test_scan_send_no_retry_on_client_error():
    """400번대 설정 오류는 재시도 없이 즉시 중단 (429 제외)."""
    import closing_scan as cs
    calls = []
    class Resp400:
        status_code = 400
        text = "Bad Request: chat not found"
        def json(self): return {"ok": False}
    orig_post, orig_sleep = cs.requests.post, cs.time.sleep
    cs.requests.post = lambda *a, **k: (calls.append(1), Resp400())[1]
    cs.time.sleep = lambda s: None
    env = _fake_env(None)
    try:
        assert cs.send_telegram("msg") is False
        assert len(calls) == 1, f"400 오류인데 {len(calls)}회 호출"
    finally:
        cs.requests.post, cs.time.sleep = orig_post, orig_sleep
        _restore_env(env)


# ---------------------------------------------------------------------------
# V6.6 (2026-09-14): 네이버 PC 금융 페이지 폐지 대응. 수급·차트·리서치가 JSON API로 바뀜
# ---------------------------------------------------------------------------
TREND_FIX = [
    {"itemCode": "005930", "bizdate": "20260910", "closePrice": "269,000",
     "organPureBuyQuant": "+4,266,985", "foreignerPureBuyQuant": "-5,769,453",
     "accumulatedTradingVolume": "22,517,075", "foreignerHoldRatio": "46.71%"},
    {"itemCode": "005930", "bizdate": "20260911", "closePrice": "259,500",
     "organPureBuyQuant": "-2,208,594", "foreignerPureBuyQuant": "-3,531,147",
     "accumulatedTradingVolume": "13,939,111"},
    {"itemCode": "005930", "bizdate": "20260909", "closePrice": "269,500",
     "organPureBuyQuant": "+10", "foreignerPureBuyQuant": "+2,000"},
    {"itemCode": "005930", "bizdate": "bad", "closePrice": "1"},             # 날짜 불량 → 제외
    {"itemCode": "005930", "bizdate": "20260908", "closePrice": None},        # 종가 없음 → 제외
]


def test_parse_trend_api():
    """수급 trend API: 부호·쉼표 문자열 → 숫자, 최신순 정렬, 옛 frgn 표 파서와 같은 행 형식."""
    rows = collect.parse_trend_api(TREND_FIX)
    assert [r["date"] for r in rows] == ["2026.09.11", "2026.09.10", "2026.09.09"]
    assert rows[0]["close"] == 259500.0 and rows[0]["inst"] == -2208594.0
    assert rows[0]["frgn"] == -3531147.0 and rows[0]["vol"] == 13939111.0
    assert rows[1]["inst"] == 4266985.0 and rows[2]["vol"] == 0        # 거래량 결측은 0
    assert set(rows[0]) == set(collect.parse_frgn_html(FRGN_HTML)[0])   # 행 형식 동일
    m = collect.flow_metrics(rows, price=259500)
    assert m["days"] == 3 and m["d1_date"] == "2026-09-11" and m["f_streak"] == 0
    assert collect.parse_trend_api([]) == [] and collect.parse_trend_api(None) == []
    assert collect.parse_trend_api({"trends": TREND_FIX[:1]})[0]["date"] == "2026.09.10"


def test_fetch_investor_flows_prefers_api_then_html():
    """API가 비면 옛 HTML 표를 한 번 더 시도한다 (비상용 경로)."""
    orig = collect.get_text
    try:
        collect.get_text = lambda url, **kw: FRGN_HTML
        rows = collect.fetch_investor_flows("005930", fetch_json=lambda url: TREND_FIX)
        assert rows[0]["date"] == "2026.09.11"                           # API 우선
        rows = collect.fetch_investor_flows("005930", fetch_json=lambda url: [])
        assert rows[0]["date"] == "2026.07.09"                           # 빈 API → HTML 폴백
        def boom(url):
            raise RuntimeError("timeout")
        rows = collect.fetch_investor_flows("005930", fetch_json=boom)
        assert rows[0]["date"] == "2026.07.09"                           # API 예외 → HTML 폴백
    finally:
        collect.get_text = orig


def test_fetch_price_history_chart_api():
    """차트 API: 과거→현재 정렬, days 상한, 고가·저가 동봉, 장 전 자리표시 행(거래량 0) 제거."""
    from datetime import datetime
    seen = {}
    def fake(url):
        seen["url"] = url
        return [
            {"localDate": "20260911", "closePrice": 259500.0, "openPrice": 258000.0,
             "highPrice": 261500.0, "lowPrice": 256500.0, "accumulatedTradingVolume": 13939111},
            {"localDate": "20260910", "closePrice": 269000.0, "openPrice": 269000.0,
             "highPrice": 270500.0, "lowPrice": 263500.0, "accumulatedTradingVolume": 22517075},
            {"localDate": "20260909", "closePrice": 269500.0, "accumulatedTradingVolume": 1},
            {"localDate": "20260914", "closePrice": 259500.0, "openPrice": 259500.0,
             "highPrice": 259500.0, "lowPrice": 259500.0, "accumulatedTradingVolume": 0},
        ]
    rows = collect.fetch_price_history("005930", days=120, fetch_json=fake,
                                       today=datetime(2026, 9, 14, 8, 0))
    assert [r["date"] for r in rows] == ["2026.09.09", "2026.09.10", "2026.09.11"]
    assert rows[-1]["high"] == 261500.0 and rows[-1]["low"] == 256500.0
    assert rows[-1]["vol"] == 13939111 and "close" in rows[0]
    assert "005930" in seen["url"] and "endDateTime=202609140000" in seen["url"]
    assert "startDateTime=2026" in seen["url"]
    assert collect.fetch_price_history("005930", days=2, fetch_json=fake,
                                       today=datetime(2026, 9, 14)) [0]["date"] == "2026.09.10"
    assert collect.parse_chart_api(None) == [] and collect.parse_chart_api([{"x": 1}]) == []
    # 차트팩 조립은 그대로 (종가·거래량만 싣는다)
    pack = collect.build_chart_pack(["005930"], {"005930": "삼성전자"},
                                    fetch_hist=lambda c, d=120: [
                                        {"date": f"d{i}", "close": 1000 + i, "vol": 10,
                                         "high": 1001 + i, "low": 999 + i} for i in range(120)])
    assert set(pack["005930"]) == {"name", "closes", "vols", "ichimoku"}


def test_parse_research_api():
    """리서치 API → HTML 파서와 같은 형식. 날짜는 yy.mm.dd로 맞춘다."""
    fix = [
        {"itemCode": "005930", "itemName": "삼성전자", "researchId": 96118,
         "title": "HBM &amp; 파운드리", "brokerName": "미리내증권", "writeDate": "2026-09-14"},
        {"itemCode": "012450", "itemName": "한화에어로스페이스", "researchId": 96100,
         "title": "수주 잔고", "brokerName": "가온투자증권", "writeDate": "2026-09-11"},
        {"itemCode": "", "itemName": "산업 리포트", "researchId": 1, "writeDate": "2026-09-14"},
    ]
    rows = collect.parse_research_api(fix)
    assert len(rows) == 2 and rows[0]["nid"] == "96118" and rows[0]["date"] == "26.09.14"
    assert rows[0]["title"] == "HBM & 파운드리" and rows[0]["broker"] == "미리내증권"
    assert set(rows[0]) == {"code", "name", "title", "broker", "date", "nid"}
    out = collect.build_reports(rows, [{"code": "005930"}, {"code": "012450"}])
    assert len(out) == 1 and out[0]["code"] == "005930"                  # 최신일만
    got = collect.fetch_research_reports(pages=2, page_size=30, fetch_json=lambda u: fix)
    assert len(got) == 2                                                  # 2쪽 중복 제거
    assert collect.parse_research_api(None) == []


def test_last_trading_day():
    """아침 자가복구 신선도 기준: 직전 거래일 (주말·휴장일 건너뜀)."""
    import holidays_kr
    assert holidays_kr.last_trading_day("2026-09-14") == "2026-09-11"   # 월 → 금
    assert holidays_kr.last_trading_day("2026-09-15") == "2026-09-14"   # 화 → 월
    assert holidays_kr.last_trading_day("2026-09-28") == "2026-09-23"   # 추석 연휴 뒤 월 → 수
    assert holidays_kr.last_trading_day("2026-09-25") == "2026-09-23"   # 휴장일 당일 기준도 동작
    assert len(holidays_kr.last_trading_day()) == 10                    # 기본 인자 경로 (사고 6 교훈)
    assert holidays_kr.last_trading_day("garbage").count("-") == 2       # 불량 입력도 죽지 않음


def test_bench_revival_rules():
    """V6.8 벤치 제도: 검색식 부활 판정(연속 2창 / 살아남)과 누적형 플래그. 순수 함수."""
    g = lambda n, w, a: {"n1": n, "win1": w, "avg1": a}
    # 연속: 최근 10일 창과 그 앞 10일 창이 둘 다 표본 5↑ · 승률 55%↑ · 평균 +
    assert collect.screen_revival({"n1": 12, "win1": 7, "avg1": 0.3,
                                   "w1": g(6, 4, 0.5), "w2": g(6, 4, 0.2)}) is True
    # 한 창만 좋으면 아직 아님
    assert collect.screen_revival({"n1": 12, "win1": 7, "avg1": 0.3,
                                   "w1": g(6, 4, 0.5), "w2": g(6, 2, -0.2)}) is False
    # 살아남: 최근 20일 누적 표본 10↑ · 승률 60%↑ · 평균 +1% 초과 (창 하나가 나빠도 통과)
    assert collect.screen_revival({"n1": 10, "win1": 7, "avg1": 1.4,
                                   "w1": g(5, 4, 2.0), "w2": g(5, 1, -1.0)}) is True
    assert collect.screen_revival({"n1": 10, "win1": 7, "avg1": 0.8, "w1": {}, "w2": {}}) is False
    assert collect.screen_revival({}) is False
    # 누적형(투매·조정대기): 표본 10↑ · 승률 50%↑ · 평균 +
    st = collect.bench_flags({"n": 21, "win": 7, "avg_pct": -0.49}, True)
    assert st["benched"] is True and st["revived"] is False and st["n"] == 21, st
    assert collect.bench_flags({"n": 12, "win": 7, "avg_pct": 0.6}, True)["revived"] is True
    assert collect.bench_flags({}, True) == {"benched": True, "revived": False}
    nb = collect.bench_flags({"n": 3, "win": 0, "avg_pct": -5}, False)
    assert nb["benched"] is False and nb["revived"] is False
    assert "gate52" in collect.CONFIG_BENCH["screens"] and "hotmoney" in collect.CONFIG_BENCH["screens"]


def test_screen_stats_windows_and_bench():
    """build_screen_stats가 avg1 · 최근 10일 창(w1/w2) · 벤치 플래그를 덧붙이는지 (기존 키는 그대로)."""
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        px = [100, 110, 99, 120]     # 가상A 종가: 상승 · 하락 · 상승
        for i, p in enumerate(px):
            doc = {"market_date": f"2026-08-0{i+1}",
                   "screens": {"hotmoney": [{"code": "000001", "name": "가상A"}], "vacancy": []},
                   "all_stocks": [{"code": "000001", "price": p}]}
            (Path(td) / f"2026-08-0{i+1}.json").write_text(json.dumps(doc), encoding="utf-8")
        allst = collect.build_screen_stats(td)
        st = allst["hotmoney"]
        assert st["n1"] == 3 and st["win1"] == 2 and st["hits"] == 4, st   # 마지막 날은 다음날이 없다
        assert st["w1"]["n1"] == 3 and st["w2"]["n1"] == 0, st             # 4일치는 전부 최근 10일 창
        assert abs(st["avg1"] - 7.07) < 0.05 and st["w1"]["avg1"] == st["avg1"], st
        assert st["w2"]["avg1"] is None, st
        assert st["benched"] is True and st["revived"] is False, st         # 표본 3건은 부활 조건 미달
        assert allst["vacancy"]["benched"] is False and allst["vacancy"]["revived"] is False


def test_notify_screen_lines_bench():
    """벤치 검색식은 저녁 요약에서 빠지고, 서버가 부활 판정하면 🔁 표시로 돌아온다."""
    import notify
    hits = {"hotmoney": [{"code": "A", "name": "과열주", "why": "대금 5배"}]}
    assert notify.screen_lines({"screens": hits}) == []          # 구 데이터(플래그 없음) → 기본 벤치
    assert notify.screen_lines({"screens": hits,
                                "screen_stats": {"hotmoney": {"benched": True, "revived": False}}}) == []
    out = "\n".join(notify.screen_lines({"screens": hits,
                                         "screen_stats": {"hotmoney": {"benched": True, "revived": True}}}))
    assert "과열주" in out and "🔁" in out, out
    out2 = "\n".join(notify.screen_lines({"screens": {"vacancy": [{"code": "B", "name": "빈집주", "why": "기관"}]}}))
    assert "빈집주" in out2 and "🔁" not in out2, out2


def test_scan_message_dumps_bench():
    """🩸 투매 눌림 블록: show_dumps=False면 기록만 하고 메시지엔 싣지 않는다."""
    import closing_scan as cs
    dumps = [{"name": "투매주", "price": 10000, "notes": ["전일 +8%", "고가 대비 -8%"]}]
    assert "마감 투매 눌림" in cs.build_scan_message([], dumps=dumps)
    assert "마감 투매 눌림" not in cs.build_scan_message([], dumps=dumps, show_dumps=False)


# ---------------------------------------------------------------------------
# V7.0 분기 실적 태그 + 52주 최저 + 미국 10년물 한 줄
# ---------------------------------------------------------------------------

def _fq_fixture():
    """finance/quarter 실응답 구조 (2026-09-15 삼성전자 응답을 본뜸). 202609는 컨센서스(Y)."""
    def cols(vals):
        return {k: {"value": v, "cx": None} for k, v in vals.items()}
    return {"itemCode": "000000", "financePeriodType": "quarter", "financeInfo": {
        "trTitleList": [{"isConsensus": "N", "title": "2025.06.", "key": "202506"},
                        {"isConsensus": "N", "title": "2025.09.", "key": "202509"},
                        {"isConsensus": "N", "title": "2025.12.", "key": "202512"},
                        {"isConsensus": "N", "title": "2026.03.", "key": "202603"},
                        {"isConsensus": "N", "title": "2026.06.", "key": "202606"},
                        {"isConsensus": "Y", "title": "2026.09.", "key": "202609"}],
        "rowList": [
            {"title": "매출액", "columns": cols({"202509": "860,617", "202609": "2,063,821", "202606": "1,714,995",
                                                "202506": "745,663", "202603": "1,338,734", "202512": "938,374"})},
            {"title": "영업이익", "columns": cols({"202509": "121,661", "202609": "1,131,257", "202606": "894,924",
                                                  "202506": "46,761", "202603": "572,328", "202512": "200,737"})},
            {"title": "당기순이익", "columns": cols({"202509": "122,257", "202609": "962,798", "202606": "716,245",
                                                    "202506": "51,164", "202603": "472,253", "202512": "-"})},
        ]}}


def test_parse_finance_quarter():
    q = collect.parse_finance_quarter(_fq_fixture())
    assert q["periods"] == ["2025.06", "2025.09", "2025.12", "2026.03", "2026.06"], q["periods"]  # 컨센서스 제외·오름차순
    assert q["sales"][0] == 745663.0 and q["sales"][-1] == 1714995.0
    assert q["op"][-1] == 894924.0
    assert q["net"][2] is None                      # "-" → None
    assert collect.parse_finance_quarter({}) is None
    assert collect.parse_finance_quarter({"financeInfo": {"trTitleList": [{"key": "202606"}], "rowList": []}}) is None


def test_parse_finance_quarter_trims_unreported_tail():
    """최신 분기가 아직 미발표('-')면 그 분기를 잘라내 직전 확정 분기를 최신으로 본다."""
    d = _fq_fixture()
    for r in d["financeInfo"]["rowList"]:
        r["columns"]["202606"]["value"] = "-"
    q = collect.parse_finance_quarter(d)
    assert q["periods"][-1] == "2026.03" and len(q["sales"]) == 4


def test_earnings_tag():
    q = collect.parse_finance_quarter(_fq_fixture())
    t = collect.earnings_tag(q)
    assert t["q"] == "2026.06" and t["tag"] == "growth", t
    assert t["sales_yoy"] == 130.0 and t["op_qoq"] == 56.4, t   # 1714995/745663-1, 894924/572328-1
    # 흑자 → 적자
    t2 = collect.earnings_tag({"periods": ["a", "b"], "sales": [100, 90], "op": [10, -5], "net": [None, None]})
    assert t2["tag"] == "turn_loss" and t2["op_qoq"] == -150.0 and t2["sales_yoy"] is None
    # 적자 → 흑자
    assert collect.earnings_tag({"periods": ["a", "b"], "sales": [100, 120], "op": [-10, 5], "net": []})["tag"] == "turn_profit"
    # 연속 적자
    assert collect.earnings_tag({"periods": ["a", "b"], "sales": [100, 120], "op": [-10, -5], "net": []})["tag"] == "loss"
    # 4분기뿐이면 YoY가 없어 growth 불가 (성장률만 남고 태그 None)
    q4 = {"periods": ["a", "b", "c", "d"], "sales": [100, 110, 120, 130], "op": [1, 2, 3, 4], "net": []}
    assert collect.earnings_tag(q4)["tag"] is None
    # 매출은 늘고 영업이익이 줄면 growth 아님
    q5 = {"periods": list("abcde"), "sales": [100, 110, 120, 130, 140], "op": [10, 9, 8, 7, 6], "net": []}
    assert collect.earnings_tag(q5)["tag"] is None
    assert collect.earnings_tag(None) is None and collect.earnings_tag({"periods": []}) is None


def test_update_earnings_cache():
    """오래된 순 · daily_cap 상한 · refresh_days 안이면 재요청 없음 · 유니버스 이탈 종목 정리 · earn 부착."""
    calls = []
    good = collect.parse_finance_quarter(_fq_fixture())
    def fetch(code):
        calls.append(code)
        if code == "ETF001":
            return None                      # 재무 없는 상품
        if code == "BAD":
            raise RuntimeError("boom")
        return good
    stocks = [{"code": c} for c in ("A", "B", "C", "ETF001", "BAD")]
    cache = {"items": {"A": {"asof": "2026-09-14", **good},        # 어제 받음 → 신선
                       "B": {"asof": "2026-09-01", **good},        # 2주 전 → 갱신 대상
                       "ZZZ": {"asof": "2026-09-10", **good}}}     # 유니버스 이탈 → 삭제
    cfg = dict(collect.CONFIG_EARN, daily_cap=3)
    n_ok, n_fail, n_tag = collect.update_earnings(stocks, cache, "2026-09-15", cfg=cfg, fetch=fetch,
                                                  sleep=lambda *_: None)
    assert "A" not in calls and "ZZZ" not in cache["items"], (calls, cache["items"].keys())
    assert len(calls) == 3 and calls[0] in ("C", "ETF001", "BAD"), calls   # 캐시 없는 것(0000-00-00)이 B보다 먼저
    assert cache["items"]["ETF001"] == {"asof": "2026-09-15"} if "ETF001" in calls else True
    assert n_ok + n_fail == 3
    tagged = {s["code"] for s in stocks if s.get("earn")}
    assert "A" in tagged and stocks[0]["earn"]["tag"] == "growth"
    assert "ETF001" not in tagged and cache["asof"] == "2026-09-15"


def test_build_earnings_stats(tmp_path=None):
    import tempfile
    d = Path(tempfile.mkdtemp())
    day1 = {"all_stocks": [{"code": "A", "price": 100, "earn": {"tag": "growth"}},
                           {"code": "B", "price": 100, "earn": {"tag": "growth"}},
                           {"code": "C", "price": 100}]}
    day2 = {"all_stocks": [{"code": "A", "price": 110}, {"code": "B", "price": 95}, {"code": "C", "price": 100}]}
    (d / "2026-09-14.json").write_text(json.dumps(day1), encoding="utf-8")
    (d / "2026-09-15.json").write_text(json.dumps(day2), encoding="utf-8")
    st = collect.build_earnings_stats(d)
    assert st["growth"]["n1"] == 2 and st["growth"]["win1"] == 1 and st["growth"]["avg1"] == 2.5, st
    assert st["base"]["n1"] == 3
    assert collect.build_earnings_stats(d / "none") == {}


def test_parse_integration_l52():
    data = {"totalInfos": [{"code": "highPriceOf52Weeks", "key": "52주 최고", "value": "380,000"},
                           {"code": "lowPriceOf52Weeks", "key": "52주 최저", "value": "75,300"},
                           {"code": "per", "key": "PER", "value": "11.15배"}]}
    f = collect.parse_integration(data)
    assert f["h52"] == 380000.0 and f["l52"] == 75300.0 and f["per"] == 11.15
    assert collect.parse_integration({})["l52"] is None


def test_notify_us_part_and_earn_note():
    import notify
    assert notify.us_part("미국10년물", 4.984, 0.6) == "미국10년물 4.98%▲"
    assert notify.us_part("미국10년물", 4.5, None) == "미국10년물 4.50%"
    assert notify.us_part("환율", 1387.4, -0.2) == "환율 1,387원▼"
    assert notify.us_part("나스닥", 20000, 1.23) == "나스닥 ▲1.2%"
    assert ("10usy.b", "미국10년물") in notify.US_INDICES and notify.YAHOO_MAP["10usy.b"] == "^TNX"
    assert notify.earn_note({"earn": {"tag": "growth"}}) == " · 📈실적 성장"
    assert notify.earn_note({"earn": {"tag": "turn_loss"}}) == " · 🩹적자 전환"
    assert notify.earn_note({}) == "" and notify.earn_note({"earn": {"tag": None}}) == ""


# ---------------------------------------------------------------------------
# V7.1 정규장 기준 보정 (애프터마켓 대응). 숫자는 2026-09-18 삼성전자 실측
# ---------------------------------------------------------------------------

def _trend_item(bd, close, cmp_, code="2"):
    return {"bizdate": bd, "closePrice": close, "compareToPreviousClosePrice": cmp_,
            "compareToPreviousPrice": {"code": code}, "organPureBuyQuant": "+1",
            "foreignerPureBuyQuant": "-1", "accumulatedTradingVolume": "100"}


SAMSUNG_TREND = [                      # 수급 자료: 9/14부터 종가가 애프터마켓 마지막 체결가
    _trend_item("20260917", "256,000", "2,500"),
    _trend_item("20260916", "253,500", "5,000"),
    _trend_item("20260915", "250,500", "1,500"),
    _trend_item("20260914", "248,500", "-11,000", "5"),
    _trend_item("20260911", "259,500", "-9,500", "5"),
]


def test_regular_base_and_trend_cmp():
    it = {"itemCode": "005930", "stockName": "삼성전자", "closePrice": "260,500",
          "compareToPreviousClosePrice": "8,000", "fluctuationsRatio": "3.17",
          "compareToPreviousPrice": {"code": "2"}}
    assert collect.parse_market_value_item(it, "KOSPI")["_base"] == 252500.0   # 전일 정규장 종가
    down = dict(it, compareToPreviousClosePrice="8,000", compareToPreviousPrice={"code": "5"})
    assert collect.parse_market_value_item(down, "KOSPI")["_base"] == 268500.0  # 부호 없는 하락 보정
    assert "_base" not in collect.parse_market_value_item({"itemCode": "1", "stockName": "x"}, "KOSPI")
    rows = collect.parse_trend_api(SAMSUNG_TREND)
    assert rows[0]["date"] == "2026.09.17" and rows[0]["cmp"] == 2500.0
    assert rows[3]["cmp"] == -11000.0
    unsigned = collect.parse_trend_api([_trend_item("20260914", "248,500", "11,000", "5")])
    assert unsigned[0]["cmp"] == -11000.0


def test_derive_regular_closes():
    rows = collect.parse_trend_api(SAMSUNG_TREND)
    reg = collect.derive_regular_closes(rows)
    # 30분봉 15:30 봉(정규장 종가)과 원 단위까지 일치해야 한다
    assert reg == {"2026.09.16": 253500.0, "2026.09.15": 248500.0,
                   "2026.09.14": 249000.0, "2026.09.11": 259500.0}
    assert "2026.09.17" not in reg                     # 가장 최근 날은 다음 날 행이 있어야 나온다
    split = collect.parse_trend_api([_trend_item("20260915", "50,000", "1,000"),
                                     _trend_item("20260914", "240,000", "0")])
    assert collect.derive_regular_closes(split) == {}  # 액면분할 같은 기준가 조정은 버린다
    series = collect.regular_closes_series(rows, reg)  # 과거→현재, 9/14 이후만 교체
    assert series == [259500.0, 249000.0, 248500.0, 253500.0, 256000.0]
    assert collect.regular_closes_series(rows, reg, since="2026-09-16") == \
        [259500.0, 248500.0, 250500.0, 253500.0, 256000.0]
    assert collect.regular_closes_series(rows, {}) == [r["close"] for r in reversed(rows)]


def _bar(t, o, h, lo, c, v):
    return {"localDateTime": t, "openPrice": o, "highPrice": h, "lowPrice": lo,
            "currentPrice": c, "accumulatedTradingVolume": v}


BARS_0918 = [_bar("20260918090000", 261000.0, 261000.0, 258000.0, 259500.0, 2025608),
             _bar("20260918140000", 261000.0, 262000.0, 257500.0, 261000.0, 1012782),
             _bar("20260918153000", 261000.0, 261000.0, 261000.0, 261000.0, 3650117),
             _bar("20260918160000", 261000.0, 263000.0, 250000.0, 260500.0, 999999)]  # 애프터마켓 봉


def test_parse_minute30():
    s = collect.parse_minute30(BARS_0918, "20260918")
    assert s == {"close": 261000.0, "open": 261000.0, "high": 262000.0, "low": 257500.0,
                 "vol": 2025608 + 1012782 + 3650117}           # 16:00 봉은 빠진다
    assert collect.parse_minute30(BARS_0918[:2], "20260918") is None   # 마감 단일가 봉 없음
    assert collect.parse_minute30(BARS_0918, "20260917") is None       # 다른 날
    assert collect.parse_minute30([], "20260918") is None
    assert collect.parse_minute30({"error": 1}, "20260918") is None


def test_fetch_regular_session_abort():
    calls = []

    def fj(url):
        calls.append(url)
        return []
    codes = [f"{i:06d}" for i in range(50)]
    out, fail, aborted = collect.fetch_regular_session(codes, "20260918", fetch_json=fj, delay=0)
    assert out == {} and aborted and fail == 50
    assert len(calls) == collect.CONFIG_REGULAR["abort_after"]    # 헛요청은 처음 20건에서 멈춘다
    ok, fail, aborted = collect.fetch_regular_session(
        ["005930"], "20260918", fetch_json=lambda u: BARS_0918, delay=0)
    assert ok["005930"]["close"] == 261000.0 and fail == 0 and not aborted
    assert "minute30?startDateTime=202609180900&endDateTime=202609181530" in \
        collect.MIN30_URL.format(code="005930", ymd="20260918")


def test_apply_regular_session():
    s = {"code": "005930", "price": 260500.0, "change_pct": 3.17, "volume": 14673683,
         "_base": 252500.0, "closes": [253500.0, 252500.0, 260500.0],
         "_last_close_date": "2026.09.18"}
    etf = {"code": "069500", "name": "KODEX 200", "price": 109285.0, "closes": [1, 2]}
    sess = {"005930": {"close": 261000.0, "open": 261000.0, "high": 262000.0,
                       "low": 257500.0, "vol": 14652390}}
    assert collect.apply_regular_session([s, etf], sess, "2026-09-18") == 1
    assert s["price"] == 261000.0 and s["change_pct"] == 3.37
    assert s["volume"] == 14652390 and s["day_high"] == 262000.0 and s["day_low"] == 257500.0
    assert s["closes"][-1] == 261000.0
    assert etf["price"] == 109285.0 and "day_high" not in etf
    old = {"code": "005930", "price": 1.0, "closes": [5.0], "_last_close_date": "2026.09.17"}
    collect.apply_regular_session([old], sess, "2026-09-18")
    assert old["closes"] == [5.0]              # 수급 자료에 오늘 행이 없으면 이력은 건드리지 않는다
    assert old["price"] == 261000.0 and "change_pct" not in old   # 기준가 없으면 등락률 유지
    # 등락률 기준은 수급 자료 유도값이 우선 (_base가 엉뚱해도 영향 없음)
    w = {"code": "005930", "_base": 261000.0}
    collect.apply_regular_session([w], sess, "2026-09-18",
                                  {"005930": {"2026.09.16": 1.0, "2026.09.17": 252500.0}})
    assert w["change_pct"] == 3.37


def test_add_base_close():
    rows = collect.parse_trend_api(SAMSUNG_TREND)          # 최신 행 = 9/17 (오늘 9/18 행 아직 없음)
    reg = collect.derive_regular_closes(rows)
    collect.add_base_close(reg, rows, 252500.0, "2026-09-18")
    assert reg["2026.09.17"] == 252500.0                    # 어제 정규장 종가를 기준가로 채움
    reg2 = collect.derive_regular_closes(rows)
    collect.add_base_close(reg2, rows, 999.0, "2026-09-17")  # 오늘 행이 있으면 손대지 않는다
    assert "2026.09.17" not in reg2
    reg3 = {}
    collect.add_base_close(reg3, rows, 100000.0, "2026-09-18")   # 원래 종가와 너무 다르면 버린다
    assert reg3 == {}
    assert collect.add_base_close({}, [], 1.0, "2026-09-18") == {}


def test_backfill_history_and_check():
    import tempfile
    from pathlib import Path as P
    reg = {"005930": {"2026.09.11": 259500.0, "2026.09.14": 249000.0, "2026.09.15": 248500.0}}

    def snap(day, px, **extra):
        d = {"market_date": day,
             "all_stocks": [{"code": "005930", "name": "삼성전자", "price": px, "change_pct": -4.43,
                             "volume": 17420000, "day_low": 247000.0}],
             "ideas": [{"code": "005930", "price": px}],
             "swing": [{"code": "005930", "entry": round(px), "chg": -4.43}]}
        d.update(extra)
        return d

    calls = []

    def fj(url):
        calls.append(url)
        if "20260914" in url:
            return [_bar("20260914090000", 249500.0, 254500.0, 248500.0, 250000.0, 16000000),
                    _bar("20260914153000", 249000.0, 249000.0, 249000.0, 249000.0, 560000)]
        return []
    with tempfile.TemporaryDirectory() as td:
        h = P(td)
        h.joinpath("2026-09-11.json").write_text(json.dumps(snap("2026-09-11", 259500.0)), encoding="utf-8")
        h.joinpath("2026-09-14.json").write_text(json.dumps(snap("2026-09-14", 248000.0)), encoding="utf-8")
        h.joinpath("2026-09-15.json").write_text(json.dumps(snap("2026-09-15", 250500.0)), encoding="utf-8")
        h.joinpath("2026-09-16.json").write_text(json.dumps(
            snap("2026-09-16", 253500.0, regular_session={"applied": 1})), encoding="utf-8")
        before11 = h.joinpath("2026-09-11.json").read_text(encoding="utf-8")
        logs = collect.backfill_history(h, reg, "2026-09-17", fetch_json=fj, delay=0)
        d14 = json.loads(h.joinpath("2026-09-14.json").read_text(encoding="utf-8"))
        a = d14["all_stocks"][0]
        assert a["price"] == 249000.0 and a["change_pct"] == -4.05       # 정규장 기준 -4.05%
        assert a["volume"] == 16560000 and a["day_low"] == 248500.0 and a["day_high"] == 254500.0
        assert d14["ideas"][0]["price"] == 249000.0                       # 성과 트래킹 진입가
        assert d14["swing"][0]["entry"] == 249000 and d14["swing"][0]["chg"] == -4.05
        assert d14["regular_fix"] == {"price": True, "bars": True}
        d15 = json.loads(h.joinpath("2026-09-15.json").read_text(encoding="utf-8"))
        assert d15["all_stocks"][0]["price"] == 248500.0 and d15["all_stocks"][0]["change_pct"] == -0.2
        assert d15["regular_fix"] == {"price": True, "bars_tries": 1}     # 30분봉 없음 1회째
        assert h.joinpath("2026-09-11.json").read_text(encoding="utf-8") == before11   # 시작일 전은 그대로
        d16 = json.loads(h.joinpath("2026-09-16.json").read_text(encoding="utf-8"))
        assert d16["all_stocks"][0]["price"] == 253500.0 and "regular_fix" not in d16  # V7.1 이후 기록
        assert any("2026-09-14" in x for x in logs)
        n_calls = len(calls)
        collect.backfill_history(h, reg, "2026-09-17", fetch_json=fj, delay=0)
        d15 = json.loads(h.joinpath("2026-09-15.json").read_text(encoding="utf-8"))
        assert d15["regular_fix"]["bars"] == "unavailable"                # 2회째에 포기
        assert len(calls) == n_calls + 1                                   # 9/14는 다시 안 받는다
        collect.backfill_history(h, reg, "2026-09-17", fetch_json=fj, delay=0)
        assert len(calls) == n_calls + 1                                   # 끝난 날짜는 요청 0
        # 자가 대조: 직전 기록(9/16)은 유도값이 없어 대조 0건, 9/15까지만 보면 일치
        assert collect.regular_check(h, reg, "2026-09-17") == (0, 0, "2026-09-16")
        assert collect.regular_check(h, reg, "2026-09-16") == (1, 0, "2026-09-15")
        bad = {"005930": {"2026.09.15": 250500.0 * 1.01}}
        assert collect.regular_check(h, bad, "2026-09-16") == (1, 1, "2026-09-15")


BARS_1119 = [_bar("20261119100000", 196000.0, 196500.0, 190500.0, 191000.0, 2786291),
             _bar("20261119153000", 194200.0, 196000.0, 194000.0, 195500.0, 809347),
             _bar("20261119160000", 195500.0, 196000.0, 195000.0, 195800.0, 555060),
             _bar("20261119163000", 196900.0, 196900.0, 196900.0, 196900.0, 1308870),   # 수능일 마감 단일가 봉
             _bar("20261119170000", 196600.0, 196900.0, 196000.0, 196600.0, 54375)]     # 애프터마켓 봉


def test_parse_minute30_late_close_day():
    """2026-11-19 수능일: 장이 10:00에 열고 16:30에 닫는다. 15:30 봉을 종가로 쓰면 틀린다."""
    s = collect.parse_minute30(BARS_1119, "20261119")
    assert s["close"] == 196900.0 and s["high"] == 196900.0, s       # 마감 봉 16:30, 17:00 봉은 제외
    assert s["vol"] == 2786291 + 809347 + 555060 + 1308870
    assert collect.close_bar_hhmm("20261119") == "1630" and collect.close_bar_hhmm("2026-11-19") == "1630"
    assert collect.close_bar_hhmm("20261120") == "1530"              # 평일은 그대로
    assert collect.parse_minute30(BARS_1119[:2], "20261119") is None  # 마감 봉이 없으면 확정하지 않는다
    urls = []
    collect.fetch_regular_session(["005930"], "20261119", fetch_json=lambda u: urls.append(u) or BARS_1119, delay=0)
    collect.fetch_regular_session(["005930"], "20261120", fetch_json=lambda u: urls.append(u) or [], delay=0)
    assert urls[0].endswith("endDateTime=202611191630") and urls[1].endswith("endDateTime=202611201530"), urls


def test_backfill_redo_late_close_day():
    """수능일 기록(마감 봉을 15:30으로 읽어 틀린 채 저장)을 정규장 값으로 다시 쓰고, 두 번 하지 않는다."""
    import tempfile
    from pathlib import Path as P
    reg = {"005930": {"2026.11.18": 193000.0, "2026.11.19": 196900.0}}
    d = {"market_date": "2026-11-19",
         "regular_session": {"applied": 1, "failed": 0, "failed_codes": []},
         "all_stocks": [{"code": "005930", "name": "삼성전자", "price": 195500.0, "change_pct": 1.3,
                         "volume": 2000000, "day_high": 196500.0},
                        {"code": "069500", "name": "KODEX 200", "price": 50000.0, "change_pct": 0.0}],
         "ideas": [{"code": "005930", "price": 195500.0}]}
    calls = []

    def fj(url):
        calls.append(url)
        return BARS_1119
    with tempfile.TemporaryDirectory() as td:
        f = P(td, "2026-11-19.json")
        f.write_text(json.dumps(d), encoding="utf-8")
        logs = collect.backfill_history(P(td), reg, "2026-11-20", fetch_json=fj, delay=0)
        got = json.loads(f.read_text(encoding="utf-8"))
        a, etf = got["all_stocks"]
        assert a["price"] == 196900.0 and a["change_pct"] == 2.02, a      # 196900/193000
        assert a["volume"] == 2786291 + 809347 + 555060 + 1308870 and a["day_high"] == 196900.0
        assert got["ideas"][0]["price"] == 196900.0
        assert etf["price"] == 50000.0                                     # ETF는 30분봉 대상이 아니다
        assert got["regular_session"]["late_fix"]["done"] is True and len(logs) == 1 and "2026-11-19" in logs[0]
        assert collect.regular_check(P(td), reg, "2026-11-20") == (1, 0, "2026-11-19")   # 자가 대조 통과
        n = len(calls)
        assert collect.backfill_history(P(td), reg, "2026-11-20", fetch_json=fj, delay=0) == []
        assert len(calls) == n                                             # 끝난 기록은 다시 안 받는다
        # 30분봉이 없으면 가격만 고치고 두 번까지 시도한 뒤 포기한다
        f.write_text(json.dumps(d), encoding="utf-8")
        collect.backfill_history(P(td), reg, "2026-11-20", fetch_json=lambda u: [], delay=0)
        got = json.loads(f.read_text(encoding="utf-8"))
        assert got["all_stocks"][0]["price"] == 196900.0 and got["regular_session"]["late_fix"]["done"] is False
        collect.backfill_history(P(td), reg, "2026-11-20", fetch_json=lambda u: [], delay=0)
        got = json.loads(f.read_text(encoding="utf-8"))
        assert got["regular_session"]["late_fix"] == {"price": 1, "bars": 0, "tries": 2, "done": True}
        # 수급 유도값이 아직 없으면(다음 날 자료 전) 봉만 충분해도 끝내지 않고, 봉 값으로 가격·등락률을 채운다
        f.write_text(json.dumps(d), encoding="utf-8")
        collect.backfill_history(P(td), {}, "2026-11-20", fetch_json=fj, delay=0)
        got = json.loads(f.read_text(encoding="utf-8"))
        a = got["all_stocks"][0]
        assert a["price"] == 196900.0 and a["change_pct"] == 2.03, a      # 옛 등락률 1.3에서 기준가를 되짚어 재계산 (반올림 오차 포함)
        assert got["regular_session"]["late_fix"]["done"] is False and got["regular_session"]["close_bar"] == "1630"
        # 이미 마감 봉 1630으로 저장된 기록(수정 뒤 수집분)은 다시 받지 않는다
        d2 = {**d, "regular_session": {"applied": 1, "close_bar": "1630"}}
        f.write_text(json.dumps(d2), encoding="utf-8")
        n = len(calls)
        assert collect.backfill_history(P(td), reg, "2026-11-20", fetch_json=fj, delay=0) == []
        assert len(calls) == n


def test_backfill_failed_codes_only():
    """V7.1 이후 기록은 그날 30분봉을 못 받은 종목만 다음 날 고친다 (나머지는 이미 정규장 값)."""
    import tempfile
    from pathlib import Path as P
    reg = {"012450": {"2026.09.17": 1097000.0, "2026.09.18": 1090000.0},
           "005930": {"2026.09.17": 252500.0, "2026.09.18": 999.0}}
    d = {"market_date": "2026-09-18",
         "regular_session": {"applied": 1, "failed": 1, "failed_codes": ["012450"]},
         "all_stocks": [{"code": "012450", "name": "한화에어로스페이스", "price": 1089000.0,
                         "change_pct": -0.73},
                        {"code": "005930", "name": "삼성전자", "price": 261000.0, "change_pct": 3.37}]}
    with tempfile.TemporaryDirectory() as td:
        f = P(td, "2026-09-18.json")
        f.write_text(json.dumps(d), encoding="utf-8")
        logs = collect.backfill_history(P(td), reg, "2026-09-21", fetch_json=lambda u: [], delay=0)
        got = json.loads(f.read_text(encoding="utf-8"))
        a, b = got["all_stocks"]
        assert a["price"] == 1090000.0 and a["change_pct"] == -0.64       # 실패 종목만 고침
        assert b["price"] == 261000.0                                      # 정상 종목은 그대로
        assert got["regular_session"]["failed_codes"] == [] and "regular_fix" not in got
        assert logs == ["2026-09-18 실패분 가격 1종목"]
        assert collect.backfill_history(P(td), reg, "2026-09-21", fetch_json=lambda u: [], delay=0) == []


def test_chart_pack_regular_closes():
    rows = [{"date": f"2026.07.{i:02d}", "close": 100.0 + i, "vol": 1} for i in range(1, 32)] + \
           [{"date": f"2026.08.{i:02d}", "close": 200.0, "vol": 1} for i in range(1, 11)] + \
           [{"date": "2026.09.14", "close": 248500.0, "vol": 1},
            {"date": "2026.09.15", "close": 250500.0, "vol": 1}]
    regular = {"005930": {"2026.09.14": 249000.0, "2026.09.15": 248500.0, "2026.08.01": 1.0}}
    pack = collect.build_chart_pack(["005930"], {"005930": "삼성전자"},
                                    fetch_hist=lambda c, d: rows, regular=regular)
    closes = pack["005930"]["closes"]
    assert closes[-2:] == [249000, 248500]          # 9/14 이후만 정규장 종가
    assert closes[31] == 200                        # 시작일 전 날짜는 표에 있어도 그대로
    plain = collect.build_chart_pack(["005930"], {}, fetch_hist=lambda c, d: rows)
    assert plain["005930"]["closes"][-2:] == [248500, 250500]   # regular 없으면 예전과 같다
    import tempfile
    from pathlib import Path as P
    with tempfile.TemporaryDirectory() as td:
        P(td, "2026-09-11.json").write_text(json.dumps({"all_stocks": [{"code": "005930", "price": 1.0}]}),
                                            encoding="utf-8")
        P(td, "2026-09-14.json").write_text(json.dumps({"all_stocks": [
            {"code": "005930", "price": 249000.0}, {"code": "000660", "price": 9.0}]}), encoding="utf-8")
        led = collect.history_price_ledger(P(td), ["005930"])
        assert led == {"005930": {"2026.09.14": 249000.0}}


def _with_base_env(value, fn):
    """KR_BASE_DAY를 잠시 바꿔 fn을 돌리고 원래 값으로 되돌린다 (Actions에선 늘 들어 있는 값)."""
    import os
    saved = os.environ.get("KR_BASE_DAY")
    try:
        if value is None:
            os.environ.pop("KR_BASE_DAY", None)
        else:
            os.environ["KR_BASE_DAY"] = value
        fn()
    finally:
        if saved is None:
            os.environ.pop("KR_BASE_DAY", None)
        else:
            os.environ["KR_BASE_DAY"] = saved


def test_base_day_unified():
    """B안 (2026-09-22): 네 모듈이 같은 순간을 같은 날로 센다. 06시 전 = 전날, 워크플로의 KR_BASE_DAY 우선."""
    import holidays_kr as hk, notify, ops_log, closing_scan as cs
    from datetime import datetime
    def pure():
        for h, m, want in [(3, 3, "2026-08-31"), (5, 59, "2026-08-31"), (6, 0, "2026-09-01"), (23, 50, "2026-09-01")]:
            now = datetime(2026, 9, 1, h, m, tzinfo=hk.KST)
            got = {hk.base_day(now), ops_log.base_day(now), cs.base_day(now), notify.kst_today(now)}
            assert got == {want}, (h, m, got)
        assert len(hk.base_day()) == 10 and notify.kst_today() == hk.base_day()   # 기본 인자 경로 (사고 6 교훈)
    _with_base_env(None, pure)
    def env():
        assert hk.base_day() == notify.kst_today() == "2026-09-18"
        assert hk.base_day(datetime(2026, 9, 20, 12, 0, tzinfo=hk.KST)) == "2026-09-20"   # now를 넘기면 환경변수 무시
    _with_base_env("2026-09-18", env)
    def bad():
        assert hk.base_day() != "garbage" and len(hk.base_day()) == 10                   # 형식이 틀리면 무시
    _with_base_env("garbage", bad)


def test_closed_reason_follows_base_day():
    """날짜 생략 휴장 판정이 기준일을 따른다: 금요일 몫 복구가 토요일 새벽에 돌아도 수집을 건너뛰지 않는다."""
    import holidays_kr as hk
    def fri():
        assert hk.closed_reason() is None and hk.last_trading_day() == "2026-09-17"
    _with_base_env("2026-09-18", fri)
    def eve():
        assert hk.closed_reason() is None          # 9/23 몫 수집이 9/24 추석 새벽으로 밀려도 거래일
    _with_base_env("2026-09-23", eve)
    def holiday():
        assert hk.closed_reason() == "추석 연휴"
    _with_base_env("2026-09-24", holiday)
    def sat():
        assert hk.closed_reason() == "주말"
    _with_base_env("2026-09-19", sat)


def test_is_final():
    """마감 판정 하나로 통일 (B안): 수집 시각을 날짜까지 비교해 새벽 복구 수집도 전날 마감분으로 센다."""
    import ops_log
    f = ops_log.is_final
    assert f({"market_date": "2026-08-31", "generated_at": "2026-08-31 19:14 KST"}, "2026-08-31")
    assert f({"market_date": "2026-08-31", "generated_at": "2026-09-01 01:05 KST"}, "2026-08-31")      # 새벽 복구
    assert not f({"market_date": "2026-08-31", "generated_at": "2026-08-31 14:00 KST"}, "2026-08-31")  # 장중 스냅샷
    assert not f({"market_date": "2026-08-28", "generated_at": "2026-08-28 19:14 KST"}, "2026-08-31")  # 전 거래일 데이터
    assert f({"market_date": "2026-09-18", "generated_at": "2026-09-21 07:50 KST"}, "2026-09-18")      # 월요일 아침 복구
    assert f({"generated_at": "2026-07-17 19:15 KST"}, "2026-07-17")                                   # 옛 형식
    assert not f({}, "2026-08-31") and not f(None, "2026-08-31")
    assert not f({"market_date": "2026-08-31", "generated_at": "zzzz"}, "2026-08-31")
    r = ops_log.build_record({"market_date": "2026-08-31", "generated_at": "2026-09-01 01:05 KST"},
                             {}, [], "2026-08-31")
    assert r["data_final"] is True                                                                    # 성적표에도


def test_date_cli_for_workflow():
    """update.yml이 부르는 명령줄 3종 (holidays_kr --base·--last, ops_log --final)을 실제 프로세스로 확인."""
    import json, os, subprocess, tempfile
    from pathlib import Path as P
    here = P(__file__).resolve().parent
    env = dict(os.environ, KR_BASE_DAY="2026-09-18", PYTHONIOENCODING="utf-8")
    def run(args, cwd=here):
        return subprocess.run([sys.executable, *args], cwd=cwd, env=env, capture_output=True,
                              text=True, encoding="utf-8").stdout.strip()
    assert run([str(here / "holidays_kr.py"), "--base"]) == "2026-09-18"
    assert run([str(here / "holidays_kr.py"), "--last", "2026-09-28"]) == "2026-09-23"
    assert run([str(here / "holidays_kr.py"), "--last"]) == "2026-09-17"
    with tempfile.TemporaryDirectory() as td:
        P(td, "data.json").write_text(json.dumps({"market_date": "2026-08-31",
                                                  "generated_at": "2026-09-01 01:05 KST"}), encoding="utf-8")
        assert run([str(here / "ops_log.py"), "--final", "2026-08-31"], td) == "yes"
        assert run([str(here / "ops_log.py"), "--final", "2026-09-01"], td) == "no"
        assert not P(td, "ops.json").exists()          # 판정만 하고 장부는 안 쓴다


def _find_bash():
    """환경변수가 제대로 넘어가는 bash를 찾는다 (윈도우는 Git Bash 우선, 없으면 None = 시험 건너뜀)."""
    import os, shutil, subprocess
    cands = [r"C:\Program Files\Git\bin\bash.exe"] if os.name == "nt" else []
    cands.append(shutil.which("bash"))
    for b in cands:
        if not b or not os.path.exists(b):
            continue
        try:
            r = subprocess.run([b, "-c", 'echo "$KR_PROBE"'], env=dict(os.environ, KR_PROBE="ok"),
                               capture_output=True, text=True, timeout=20)
        except Exception:
            continue
        if r.stdout.strip() == "ok":
            return b
    return None


def test_base_day_step_schedule_aware():
    """update.yml 첫 단계 "기준일 정하기"를 실제 bash로 돌린다 (2026-10-06 보완).

    예약 실행은 "예정 시각이 지난 가장 최근 날", 정시 호출·손 실행은 06시 규칙.
    10/5 휴일 야간 예비가 10/6 06:27에 시작해 10/6 몫으로 헛경보를 낸 실사고를 재현한다.
    date는 가짜 함수로 바꿔 시각을 고정한다. bash가 없으면 건너뛴다."""
    import os, subprocess, tempfile
    from pathlib import Path as P
    bash = _find_bash()
    if not bash:
        print("  (bash 없음, 기준일 단계 시험 건너뜀)")
        return
    text = (P(__file__).resolve().parent / ".github" / "workflows" / "update.yml").read_text(encoding="utf-8")
    start = text.index("- name: 기준일 정하기")
    head = text[start:text.index("run: |", start)]
    # env 줄에 오타가 나면 값이 빈 문자열이 되어 예약 실행이 조용히 06시 규칙으로 돌아간다 (검토 지적, 2026-10-06)
    assert "EVENT: ${{ github.event_name }}" in head and "SCHED: ${{ github.event.schedule }}" in head, head
    lines = text[text.index("run: |", start):].splitlines()[1:]
    body = []
    for ln in lines:
        if ln.strip() and not ln.startswith(" " * 10):
            break
        body.append(ln[10:])
    fake = ('date() { case "$*" in *yesterday*) echo "$FAKE_YDAY";; *%Y-%m-%d*) echo "$FAKE_TODAY";;'
            ' *%H*) echo "$FAKE_H";; *%M*) echo "$FAKE_M";; *) command date "$@";; esac; }\n')
    T, Y = "2026-10-06", "2026-10-05"
    cases = [  # (이벤트, 크론, 시, 분, 기대 기준일)
        ("schedule", "3 14 * * 1-5", "06", "27", Y),        # 실사고: 23:03 야간 예비가 다음 날 06:27 시작
        ("schedule", "3 14 * * 1-5", "09", "11", Y),        # 사고 5: 다음 날 09:11 시작
        ("schedule", "3 14 * * 1-5", "23", "10", T),        # 거의 정시
        ("schedule", "3 14 * * 1-5", "23", "03", T),        # 정시 경계 (-lt를 -le로 잘못 바꾸면 걸린다)
        ("schedule", "38 3 * * 1-5", "12", "40", T),        # 12:38 점심 예비
        ("schedule", "38 3 * * 1-5", "06", "30", Y),
        ("schedule", "7 6 * * 1-5", "15", "10", T),         # 15:07 스캔 예비
        ("schedule", "43 10 * * 1-5", "08", "10", Y),       # 19:43 저녁 예비가 다음 날 아침
        ("schedule", "43 10 * * 1-5", "19", "50", T),
        ("schedule", "7 9 * * 0", "07", "00", Y),           # 일요일 18:07 주간 결산이 월요일 아침
        ("schedule", "7 9 * * 0", "23", "44", T),           # 10/4처럼 같은 날 밤
        ("schedule", "28 23 * * 0-4", "08", "40", T),       # 08:28 아침 예비 (UTC 23:28)
        ("workflow_dispatch", "", "03", "00", Y),           # 정시 호출·손 실행은 06시 규칙
        ("workflow_dispatch", "", "05", "59", Y),
        ("workflow_dispatch", "", "06", "00", T),
        ("workflow_dispatch", "", "09", "05", T),           # 09가 8진수로 읽히면 bash가 죽는다
        ("schedule", "x y", "03", "00", Y),                 # 크론을 못 읽으면 06시 규칙으로
        ("schedule", "x y", "07", "00", T),
    ]
    with tempfile.TemporaryDirectory() as td:
        for ev, sched, h, m, want in cases:
            genv = P(td) / "genv"
            genv.write_text("", encoding="utf-8")
            env = dict(os.environ, EVENT=ev, SCHED=sched, FAKE_H=h, FAKE_M=m, FAKE_TODAY=T, FAKE_YDAY=Y,
                       GITHUB_ENV=str(genv))
            r = subprocess.run([bash, "-e", "-c", fake + "\n".join(body)], env=env, capture_output=True,
                               text=True, encoding="utf-8", timeout=30)
            got = genv.read_text(encoding="utf-8").strip()
            assert r.returncode == 0, (ev, sched, h, m, r.stderr[-300:])
            assert got == f"KR_BASE_DAY={want}", (ev, sched, h, m, got)


def test_stock_link_and_name_index():
    """V7.4 텔레그램 종목 링크: 6자리 번호(영문 섞인 새 번호 포함)면 네이버 증권 휴대폰 주소 링크,
    아니면 이름만. 이름의 특수문자(KT&G)는 이스케이프."""
    import notify
    assert notify.stock_link("삼성전자", "005930") == \
        '<a href="https://m.stock.naver.com/domestic/stock/005930/total">삼성전자</a>'
    assert "/0126Z0/total" in notify.stock_link("삼성에피스홀딩스", "0126Z0")
    assert notify.stock_link("KT&G", "033780").endswith(">KT&amp;G</a>")
    assert notify.stock_link("KT&G") == "KT&amp;G"              # 번호 없음
    assert notify.stock_link("이상한", "12345") == "이상한"       # 5자리
    assert notify.stock_link("이상한", "abc123") == "이상한"      # 소문자
    idx = notify.name_index({"all_stocks": [{"code": "005930", "name": "삼성전자"},
                                            {"code": "", "name": "빈번호"}]})
    assert idx == {"삼성전자": "005930"}
    assert "/005930/" in notify.stock_link("삼성전자", index=idx)
    assert notify.stock_link("없는회사", index=idx) == "없는회사"
    assert notify.name_index({}) == {} and notify.name_index(None) == {}
    assert notify.plain_text('<b>KT&amp;G</b> <a href="x">링크</a>') == "KT&G 링크"


class _TgResp:
    """V7.4 시험용 텔레그램 가짜 응답."""
    def __init__(self, status, text):
        self.status_code, self.text = status, text
    def json(self): return {"ok": self.status_code == 200}


def _tg_fake_post(sent, reject_plain=False):
    """HTML 서식이면 거부(can't parse entities), 보통 글이면 성공(reject_plain이면 그것도 거부)하는 가짜 post."""
    bad = _TgResp(400, "Bad Request: can't parse entities: Unsupported start tag \"x\" at byte offset 3")
    def post(url, json=None, timeout=None):
        sent.append(json)
        return bad if ("parse_mode" in json or reject_plain) else _TgResp(200, "ok")
    return post


def test_send_parse_reject_fallback():
    """V7.4: 서식 거부(can't parse entities)면 서식을 뺀 보통 글로 한 번 더 보낸다.
    재시도 횟수와 별개이고, 보통 글도 거부되면 거기서 끝난다 (무한 재발송 없음).
    종가 스캔·맥박 발송(closing_scan.send_telegram)도 같은 함수(notify.tg_post)를 쓴다."""
    import notify
    import closing_scan as cs
    sent = []
    orig_post, orig_sleep = notify.requests.post, notify.time.sleep
    notify.requests.post, notify.time.sleep = _tg_fake_post(sent), (lambda s: None)
    env = _fake_env(None)
    try:
        assert notify.send("tok", "chat", '<b>KT&amp;G</b> <a href="x">링크</a>', retries=1) is True
        assert len(sent) == 2 and "parse_mode" not in sent[1]
        assert sent[1]["text"] == "KT&G 링크"
        sent.clear()
        assert cs.send_telegram("<b>F&amp;F</b>", retries=1) is True
        assert len(sent) == 2 and sent[1]["text"] == "F&F" and "parse_mode" not in sent[1]
        sent.clear()
        notify.requests.post = _tg_fake_post(sent, reject_plain=True)
        assert notify.send("tok", "chat", "<b>x</b>", retries=3) is False
        assert len(sent) == 2, f"서식 거부 뒤 보통 글까지 거부되면 2회여야 하는데 {len(sent)}회"
    finally:
        notify.requests.post, notify.time.sleep = orig_post, orig_sleep
        _restore_env(env)


def test_message_stock_links():
    """V7.4: 아침·저녁·주간·종가 스캔·맥박 메시지의 종목 이름에 링크가 걸리고,
    회사 이름만 있는 공시는 이름표로 찾아 걸며, 유니버스 밖 회사는 이름만 남는다. 이중 이스케이프 없음."""
    import notify
    import closing_scan as cs
    data = {
        "market_date": "2026-10-06", "indices": {},
        "all_stocks": [{"code": "005930", "name": "삼성전자", "price": 1000, "change_pct": 9.0},
                       {"code": "033780", "name": "KT&G", "price": 100, "change_pct": 1.0},
                       {"code": "000660", "name": "SK하이닉스", "price": 500, "change_pct": 0.5}],
        "ideas": [{"code": "005930", "name": "삼성전자", "score": 60, "reasons": ["외국인 순매수"],
                   "idea_days": 1}],
        "disclosures": [{"company": "KT&G", "tag": "배당결정", "sentiment": "positive"},
                        {"company": "유니버스밖", "tag": "유상증자", "sentiment": "negative"}],
        "insider_trades": [{"code": "000660", "name": "SK하이닉스", "net_amt_100m": 12.5}],
        "swing": [{"code": "000660", "name": "SK하이닉스", "swing": 70, "setups": [],
                   "target_pct": 5, "stop_pct": -3}],
        "mines": [{"code": "033780", "name": "KT&G", "score": 40, "reasons": ["적자"]}],
        "graduates": [{"code": "005930", "name": "삼성전자", "ret_pct": 5.0},
                      {"code": "000660", "name": "SK하이닉스", "ret_pct": -4.0}],
    }
    link = lambda code, name: f'/{code}/total">{name}</a>'
    old_us, old_wl = notify.us_market_block, notify.WATCHLIST_PATH
    notify.us_market_block = lambda *a, **k: []        # 시험이 외부 요청을 하지 않게
    notify.WATCHLIST_PATH = Path(__file__).resolve().parent / "_없는_관심종목_시험용.txt"
    try:
        am = notify.build_message(data)
        assert link("005930", "삼성전자") in am
        assert link("033780", "KT&amp;G") + "(배당결정)" in am     # 공시는 이름표로 찾아 건다
        assert "유니버스밖(유상증자)" in am                          # 못 찾으면 이름만
        assert link("000660", "SK하이닉스") in am                   # 내부자
        pm = notify.build_evening_message(data)
        assert link("005930", "삼성전자") in pm and link("000660", "SK하이닉스") in pm
        assert link("033780", "KT&amp;G") in pm                     # 위험 신호
        wk = "\n".join(notify.weekly_extra_lines(data, today="2026-10-11"))
        assert link("005930", "삼성전자") in wk and link("000660", "SK하이닉스") in wk
        wl = notify.watchlist_lines(data, ["033780"])
        assert link("033780", "KT&amp;G") in wl[0] and "&amp;amp;" not in wl[0]
        ev = "\n".join(notify.watchlist_events(data, ["005930", "033780"]))   # 이스케이프가 함수 안으로 옮겨졌다
        assert link("005930", "삼성전자") + " · 오늘의 5선 진입!" in ev
        assert link("033780", "KT&amp;G") + " · 호재성 공시: 배당결정" in ev and "&amp;amp;" not in ev
        # 이름만 있는 자리: 뉴스 나침반 테마 종목(이름표로 찾음)·데뷔, 내부자 관심 회사
        nc = dict(data, insider_trades=[], insider_watch=[{"company": "KT&G", "count": 3}],
                  news_compass={"hot_themes": [{"name": "반도체", "count": 5, "mult": 3,
                                                "stocks": [{"name": "SK하이닉스", "change_pct": 1.0,
                                                            "verdict": "주도주"}]}],
                                "debuts": [{"code": "005930", "name": "삼성전자", "news_24h": 6}]})
        am2 = notify.build_message(nc)
        assert link("000660", "SK하이닉스") + " +1.0%" in am2 and link("005930", "삼성전자") + "(6건)" in am2
        assert link("033780", "KT&amp;G") + "(3건)" in am2
        # 주간 결산 최다 선정 (V7.4 검토에서 빠진 자리로 지적됨)
        import tempfile
        wkd = dict(data, performance={"days": 3, "summary": {"avg_ret_pct": 1.0},
                                      "records": [{"date": "2026-10-06", "avg_ret_pct": 1.0,
                                                   "ideas": [{"code": "005930", "name": "삼성전자"}]}]})
        with tempfile.TemporaryDirectory() as td:
            wm = notify.build_weekly_message(wkd, hist_dir=td)
        assert "최다 선정: <a href=" in wm and link("005930", "삼성전자") + "(1회)" in wm
        for msg in (am, pm, wk, am2, wm):
            assert msg.count("<a ") == msg.count("</a>") and "&amp;amp;" not in msg
    finally:
        notify.us_market_block, notify.WATCHLIST_PATH = old_us, old_wl
    old_map = notify.load_us_map
    notify.load_us_map = lambda: [{"us": "x", "us_name": "A&B", "theme": "R&D",
                                   "kr": ["SK하이닉스", "없는종목"]}]
    try:   # 미국장 연동주: 이름표로 번호를 찾고, 미국 쪽 이름·테마도 이스케이프
        gl = notify.gap_signal_lines(fetch=lambda s: (100, 5.0), index=notify.name_index(data))[0]
        assert link("000660", "SK하이닉스") + "·없는종목" in gl and "A&amp;B" in gl and "R&amp;D" in gl
    finally:
        notify.load_us_map = old_map
    sm = cs.build_scan_message([{"code": "005930", "name": "삼성전자", "price": 1000, "notes": ["고가 유지"]}],
                               dumps=[{"code": "033780", "name": "KT&G", "price": 100, "notes": ["투매"]}])
    assert link("005930", "삼성전자") in sm and link("033780", "KT&amp;G") in sm
    old_rt = cs.fetch_realtime
    cs.fetch_realtime = lambda codes, chunk=20: {}             # 지수 조회도 외부 요청이라 막는다
    try:
        pu = cs.build_pulse_message(data, {"005930": {"chg": 6.0}, "033780": {"chg": 1.0}})
        assert link("005930", "삼성전자") in pu                   # 5선 장중·장중 급등
    finally:
        cs.fetch_realtime = old_rt


def test_v74b_us_escape_and_events_first_tier():
    """V7.4b (2026-10-12): 아침 미국장 지수 줄의 &를 이스케이프하고(S&P500은 S&amp;P500, 보이는 글자는 같다),
    관심종목 이벤트는 1군 15종목만 본다 (watchlist.txt: 16번째부터 2군은 텔레그램 알림 제외)."""
    import notify
    old_fetch, old_map = notify.fetch_stooq_change, notify.load_us_map
    notify.fetch_stooq_change = lambda sym: (5000.0, 0.5)
    notify.load_us_map = lambda: []
    try:
        us = notify.us_market_block()
        assert "S&amp;P500 ▲0.5%" in us[1] and "S&P" not in us[1]
        assert notify.plain_text(us[1]).startswith("S&P500 ▲0.5%")
    finally:
        notify.fetch_stooq_change, notify.load_us_map = old_fetch, old_map
    hot = {"all_stocks": [{"code": "033780", "name": "KT&G", "change_pct": 7.0}]}
    first15 = [f"{i:06d}" for i in range(100001, 100016)]
    assert notify.watchlist_events(hot, first15 + ["033780"]) == []      # 16번째는 2군
    ev = notify.watchlist_events(hot, ["033780"])
    assert len(ev) == 1 and "급등" in ev[0]


def _rb_days(n, build):
    """n거래일짜리 합성 기록. build(i)가 그날의 {코드: 필드} 를 돌려준다."""
    return [(f"2026-03-{i + 1:02d}", build(i)) for i in range(n)]


def _rb_stock(p, chg=0.0, fs=0, op=None, name="종목", cap=2000, turnover=40):
    vol = int(turnover * 1e8 / p)
    return {"p": p, "chg": chg, "vol": vol, "cap": cap, "fs": fs, "op": op, "name": name}


def test_rebound_variant_boundaries():
    """V7.5: 변형 A(낙폭 20%↑·+3%↑)와 B(낙폭 15%↑·+2%↑·외인 순매수)의 경계값, ETF·유동성 제외."""
    def build(i):
        m = {"FLAT": _rb_stock(100.0)}
        top = 100.0
        if i < 10:
            for c in ("D199", "D200", "U29", "NOFS", "SMALL", "ETFX"):
                m[c] = _rb_stock(top)
        else:
            m["D199"] = _rb_stock(80.1, 3.0, fs=1)          # 낙폭 19.9%: A 아님, B 맞음
            m["D200"] = _rb_stock(80.0, 3.0, fs=0)          # 낙폭 정확히 20.0%: A 맞음, B는 외인 없어 아님
            m["U29"] = _rb_stock(70.0, 2.9, fs=2)           # 반등 +2.9%: A 아님, B 맞음
            m["NOFS"] = _rb_stock(70.0, 2.5, fs=0)          # 외인 없음 +2.5%: 둘 다 아님
            m["SMALL"] = dict(_rb_stock(70.0, 5.0, fs=1), cap=500)   # 시총 미달
            m["ETFX"] = _rb_stock(70.0, 5.0, fs=1, name="KODEX 레버리지")
        return m
    days = _rb_days(11, build)
    etf = {"ETFX"}
    sigs = collect.rebound_signals(days, etf)
    got = {v: sorted(e["code"] for e in sigs[v].get(10, [])) for v in "AB"}
    assert got["A"] == ["D200"], got
    assert got["B"] == ["D199", "U29"], got
    # 고점을 볼 기록이 10개 미만이면 신호 없음 (신규 상장 등)
    short = _rb_days(11, lambda i: {"FLAT": _rb_stock(100.0), "NEW": _rb_stock(70.0, 9.0, fs=1)} if i >= 3
                     else {"FLAT": _rb_stock(100.0)})
    assert collect.rebound_signals(short, set())["A"] == {}


def test_rebound_regime_levels():
    """V7.5: 장세 구간. 평온 · 하락 진행(5일 -4% 이하 또는 최근 5일 안 하루 -3% 이하) · 반등 시도."""
    cfg = collect.CONFIG_REBOUND
    assert collect.rebound_regime([0.0] * 12, 11, cfg)[0] == "calm"
    one_day = [0.0] * 6 + [-3.0] + [0.0] * 3                  # 하루 -3.0%: 5일 합 -3%라도 하락 진행
    assert collect.rebound_regime(one_day, 9, cfg)[0] == "decline"
    slow = [0.0] * 6 + [-1.0] * 5                              # 하루는 얕아도 5일 -4.9%
    assert collect.rebound_regime(slow, 10, cfg)[0] == "decline"
    after = [0.0] * 5 + [-9.0] + [0.0] * 14                    # 큰 낙폭 6일 뒤: 하루 낙폭도 5일 낙폭도 지났다
    assert collect.rebound_regime(after, 11, cfg)[0] == "attempt"
    assert collect.rebound_regime(after, 5, cfg)[0] == "decline"
    assert collect.rebound_regime(after, 17, cfg)[0] == "attempt"  # 5일 낙폭 창에 아직 걸려 있다
    assert collect.rebound_regime(after, 19, cfg)[0] == "calm"     # 10일이 지나면 평온으로 돌아온다


def test_rebound_rescore_once_and_open_entry():
    """V7.5: 재신호는 표시하되 채점은 처음 한 번만. 시가 진입 기준 값을 따로 센다."""
    def build(i):
        m = {f"F{k}": _rb_stock(100.0) for k in range(99)}     # 시장 평균을 안 흔들 평평한 종목 99개
        px = {**{k: 100.0 for k in range(10)}, 10: 70.0, 11: 77.0, 12: 77.0, 13: 77.0, 14: 77.0, 15: 84.7}
        chg = {10: 5.0, 11: 10.0}
        if i in px:
            m["X"] = _rb_stock(px[i], chg.get(i, 0.0), op=72.0 if i == 11 else None)
        return m
    days = _rb_days(16, build)
    sigs = collect.rebound_signals(days, set())
    flags = [e["resignal"] for j in (10, 11) for e in sigs["A"][j]]
    assert flags == [False, True], flags                      # 11일째 신호는 재신호
    regimes = ["calm"] * 16
    cfg = dict(collect.CONFIG_REBOUND, since="2026-01-01")
    st = collect.rebound_score(days, set(), sigs, regimes, cfg)["A"]["forward"]
    assert st["signal_days"] == 1 and st["n"] == 1, st
    d1, d5 = st["all"]["d1"], st["all"]["d5"]
    assert d1["n"] == 1 and abs(d1["avg"] - 10.0) < 0.01 and abs(d1["ex"] - 9.9) < 0.01, d1
    assert abs(d1["avg_open"] - (77 / 72 - 1) * 100) < 0.01, d1   # 신호 다음 날 시가 72에 샀다면
    assert abs(d5["avg"] - 21.0) < 0.01, d5                       # 70 -> 84.7
    # 하락 진행 에피소드: 폭락장 하나로 묶여 1일 뒤 평균이 따로 나온다
    ep = collect.rebound_score(days, set(), sigs, ["decline"] * 16, cfg)["A"]["episodes"]
    assert len(ep) == 1 and ep[0]["signal_days"] == 1 and abs(ep[0]["d1"] - 10.0) < 0.01, ep
    assert collect.rebound_score(days, set(), sigs, regimes, cfg)["A"]["episodes"] == []
    # 그룹 구분: 시작일 이전 신호는 backfill, 이후는 forward
    old = collect.rebound_score(days, set(), sigs, regimes, dict(collect.CONFIG_REBOUND, since="2027-01-01"))["A"]
    assert "backfill" in old and "forward" not in old, list(old)


def test_rebound_judge_gates():
    """V7.5: 합격 기준(계획 6절). 표본이 모자라면 판정 안 함, 하락 진행 구간 1일 뒤가 -1.0%보다 나쁘면 불합격."""
    good = {"avg": 1.0, "ex": 0.5, "avg_open": 0.5, "ex_open": 0.2, "days": 15}
    mk = lambda decline_d1: {"A": {"forward": {
        "signal_days": 15, "decline_days": 3, "n": 40,
        "all": {"d1": good, "d5": good, "d10": good},
        "decline": {"d1": {"avg": decline_d1, "days": 3}}}}}
    assert collect.rebound_judge(mk(-0.9))["A"]["pass"] is True
    j = collect.rebound_judge(mk(-1.5))["A"]
    assert j["pass"] is False and j["checks"]["decline_d1"] is False, j
    few = mk(0.0)
    few["A"]["forward"]["decline_days"] = 2                    # 하락 진행 신호일 3일 미만
    assert collect.rebound_judge(few)["A"]["pass"] is None
    few["A"]["forward"].update(decline_days=3, signal_days=14)
    assert collect.rebound_judge(few)["A"]["pass"] is None
    assert collect.rebound_judge({"A": {}})["A"]["pass"] is None   # 기록 없음
    young = mk(0.0)                                            # 신호일은 충분해도 10일 뒤 결과가 15일치 안 쌓였다
    young["A"]["forward"]["all"]["d10"] = dict(good, days=9)
    assert collect.rebound_judge(young)["A"]["pass"] is None
    weak = mk(0.0)                                             # 시가 진입이 시장보다 못하면 불합격
    weak["A"]["forward"]["all"]["d5"] = dict(good, ex_open=-0.1)
    jw = collect.rebound_judge(weak)["A"]
    assert jw["pass"] is False and jw["checks"]["open_plus"] is False, jw


def test_build_rebound_safe_and_additive():
    """V7.5: 기록이 없거나 형식이 달라도 {}로 끝나고, data.json에는 키 하나만 더해진다."""
    import tempfile, os
    assert collect.build_rebound("/없는폴더", [{"code": "A", "price": 1}], "2026-08-07") == {}
    assert collect.build_rebound("history", [{"code": "A", "price": 1, "name": "A"}], None) == {}   # 기준일 없음
    with tempfile.TemporaryDirectory() as td:
        (Path(td) / "2026-08-01.json").write_text('{"market_date": "2026-08-01"}', encoding="utf-8")  # all_stocks 없음
        (Path(td) / "2026-08-02.json").write_text("깨진 파일", encoding="utf-8")
        assert collect.build_rebound(td, [{"code": "A", "price": 1, "name": "A"}], "2026-08-07") == {}
    data = collect.build_sample()
    assert "rebound" in data and data["rebound"]["today"][0]["variant"] == "A"
    json.dumps(data, ensure_ascii=False)


def test_rebound_reproduces_plan_numbers():
    """V7.5: 소급 계산이 계획 문서 2절의 숫자(낙폭 20%↑·+3%↑: 28일 156건)를 같은 기록으로 되풀이하는지.
    기록이 없는 환경(다른 저장소 사본 등)에서는 건너뛴다."""
    hd = Path(collect.__file__).resolve().parent / "history"
    if not hd.exists():
        return
    days = collect._rebound_days(hd, [], "2026-10-24")
    if not days or days[-1][0] != "2026-10-23" or days[0][0] != "2026-07-14":
        return
    etf = {c for _, m in days for c, s in m.items() if collect.is_index_product(s["name"])}
    a = collect.rebound_signals(days, etf)["A"]
    assert len(a) == 28 and sum(len(v) for v in a.values()) == 156, (len(a), sum(len(v) for v in a.values()))


def test_mask_secrets_hides_dart_key():
    key = "ABCDEF0123456789abcdef0123456789abcdef01"
    msg = (f"HTTPSConnectionPool(host='opendart.fss.or.kr'): Max retries exceeded with url: "
           f"/api/list.json?crtfc_key={key}&bgn_de=20261102&end_de=20261105 (Caused by timeout)")
    out = collect.mask_secrets(msg)
    assert key not in out and "crtfc_key=***&bgn_de" in out, out
    # 따옴표·괄호로 끝나는 경우, 키가 마지막인 경우
    assert key not in collect.mask_secrets(f"url='https://x/y?crtfc_key={key}'")
    assert key not in collect.mask_secrets(f"failed: https://x/y?crtfc_key={key}")
    # 키 없는 문구는 그대로
    assert collect.mask_secrets("flow 005930: timeout") == "flow 005930: timeout"
    # data.json에 실리는 errors 경로도 가려진다
    now = collect.datetime.now(collect.KST)
    data = collect.assemble([], [], [], {}, now, sample=True, errors=[f"dart: crtfc_key={key}&x=1"])
    assert key not in json.dumps(data, ensure_ascii=False)


def test_telegram_errors_hide_bot_token():
    """텔레그램 발송 오류 문구(재시도 안내와 최종 실패 줄)에 봇 토큰이 찍히면 안 된다.
    requests 예외 문구에는 요청 주소 전체가 들어가므로 /bot<토큰>/ 부분이 그대로 새 수 있다.
    공개 저장소의 Actions 로그로 나가는 줄이라 가려야 한다 (2026-12-09)."""
    import io, os, contextlib
    import notify, closing_scan as cs
    token = "123456789:AAH-secret_Token0123456789abcdefghijk"
    msg = (f"HTTPSConnectionPool(host='api.telegram.org', port=443): Max retries exceeded with url: "
           f"/bot{token}/sendMessage (Caused by timeout)")
    # 가리기 함수 자체
    out = notify.mask_bot_token(msg)
    assert token not in out and "/bot***/sendMessage" in out, out
    assert notify.mask_bot_token("400 Bad Request: chat not found") == "400 Bad Request: chat not found"
    assert token not in notify.mask_bot_token(msg, token)   # 주소 모양이 달라도 토큰 값 자체를 가린다
    assert token not in notify.mask_bot_token(f"token={token}!", token)

    def boom(*a, **k):
        raise notify.requests.exceptions.ConnectTimeout(msg)

    # notify.send
    orig_post, orig_sleep = notify.requests.post, notify.time.sleep
    notify.requests.post, notify.time.sleep = boom, (lambda s: None)
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            assert notify.send(token, "chat", "msg", retries=2) is False
    finally:
        notify.requests.post, notify.time.sleep = orig_post, orig_sleep
    assert "텔레그램 발송 실패" in buf.getvalue() and token not in buf.getvalue(), buf.getvalue()

    # closing_scan.send_telegram
    saved = {k: os.environ.get(k) for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")}
    os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"] = token, "chat"
    orig_post, orig_sleep = cs.requests.post, cs.time.sleep
    cs.requests.post, cs.time.sleep = boom, (lambda s: None)
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            assert cs.send_telegram("msg", retries=2) is False
    finally:
        cs.requests.post, cs.time.sleep = orig_post, orig_sleep
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    assert "텔레그램 발송 실패" in buf.getvalue() and token not in buf.getvalue(), buf.getvalue()


def _fake_market_pages(boundary_dup):
    """시총 순위 API 흉내. 시장마다 100개씩 페이지를 준다. boundary_dup이면 각 페이지의
    첫 종목이 앞 페이지의 마지막 종목과 같다 (history 7일의 중복이 모두 99·100, 199·200,
    299·300번째 경계에서 났다)."""
    import re as _re
    def fake(url, retries=3, delay=1.0):
        mk = "K" if "/KOSPI?" in url else "Q"
        page = int(_re.search(r"page=(\d+)", url).group(1))
        start = (page - 1) * 100 - (1 if boundary_dup and page > 1 else 0)
        items = [{"itemCode": f"{mk}{i:05d}", "stockName": f"{mk}종목{i}",
                  "closePrice": "1000", "fluctuationsRatio": "1.0",
                  "marketValue": str(900000 - i)} for i in range(start, start + 100)]
        return {"stocks": items}
    return fake


def test_universe_dedupes_page_boundary():
    """유니버스 조립에서 같은 종목번호가 두 번 들어오면 한 번만 남기고, 모자란 한 자리는
    다음 순위로 채운다. 12/7 사례처럼 겹친 종목이 1등이어도 5선은 서로 다른 5종목이다."""
    orig_get, orig_sleep = collect.get_json, collect.time.sleep
    collect.get_json, collect.time.sleep = _fake_market_pages(True), (lambda s: None)
    try:
        st = collect.fetch_universe(kospi_n=150, kosdaq_n=250)
    finally:
        collect.get_json, collect.time.sleep = orig_get, orig_sleep
    codes = [s["code"] for s in st]
    assert len(codes) == len(set(codes)), [c for c in set(codes) if codes.count(c) > 1][:5]
    assert len(codes) == 400, len(codes)
    k = [c for c in codes if c.startswith("K")]
    q = [c for c in codes if c.startswith("Q")]
    assert len(k) == 150 and len(q) == 250, (len(k), len(q))
    assert k == [f"K{i:05d}" for i in range(150)], k[95:105]     # 순서는 그대로, 빈자리는 다음 순위
    # 12/7 흉내: 경계에서 겹친 종목(K00099)이 점수 1등
    for s in st:
        s.update(score=10.0, disc_score=0, mktcap_100m=900000)
    st[99]["score"] = 99.0
    picks = collect.pick_ideas(st, n=5, min_mktcap_100m=1)
    pc = [s["code"] for s in picks]
    assert len(pc) == 5 and len(set(pc)) == 5, pc


def test_universe_unchanged_without_dup():
    """겹침이 없는 날은 결과가 예전과 같다 (순위대로 앞에서 want개)."""
    orig_get, orig_sleep = collect.get_json, collect.time.sleep
    collect.get_json, collect.time.sleep = _fake_market_pages(False), (lambda s: None)
    try:
        st = collect.fetch_universe(kospi_n=150, kosdaq_n=250)
    finally:
        collect.get_json, collect.time.sleep = orig_get, orig_sleep
    codes = [s["code"] for s in st]
    assert codes == [f"K{i:05d}" for i in range(150)] + [f"Q{i:05d}" for i in range(250)], codes[:3]


def _dup_hist(tmp, ndays=7):
    """옛 기록 흉내: 날마다 전 종목 60개, 5선은 [A, A, B] (12/7처럼 A가 두 칸).
    A는 날마다 10% 오르고 나머지는 그대로다. A는 실적 태그 growth."""
    import json as _j
    from pathlib import Path as _P
    for i in range(ndays):
        pa = round(100 * 1.1 ** i, 4)
        a = {"code": "A00001", "name": "A", "price": pa, "earn": {"tag": "growth"},
             "score": 99, "mktcap_100m": 99999, "disc_score": 0}
        b = {"code": "B00002", "name": "B", "price": 100.0, "score": 50,
             "mktcap_100m": 99999, "disc_score": 0}
        rest = [{"code": f"C{k:05d}", "name": f"C{k}", "price": 100.0} for k in range(58)]
        d = {"market_date": f"2026-11-{i + 10:02d}",
             "indices": {"KOSPI": {"value": 1000.0}},
             "all_stocks": [a, dict(a), b] + rest,
             "ideas": [a, dict(a), b],
             "strategies": {}}
        (_P(tmp) / f"2026-11-{i + 10:02d}.json").write_text(_j.dumps(d), encoding="utf-8")


def test_perf_readers_count_dup_once():
    """옛 기록에 같은 종목번호가 두 번 있어도 성과는 한 번만 센다 (소유자 결정 2026-12-10).
    A(+10%)와 B(0%)를 한 번씩 세면 하루 평균 +5%, A를 두 번 세면 +6.67%가 된다.
    시장 평균은 서로 다른 60종목 기준이라 A의 +10%가 60분의 1로 들어간다."""
    import tempfile
    import notify
    with tempfile.TemporaryDirectory() as tmp:
        _dup_hist(tmp)
        # 5선 성적(선정일→오늘)
        today = [{"code": "A00001", "price": 110.0}, {"code": "B00002", "price": 100.0}]
        perf = collect.build_performance(tmp, today, {"KOSPI": {"value": 1000.0}}, "2026-12-31")
        rec = [r for r in perf["records"] if r["date"] == "2026-11-16"][0]
        assert rec["avg_ret_pct"] == round(((110 / (100 * 1.1 ** 6)) - 1) * 50, 2), rec
        assert len(rec["ideas"]) == 2, rec["ideas"]
        # 누적 곡선: 첫날 수익 = (10% + 0%) / 2
        curve = collect.build_perf_curve(tmp, None)
        assert abs(curve[1]["port"] - 105.0) < 0.01, curve[:2]
        # 5선 벤치(다음날 초과수익, 날짜별 한 번)
        bench = collect.build_ideas_bench(tmp, cfg=dict(collect.CONFIG_BENCH, ideas_days=10))
        assert bench["n"] >= 1 and abs(bench["avg_pct"] - (5 - 10 / 60)) < 0.01, bench
        # 실적 태그 통계: 하루에 A 한 번 + B + 나머지 58 = 60건, growth는 A 한 번
        es = collect.build_earnings_stats(tmp, max_days=1)
        assert es["base"]["n1"] == 60 and es["growth"]["n1"] == 1, es
        # 주간 결산의 시장 대비 성적
        vm = notify.ideas_vs_market(tmp)
        assert vm and abs(vm["d1"]["avg"] - round(5 - 10 / 60, 2)) < 0.01, vm


def test_report_link_new_address():
    """리포트 레이더 제목 링크는 새 주소(stock.naver.com/research/company/<nid>)를 쓴다.
    옛 PC 주소(finance.naver.com/research/company_read.naver)는 지금은 새 주소로 넘겨 주지만
    네이버 PC 페이지는 언제든 사라질 수 있다 (사고 10 일반화, 2026-12-10)."""
    html_text = (Path(__file__).parent / "index.html").read_text(encoding="utf-8")
    assert "finance.naver.com/research/company_read" not in html_text
    assert "https://stock.naver.com/research/company/${esc(r.nid)}" in html_text


def test_service_worker_keeps_one_latest_copy():
    """오프라인 저장(sw.js)은 파일마다 최신 정상 응답 하나만 남긴다.
    주소 뒤 ?t=시각이 매번 달라 방문마다 data.json 사본이 쌓였고, 끊긴 상태에서는
    가장 오래된 사본이 나왔다 (2026-12-29 확인). node가 없는 곳에서는 건너뛴다."""
    import shutil, subprocess
    node = shutil.which("node")
    if not node:
        print("SKIP  node 없음: sw.js 동작 시험")
        return
    harness = r"""
const src = require('fs').readFileSync(process.argv[1], 'utf8');
const stores = new Map(), on = {};
const open = async n => {
  if (!stores.has(n)) stores.set(n, new Map());
  const m = stores.get(n);
  const find = (req, o) => {
    const k = typeof req === 'string' ? req : req.url;
    for (const [u, v] of m)
      if (o && o.ignoreSearch ? u.split('?')[0] === k.split('?')[0] : u === k) return v;
  };
  return { put: async (req, v) => { m.set(typeof req === 'string' ? req : req.url, v); },
           match: async (req, o) => find(req, o) };
};
const caches = {
  open, keys: async () => [...stores.keys()], delete: async n => stores.delete(n),
  match: async (req, o) => { for (const n of stores.keys()) { const v = await (await open(n)).match(req, o); if (v) return v; } }
};
let next;
const fetch = async () => { if (!next) throw new Error('offline'); const r = next; return r; };
const res = (body, ok = true) => ({ body, ok, clone() { return this; } });
const self = { addEventListener: (t, f) => { on[t] = f; }, skipWaiting() {}, clients: { claim() {} } };
new Function('self', 'caches', 'location', 'fetch', src)(self, caches, { origin: 'https://x.test' }, fetch);
const get = async (q, r) => {
  next = r; let p;
  on.fetch({ request: { method: 'GET', url: 'https://x.test/app/data.json?t=' + q },
             respondWith: v => { p = v; }, waitUntil() {} });
  const out = await p;
  await new Promise(done => setTimeout(done, 5));
  return out;
};
(async () => {
  await open('kr-idea-v1'); await open('other-app');
  let w; on.activate({ waitUntil: v => { w = v; } }); await w;
  const afterActivate = [...stores.keys()];
  await get(1, res('v1')); await get(2, res('v2')); await get(3, res('v3'));
  await get(4, res('error page', false));
  const offline = await get(5, null);
  const entries = [...stores].filter(([n]) => n !== 'other-app').reduce((a, [, m]) => a + m.size, 0);
  console.log(JSON.stringify({ afterActivate, entries, offline: offline && offline.body }));
})();
"""
    r = subprocess.run([node, "-e", harness, str(Path(__file__).parent / "sw.js")],
                       capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    assert got["entries"] == 1, got
    assert got["offline"] == "v3", got
    assert got["afterActivate"] == ["other-app"], got


if __name__ == "__main__":
    fns =[v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS  {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL  {fn.__name__}: {e}")
        except Exception as e:
            failed += 1
            print(f"ERROR {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
