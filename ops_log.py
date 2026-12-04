"""실행 성적표 장부 (ops.json) · 야간 자가 점검이 하루 1회 그날의 자동화 결과를 기록.

기록 항목: 마감 수집 반영 여부, 아침/점심/저녁 발송, 종가 스캔, 자가복구 여부.
대시보드 자가진단(신호등 클릭)에서 최근 5영업일 매트릭스로 표시된다.
사용: python ops_log.py [none|ok|fail] [YYYY-MM-DD]
      1번 인자 = 그날 자가복구 결과, 2번 인자 = 기준일(생략 시 자동 판정)
      python ops_log.py --final YYYY-MM-DD → data.json이 그날 마감분이면 yes, 아니면 no
"""
import json
import sys
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
KEEP_DAYS = 30
LATE_NIGHT_UNTIL = 6  # 이 시각(KST) 전 실행은 전날 몫으로 본다


def base_day(now):
    """기록 기준일을 정한다. 순수 함수.

    크론이 밀려 자정을 넘겨(새벽에) 실행되면 실행 시각의 날짜는 이미 다음 날이라
    '오늘 데이터가 없다'는 오판이 난다. 새벽 실행은 전날 몫으로 되돌린다.
    """
    if now.hour < LATE_NIGHT_UNTIL:
        now = now - timedelta(days=1)
    return now.strftime("%Y-%m-%d")


def valid_date(text):
    """YYYY-MM-DD 형식이면 그대로, 아니면 None. 순수 함수."""
    try:
        datetime.strptime(str(text), "%Y-%m-%d")
    except (ValueError, TypeError):
        return None
    return str(text)


def is_final(data, day):
    """data가 day(또는 그 뒤 거래일)의 마감 후 수집인가. 순수 함수 (B안, 2026-09-22).

    기준 = market_date가 day 이상이고, 수집 시각이 그 market_date 15:40 이후.
    수집 시각을 날짜까지 붙여 통째로 비교하므로 다음 날 새벽 복구 수집도 전날 마감분으로 센다.
    (예전 식은 수집 시각의 날짜 부분만 봐서, 새벽 1시 복구가 성공해도 '미반영'으로 판정했다)
    market_date가 없는 옛 형식은 수집 시각의 날짜를 market_date로 본다.
    update.yml의 마감 판정 4곳도 `python ops_log.py --final 날짜`로 이 함수를 쓴다."""
    gen = str((data or {}).get("generated_at") or "")
    md = str((data or {}).get("market_date") or gen[:10])
    try:
        datetime.strptime(gen[:16], "%Y-%m-%d %H:%M")
        datetime.strptime(md, "%Y-%m-%d")
    except ValueError:
        return False
    return md >= (day or "") and gen[:16] >= f"{md} 15:40"


def build_record(data, sent, scans, today, recover="none"):
    """당일 실행 결과 1건을 조립한다 (모든 입력은 이미 파싱된 객체, 오프라인 테스트 가능)."""
    gen = str((data or {}).get("generated_at") or "")
    return {
        "date": today,
        "data_final": is_final(data, today),
        "data_gen": gen,
        "morning": (sent or {}).get("morning") == today,
        "pulse": (sent or {}).get("pulse") == today,
        "evening": (sent or {}).get("evening") == today,
        "scan": any(r.get("date") == today for r in (scans or []) if isinstance(r, dict)),
        "recover": recover,  # none=복구 불필요 | ok=자가복구 성공 | fail=복구 실패
    }


SEND_LABELS = {"morning": "아침브리핑", "pulse": "점심맥박",
               "scan": "종가스캔", "evening": "저녁요약"}


def missing_sends(record):
    """성적표 1건에서 발송·스캔 누락 항목명을 뽑는다. 순수 함수.

    야간 점검(호출부)이 휴장일을 이미 걸러내므로, 여기 들어온 record의
    False는 곧 진짜 누락이다. 정시 스케줄러(cron-job.org)가 멈추면
    맥박·스캔이 시간 창 가드에 걸려 조용히 사라지는데, 그걸 잡는 마지막 그물이다.
    """
    return [SEND_LABELS[k] for k in ("morning", "pulse", "scan", "evening")
            if not record.get(k)]


FLAG_KEYS = ("data_final", "morning", "pulse", "evening", "scan")


def merge_record(old, new):
    """같은 날짜 행을 다시 쓸 때 이미 true인 항목을 false로 내리지 않는다. 순수 함수.

    GitHub 예약 사본이 11시간 늦게 돌아 지난 날 몫을 다시 계산하면, 그사이 발송 장부(날짜 하나만 보관)가
    다음 날로 바뀌어 아침 발송이 false로 보인다 (2026-11-09·11-16·11-23 월요일 실사고, 헛경보 포함).
    한 번 true가 된 사실은 되돌아갈 수 없으므로 합친다. 복구 결과는 새 값이 none이면 옛 값을 둔다."""
    if not isinstance(old, dict) or old.get("date") != new.get("date"):
        return new
    out = dict(new)
    for k in FLAG_KEYS:
        out[k] = bool(old.get(k)) or bool(new.get(k))
    if new.get("recover", "none") == "none" and old.get("recover") in ("ok", "fail"):
        out["recover"] = old["recover"]
    if old.get("data_final") and old.get("data_gen"):
        out["data_gen"] = old["data_gen"]   # 처음 마감된 수집 시각을 둔다 (12/1 실사고: 다음 날 수집 시각으로 바뀜)
    return out


def append_record(log, record, keep=KEEP_DAYS):
    """장부에 기록 추가 (같은 날짜는 최신으로 교체, keep일만 유지). 순수 함수."""
    if not isinstance(log, list):
        log = []
    log = [r for r in log if isinstance(r, dict) and r.get("date") != record["date"]]
    log.append(record)
    return sorted(log, key=lambda r: r.get("date", ""))[-keep:]


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--final":   # 워크플로의 마감 판정: yes/no 출력
        print("yes" if is_final(_load("data.json", {}), sys.argv[2] if len(sys.argv) > 2 else "") else "no")
        return
    recover = sys.argv[1] if len(sys.argv) > 1 else "none"
    if recover not in ("none", "ok", "fail"):
        recover = "none"
    today = valid_date(sys.argv[2]) if len(sys.argv) > 2 else None
    if not today:
        today = base_day(datetime.now(KST))
    record = build_record(
        _load("data.json", {}), _load("sent_log.json", {}),
        _load("scans.json", []), today, recover)
    old_log = _load("ops.json", [])
    old = next((r for r in old_log if isinstance(r, dict) and r.get("date") == today), None) \
        if isinstance(old_log, list) else None
    record = merge_record(old, record)          # 늦게 도는 사본이 지난 기록을 false로 덮지 못하게
    log = append_record(old_log, record)
    with open("ops.json", "w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False, indent=1)
    print(f"ops 기록 완료: {record}")
    miss = missing_sends(record)
    if miss:                                   # 야간 점검이 이 줄을 읽어 텔레그램에 경고
        print("SEND_MISSING=" + "·".join(miss))


if __name__ == "__main__":
    main()
