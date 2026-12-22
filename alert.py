"""
跑馬地主力策略臨場手機通知（只讀賠率，唔會投注）

Tony 2026/12/22 決定：ntfy 只留「跑馬地主力」，取消耐性D 同沙田博冷通知。
跑馬地主力條件：跑馬地、第五班、路程 1400–1650 米（冇賠率門檻，合條件就買）。
買法：四重彩，膽 1熱＋4熱（膽喺頭四名任何位置），拖第 5–10 熱，
6 隻腳揀 2 隻 × 24 種次序＝360 注，每注 $5（$1,800）。熱門按獨贏賠率由低至高，同賠率細馬號排先。

開跑前 30 分鐘起每 2.5 分鐘、開跑前 7 分鐘內每 30 秒讀一次獨贏賠率（寫入 data/{季}_賠率監察.csv）。
開跑前約 7 分鐘經 ntfy 推送膽同腳嘅馬號；之後如果膽或者腳變咗，再推「更新」（最多 3 次）。

用法：
  python alert.py auto        # 處理之後 45 分鐘內開始監察嘅候選場次
  python alert.py race 6      # 即刻監察今日第 6 場（只限主力場次；其他場次會略過）
  python alert.py race 6 force  # 唔理條件照監察（測試用）
  python alert.py test        # 只發一個測試通知
"""
import csv
import json
import math
import os
import subprocess
import sys
from pathlib import Path
import urllib.request
from datetime import datetime, timedelta
from time import sleep

import recorder as R

WINDOW_MIN = 30          # 開跑前幾多分鐘開始
EVERY_SEC = 150          # 每 2.5 分鐘
FAST_MIN = 7             # 開跑前 7 分鐘內（Tony 12/16 要求）
FAST_SEC = 30            # 改為每 30 秒讀一次
PUSH_EVERY_SEC = 120     # 快讀期間每 2 分鐘先 push 一次資料（達標即刻 push）
THRESHOLD = 0.55
LOOKAHEAD_MIN = 45       # 今次執行處理幾多分鐘內開始窗口嘅場次
ALERT_MIN = 7            # 開跑前幾多分鐘推送膽腳（Tony 2026-12-22 改 7 分鐘）
UNIT = 5                 # 每注金額（Tony 2026/12/21 定 $5）
MAX_UPDATES = 3          # 推送之後排名變咗，最多再推幾次更新
STRATEGY = "跑馬地主力"
TOPIC = os.environ.get("NTFY_TOPIC") or "hkodds-a7k3q9x2m4"
COLS = R.COLUMNS + ["頭三熱合計機率", "已通知"]


