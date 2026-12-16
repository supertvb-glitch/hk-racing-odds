"""
耐性D／沙田博冷 賠率達標手機通知（只做模擬記錄，唔會投注）

耐性D 條件：跑馬地、12 匹或以上、1650 米或以上、第四班；頭3熱合計 >= 55% 通知第 3–11 熱。
沙田博冷（全天候第四班大場博冷，2026/12/16 Tony 要求加）：沙田全天候跑道、第四班、13 匹或以上；
大熱獨贏 >= 3 倍就通知第 4–10 熱（四重彩全包 $840）。數據時間點類別記做「監察博冷」。
通知咗之後，如果開跑時已經唔再達標，會再發一個「收市已唔達標」通知。
以下說明以耐性D 為例：
開跑前 30 分鐘起，每 2.5 分鐘、開跑前 7 分鐘內每 30 秒讀一次獨贏賠率（寫入 data/{季}_賠率監察.csv），
計頭 3 熱合計勝出機會（1/賠率 正規化）。第一次 >= 55% 就經 ntfy 推送手機通知，
列出第 3–11 熱（Tony 12/12 留大注：四重彩 3–11 熱 $3,024）。開跑時仍未達標，會發一個「未達標」通知。

用法：
  python alert.py auto        # 由 GitHub Actions 定時呼叫：處理之後 45 分鐘內開始監察嘅候選場次
  python alert.py race 6      # 即刻監察今日第 6 場（唔理條件，測試用）
  python alert.py test        # 只發一個測試通知
"""
import csv
import json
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
    if venue == "跑馬地" and cls == "第四班" and dist >= 1650 and n >= 12:
        return "耐性D"
    if venue == "沙田" and "全天候" in track and cls == "第四班" and n >= 13:
        return "沙田博冷"
    return None


def race_strategies(d):
    return {k: s for k, info in sorted(card_races(d).items()) if (s := strategy_of(info))}


def candidates(d):
    return list(race_strategies(d))


def check(strategy, rk):
    """回傳 (達標?, 數值文字, 頭3熱合計)"""
    top3 = sum(p for _, p, _ in rk[:3])
    if strategy == "沙田博冷":
        fav = rk[0][0] if rk else 0
        return fav >= 3 and len(rk) >= 10, f"大熱 {fav:g} 倍", top3
    return top3 >= THRESHOLD and len(rk) >= 4, f"頭3熱 {top3:.0%}", top3


def alert_text(strategy, race, post, mins, rk, val):
    heads = "、".join(f"{r['馬號']}號{o:g}" for o, _, r in rk[:3])
    if strategy == "沙田博冷":
        lines = [f"{r['馬號']}號 {r['馬名']} {o:g}" for o, _, r in rk[3:10]]
        return (f"沙田博冷達標 第{race}場 {post:%H:%M}（{val}）",
                f"距開跑約 {mins:.0f} 分鐘\n頭3熱（唔要）：{heads}\n四重彩全包第4–10熱（$840）：\n" + "\n".join(lines)
                + "\n（模擬記錄，唔係投注建議）")
    lines = [f"{r['馬號']}號 {r['馬名']} {o:g}" for o, _, r in rk[2:11]]
    return (f"耐性D達標 第{race}場 {post:%H:%M}（{val}）",
            f"距開跑約 {mins:.0f} 分鐘\n頭3熱：{heads}\n四重彩全包第3–11熱（$3,024）：\n" + "\n".join(lines)
            + "\n（模擬記錄，唔係投注建議）")


def ranked(rows):
    live = [(R.num(r["獨贏賠率"]), r) for r in rows if R.num(r["獨贏賠率"])]
    live.sort(key=lambda x: x[0])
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


def monitor(site, d, code, venue, race, force=False, strategy="耐性D"):
    st = {"date": f"{d:%Y/%m/%d}", "venue": venue, "code": code, "post": {}}
    alerted = False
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
        rows = R.horse_rows(data, st, race, post, now, "監察博冷" if strategy == "沙田博冷" else "監察")
        rk = ranked(rows)
        hit, val, top3 = check(strategy, rk)
        last = (rk, top3, mins, hit, val)
        for r in rows:
            r["頭三熱合計機率"] = f"{top3:.4f}"
            r["已通知"] = "Y" if (hit and not alerted) else ""
        save_rows(d, rows)
        print(f"  [{strategy}] 第 {race} 場 距開跑 {mins:.1f} 分鐘：{val}，頭3熱合計 {top3:.1%}（{len(rk)} 匹有賠率）")
        if hit and not alerted:
            title, msg = alert_text(strategy, race, post, mins, rk, val)
            alerted = notify(title, msg, priority=5, tags=["rotating_light"])
        if mins > FAST_MIN or last_push is None or r_alert_now(rows) \
                or (now - last_push).total_seconds() >= PUSH_EVERY_SEC:
            R.push_now(f"監察 第{race}場")
            last_push = R.now_hkt()
        if mins > FAST_MIN:
            gap = min(EVERY_SEC, max(5, (mins - FAST_MIN) * 60))  # 唔好錯過 7 分鐘快讀起點
        else:
            gap = FAST_SEC
        sleep(min(gap, max(5, mins * 60 - 20)))
    if last and not alerted:
        rule = "大熱要 3 倍或以上" if strategy == "沙田博冷" else "頭3熱合計要 55%"
        notify(f"第{race}場 開跑前未達標（{strategy}）", f"最後一次（距開跑約 {last[2]:.0f} 分鐘）{last[4]}，{rule}。",
               priority=2, tags=["zzz"])
    elif last and alerted and not last[3]:
        notify(f"第{race}場 收市已唔達標（{strategy}）", f"通知之後賠率變咗：最後一次（距開跑約 {last[2]:.0f} 分鐘）{last[4]}。",
               priority=3, tags=["warning"])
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
        ok = notify("測試通知", "耐性D 賠率通知已接通 ✅")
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
            monitor(site, d, code, venue, k, force=(mode == "race"), strategy=strats.get(k, "耐性D"))
    finally:
        site.close()


if __name__ == "__main__":
    main()
