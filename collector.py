#!/usr/bin/env python3
"""부동산 펀드 · 리츠 · PFV 수집기 (추가 설치 없이 Python 3.9+ 로 실행)

환경변수
  DATA_GO_KEY   공공데이터포털 일반 인증키(Decoding)
  DART_KEY      OpenDART 인증키 (40자리)
  FUND_URL      펀드상품기본정보 요청주소 (포털 활용가이드에서 확인 후 필요하면 교체)
  REIT_URL      국토교통부 리츠정보 요청주소 (포털 상세기능에서 확인해 입력)
  WEBHOOK_URL   (선택) 슬랙 등 알림 웹훅 주소

사용법
  python collector.py check     각 API의 첫 응답을 그대로 출력 (항목명 확인용, 가장 먼저 실행)
  python collector.py daily     매일 실행: 신규 감지 + 알림
  python collector.py backfill  2020년 이후 PFV 감사보고서 소급 수집
  python collector.py list      저장된 목록을 최신순으로 출력

첫 daily 실행은 기준 목록을 만드는 단계라 알림을 보내지 않습니다.
"""
import datetime as dt
import io
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

DB = os.environ.get("DB_PATH", "realestate.db")
FUND_URL = os.environ.get(
    "FUND_URL",
    "https://apis.data.go.kr/1160100/service/GetFundProductInfoService/getStandardCodeInfo")
REIT_URL = os.environ.get("REIT_URL", "")
DART = "https://opendart.fss.or.kr/api/"
START = dt.date(2020, 1, 1)

# 응답 항목명 후보. check 결과에 다른 이름이 보이면 여기에 추가하세요.
FIELDS = {
    "code": ["srtnCd", "isinCd", "fndCd", "reitsId", "reitId", "id"],
    "name": ["fndNm", "reitsNm", "reitNm", "cmpnyNm", "name"],
    "set_date": ["setpDt", "stpDt", "fndSetpDt", "estbDt", "setDate"],
    "manager": ["mngCoNm", "amcNm", "oprCoNm", "astMngCoNm"],
}

PFV_NAME = re.compile(r"피에프브이|PFV|프로젝트\s*금융\s*투자", re.I)
DATE = r"((?:19|20)\d{2})\s*[년.\-/]\s*(\d{1,2})\s*[월.\-/]\s*(\d{1,2})"


# ---------- 공통 ----------
def fetch(url, params, tries=3):
    full = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    for i in range(tries):
        try:
            with urllib.request.urlopen(full, timeout=60) as r:
                return r.read()
        except OSError as e:
            if i == tries - 1:
                # 인증키가 로그에 남지 않도록 주소는 앞부분만 표시
                raise RuntimeError(f"요청 실패: {url} ({type(e).__name__})") from None
            time.sleep(2 ** i)


def need(name):
    v = os.environ.get(name)
    if not v:
        raise RuntimeError(f"환경변수 {name} 가 없습니다.")
    return v


def pick(row, key):
    for f in FIELDS[key]:
        if row.get(f):
            return str(row[f]).strip()
    return None


def connect():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    c.executescript("""
    CREATE TABLE IF NOT EXISTS vehicle(
      kind TEXT, code TEXT, name TEXT, set_date TEXT, manager TEXT,
      maturity TEXT, maturity_basis TEXT, address TEXT, source_url TEXT,
      first_seen TEXT, notified INTEGER DEFAULT 0, raw TEXT,
      PRIMARY KEY(kind, code));
    CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, v TEXT);
    """)
    return c


def save(c, kind, code, name, **kw):
    """처음 보는 건이면 True"""
    known = c.execute("SELECT 1 FROM vehicle WHERE kind=? AND code=?", (kind, code)).fetchone()
    if not known:
        c.execute("INSERT INTO vehicle(kind,code,name,first_seen) VALUES(?,?,?,?)",
                  (kind, code, name, dt.date.today().isoformat()))
    for k, v in kw.items():  # k 는 이 파일 안에서만 정해지는 열 이름
        if v:
            c.execute(f"UPDATE vehicle SET {k}=? WHERE kind=? AND code=?", (v, kind, code))
    return not known


# ---------- 펀드 · 리츠 (공공데이터포털) ----------
def items(raw):
    """포털 표준 응답에서 목록과 전체 건수를 꺼낸다."""
    text = raw.decode("utf-8", "replace")
    try:
        d = json.loads(text)
    except ValueError:
        raise RuntimeError("JSON이 아닌 응답(인증키·주소 확인): " + text[:200]) from None
    body = d.get("response", d).get("body", d)
    it = body.get("items") or []
    if isinstance(it, dict):
        it = it.get("item") or []
    if isinstance(it, dict):
        it = [it]
    return it, int(body.get("totalCount") or len(it))


