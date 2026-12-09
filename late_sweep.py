"""夜の見回り：21:00の面談記録シートBotのあと、23:50まで録音を探し直す（2026-12-09 新設）。

院長「一日中録音しているから、朝練・面談・ミーティングを切り分けるタイミングが結構後になる。
取りに行くタイミングをもうちょっと遅くまでつけてほしい」（2026-12-09）。

【何をする】mendan_sheets.yml（月〜土 21:00）の最後の段として動き、次の回に探し直す。
  - 21:00すぐ … 朝練（水〜土）だけ（面談・配信は前の段で済んでいる）
  - 22:00・23:00・23:50 … 面談記録シート・PLAUD配信・朝練（水〜土）
  どれも録音IDやドキュメントの記録で二重を防いでいるので、何回探しても同じ録音を二度書かない。
【知らせ】途中の回は同じエラーを何度も院長DMへ送らない（LATE_QUIET=1）。最後の23:50の回でだけ知らせる。
  「木曜なのに面談（篠宮）が無い」などの曜日の知らせも最後の回だけ（SHARE_WEEKDAY_ALERT）。
【休診日】休診日は何もしない（スキップの1行は前の段の面談記録シートBotが送っている）。
  休診日の判定に失敗したら診療日として続ける。
【試し】LATE_SLOTS="now" で今すぐ1回だけ（最後の回として）動かす。NO_NOTIFY=1 のときは
  PLAUD配信Bot（スタッフDMへの配信は NO_NOTIFY では止まらない）を動かさず、院長DMにも送らない。
  面談記録シートへの書き込みは本番と同じに行う（重複は録音IDで防ぐ）。
【起動時刻】20:30より前に起動したとき（翌朝の Re-run など）は、決まった時刻（既定）では待たずに終わる。
"""
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
ASAREN_WEEKDAYS = {2, 3, 4, 5}  # 水〜土（apotool の sassatopay.yml が朝練Botを起こす曜日と同じ）


def run(script, env_extra):
    env = dict(os.environ, **env_extra)
    print(f"\n===== {datetime.now(JST).strftime('%H:%M')} {script} {env_extra} =====", flush=True)
    r = subprocess.run([sys.executable, script], env=env)
    if r.returncode != 0:
        print(f"!! {script} が終了コード {r.returncode} で終わりました", flush=True)
    return r.returncode == 0


def main():
    now = datetime.now(JST)
    today = now.date()
    try:
        from clinic_calendar import closed_reason
        reason = closed_reason(today)
    except Exception as e:  # 判定に失敗したら診療日として続ける
        print(f"休診日の判定に失敗（{type(e).__name__}）→ 診療日として続けます")
        reason = None
    if reason:
        print(f"本日は{reason} → 夜の見回りはしません")
        return 0

    slots_env = os.environ.get("LATE_SLOTS", "").strip()
    if not slots_env and now.hour * 60 + now.minute < 20 * 60 + 30:
        # 21:00枠の連鎖以外（翌朝の Re-run・昼の手動起動）で22:00まで何時間も待たない
        print(f"{now.strftime('%H:%M')} の起動のため夜の見回りはしません（21:00台の起動のときだけ動く）")
        return 0
    slots = [s.strip() for s in (slots_env or "now,22:00,23:00,23:50").split(",") if s.strip()]
    no_notify = "1" if os.environ.get("NO_NOTIFY", "") in ("1", "true") else ""
    share_stopped = False   # 配信ログに書けなかった夜は、再送を防ぐため以後の配信をしない
    ok_final = False        # 最後の回まで実行できなかったら失敗（緑で終わらせない）
    for i, slot in enumerate(slots):
        final = i == len(slots) - 1
        if slot != "now":
            h, m = map(int, slot.split(":"))
            at = datetime.combine(today, datetime.min.time(), JST).replace(hour=h, minute=m)
            wait = (at - datetime.now(JST)).total_seconds()
            if wait > 0:
                print(f"{datetime.now(JST).strftime('%H:%M')} → {slot} まで {int(wait // 60)} 分待ちます", flush=True)
                time.sleep(wait)
        if datetime.now(JST).date() != today:
            print("!! 日付が変わったため最後の回を実行できませんでした（曜日の知らせ・最後の警告が出ていません）")
            break
        quiet = "" if final else "1"
        results = []
        # 21:00すぐの回は面談・配信が前の段で済んでいるので朝練だけ（最後の回を兼ねるときは全部）
        if slot != "now" or final:
            # 配信Botは今日・曜日を実行時刻で決めるので先に動かす（23:50の回で0時をまたがないように）
            if no_notify:
                print("試し（NO_NOTIFY）のため PLAUD配信Bot は動かしません（スタッフDMが止まらないため）")
            elif share_stopped or os.path.exists("share_stopped.flag"):
                print("配信ログに書けなかったため、今夜の PLAUD配信Bot は止めています")
                results.append(False)
            else:
                env = dict(os.environ, LATE_QUIET=quiet, SHARE_WEEKDAY_ALERT="1" if final else "0")
                print(f"\n===== {datetime.now(JST).strftime('%H:%M')} share_bot.py =====", flush=True)
                rc = subprocess.run([sys.executable, "share_bot.py"], env=env).returncode
                if rc == 3:
                    share_stopped = True
                results.append(rc == 0)
            results.append(run("mendan_sheets.py", {"LATE_QUIET": quiet, "NO_NOTIFY": no_notify}))
        if today.weekday() in ASAREN_WEEKDAYS:
            results.append(run("asaren_bot.py", {"ASAREN_ONCE": "1", "ASAREN_FINAL": "1" if final else "",
                                                 "TARGET_DATE": today.isoformat(),
                                                 "NO_NOTIFY": "true" if no_notify else ""}))
        if final:
            ok_final = all(results)
    print(f"\n夜の見回り 終了: {datetime.now(JST).strftime('%H:%M')}（最後の回 {'成功' if ok_final else '失敗あり'}）")
    return 0 if ok_final else 1


if __name__ == "__main__":
    sys.exit(main())
