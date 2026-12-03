# -*- coding: utf-8 -*-
"""
PLAUD配信Bot - 録音タイトルをトリガーに、PLAUD要約の共有リンクをLINEワークスへ自動配信
  - 「面談（桑野）」→ 桑野碧さんの個人DM（金曜14時〜の面談。当日夜に配信）
  - 「面談（斉藤）」→ 斉藤愛莉さんの個人DM（不定期）
  - 「面談（篠宮）」→ シノ（篠宮翔鳳さん）の個人DM（木曜。2026-10-01 院長指示で事務MTGと入れ替え）
  - 「面談（秋野）」→ 秋野友希先生の個人DM（月1回。2026-10-31 院長指示）。リンクではなく要約の本文だけを送る
    （院長「録音や文字起こしはなし、要約だけね」）。最後の面談から40日あくと院長DMへ知らせる（7日おき）
  - 「事務MTG」    → 事務トークルーム ※2026-10-01 院長指示で一時中止（ROUTES からコメントアウト）
  - 朝練Bot・軸MTGBotと同じ方式（PLAUD要約リンクを投稿。文字起こし・音声は非表示）

運用:
  - 毎日21時の連鎖（mendan_sheets.yml）に相乗りして月〜土に実行
  - 配信済み管理は面談記録スプシの「配信ログ」タブ（録音IDで重複防止）
  - 初回実行（配信ログタブが無い時）は既存録音を配信済み扱いで登録し、送信しない
  - 録音はあるが要約未生成 → 院長DMに知らせて翌日再試行
  - 木曜に面談（篠宮）・金曜に面談（桑野）の録音が無い → 院長DMにアラート
  - SHARE_MODE=test: 全メッセージを院長DMのみに送る（配信ログは更新しない）
"""
import os, json, gzip, re, time, sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests
from sheets_retry import requests_session  # 一時エラー(503/タイムアウト)を自動で再試行（2026-09-12）
HTTP = requests_session()

from clinic_calendar import closed_reason

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

JST = timezone(timedelta(hours=9))
PLAUD_API = "https://api-apne1.plaud.ai"
SHEET_ID = os.environ.get("MENDAN_SHEET_ID", "11Zct4Knwz6ItPB1dmFIKz0Yx-ZEAbeZVp5LvWLx6D7A")
DAYS_BACK = int(os.environ.get("SHARE_DAYS_BACK", "7"))
SHARE_MODE = os.environ.get("SHARE_MODE", "")  # "" / "test"
LOG_TAB = "配信ログ"
LOG_HEADER = ["録音ID", "配信日時", "録音タイトル", "配信先", "状態"]

# ---- PLAUDトークン（ローカルはplaud_storage.json、Actionsは環境変数） ----
def plaud_files(r):
    """PLAUDの録音一覧の返事から録音を取り出す。鍵切れ（HTTP 200 で status -419 など）は例外にする。
    2026-12-03：鍵が切れても「録音0件」に見えて黙って終わり、軸MTGの投稿が止まったため。"""
    j = r.json()
    if j.get("status", 0) != 0:
        raise RuntimeError(f"PLAUDの鍵が使えません（status {j.get('status')}・{j.get('msg', '')}）。鍵の取り直しが必要です")
    return j.get("data_file_list", [])


def _plaud_token_local():
    """院長PCの _secrets から鍵を取る（期限が近ければ _tools/plaud_auth.py が自動で取り直す）"""
    import sys as _s
    _s.path.insert(0, r"C:\Users\shin3\Desktop\AI\_tools")
    import plaud_auth
    return plaud_auth.get_token()


_token_file = Path(r"C:\Users\shin3\Desktop\AI\_secrets\plaud_storage.json")
if _token_file.exists():
    PLAUD_TOKEN = _plaud_token_local()
else:
    PLAUD_TOKEN = os.environ.get("PLAUD_TOKEN", "").strip('"')