def portal(url, extra, rows=1000, max_pages=200):
    page = 1
    while page <= max_pages:
        got, total = items(fetch(url, {
            "serviceKey": need("DATA_GO_KEY"), "resultType": "json", "_type": "json",
            "pageNo": page, "numOfRows": rows, **extra}))
        yield from got
        if not got or page * rows >= total:
            return
        page += 1


def latest_fund_rows():
    """최근 영업일 기준 자료를 찾는다 (연휴 대비 최대 10일 전까지)."""
    for back in range(1, 11):
        day = (dt.date.today() - dt.timedelta(days=back)).strftime("%Y%m%d")
        rows = list(portal(FUND_URL, {"likeFndNm": "부동산", "basDt": day}))
        if rows:
            return rows
    raise RuntimeError("최근 10일 안에 펀드 자료가 없습니다. check 로 응답을 확인하세요.")


def collect_portal(c, kind, rows):
    skipped = 0
    for r in rows:
        code, name = pick(r, "code"), pick(r, "name")
        if not code or not name:
            skipped += 1
            continue
        save(c, kind, code, name, set_date=pick(r, "set_date"),
             manager=pick(r, "manager"), raw=json.dumps(r, ensure_ascii=False))
    if skipped:
        print(f"[주의] {kind} {skipped}건은 코드·이름 항목을 못 찾았습니다. FIELDS 를 보완하세요.")


# ---------- PFV (DART) ----------
def dart_json(path, **p):
    d = json.loads(fetch(DART + path, {"crtfc_key": need("DART_KEY"), **p}))
    if d.get("status") == "013":  # 조회된 자료 없음
        return None
    if d.get("status") != "000":
        raise RuntimeError(f"DART 오류 {d.get('status')}: {d.get('message')}")
    return d


def pfv_corps():
    """DART 전체 회사 목록에서 이름으로 PFV 후보를 고른다."""
    z = zipfile.ZipFile(io.BytesIO(fetch(DART + "corpCode.xml", {"crtfc_key": need("DART_KEY")})))
    for e in ET.fromstring(z.read(z.namelist()[0])).iter("list"):
        name = (e.findtext("corp_name") or "").strip()
        if PFV_NAME.search(name):
            yield e.findtext("corp_code").strip(), name


def add_pfv(c, code, name):
    if not save(c, "PFV", code, name):
        return
    d = dart_json("company.json", corp_code=code) or {}
    save(c, "PFV", code, name, set_date=d.get("est_dt"), address=d.get("adres"),
         raw=json.dumps(d, ensure_ascii=False))
    time.sleep(0.1)


def find_maturity(text):
    """감사보고서 본문에서 존립기간 문구를 찾는다. (만기, 근거문장)"""
    t = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))
    for m in re.finditer(r"존립\s*기간|존속\s*기간|해산\s*예정일", t):
        s = t[max(0, m.start() - 60):m.end() + 160]
        after = t[m.start():m.end() + 160]
        ds = list(re.finditer(DATE, after))
        basis = s.strip()
        if ds:
            y, mo, d = map(int, ds[-1].groups())
            try:
                return dt.date(y, mo, d).strftime("%Y%m%d"), basis
            except ValueError:
                pass
        # "설립일로부터 5년" 형태는 날짜 대신 연수를 돌려준다
        yr = re.search(r"(\d{1,2})\s*년\s*(?:간|이내|까지|으로|이며|이다|동안)?", after)
        if yr and not ds:
            return f"+{int(yr.group(1))}Y", basis
    return None, None


def plus_years(ymd, n):
    y, m, d = int(ymd[:4]) + n, int(ymd[4:6]), int(ymd[6:8])
    return f"{y}{m:02d}{28 if (m, d) == (2, 29) else d:02d}"


def read_audit(c, code, name, rcept_no):
    z = zipfile.ZipFile(io.BytesIO(fetch(
        DART + "document.xml", {"crtfc_key": need("DART_KEY"), "rcept_no": rcept_no})))
    for n in z.namelist():
        b = z.read(n)
        try:
            t = b.decode("utf-8")
        except UnicodeDecodeError:
            t = b.decode("cp949", "replace")
        mat, basis = find_maturity(t)
        if not mat:
            continue
        if mat.startswith("+"):
            est = c.execute("SELECT set_date FROM vehicle WHERE kind='PFV' AND code=?",
                            (code,)).fetchone()["set_date"]
            mat = plus_years(est, int(mat[1:-1])) if est and len(est) == 8 else None
        save(c, "PFV", code, name, maturity=mat, maturity_basis=basis,
             source_url=f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}")
        return


