"""송이모지 순인원 예측 이벤트 (Streamlit)"""
import base64
import csv
import hmac
import html
import io
import json
import math
import os
import re
import sqlite3
import struct
import wave
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from banner_data import BANNER_B64

# ───────────── 설정 (여기만 고치면 돼요) ─────────────
KST = timezone(timedelta(hours=9))
EVENT_START = date(2026, 11, 23)   # 이벤트 시작일 (임시)
EVENT_END = date(2026, 11, 30)     # 이벤트 종료일 (임시, 당일 23:59까지)
DISCORD_URL = "https://discord.com/invite/songemoji"
BGM_VIDEO_ID = "_xHknbGUzk0"        # 배경음악 유튜브 영상 ID (Duggy - 그 때 그 날들)
BGM_VOLUME = 35                    # 배경음악 기본 볼륨 (0~100)
FX_DEFAULT = 70                    # 효과음 기본 볼륨 (0~100)
ALERT_WINDOW_DAYS = 3              # 달성 팝업을 보여주는 기간(일)
# 관리진 비밀번호는 Streamlit 앱 설정의 Secrets에 ADMIN_PASSWORD로 넣는 걸 권장해요.
# Secrets를 쓰기 어렵다면 아래 따옴표 안에 직접 적어도 돼요. (단, 공개 저장소에 올리면 누구나 볼 수 있어요)
ADMIN_PASSWORD_FALLBACK = ""
DB_PATH = Path(os.environ.get("SONGEMOJI_DB", "data/songemoji.db"))

st.set_page_config(page_title="순인원 예측 이벤트", page_icon="🌸", layout="wide")

# ───────────── 효과음 ─────────────
# 소리 파일 없이 코드로 직접 만든 짧은 WAV 소리를 써요. (클릭 = 뿅~, 접수/달성 = 반짝반짝)
def _wav(parts, rate=22050, gain=1.0) -> bytes:
    """parts = [(시작초, 길이초, 시작Hz, 끝Hz, 크기), ...] 를 하나의 WAV로 합쳐요."""
    n = int((max(st_ + d for st_, d, *_ in parts) + 0.05) * rate)
    buf = [0.0] * n
    for start, dur, f0, f1, vol in parts:
        i0, m, ph = int(start * rate), int(dur * rate), 0.0
        for k in range(m):
            x = k / m
            ph += 2 * math.pi * (f0 * (f1 / f0) ** x) / rate
            env = min(1.0, k / (0.008 * rate)) * (1 - x) ** 2
            if i0 + k < n:
                buf[i0 + k] += gain * vol * env * math.sin(ph)
    pcm = b"".join(struct.pack("<h", int(max(-1.0, min(1.0, v)) * 32000)) for v in buf)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


@st.cache_resource
def sounds(fx: int) -> dict:
    pops = [
        _wav([(0, 0.14, 480 * m, 980 * m, 0.55), (0.05, 0.10, 1760 * m, 1760 * m, 0.2)], gain=fx / 100)
        for m in (1, 1.122, 1.26, 1.335)  # 누를 때마다 음이 살짝 달라져요
    ]
    chime = _wav([(0, 0.12, 520, 1040, 0.45)] +
                 [(0.1 + i * 0.09, 0.3, f, f, 0.35) for i, f in enumerate((1047, 1319, 1568, 2093))],
                 gain=fx / 100)
    return {"pops": pops, "chime": chime}


SOUND_JS = """
<script>
(function(){
  var P = window.parent; if(!P) return;
  try{ if(P.__songPop) P.document.removeEventListener("click", P.__songPop, true); }catch(err){}  // 예전 것 제거
  var pool = __POPS__.map(function(u){ var a = new P.Audio(u); a.preload = "auto"; return a; });
  P.__songPop = function(e){
    if(!(e.target.closest && e.target.closest("button, a"))) return;
    var a = pool[Math.floor(Math.random() * pool.length)];
    try{ a.currentTime = 0; var r = a.play(); if(r && r.catch) r.catch(function(){}); }catch(err){}
  };
  P.document.addEventListener("click", P.__songPop, true);
})();
</script>
"""