# LINE WORKS（朝練Bot・軸MTGBotと共通の値）
LW_CLIENT_ID = "0cAEPO2Yzau80tSsEhxV"
LW_CLIENT_SECRET = os.environ["LW_CLIENT_SECRET"]
LW_SERVICE_ACCOUNT = "3w266.serviceaccount@ovalcourtdental"
LW_BOT_ID = "12266491"
LW_FAIL_BOT_ID = "12789558"  # 失敗通知Bot（2026-09-23: 失敗DMをここへ分けた）
LW_DONE_BOT_ID = "12786833"  # 完了通知Bot（配信できたときの院長への報告）
LW_SHINCHO_ID = "shin@ovalcourtdental"
LW_PRIVATE_KEY = os.environ.get("LW_PRIVATE_KEY", "")
LW_JIMU_CH = os.environ.get("LW_JIMU_CH", "")  # 事務トークルームID（Bot招待後に設定）

# ==============================
# 配信ルート定義
#   match   : タイトル先頭一致（半角カッコは全角に正規化してから判定）
#   dest    : ("user", アカウントID) or ("channel", チャンネルID)
#   header  : 通知メッセージの見出し（【タスク名】ルール）
#   expect_weekday : この曜日(月=0)に録音が無ければ院長へアラート。Noneは不定期
# ==============================
ROUTES = [
    {"key": "mendan_kuwano", "match": "面談（桑野）",
     "dest": ("user", "ov.46600@ovalcourtdental"),  # 桑野碧さん
     "dest_label": "桑野さんDM", "header": "【面談議事録】", "expect_weekday": 4},   # 金曜
    {"key": "mendan_saito", "match": "面談（斉藤）",
     "dest": ("user", "ov.20438@ovalcourtdental"),  # 斉藤愛莉さん
     "dest_label": "斉藤さんDM", "header": "【面談議事録】", "expect_weekday": None},  # 不定期
    {"key": "mendan_shino", "match": "面談（篠宮）",
     "dest": ("user", "asukasama23@ovalcourtdental"),  # 篠宮翔鳳さん（シノ）
     "dest_label": "シノDM", "header": "【面談議事録】", "expect_weekday": 3},  # 木曜
    {"key": "mendan_akino", "match": "面談（秋野）",
     "dest": ("user", "ov.99552@ovalcourtdental"),  # 秋野友希先生
     "dest_label": "秋野先生DM", "header": "【面談議事録】", "expect_weekday": None,  # 月1回
     "send": "summary", "stall_days": 40},
    # 事務MTG → 事務ルームは 2026-10-01 院長指示で一時中止（木曜はシノとの面談に入れ替え）。
    # 再開するときはこの3行を戻し、上の面談（篠宮）と曜日アラートが重ならないか確認する。
    # {"key": "jimu_mtg", "match": "事務MTG",
    #  "dest": ("channel", LW_JIMU_CH),
    #  "dest_label": "事務ルーム", "header": "【事務MTG議事録】", "expect_weekday": 3},  # 木曜
]

WEEKDAY_JA = ["月", "火", "水", "木", "金", "土", "日"]


def norm(title):
    return title.replace("(", "（").replace(")", "）")


# ==============================
# PLAUD
# ==============================
def find_target_files():
    """過去DAYS_BACK日の録音から、ルートに一致するものを古い順で返す"""
    headers = {"Authorization": PLAUD_TOKEN, "Content-Type": "application/json"}
    r = HTTP.get(
        f"{PLAUD_API}/file/simple/web?skip=0&limit=200&is_trash=0&sort_by=start_time&is_desc=true",
        headers=headers, timeout=30,
    )
    r.raise_for_status()
    cutoff = datetime.now(JST) - timedelta(days=DAYS_BACK)
    results = []
    for f in plaud_files(r):
        title = f.get("filename", "") or f.get("title", "")
        file_dt = datetime.fromtimestamp(f.get("start_time", 0) / 1000, tz=JST)
        if file_dt < cutoff:
            continue
        for route in ROUTES:
            if norm(title).startswith(route["match"]):
                results.append({"id": f.get("id", ""), "title": title,
                                "date": file_dt.strftime("%Y-%m-%d"), "route": route})
                break
    return sorted(results, key=lambda x: x["date"])