def pfv_audits(c, bgn, end):
    """기간 내 감사보고서(F001)를 훑는다. 회사 지정이 없으면 3개월씩만 조회 가능."""
    while bgn <= end:
        stop = min(bgn + dt.timedelta(days=88), end)
        page = 1
        while True:
            d = dart_json("list.json", bgn_de=bgn.strftime("%Y%m%d"), end_de=stop.strftime("%Y%m%d"),
                          pblntf_ty="F", pblntf_detail_ty="F001", page_no=page, page_count=100)
            if not d:
                break
            for r in d["list"]:
                if PFV_NAME.search(r["corp_name"]):
                    add_pfv(c, r["corp_code"], r["corp_name"])
                    try:
                        read_audit(c, r["corp_code"], r["corp_name"], r["rcept_no"])
                    except (RuntimeError, zipfile.BadZipFile) as e:
                        print("[건너뜀]", r["corp_name"], e)
            if page >= int(d["total_page"]):
                break
            page += 1
            time.sleep(0.1)
        c.commit()
        bgn = stop + dt.timedelta(days=1)


# ---------- 알림 ----------
def notify(c, kinds):
    for kind in kinds:
        key = "ready_" + kind
        new = c.execute("SELECT * FROM vehicle WHERE kind=? AND notified=0", (kind,)).fetchall()
        first = not c.execute("SELECT 1 FROM state WHERE k=?", (key,)).fetchone()
        if new and not first:
            msg = f"[신규 {kind}] {len(new)}건\n" + "\n".join(
                f"- {r['name']} (설정·설립 {r['set_date'] or '미확인'})" for r in new[:30])
            print(msg)
            if os.environ.get("WEBHOOK_URL"):
                req = urllib.request.Request(
                    os.environ["WEBHOOK_URL"], json.dumps({"text": msg}).encode(),
                    {"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=30).close()
        elif first:
            print(f"{kind}: 기준 목록 {len(new)}건 저장 (첫 실행이라 알림 없음)")
        c.execute("UPDATE vehicle SET notified=1 WHERE kind=?", (kind,))
        if new:
            c.execute("INSERT OR IGNORE INTO state VALUES(?,?)", (key, "1"))
        c.commit()


# ---------- 명령 ----------
def cmd_check():
    for label, url in (("펀드", FUND_URL), ("리츠", REIT_URL)):
        print(f"\n== {label} ==")
        if not url:
            print("요청주소가 비어 있습니다.")
            continue
        try:
            extra = {"likeFndNm": "부동산"} if label == "펀드" else {}
            got, total = items(fetch(url, {"serviceKey": need("DATA_GO_KEY"), "resultType": "json",
                                           "_type": "json", "pageNo": 1, "numOfRows": 1, **extra}))
            print("전체", total, "건\n", json.dumps(got[:1], ensure_ascii=False, indent=2))
        except RuntimeError as e:
            print(e)
    print("\n== DART PFV ==")
    try:
        found = list(pfv_corps())
        print(len(found), "개 후보, 예:", [n for _, n in found[:10]])
    except RuntimeError as e:
        print(e)


def cmd_daily(c):
    done, failed = [], False

    def pfv():
        for code, name in pfv_corps():
            add_pfv(c, code, name)
        today = dt.date.today()
        pfv_audits(c, today - dt.timedelta(days=7), today)

    jobs = [("펀드", lambda: collect_portal(c, "펀드", latest_fund_rows())), ("PFV", pfv)]
    if REIT_URL:
        jobs.append(("리츠", lambda: collect_portal(c, "리츠", portal(REIT_URL, {}))))
    else:
        print("리츠: REIT_URL 이 없어 건너뜁니다.")
    for kind, job in jobs:  # 한 출처가 실패해도 나머지는 계속
        try:
            job()
            c.commit()
            done.append(kind)
        except RuntimeError as e:
            c.rollback()
            failed = True
            print(f"[실패] {kind}: {e}")
    notify(c, done)
    return 1 if failed else 0


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "check":
        return cmd_check()
    if cmd not in ("daily", "backfill", "list"):
        print(__doc__)
        return 2
    c = connect()
    if cmd == "daily":
        return cmd_daily(c)
    if cmd == "backfill":
        pfv_audits(c, START, dt.date.today())
        return notify(c, ["PFV"])
    for r in c.execute("SELECT * FROM vehicle ORDER BY COALESCE(set_date,'') DESC"):
        print(r["set_date"] or "--------", r["kind"], r["name"], "만기", r["maturity"] or "미확인")


if __name__ == "__main__":
    sys.exit(main())