BGM_HTML = """
<style>html, body {margin:0; background:transparent;} #yt {position:absolute; left:-9999px; width:1px; height:1px;}</style>
<div id="yt"></div>
<script>
var ID = "__ID__", VOL = __VOL__, player = null, ready = false, gestured = false, mode = "off", want = true;
function setVol(v){ VOL = +v; if(ready){ player.setVolume(VOL); } }
function apply(){            // 켜기/끄기 상태를 노래에 반영
  if(!ready) return;
  if(!want){ if(mode !== "off"){ player.pauseVideo(); mode = "off"; } return; }
  if(mode === "off"){
    player.setVolume(VOL);
    if(gestured){ player.unMute(); mode = "on"; } else { player.mute(); mode = "muted"; }   // 입장 직후엔 소리 없이 먼저 재생
    player.playVideo();
  }
}
function unmute(){           // 브라우저는 사용자가 한 번 누른 뒤에만 소리를 허용해요
  if(!ready || !want || mode !== "muted") return;
  player.unMute(); player.setVolume(VOL); player.playVideo(); mode = "on";
}
window.onYouTubeIframeAPIReady = function(){
  player = new YT.Player("yt", {
    height: "1", width: "1", videoId: ID,
    playerVars: {loop: 1, playlist: ID, controls: 0, playsinline: 1, rel: 0},
    events: {
      onReady: function(){ ready = true; apply(); },
      onStateChange: function(e){ if(e.data === 0){ player.seekTo(0); player.playVideo(); } }   // 끝나면 처음부터 반복
    }
  });
};
function firstGesture(){ gestured = true; unmute(); }
["pointerdown", "keydown", "touchstart"].forEach(function(t){
  document.addEventListener(t, firstGesture, true);
  try{ window.parent.document.addEventListener(t, firstGesture, true); }catch(err){}
});
function sync(){             // ☰ 메뉴의 '소리 설정' 값(볼륨, 켜기/끄기)을 읽어서 반영
  try{
    var el = window.parent.document.querySelector(".songvol"); if(!el) return;
    var t = el.textContent, b = /bgm=([0-9]+)/.exec(t), p = /play=([01])/.exec(t);
    if(b && +b[1] !== VOL){ setVol(b[1]); }
    if(p){ var w = (p[1] === "1"); if(w !== want){ want = w; apply(); } }
  }catch(err){}
}
setInterval(sync, 300);
var sc = document.createElement("script"); sc.src = "https://www.youtube.com/iframe_api"; document.head.appendChild(sc);
</script>
"""


def bgm_html() -> str:
    return BGM_HTML.replace("__ID__", BGM_VIDEO_ID).replace("__VOL__", str(BGM_VOLUME))


def fx_volume() -> int:
    """아래 '효과음 볼륨' 슬라이더 값 (0~100)"""
    return int(st.session_state.get("v_fx", FX_DEFAULT))


def sound_js() -> str:
    uris = ["data:audio/wav;base64," + base64.b64encode(w).decode() for w in sounds(fx_volume())["pops"]]
    return SOUND_JS.replace("__POPS__", json.dumps(uris))


def play_chime() -> None:
    """서버가 소리를 내려보내 자동 재생해요. (예측 접수, 달성 팝업)"""
    if fx_volume() == 0:
        return
    try:
        st.audio(sounds(fx_volume())["chime"], format="audio/wav", autoplay=True)
    except TypeError:  # autoplay를 지원하지 않는 옛 버전
        pass


CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Jua&display=swap');
html, body, .stApp, [data-testid="stDialog"], div[role="dialog"] {font-family:'Jua','Apple SD Gothic Neo','Malgun Gothic',sans-serif !important;}
.stApp *:not([data-testid="stIconMaterial"]):not([data-testid="stExpanderToggleIcon"]),
[data-testid="stDialog"] *:not([data-testid="stIconMaterial"]),
input::placeholder, textarea::placeholder {font-family:'Jua','Apple SD Gothic Neo','Malgun Gothic',sans-serif !important;}
.stApp h1, .stApp h2, .stApp h3, .stApp h4, .stApp strong, .stApp b {font-weight:400 !important;}
.stApp {background:radial-gradient(#ffe1ef 1.5px, transparent 1.5px) 0 0/28px 28px #fff7fb; color:#5a2a44; overflow-x:hidden;}
header[data-testid="stHeader"] {display:none !important;}
footer, #MainMenu {visibility:hidden;}
.block-container, [data-testid="stMainBlockContainer"] {max-width:1180px; padding-top:0 !important; padding-bottom:3rem !important; padding-left:1rem; padding-right:1rem;}
[data-testid="stMain"], [data-testid="stAppViewContainer"] > section {padding-top:0 !important;}
.stElementContainer:has(style) {position:absolute; width:1px; height:0; overflow:hidden; margin:0;}
[data-testid="stHeaderActionElements"], .stApp h1 a, .stApp h2 a {display:none !important;}
.hero {position:relative; width:100vw; margin-left:calc(50% - 50vw); height:clamp(240px,40vw,560px);
  border-radius:0 0 36px 36px; border-bottom:4px solid #fff; box-shadow:0 8px 0 #ffc2dd;
  background-size:cover; background-position:center; background-repeat:no-repeat;}
.titlecard {position:relative; width:calc((100% - 2rem) * 0.5652); margin:-44px auto 22px; text-align:center;
  background:#fff; border:3px solid #ffd3e6; border-radius:24px; box-shadow:0 6px 0 #ffc2dd; padding:14px 12px;}
.logo {display:inline-block; background:#ff7eb6; color:#fff; padding:6px 18px; border-radius:999px; box-shadow:0 4px 0 #ffc2dd;}
.titlecard h1 {font-size:44px; font-weight:400; margin:12px 0 4px; color:#5a2a44;}
.sub {color:#a0607f; margin:0;}
.pill {display:inline-block; background:#ffc2dd; border-radius:999px; padding:5px 18px; margin-top:10px;}
.side {background:#fff; border:3px solid #ffd3e6; border-radius:24px; box-shadow:0 6px 0 #ffc2dd; padding:16px; margin-bottom:18px;}
.side h3 {font-size:20px; font-weight:400; margin:0 0 6px; color:#5a2a44;}
.side ul {list-style:none; margin:8px 0 0; padding:0; max-height:420px; overflow-y:auto;}
.side li {background:#fff7fb; border-radius:14px; padding:8px 12px; margin-top:8px; word-break:break-all;}
.tag {display:inline-block; background:#ffc2dd; border-radius:999px; padding:2px 14px; font-size:14px;}
.evt h2 {font-size:30px; font-weight:400; margin:8px 0 2px; color:#5a2a44;}
[data-testid="stWidgetLabel"], [data-testid="stWidgetLabel"] *, .stApp label, .stApp label * {color:#000 !important;}
.flabel {color:#000 !important; font-size:18px; margin:8px 0 4px;}
.stApp [data-baseweb="input"], .stApp [data-baseweb="base-input"], .stApp [data-baseweb="input"] > div {background:#fff !important;}
.stApp [data-baseweb="input"] input, .stApp input, .stApp textarea {color:#000 !important; -webkit-text-fill-color:#000 !important; background:#fff !important;}
.stApp input::placeholder, .stApp textarea::placeholder {color:#9a7a8a !important; -webkit-text-fill-color:#9a7a8a !important;}
[data-baseweb="input"], [data-baseweb="base-input"] {background:#fff !important;}
[data-testid="stForm"] {background:#fff; border:3px solid #ffd3e6; border-radius:32px; padding:36px 30px 32px; box-shadow:0 6px 0 #ffc2dd;}
.stFormSubmitButton button, .stButton button {border-radius:22px; background:#ff7eb6; color:#fff; border:0; font-size:22px; padding:14px; box-shadow:0 5px 0 #e0559a;}
.stFormSubmitButton button:disabled {background:#d9a8bf; box-shadow:0 5px 0 #b98aa3;}
@media (max-width:640px) {
  .titlecard {width:100%;}
  [data-testid="stHorizontalBlock"]:has(> *:nth-child(3)) {flex-direction:column !important;}
  [data-testid="stHorizontalBlock"]:has(> *:nth-child(3)) > *:nth-child(1) {order:2;}
  [data-testid="stHorizontalBlock"]:has(> *:nth-child(3)) > *:nth-child(3) {display:none;}
}
[data-testid="stForm"] [data-testid="stHorizontalBlock"] {flex-wrap:nowrap !important; align-items:center;}
[data-testid="stForm"] [data-testid="stColumn"], [data-testid="stForm"] [data-testid="column"] {min-width:0 !important;}
.stSlider [role="slider"] {background-color:#ff7eb6 !important;}
[data-testid="stToolbar"], [data-testid="stDeployButton"], [data-testid="stStatusWidget"] {display:none !important;}
.st-key-hamb {position:fixed !important; top:12px !important; right:16px !important; left:auto !important; bottom:auto !important; z-index:1002; width:auto !important;}
.st-key-hamb button {width:52px; height:52px; padding:0 !important; border-radius:50%; background:#fff !important; border:3px solid #ff7eb6 !important; box-shadow:0 4px 0 #ffc2dd !important;}
.st-key-hamb button, .st-key-hamb button * {color:#ff7eb6 !important; font-size:28px !important; line-height:1;}
.st-key-menupanel {position:fixed !important; top:76px; right:14px; left:auto; z-index:1001; width:min(92vw,560px) !important; max-height:78vh; overflow:auto; background:#fff; border:3px solid #ffd3e6; border-radius:24px; box-shadow:0 6px 0 #ffc2dd; padding:16px;}
.st-key-menupanel *:not([data-testid="stIconMaterial"]) {color:#5a2a44;}
.st-key-menupanel label, .st-key-menupanel label * {color:#000 !important;}
.st-key-menupanel textarea, .st-key-menupanel input {color:#000 !important; -webkit-text-fill-color:#000 !important; background:#fff !important;}
.st-key-menupanel .stButton button *, .st-key-menupanel .stFormSubmitButton button * {color:#fff !important;}
.led {position:absolute; top:clamp(14px,3vw,34px); left:50%; transform:translateX(-50%); z-index:2;
  width:min(560px, calc(100% - 150px)); height:58px; overflow:hidden; box-sizing:border-box;
  border:4px solid #fff; border-radius:22px; background:#1b0612; box-shadow:0 6px 0 rgba(90,20,60,.35);}
.led .track {display:inline-block; padding-left:100%; white-space:nowrap; line-height:50px; font-size:27px;
  color:#ffa6d2; -webkit-text-stroke:0.8px #ffa6d2; text-shadow:0 0 8px #ff4f9f, 0 0 2px #fff; animation:ledscroll 20s linear infinite;}
.led::after {content:""; position:absolute; inset:0; pointer-events:none;
  background:radial-gradient(circle at center, rgba(27,6,18,0) 0 52%, rgba(27,6,18,.72) 72%) 0 0/3px 3px;}
@keyframes ledscroll {from {transform:translateX(0);} to {transform:translateX(-100%);}}
.notice {background:#fff; border:3px solid #ffd3e6; border-radius:32px; box-shadow:0 6px 0 #ffc2dd; padding:22px 24px; margin-bottom:18px;}
.notice h2 {font-size:26px; font-weight:400; margin:0 0 6px; color:#5a2a44;}
.nitem {background:#fff7fb; border-radius:18px; padding:12px 14px; margin-top:10px;}
.nhead {display:flex; justify-content:space-between; gap:8px; color:#5a2a44;}
.nhead span {color:#a0607f; font-size:14px;}
.nbody {margin-top:6px; color:#5a2a44; word-break:break-word;}
.nitem.muted {text-align:center; color:#a0607f;}
.stElementContainer:has(.songvol) {position:absolute; width:1px; height:1px; overflow:hidden; opacity:0; pointer-events:none; margin:0;}
.stLinkButton {margin-top:18px;}
.stElementContainer:has(iframe[height="0"]), .stElementContainer:has([data-testid="stAudio"]) {position:absolute; width:1px; height:1px; overflow:hidden; opacity:0; pointer-events:none; margin:0;}
.stLinkButton a {border-radius:22px; border:3px solid #ff7eb6; background:#fff; box-shadow:0 5px 0 #ffc2dd; padding:14px;}
.stLinkButton a, .stLinkButton a *, .stLinkButton a:hover, .stLinkButton a:hover * {color:#5a2a44 !important; font-size:20px;}
</style>
"""


# ───────────── 시간 / 기간 ─────────────
def today_kst() -> date:
    return datetime.now(KST).date()


def phase() -> str:
    t = today_kst()
    if t < EVENT_START:
        return "before"
    return "after" if t > EVENT_END else "open"


# ───────────── 날짜 인식 ─────────────
_FULL = re.compile(r"(\d{4})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})")
_KO = re.compile(r"(\d{1,2})\s*월\s*(\d{1,2})")
_SHORT = re.compile(r"(\d{1,2})\s*[.\-/]\s*(\d{1,2})")


def parse_date(text: str):
    m = _FULL.search(text)
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = _KO.search(text) or _SHORT.search(text)
        if not m:
            return None
        y, (mo, d) = None, map(int, m.groups())
    return (y, mo, d) if 1 <= mo <= 12 and 1 <= d <= 31 else None


def is_hit(pred_text: str, achieved: date) -> bool:
    p = parse_date(pred_text)
    return bool(p and p[1] == achieved.month and p[2] == achieved.day and (p[0] in (None, achieved.year)))


# ───────────── 저장소 (SQLite) ─────────────
def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.executescript(
        """CREATE TABLE IF NOT EXISTS predictions(
             id INTEGER PRIMARY KEY AUTOINCREMENT, nick TEXT NOT NULL, pred TEXT NOT NULL, created TEXT NOT NULL);
           CREATE TABLE IF NOT EXISTS notices(
             id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, body TEXT NOT NULL, created TEXT NOT NULL);
           CREATE TABLE IF NOT EXISTS milestones(
             level INTEGER PRIMARY KEY, achieved TEXT NOT NULL, winners TEXT NOT NULL, created TEXT NOT NULL);"""
    )
    for ddl in ("ALTER TABLE predictions ADD COLUMN ampm TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE milestones ADD COLUMN ampm TEXT NOT NULL DEFAULT ''"):
        try:
            con.execute(ddl)
        except sqlite3.OperationalError:  # 이미 있으면 통과
            pass
    return con


def when_label(pred: str, ampm: str = "") -> str:
    return f"{pred} {ampm}".strip()


def now_iso() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


def add_prediction(nick: str, pred: str, ampm: str) -> None:
    with closing(connect()) as con:
        con.execute("INSERT INTO predictions(nick,pred,ampm,created) VALUES (?,?,?,?)", (nick, pred, ampm, now_iso()))
        con.commit()


def all_predictions():
    with closing(connect()) as con:
        return [dict(r) for r in con.execute("SELECT nick,pred,ampm,created FROM predictions ORDER BY id DESC")]


def participants():
    seen, out = set(), []
    for r in reversed(all_predictions()):
        if r["nick"] not in seen:
            seen.add(r["nick"])
            out.append(r["nick"])
    return out


def latest_milestone():
    with closing(connect()) as con:
        r = con.execute("SELECT * FROM milestones ORDER BY level DESC LIMIT 1").fetchone()
        return dict(r) if r else None


def apply_count(current: int, achieved: date, ampm: str):
    """100명 단위를 새로 넘겼으면 기록하고 달성한 단위 목록을 돌려줘요."""
    top = current // 100 * 100
    with closing(connect()) as con:
        last = con.execute("SELECT COALESCE(MAX(level),0) FROM milestones").fetchone()[0]
        if top < 100 or top <= last:
            return []
        levels = [top] if last == 0 else list(range(last + 100, top + 1, 100))
        winners = []
        for r in con.execute("SELECT nick,pred,ampm FROM predictions ORDER BY id"):
            # 날짜가 같고, 오전/오후까지 같아야 정답 (예전 기록처럼 오전/오후가 없으면 날짜만 봐요)
            if is_hit(r["pred"], achieved) and (not r["ampm"] or r["ampm"] == ampm) and r["nick"] not in winners:
                winners.append(r["nick"])
        for lv in levels:
            con.execute(
                "INSERT OR REPLACE INTO milestones(level,achieved,winners,created,ampm) VALUES (?,?,?,?,?)",
                (lv, achieved.isoformat(), json.dumps(winners, ensure_ascii=False), now_iso(), ampm),
            )
        con.commit()
    return levels


def list_notices(limit: int = 5):
    with closing(connect()) as con:
        return [dict(r) for r in con.execute("SELECT id,title,body,created FROM notices ORDER BY id DESC LIMIT ?", (limit,))]


def add_notice(title: str, body: str) -> None:
    with closing(connect()) as con:
        con.execute("INSERT INTO notices(title,body,created) VALUES (?,?,?)", (title, body, now_iso()))
        con.commit()


def delete_notice(notice_id: int) -> None:
    with closing(connect()) as con:
        con.execute("DELETE FROM notices WHERE id=?", (notice_id,))
        con.commit()


def clear_milestones() -> None:
    with closing(connect()) as con:
        con.execute("DELETE FROM milestones")
        con.commit()


# ───────────── 관리진 ─────────────
def admin_password() -> str:
    try:
        pw = str(st.secrets["ADMIN_PASSWORD"]).strip()
        if pw:
            return pw
    except Exception:
        pass
    return os.environ.get("ADMIN_PASSWORD", "").strip() or ADMIN_PASSWORD_FALLBACK.strip()


def admin_panel() -> None:
    st.markdown("#### 📢 공지 올리기")
    with st.form("notice_form", clear_on_submit=True):
        n_title = st.text_input("공지 제목", max_chars=60)
        n_body = st.text_area("공지 내용", max_chars=1000, height=120)
        if st.form_submit_button("공지 올리기", use_container_width=True):
            if n_title.strip() and n_body.strip():
                add_notice(n_title.strip(), n_body.strip())
                st.rerun()
            else:
                st.warning("제목과 내용을 모두 적어주세요 🥺")
    for n in list_notices(10):
        if st.button(f"🗑 삭제 · {n['title']}", key=f"del_{n['id']}"):
            delete_notice(n["id"])
            st.rerun()
    st.markdown("#### 📈 순인원 반영 (봇 제외)")
    with st.form("count"):
        cur = st.number_input("현재 순인원", min_value=0, step=1)
        ach = st.date_input("달성 날짜", value=today_kst())
        ach_ampm = st.radio("달성 시간대", ["오전", "오후"], horizontal=True)
        if st.form_submit_button("반영하기", use_container_width=True):
            levels = apply_count(int(cur), ach, ach_ampm)
            if levels:
                st.session_state.pop("seen", None)  # 팝업 다시 띄우기
                st.rerun()
            else:
                st.info("새로 달성한 100명 단위가 없어요.")
    st.markdown("#### 📋 전체 예측 기록")
    rows = all_predictions()
    st.caption(f"총 {len(rows)}건")
    st.dataframe(
        [{"닉네임": r["nick"], "예측 날짜": when_label(r["pred"], r["ampm"]), "제출 시각": r["created"]} for r in rows],
        use_container_width=True, hide_index=True,
    )
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["닉네임", "예측 날짜", "제출 시각"])
    w.writerows([[r["nick"], when_label(r["pred"], r["ampm"]), r["created"]] for r in rows])
    st.download_button("CSV로 내려받기", buf.getvalue().encode("utf-8-sig"), "predictions.csv", "text/csv")
    if st.button("달성 기록 초기화"):
        clear_milestones()
        st.session_state.pop("seen", None)
        st.rerun()
    if st.button("로그아웃"):
        st.session_state.admin = False
        st.rerun()


# ───────────── 화면 조각 ─────────────
def field_label(text: str) -> None:
    """입력칸 이름을 직접 그려서 어떤 테마에서도 검정색으로 보이게 해요."""
    st.markdown(f'<div class="flabel" style="color:#000;">{html.escape(text)}</div>', unsafe_allow_html=True)


@st.cache_resource
def banner_style() -> str:
    return f"background-image:url(data:image/gif;base64,{BANNER_B64})"


def notice_html() -> str:
    rows = list_notices(5)
    if rows:
        items = "".join(
            f'<div class="nitem"><div class="nhead"><b>{html.escape(r["title"])}</b>'
            f'<span>{html.escape(r["created"][:10])}</span></div>'
            f'<div class="nbody">{html.escape(r["body"]).replace(chr(10), "<br>")}</div></div>'
            for r in rows
        )
    else:
        items = '<div class="nitem muted">아직 올라온 공지가 없어요</div>'
    return f'<div class="notice"><h2>📢 공지사항</h2>{items}</div>'


def led_html() -> str:
    """사진 위 가운데에 떠서 오른쪽에서 왼쪽으로 흘러가는 LED 공지"""
    rows = list_notices(5)
    if rows:
        text = "   ✦   ".join(f'{r["title"]}: {" ".join(r["body"].split())}' for r in rows)
    else:
        text = "순인원 예측 이벤트에 오신 걸 환영해요! 편하게 놀다 가세요"
    dur = max(12, int(len(text) * 0.28) + 6)  # 글이 길수록 천천히
    return f'<div class="led"><span class="track" style="animation-duration:{dur}s">{html.escape(text)}</span></div>'


def side_card(title: str, names, empty: str = "") -> str:
    items = "".join(f"<li>{html.escape(n)}</li>" for n in names) or f"<li>{html.escape(empty)}</li>"
    return f'<div class="side"><h3>{html.escape(title)}</h3>{items and "<ul>" + items + "</ul>"}</div>'


@st.dialog("🎉 순인원 달성!")
def show_alert(ms: dict) -> None:
    play_chime()
    st.subheader(f"순인원 {ms['level']:,}명 달성!")
    winners = json.loads(ms["winners"])
    if winners:
        st.success(f"**{', '.join(winners)}** 님이 {when_label(ms['achieved'], ms.get('ampm') or '')} 예측을 정확하게 맞혔어요! 축하해요 💗")
    else:
        st.info("이번에는 날짜를 정확히 맞힌 분이 없어요 🥺 다음 100명 단위도 도전해주세요!")
    if st.button("확인"):
        st.rerun()


# ───────────── 페이지 ─────────────
st.markdown(CSS, unsafe_allow_html=True)
components.html(sound_js(), height=0)
components.html(bgm_html(), height=0)  # 보이지 않는 배경음악 플레이어 (켜기/끄기는 ☰ 메뉴에서)
st.markdown(f'<div class="hero" style="{banner_style()}">{led_html()}</div>', unsafe_allow_html=True)

ph = phase()
period = f"이벤트 기간  {EVENT_START:%Y.%m.%d} ~ {EVENT_END:%Y.%m.%d}"
st.markdown(
    f'<div class="titlecard"><span class="logo">🌸 송이모지 🌸</span><h1>순인원 예측 이벤트</h1>'
    f'<p class="sub">날짜를 적고 예측에 참여해보세요 ♡</p><span class="pill">{period}</span></div>',
    unsafe_allow_html=True,
)

ms = latest_milestone()
if ms and st.session_state.get("seen") != ms["level"]:
    st.session_state["seen"] = ms["level"]
    if datetime.fromisoformat(ms["created"]) > datetime.now(KST) - timedelta(days=ALERT_WINDOW_DAYS):
        st.balloons()
        show_alert(ms)

# 왼쪽: 참여자 목록 / 가운데: 이벤트 카드 / 오른쪽: 빈 칸(있어야 가운데 카드가 정확히 가운데에 와요)
left, mid, _spacer = st.columns([1, 2.6, 1])

with mid:  # 가운데를 먼저 그려야 제출 직후 왼쪽 목록에 바로 반영돼요
    status = {"open": "🔥 진행 중", "before": "⏳ 시작 전", "after": "🔒 종료"}[ph]
    open_now = ph == "open"
    with st.form("predict", clear_on_submit=True):
        st.markdown(f'<div class="evt"><span class="tag">{status}</span><h2>예측 참여하기</h2>'
                    f'<p class="sub">예측하는 날짜를 직접 적어주세요!</p></div>', unsafe_allow_html=True)
        field_label("🐣 닉네임")
        nick = st.text_input("닉네임", max_chars=16, placeholder="닉네임을 적어주세요",
                             disabled=not open_now, label_visibility="collapsed")
        field_label("📅 예측 날짜")
        c_date, c_ampm = st.columns([2.2, 1.3])
        with c_date:
            pred = st.text_input("예측 날짜", max_chars=40, placeholder="예: 12월 25일",
                                 disabled=not open_now, label_visibility="collapsed")
        with c_ampm:
            ampm = st.radio("오전/오후", ["오전", "오후"], horizontal=True,
                            disabled=not open_now, label_visibility="collapsed")
        submitted = st.form_submit_button("예측 제출하기 💌", use_container_width=True, disabled=not open_now)
        msg = st.empty()  # 안내 메시지가 카드 안, 버튼 아래에 나와요
    if not open_now:
        msg.info("아직 이벤트 기간이 아니에요. 시작일에 만나요 💗" if ph == "before"
                else "이벤트가 종료됐어요. 참여해주셔서 감사합니다 💗")
    saved = False
    if submitted:
        nick, pred = nick.strip(), pred.strip()
        if phase() != "open":  # 제출 시점에 서버에서 한 번 더 확인
            msg.error("이벤트 기간이 아니에요.")
        elif not nick or not pred:
            msg.warning("닉네임과 예측 날짜를 적어주세요 🥺")
        elif not parse_date(pred):
            msg.warning("날짜를 인식하지 못했어요. 예: 12월 25일, 2026.12.25 🥺")
        else:
            add_prediction(nick, pred, ampm)
            msg.success(f"🎉 {when_label(pred, ampm)} 예측이 완료됐어요!")
            saved = True
    if saved:
        play_chime()
    st.link_button("💬 송이모지 디스코드 서버 놀러가기", DISCORD_URL, use_container_width=True)

with left:
    names = participants()
    st.markdown(side_card("참여한 애송이분들", names, "아직 참여자가 없어요"), unsafe_allow_html=True)
    if names:
        st.caption(f"총 {len(names)}명")

# ───────────── 오른쪽 위 ☰ 메뉴 ─────────────
def _toggle_menu() -> None:
    st.session_state["menu_open"] = not st.session_state.get("menu_open", False)


def _keep(key: str, widget_key: str, default):
    """메뉴를 닫아도 설정값이 사라지지 않게, 값을 따로 보관해서 위젯에 넣어줘요."""
    if widget_key not in st.session_state:
        st.session_state[widget_key] = st.session_state.get(key, default)


def sound_tab() -> None:
    _keep("v_on", "w_on", True)
    _keep("v_bgm", "w_bgm", BGM_VOLUME)
    _keep("v_fx", "w_fx", FX_DEFAULT)
    st.toggle("🎵 배경음악 켜기", key="w_on",
              on_change=lambda: st.session_state.update(v_on=st.session_state["w_on"]))
    st.caption("Duggy - 그 때 그 날들 (반복 재생). 처음엔 소리 없이 시작하고, 화면을 한 번 누르면 소리가 켜져요.")
    st.slider("🎵 배경음악 볼륨", 0, 100, key="w_bgm",
              on_change=lambda: st.session_state.update(v_bgm=st.session_state["w_bgm"]))
    st.slider("🔔 효과음 볼륨", 0, 100, key="w_fx",
              on_change=lambda: st.session_state.update(v_fx=st.session_state["w_fx"], fx_preview=True))
    st.caption("0으로 내리면 소리가 꺼져요. 효과음 막대를 움직이면 그 크기로 한 번 들려줘요.")
    if st.session_state.pop("fx_preview", False) and fx_volume() > 0:
        st.audio(sounds(fx_volume())["pops"][1], format="audio/wav", autoplay=True)


def admin_section() -> None:
    pw = admin_password()
    if not pw:
        st.warning("관리진 비밀번호가 아직 설정되지 않았어요. 앱 설정의 Secrets에 ADMIN_PASSWORD = \"원하는비밀번호\"를 넣고 앱을 재시작해주세요.")
    elif not st.session_state.get("admin"):
        with st.form("login"):
            typed = st.text_input("비밀번호", type="password")
            if st.form_submit_button("확인"):
                if hmac.compare_digest(typed.encode(), pw.encode()):
                    st.session_state.admin = True
                    st.rerun()
                else:
                    st.error("비밀번호가 달라요 🥺")
    else:
        admin_panel()


# ☰ 버튼은 CSS로 화면 오른쪽 위에 고정돼요 (.st-key-hamb)
st.button("☰", key="hamb", on_click=_toggle_menu)

if st.session_state.get("menu_open"):
    with st.container(key="menupanel"):  # 오른쪽 위에 떠 있는 메뉴 카드 (.st-key-menupanel)
        st.button("✕ 닫기", key="menu_close", on_click=_toggle_menu)
        tab_sound, tab_notice, tab_admin = st.tabs(["🔊 소리 설정", "📢 공지", "🔒 관리진 전용"])
        with tab_sound:
            sound_tab()
        with tab_notice:
            st.markdown(notice_html(), unsafe_allow_html=True)
        with tab_admin:
            admin_section()

# 노래가 나오는 창이 읽어 가는 현재 배경음악 설정 (화면에는 보이지 않아요)
st.markdown(
    f'<div class="songvol" style="display:none">bgm={int(st.session_state.get("v_bgm", BGM_VOLUME))};'
    f'fx={fx_volume()};play={1 if st.session_state.get("v_on", True) else 0}</div>',
    unsafe_allow_html=True,
)