def find_last_date(route):
    """そのルートの録音で一番新しい日付（直近200件から）。無ければNone"""
    headers = {"Authorization": PLAUD_TOKEN, "Content-Type": "application/json"}
    r = HTTP.get(
        f"{PLAUD_API}/file/simple/web?skip=0&limit=200&is_trash=0&sort_by=start_time&is_desc=true",
        headers=headers, timeout=30,
    )
    r.raise_for_status()
    dates = [datetime.fromtimestamp(f.get("start_time", 0) / 1000, tz=JST).date()
             for f in plaud_files(r)
             if norm(f.get("filename", "") or f.get("title", "")).startswith(route["match"])]
    return max(dates) if dates else None


def get_file_detail(file_id):
    headers = {"Authorization": PLAUD_TOKEN, "Content-Type": "application/json"}
    r = HTTP.get(f"{PLAUD_API}/file/detail/{file_id}", headers=headers, timeout=30)
    r.raise_for_status()
    return r.json().get("data", {})


def has_summary(detail):
    """PLAUD要約（auto_sum_note）が生成済みか"""
    for item in detail.get("content_list", []):
        if item.get("data_type") == "auto_sum_note":
            return True
    return False


def get_note_ids(detail):
    return [str(i["data_id"]) for i in detail.get("content_list", [])
            if i.get("data_type") in ("auto_sum_note", "sum_multi_note") and i.get("data_id")]


def get_summary_text(detail):
    """PLAUD要約の本文（send="summary" のルート用）。表紙画像の行は除く"""
    for item in detail.get("content_list", []):
        if item.get("data_type") != "auto_sum_note":
            continue
        r = HTTP.get(item["data_link"], timeout=30)
        r.raise_for_status()
        try:
            text = json.loads(gzip.decompress(r.content)).get("ai_content", "")
        except Exception:
            text = r.content.decode("utf-8")
        text = re.sub(r"!\[[^\]]*\]\([^)]*\)|\[[^\]]*\]\(plaud://[^)]*\)", "", text)
        text = re.sub(r"^.*オーナー別チェックリスト.*$", "", text, flags=re.M)
        text = re.sub(r"^-{6,}$", "", text, flags=re.M)
        text = re.sub(r"^#+\s*", "■ ", text, flags=re.M)
        text = text.replace("**", "").replace("- [ ] ", "・").replace(" - [TBD]", "")
        text = re.sub(r"斎藤氏|斉藤氏", "斉藤さん", text)
        return re.sub(r"\n{3,}", "\n\n", text).strip()
    return ""


def split_message(text, limit=1900):
    """LINE WORKSの1通2000字上限に合わせ、段落の切れ目で分ける"""
    parts, cur = [], ""
    for para in text.split("\n\n"):
        if len(para) > limit and cur:
            parts.append(cur)
            cur = ""
        while len(para) > limit:
            parts.append(para[:limit])
            para = para[limit:]
        if cur and len(cur) + len(para) + 2 > limit:
            parts.append(cur)
            cur = para
        else:
            cur = f"{cur}\n\n{para}" if cur else para
    if cur:
        parts.append(cur)
    return parts