def notify(title, msg, priority=4, tags=None):
    body = json.dumps({"topic": TOPIC, "title": title, "message": msg,
                       "priority": priority, "tags": tags or ["horse_racing"]}).encode()
    req = urllib.request.Request("https://ntfy.sh/", data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            print(f"  ntfy 已發送（HTTP {r.status}）：{title}")
            return True
    except Exception as e:  # noqa: BLE001
        print(f"  ⚠️ ntfy 發送失敗：{e!r}"[:300])
        return False


def card_races(d):
    """由排位表攞今日每場資料：{場次: (場地, 班次, 路程, 匹數, 跑道)}"""
    p = R.DATA / f"{R.season_name(d)}_排位表.csv"
    out = {}
    if not p.exists():
        return out
    with open(p, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if r.get("日期") != f"{d:%Y/%m/%d}":
                continue
            k = int(r["場次"])
            v = out.get(k, (r["場地"], r["班次"], int(r["路程"] or 0), 0, r.get("跑道", "")))
            out[k] = (v[0], v[1], v[2], v[3] + 1, v[4])
    return out


def strategy_of(info):
    venue, cls, dist, n, track = info
    if venue == "跑馬地" and cls == "第五班" and 1400 <= dist <= 1650:
        return STRATEGY
    return None


def race_strategies(d):
    return {k: s for k, info in sorted(card_races(d).items()) if (s := strategy_of(info))}


def candidates(d):
    return list(race_strategies(d))


def selection(rk):
    """回傳 (膽, 腳)：膽＝1熱同4熱，腳＝第5–10熱"""
    return rk[0:1] + rk[3:4], rk[4:10]


def sel_key(rk):
    b, l = selection(rk)
    return tuple(r["馬號"] for _, _, r in b), tuple(sorted(r["馬號"] for _, _, r in l))


def alert_text(race, post, mins, rk, update=False):
    b, l = selection(rk)
    n = len(l)
    combos = 24 * math.comb(n, 2) if n >= 2 else 0
    fmt = lambda x: "、".join(f"{r['馬號']}號 {r['馬名']} {o:g}" for o, _, r in x)
    nos = lambda x: " ".join(r["馬號"] for _, _, r in x)
    head = "⚠️ 更新" if update else "🐎"
    title = f"{head} 跑馬地主力 第{race}場 {post:%H:%M}｜膽 {nos(b)}｜腳 {nos(l)}"
    msg = (f"距開跑約 {mins:.0f} 分鐘\n"
           f"膽（1熱、4熱）：{fmt(b)}\n"
           f"腳（第5–10熱）：{fmt(l)}\n"
           f"四重彩膽拖（膽任何位置）：{combos} 注 × ${UNIT}＝${combos * UNIT:,}\n"
           f"注單應該顯示 {combos} 注；以你落注時最新賠率為準。")
    if update:
        msg = "排名變咗，膽或腳唔同咗！\n" + msg
    return title, msg


def ranked(rows):
    live = [(R.num(r["獨贏賠率"]), r) for r in rows if R.num(r["獨贏賠率"])]
    live.sort(key=lambda x: (x[0], int(x[1]["馬號"]) if str(x[1]["馬號"]).isdigit() else 99))
    inv = sum(1 / o for o, _ in live)
    return [(o, (1 / o) / inv, r) for o, r in live]


def save_rows(d, rows):
    p = R.DATA / f"{R.season_name(d)}_賠率監察.csv"
    new = not p.exists()
    with open(p, "a", encoding="utf-8-sig" if new else "utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)


def r_alert_now(rows):
    return any(r.get("已通知") == "Y" for r in rows)


def monitor(site, d, code, venue, race, force=False, strategy=STRATEGY):
    st = {"date": f"{d:%Y/%m/%d}", "venue": venue, "code": code, "post": {}}
    alerted = False
    sent = None
    updates = 0
    last = None
    last_push = None
    while True:
        try:
            data, post = R.read_wp(site, d, st, race)
        except Exception as e:  # noqa: BLE001
            print(f"  第 {race} 場讀取失敗：{e!r}"[:300])
            sleep(30)
            continue
        now = R.now_hkt()
        mins = (post - now).total_seconds() / 60
        if mins > WINDOW_MIN + 1 and not force:
            wait = (mins - WINDOW_MIN) * 60
            print(f"第 {race} 場 {post:%H:%M} 開跑，等 {wait / 60:.1f} 分鐘到開跑前 {WINDOW_MIN} 分鐘…")
            sleep(wait)
            continue
        if mins <= 0:
            break
        rows = R.horse_rows(data, st, race, post, now, "監察主力")
        rk = ranked(rows)
        top3 = sum(p for _, p, _ in rk[:3])
        ready = len(rk) >= 6
        key = sel_key(rk) if ready else None
        due = ready and (mins <= ALERT_MIN or force)
        fire = due and not alerted
        upd = alerted and ready and key != sent and updates < MAX_UPDATES and mins >= 1
        last = (rk, mins)
        for r in rows:
            r["頭三熱合計機率"] = f"{top3:.4f}"
            r["已通知"] = "Y" if (fire or upd) else ""
        save_rows(d, rows)
        print(f"  [{strategy}] 第 {race} 場 距開跑 {mins:.1f} 分鐘：膽腳 {key}（{len(rk)} 匹有賠率）")
        if fire:
            title, msg = alert_text(race, post, mins, rk)
            alerted = notify(title, msg, priority=5, tags=["rotating_light"])
            if alerted:
                sent = key
        elif upd:
            title, msg = alert_text(race, post, mins, rk, update=True)
            if notify(title, msg, priority=5, tags=["warning"]):
                sent = key
                updates += 1
        if mins > FAST_MIN or last_push is None or r_alert_now(rows) \
                or (now - last_push).total_seconds() >= PUSH_EVERY_SEC:
            R.push_now(f"監察 第{race}場")
            last_push = R.now_hkt()
        if mins > FAST_MIN:
            gap = min(EVERY_SEC, max(5, (mins - FAST_MIN) * 60))
        else:
            gap = FAST_SEC
        if not alerted and mins > ALERT_MIN:
            gap = min(gap, max(5, (mins - ALERT_MIN) * 60))  # 唔好錯過推送時間
        sleep(min(gap, max(5, mins * 60 - 20)))
    if not alerted:
        notify(f"⚠️ 跑馬地主力 第{race}場 冇推到膽腳", "讀唔到足夠賠率（或者通知發送失敗），請自己喺馬會睇：膽 1熱＋4熱，拖第 5–10 熱。",
               priority=5, tags=["warning"])
    R.push_now(f"監察 第{race}場 完")


def fire_from_recorder(st, d, done):
    """由 recorder 呼叫：候選場次一記錄完「開跑前30」（或後備「開跑前10」），就觸發 odds-alert 監察嗰場。
    用 st["alert_fired"] 防止重複觸發。出錯只警告，唔影響記錄器。"""
    try:
        if os.environ.get("GITHUB_ACTIONS") != "true" or not st.get("race_day"):
            return
        cands = set(candidates(d))
        fired = set(st.get("alert_fired", []))
        for x in done:
            if not (x.endswith("開跑前30") or x.endswith("開跑前10")):
                continue
            race = int(x[1:x.index("場")])
            if race not in cands or race in fired:
                continue
            r = subprocess.run(["gh", "workflow", "run", "odds-alert.yml", "-f", "mode=race", "-f", f"race={race}"],
                               cwd=Path(__file__).parent, capture_output=True, text=True)
            if r.returncode == 0:
                fired.add(race)
                print(f"  已觸發賠率監察（{race_strategies(d).get(race)}）：第 {race} 場")
            else:
                print(f"  ⚠️ 觸發賠率監察失敗：{(r.stderr or r.stdout).strip()[:300]}")
        st["alert_fired"] = sorted(fired)
    except Exception as e:  # noqa: BLE001
        print(f"  ⚠️ 觸發賠率監察出錯（唔影響記錄）：{e!r}"[:300])


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "auto"
    if mode == "test":
        ok = notify("測試通知", "跑馬地主力賠率通知已接通 ✅")
        sys.exit(0 if ok else 1)
    now = R.now_hkt()
    d = now.date()
    st = R.load_state(d)
    if not (st and st.get("race_day")):
        print("今日未見本地賽事狀態，結束。")
        return
    code, venue = st["code"], st["venue"]
    strats = race_strategies(d)
    if mode == "race":
        races = [int(sys.argv[2])]
        forced = len(sys.argv) > 3 and sys.argv[3] == "force"
        if not forced and races[0] not in strats:
            print(f"第 {races[0]} 場唔係跑馬地主力場次（今日主力：{list(strats)}），唔監察、唔通知。")
            return
    else:
        posts = {int(k): v for k, v in st.get("post", {}).items()}
        races = []
        for k in candidates(d):
            if k not in posts:
                continue
            post = datetime.combine(d, datetime.strptime(posts[k], "%H:%M").time(), tzinfo=R.HKT)
            start = post - timedelta(minutes=WINDOW_MIN + 1)
            if post > now and start <= now + timedelta(minutes=LOOKAHEAD_MIN):
                races.append(k)
        print(f"今日候選：{candidates(d)}；今次處理：{races}")
    if not races:
        return
    site = R.Site()
    try:
        for k in races:
            monitor(site, d, code, venue, k, force=(mode == "race"), strategy=strats.get(k, STRATEGY))
    finally:
        site.close()


if __name__ == "__main__":
    main()
