#!/usr/bin/env python3
"""부동산 펀드 목록을 받아 out/index.html 웹페이지를 만든다. (collector.py 와 같은 폴더에서 실행)"""
import datetime as dt
import json
import os
import re
import sys

from collector import FUND_URL, fetch, items, need

KST = dt.timezone(dt.timedelta(hours=9))
CLASS = re.compile(r"[\s_\-(\[]*(?:종류|클래스|class)\s*[A-Za-z0-9(].*$", re.I)


def funds():
    rows, page = [], 1
    while True:
        got, total = items(fetch(FUND_URL, {
            "serviceKey": need("DATA_GO_KEY"), "resultType": "json",
            "pageNo": page, "numOfRows": 500, "likeFndNm": "부동산"}))
        rows += got
        if len(rows) >= total:
            return rows
        if not got or page >= 300:
            raise RuntimeError(f"전체 {total}건 중 {len(rows)}건만 받았습니다.")
        page += 1


def group(rows):
    """같은 코드는 최신 자료만 남기고, 종류A/C 등은 한 펀드로 묶는다."""
    latest = {}
    for r in rows:
        k = r.get("srtnCd")
        if k and r.get("fndNm") and r.get("basDt", "") >= latest.get(k, {}).get("basDt", ""):
            latest[k] = r
    out = {}
    for r in latest.values():
        full = re.sub(r"\s+", " ", r["fndNm"]).strip()
        name = CLASS.sub("", full).strip() or full
        d = r.get("setpDt") or ""
        d = d if re.fullmatch(r"\d{8}", d) else ""
        g = out.setdefault(name, {"n": name, "d": d, "c": [], "t": r.get("fndTp") or "",
                                  "r": int(bool(re.search(r"재간접|증권", full)))})
        g["c"].append(r["srtnCd"])
        if d and (not g["d"] or d < g["d"]):
            g["d"] = d
    for g in out.values():
        g["c"].sort()
    return sorted(out.values(), key=lambda g: (g["d"], g["n"]), reverse=True)