def get_share_url(file_id, note_ids):
    """共有リンクを取得（無ければ作成）。文字起こし・音声は常に非表示"""
    headers = {"Authorization": PLAUD_TOKEN, "Content-Type": "application/json"}
    cfg = {"overview": True, "transcript": False, "audio": False, "notes": note_ids}
    r = HTTP.post(f"{PLAUD_API}/share/public/get", headers=headers,
                      json={"object_id": file_id, "object_type": "file"}, timeout=30)
    r.raise_for_status()
    data = r.json().get("data", {})
    url = data.get("share_url", "")
    if url:
        c = data.get("content_config", {})
        if not c.get("overview") or not c.get("notes") or c.get("transcript"):
            HTTP.post(f"{PLAUD_API}/share/public/update", headers=headers,
                          json={"object_id": file_id, "object_type": "file", "content_config": cfg}, timeout=30)
        return url
    r2 = HTTP.post(f"{PLAUD_API}/share/public/create", headers=headers,
                       json={"object_id": file_id, "object_type": "file", "content_config": cfg}, timeout=30)
    r2.raise_for_status()
    return r2.json().get("data", {}).get("share_url", "")


# ==============================
# Google Sheets（配信ログ）
# ==============================
def get_sheets_service():
    from googleapiclient.discovery import build
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    creds_json = os.environ.get("GOOGLE_CREDENTIALS_JSON")
    if creds_json:
        from google.oauth2 import service_account
        info = json.loads(creds_json.lstrip("﻿"))
        creds = service_account.Credentials.from_service_account_info(info, scopes=scopes)
    else:
        from google.oauth2.credentials import Credentials
        from google.auth.transport.requests import Request
        token_path = os.environ.get("DRIVE_TOKEN_PATH", r"C:\Users\shin3\Desktop\AI\_secrets\drive_token.json")
        creds = Credentials.from_authorized_user_file(token_path, scopes)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
    return build("sheets", "v4", credentials=creds)


def ensure_log_tab(service):
    """配信ログタブを用意。新規作成した場合はTrueを返す（=初回実行）"""
    meta = service.spreadsheets().get(spreadsheetId=SHEET_ID).execute(num_retries=3)
    titles = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta["sheets"]}
    if LOG_TAB in titles:
        return False
    resp = service.spreadsheets().batchUpdate(
        spreadsheetId=SHEET_ID,
        body={"requests": [{"addSheet": {"properties": {
            "title": LOG_TAB, "gridProperties": {"columnCount": 5, "frozenRowCount": 1}}}}]},
    ).execute(num_retries=3)
    sid = resp["replies"][0]["addSheet"]["properties"]["sheetId"]
    service.spreadsheets().values().update(
        spreadsheetId=SHEET_ID, range=f"{LOG_TAB}!A1:E1",
        valueInputOption="RAW", body={"values": [LOG_HEADER]},
    ).execute(num_retries=3)
    widths = {0: 150, 1: 130, 2: 420, 3: 110, 4: 130}
    reqs = [
        {"repeatCell": {"range": {"sheetId": sid},
                        "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "TOP"}},
                        "fields": "userEnteredFormat(wrapStrategy,verticalAlignment)"}},
        {"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1},
                        "cell": {"userEnteredFormat": {"textFormat": {"bold": True},
                                                       "backgroundColor": {"red": 0.85, "green": 0.9, "blue": 0.95}}},
                        "fields": "userEnteredFormat(textFormat,backgroundColor)"}},
    ]
    for col, px in widths.items():
        reqs.append({"updateDimensionProperties": {
            "range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": col, "endIndex": col + 1},
            "properties": {"pixelSize": px}, "fields": "pixelSize"}})
    service.spreadsheets().batchUpdate(spreadsheetId=SHEET_ID, body={"requests": reqs}).execute(num_retries=3)
    return True


def get_sent_ids(service):
    resp = service.spreadsheets().values().get(
        spreadsheetId=SHEET_ID, range=f"{LOG_TAB}!A2:A").execute(num_retries=3)
    return {row[0].strip() for row in resp.get("values", []) if row and row[0].strip()}


def recently_notified(service, log_id, now, days):
    """配信ログに log_id の行が days 日以内にあるか（途切れの知らせを毎日出さないため）"""
    resp = service.spreadsheets().values().get(
        spreadsheetId=SHEET_ID, range=f"{LOG_TAB}!A2:B").execute(num_retries=3)
    for row in resp.get("values", []):
        if len(row) >= 2 and row[0].strip() == log_id:
            try:
                # シートが日時として表示し直しても読めるよう、区切りをそろえて先頭16字だけ見る
                sent = datetime.strptime(row[1].strip().replace("/", "-")[:16],
                                         "%Y-%m-%d %H:%M").replace(tzinfo=JST)
            except ValueError:
                continue
            if now - sent < timedelta(days=days):
                return True
    return False


def append_log(service, rows):
    if not rows:
        return
    service.spreadsheets().values().append(
        spreadsheetId=SHEET_ID, range=f"{LOG_TAB}!A1",
        valueInputOption="USER_ENTERED", insertDataOption="INSERT_ROWS",
        body={"values": rows},
    ).execute(num_retries=3)


# ==============================
# LINE WORKS
# ==============================
def get_lw_access_token():
    import jwt as pyjwt
    now = int(time.time())
    assertion = pyjwt.encode(
        {"iss": LW_CLIENT_ID, "sub": LW_SERVICE_ACCOUNT, "iat": now, "exp": now + 3600},
        LW_PRIVATE_KEY, algorithm="RS256")
    r = HTTP.post("https://auth.worksmobile.com/oauth2/v2.0/token",
                      data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                            "assertion": assertion, "client_id": LW_CLIENT_ID,
                            "client_secret": LW_CLIENT_SECRET, "scope": "bot"},
                      timeout=30)
    r.raise_for_status()
    return r.json()["access_token"]


_lw_token_cache = {}


def send_lw(dest, message, bot_id=None):
    """dest=("user", id) or ("channel", id)。SHARE_MODE=testなら院長DMへ振り替え"""
    if SHARE_MODE == "test":
        message = f"（テスト配信・本来の宛先: {dest[0]}:{dest[1] or '未設定'}）\n\n{message}"
        dest = ("user", LW_SHINCHO_ID)
    if not _lw_token_cache.get("token"):
        _lw_token_cache["token"] = get_lw_access_token()
    headers = {"Authorization": f"Bearer {_lw_token_cache['token']}", "Content-Type": "application/json"}
    kind = "users" if dest[0] == "user" else "channels"
    r = HTTP.post(f"https://www.worksapis.com/v1.0/bots/{bot_id or LW_BOT_ID}/{kind}/{dest[1]}/messages",
                      headers=headers, json={"content": {"type": "text", "text": message}}, timeout=30)
    r.raise_for_status()


def notify_shincho(message, bot_id=None):
    if os.environ.get("NO_NOTIFY", "") in ("1", "true"):
        print(f"  [試し・未送信] 院長DM: {message[:120]}")
        return
    try:
        send_lw(("user", LW_SHINCHO_ID), message, bot_id=bot_id)
        print("  院長DM通知完了")
    except Exception as e:
        print(f"  院長DM通知エラー: {e}")