PAGE = r"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><title>부동산 펀드 레이더</title>
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
<style>
:root{color-scheme:light dark;--bg:light-dark(#fff,#10191e);--ink:light-dark(#121212,#f1f5f6);--sub:light-dark(#4d5a61,#a9bac2);--red:light-dark(#c9080f,#ff6b66);--slate:light-dark(#23607d,#7dbbd8);--pale:light-dark(#e3ecf0,#1c2b33);--line:light-dark(#c8d4d9,#33464f)}
*{box-sizing:border-box;min-width:0}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 "Apple SD Gothic Neo","Noto Sans KR",sans-serif;word-break:keep-all;overflow-wrap:anywhere}
main,header>div{max-width:760px;margin:auto;padding-inline:16px}
button,input{font:inherit;color:inherit}button{cursor:pointer;min-height:44px}
:focus-visible{outline:3px solid var(--slate);outline-offset:2px}
small{font-size:13px;color:var(--sub)}
header{background:var(--pale);padding-top:22px}h1{font-size:32px;line-height:1.1;margin:0 0 4px}.note{margin:0 0 14px;font-size:14px;color:var(--sub)}
.tabs{display:flex;gap:4px}.tabs button{flex:1;border:0;background:none;font-weight:700;border-bottom:4px solid transparent}.tabs [aria-pressed=true]{border-color:var(--red);color:var(--red)}
#q{width:100%;height:46px;margin-top:14px;padding:0 14px;border:1px solid var(--line);border-radius:6px;background:var(--bg)}
label{display:flex;align-items:center;gap:8px;min-height:44px}label input{width:20px;height:20px}
#sum{margin:4px 0 12px}ul{list-style:none;margin:0;padding:0}li{border-top:1px solid var(--line);padding:14px 0;display:grid;grid-template-columns:minmax(0,1fr) auto;gap:2px 14px}
li b{font-size:17px;line-height:1.35}.d{text-align:end;font-weight:700;font-size:18px;color:var(--red);white-space:nowrap}.d small{display:block;font-weight:400}
.new{background:var(--red);color:var(--bg);font-size:13px;padding:1px 6px;border-radius:4px;margin-inline-end:6px}
li a{color:var(--slate);display:inline-block;padding:8px 0}
#more{width:100%;margin:8px 0 40px;border:1px solid var(--ink);background:none;border-radius:6px;font-weight:700}[hidden]{display:none!important}
</style></head><body>
<header><div><h1>부동산 펀드 레이더</h1><p class="note">__UPDATED__ 갱신. 자료: 금융위원회 펀드상품기본정보</p>
<div class="tabs"><button data-t="new">신규 설정</button><button data-t="mat">만기 임박</button></div></div></header>
<main><input id="q" type="search" placeholder="펀드 이름, 운용사 검색" aria-label="펀드 이름, 운용사 검색">
<label><input id="re" type="checkbox"> 증권형·재간접형 포함</label>
<p id="sum" aria-live="polite"></p><ul id="list"></ul><button id="more">더 보기</button></main>
<script>{
const D=__DATA__,$=i=>document.getElementById(i),now=new Date();now.setHours(0,0,0,0);
const esc=s=>String(s).replace(/[&<>"']/g,c=>"&#"+c.charCodeAt(0)+";");
const fmt=s=>s?s.slice(0,4)+"."+s.slice(4,6)+"."+s.slice(6):"미확인";
let seen=null;try{seen=JSON.parse(localStorage.getItem("seen"))}catch{}
const old=Array.isArray(seen)?new Set(seen):null;
for(const v of D){v.isNew=!!old&&!v.c.some(c=>old.has(c));if(v.d){v.m=(+v.d.slice(0,4)+5)+v.d.slice(4);v.left=(new Date(+v.m.slice(0,4),v.m.slice(4,6)-1,+v.m.slice(6))-now)/864e5}}
try{localStorage.setItem("seen",JSON.stringify(D.flatMap(v=>v.c)))}catch{}
let tab="new",max=100;
function draw(){const q=$("q").value.trim().toLowerCase();
 let l=D.filter(v=>($("re").checked||!v.r)&&v.n.toLowerCase().includes(q));
 if(tab==="mat"){l=l.filter(v=>v.d>="20200101"&&v.left<=365);
  l.sort((a,b)=>(a.left<0)-(b.left<0)||(a.left<0?b.left-a.left:a.left-b.left))}
 const fresh=l.filter(v=>v.isNew).length;
 $("sum").textContent=tab==="new"?`설정일 최신순 ${l.length}건`+(old?`, 지난 방문 이후 신규 ${fresh}건`:""):`2020년 이후 설정, 1년 안에 5년이 되거나 이미 지난 ${l.length}건. 만기는 설정일+5년으로 추정한 값입니다.`;
 document.querySelectorAll("[data-t]").forEach(b=>b.setAttribute("aria-pressed",b.dataset.t===tab));
 $("list").innerHTML=l.slice(0,max).map(v=>`<li><div>${v.isNew?'<span class="new">신규</span>':""}<b>${esc(v.n)}</b><br><small>${tab==="mat"?"설정 "+fmt(v.d)+", ":""}코드 ${esc(v.c[0])}${v.c.length>1?` 외 ${v.c.length-1}개 종류`:""}</small><br><a href="https://search.naver.com/search.naver?where=news&query=${encodeURIComponent(v.n)}" target="_blank" rel="noopener">관련 뉴스 찾기</a></div><div class="d">${tab==="new"?fmt(v.d)+"<small>설정일</small>":fmt(v.m)+`<small>${v.left<0?"추정 만기 지남":"추정 만기"}</small>`}</div></li>`).join("")||"<li>조건에 맞는 펀드가 없습니다.</li>";
 $("more").hidden=l.length<=max}
document.querySelector(".tabs").onclick=e=>{const b=e.target.closest("[data-t]");if(b){tab=b.dataset.t;max=100;draw()}};
$("q").oninput=$("re").onchange=()=>{max=100;draw()};$("more").onclick=()=>{max+=100;draw()};draw();
}</script></body></html>
"""


def main():
    data = group(funds())
    if not data:
        raise RuntimeError("펀드 자료가 비어 있어 웹페이지를 바꾸지 않습니다.")
    js = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    html = PAGE.replace("__UPDATED__", dt.datetime.now(KST).strftime("%Y.%m.%d %H:%M")).replace("__DATA__", js)
    os.makedirs("out", exist_ok=True)
    with open("out/index.html", "w", encoding="utf-8") as f:
        f.write(html)
    since = [g for g in data if g["d"] >= "20200101"]
    print(f"펀드 {len(data)}개 (2020년 이후 설정 {len(since)}개), 설정일 없음 {sum(not g['d'] for g in data)}개")
    print("최근 설정:", *[f"\n  {g['d']} {g['n']}" for g in data[:5]])


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as e:
        sys.exit(f"[실패] {e}")