# ==============================
# Main
# ==============================
def main():
    now = datetime.now(JST)
    today = now.strftime("%Y-%m-%d")
    weekday = now.weekday()
    print(f"PLAUD配信Bot 開始: {now.strftime('%Y-%m-%d %H:%M:%S')} JST（{WEEKDAY_JA[weekday]}曜・mode={SHARE_MODE or '本番'}）")

    # ── 休診日は丸ごとスキップ（院長指示 2026-08-12）──
    # 休診日は面談をしない。ここを止めないと「木曜なのに面談（篠宮）の録音が無い」
    # 「金曜なのに面談（桑野）の録音が無い」という曜日アラートが休診日に必ず誤爆する。
    # 祝日判定では お盆・年末年始・臨時休診 を拾えないため公開カレンダーで判定する。
    # SHARE_MODE=test（動作確認）のときはガードしない。
    if SHARE_MODE != "test":
        reason = closed_reason(now.date())
        if reason:
            # 1行の知らせは面談記録シートBot（同じジョブの先行ステップ）がまとめて送るので、
            # ここでは送らない（21:00に同じ内容が2通届くのを避ける）
            print(f"本日は{reason} → 配信もアラートも行いません")
            return

    if not PLAUD_TOKEN:
        print("❌ PLAUD_TOKEN未設定")
        sys.exit(1)

    service = get_sheets_service()
    if SHARE_MODE == "test":
        # テストは配信ログを読み書きせず、直近の対象を全て院長DMへプレビュー送信
        first_run, sent_ids = False, set()
    else:
        created = ensure_log_tab(service)
        sent_ids = set() if created else get_sent_ids(service)
        first_run = created or not sent_ids  # ログが空のうちは常に初期化扱い（テスト実行後でも安全）
    print(f"配信済み録音ID: {len(sent_ids)}件")

    files = find_target_files()
    print(f"対象録音: {len(files)}件（過去{DAYS_BACK}日）")

    # 初回実行: 既存録音は配信済み扱いで登録し、送信しない（過去分の一斉送信を防ぐ）
    if first_run:
        rows = [[f["id"], now.strftime("%Y-%m-%d %H:%M"), f["title"],
                 f["route"]["dest_label"], "初期化（送信なし）"] for f in files]
        # マーカー行を必ず入れてログを非空にする（0件初期化でも次回から本番配信になる）
        rows.append(["-", now.strftime("%Y-%m-%d %H:%M"), "（初期化完了マーカー）", "-", "初期化"])
        append_log(service, rows)
        print(f"初回実行: 既存{len(rows) - 1}件を配信済み登録（送信なし）。次回から新規録音を配信します")
        return

    sent, pending, errors = [], [], []
    log_rows = []
    for f in files:
        if f["id"] in sent_ids:
            continue
        route = f["route"]
        try:
            if route["dest"][0] == "channel" and not route["dest"][1]:
                print(f"  スキップ（チャンネル未設定）: {f['title']}")
                continue
            detail = get_file_detail(f["id"])
            if not has_summary(detail):
                print(f"  要約未生成→翌日再試行: {f['title']}")
                pending.append(f["title"])
                continue
            if route.get("send") == "summary":
                text = get_summary_text(detail)
                if not text:
                    raise RuntimeError("要約本文の取得失敗")
                parts = split_message(text)
                for i, part in enumerate(parts, 1):
                    no = f"（{i}/{len(parts)}）" if len(parts) > 1 else ""
                    try:
                        send_lw(route["dest"], f"{route['header']}{f['date'][5:].replace('-', '/')}{no}\n\n{part}")
                    except Exception as e:
                        if i == 1:
                            raise
                        # 途中まで届いた分を翌日また送らないよう、配信済み（一部）で残して院長に知らせる
                        if SHARE_MODE != "test":
                            log_rows.append([f["id"], now.strftime("%Y-%m-%d %H:%M"), f["title"],
                                             route["dest_label"], f"一部のみ配信（{i - 1}/{len(parts)}）"])
                        raise RuntimeError(f"{i}/{len(parts)}通目で失敗（{i - 1}通目までは送信済み・残りは手で送ってください）: {e}")
            else:
                share_url = get_share_url(f["id"], get_note_ids(detail))
                if not share_url:
                    raise RuntimeError("共有URL取得失敗")
                msg = f"{route['header']}\n{f['title']}\n\nPLAUD要約リンク: {share_url}"
                send_lw(route["dest"], msg)
            print(f"  配信[{route['dest_label']}]: {f['title']}")
            sent.append(f"{route['dest_label']}: {f['title']}")
            if SHARE_MODE != "test":
                log_rows.append([f["id"], now.strftime("%Y-%m-%d %H:%M"), f["title"],
                                 route["dest_label"], "配信済み"])
        except Exception as e:
            print(f"  ERROR {f['title']}: {e}")
            errors.append(f"{f['title']}: {e}")

    append_log(service, log_rows)

    # 予定曜日なのに今日の録音が無い → 院長へアラート（斉藤さんは不定期なので対象外）
    for route in ROUTES:
        if route["expect_weekday"] != weekday:
            continue
        todays = [f for f in files if f["route"]["key"] == route["key"] and f["date"] == today]
        if not todays:
            notify_shincho(
                f"【PLAUD配信Bot】本日（{WEEKDAY_JA[weekday]}曜）の「{route['match']}」の録音が"
                f"PLAUDに見つかりません。\n\n録音がある場合はPLAUDへアップロードしてください。"
                f"明日以降の実行で見つかり次第、{route['dest_label']}へ自動配信します。\n"
                f"本日実施がなかった場合はこのメッセージは無視してください。")

    # 月1回などの面談が stall_days 日あいた → 院長へ知らせる（7日おき。控えは配信ログの「stall:キー」行）
    for route in ROUTES:
        if not route.get("stall_days"):
            continue
        try:
            last = find_last_date(route)
            days = (now.date() - last).days if last else None
            if days is not None and days < route["stall_days"]:
                continue
            stall_id = f"stall:{route['key']}"
            if SHARE_MODE != "test" and recently_notified(service, stall_id, now, 7):
                continue
            when = f"最後は{last.strftime('%m/%d')}（{days}日前）" if last else "直近200件の録音に見つかりません"
            notify_shincho(f"🔴【PLAUD配信Bot】「{route['match']}」の録音が{route['stall_days']}日以上ありません（{when}）。\n\n"
                           f"面談が録れていればPLAUDへアップロードしてください。見つかり次第、{route['dest_label']}へ要約を送ります。",
                           bot_id=LW_FAIL_BOT_ID)
            if SHARE_MODE != "test":
                append_log(service, [[stall_id, now.strftime("%Y-%m-%d %H:%M"),
                                      f"（{route['match']}が{route['stall_days']}日なし）", "院長DM", "途切れの知らせ"]])
        except Exception as e:
            # ここで止まると他の面談の完了通知が出なくなるので、失敗として最後にまとめて知らせる
            print(f"  ERROR 途切れ判定[{route['key']}]: {e}")
            errors.append(f"途切れ判定（{route['match']}）: {e}")

    # 要約未生成の録音 → 院長へ知らせて翌日再試行
    if pending:
        notify_shincho("【PLAUD配信Bot】録音は見つかりましたが、PLAUD要約が未生成のため配信できませんでした"
                       "（明日の実行で自動再試行します）。\n\n" + "\n".join(f"・{t}" for t in pending))

    # 配信できた分 → 院長へ完了報告（完了通知Bot。2026-10-02 院長「完了通知って、私にしてくれた？」）
    if sent:
        notify_shincho("【PLAUD配信Bot】面談の要約を配信しました\n\n" + "\n".join(f"・{s}" for s in sent),
                       bot_id=LW_DONE_BOT_ID)

    print(f"完了: 配信{len(sent)}件 / 要約待ち{len(pending)}件 / エラー{len(errors)}件")
    if errors:
        notify_shincho("⚠️【PLAUD配信Bot】一部の配信に失敗しました\n\n" + "\n".join(errors), bot_id=LW_FAIL_BOT_ID)
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        # 想定外のエラー（PLAUDの鍵切れなど）で赤になっても、院長に知らせずに終わらないように（2026-12-03）
        import traceback
        traceback.print_exc()
        notify_shincho(f"⚠️【PLAUD配信Bot】エラーで止まりました（{type(e).__name__}: {str(e)[:150]}）。"
                       "GitHub Actions のログを確認してください。", bot_id="12789558")
        sys.exit(1)
