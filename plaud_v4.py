# -*- coding: utf-8 -*-
"""PLAUD 4.0 の窓口を、旧窓口（/file/simple/web・/file/detail・/share/public/*）の形で返す共通部品。

なぜ（2026-12-03）：PLAUD のアカウントが 4.0 に移り、旧窓口は HTTP 200 のまま
status -1800907「Account migrated to 4.0」を返すようになった。4本のBot（軸MTG・朝練・面談記録シート・
PLAUD配信）は旧窓口の形を前提に作られているので、ここで新窓口を旧の形に読み替える。

録音IDの注意：4.0 では移行前の録音のIDに "of_" が付いた（例 74da66d9… → of_74da66d9…）。
Docs・スプシに残した投稿済みのIDは旧の形なので、一覧では "of_" を外して返し、
詳細・共有を呼ぶときに付け直す。4.0 以後の録音は "f_…" のまま（両方で同じ）。

共有リンクは要約だけ（音声・文字起こしは出さない）。4.0 の設定は {"summary": true, "version": "4"}。
"""
import requests

API = "https://api-apne1.plaud.ai"
SUMMARY_ONLY = {"summary": True, "version": "4"}


class PlaudError(RuntimeError):
    pass


def short_id(fid):
    return fid[3:] if fid.startswith("of_") else fid


def full_id(fid):
    return fid if fid.startswith(("f_", "of_")) else f"of_{fid}"


def _h(token):
    return {"Authorization": token, "Content-Type": "application/json"}


def _ok(r, what):
    r.raise_for_status()
    j = r.json()
    if j.get("status", 0) != 0:
        raise PlaudError(f"PLAUDの{what}に失敗（status {j.get('status')}・{j.get('msg', '')}）。"
                         "鍵が切れていれば院長PCの鍵の受け渡し（plaud_token_sync）を確かめてください")
    return j.get("data") or {}


class Files:
    """新しい順の録音一覧。旧の skip/limit で読めるよう、必要な分だけページを足していく"""

    def __init__(self, token, http=None):
        self.token, self.http = token, (http or requests)
        self.items, self.cursor, self.done = [], None, False

    def _more(self):
        p = {"page_size": 100}
        if self.cursor:
            p["cursor"] = self.cursor
        d = _ok(self.http.get(f"{API}/file-app/v4/recordings/all", params=p,
                              headers=_h(self.token), timeout=30), "録音一覧の読み出し")
        for i in d.get("items", []):
            self.items.append({"id": short_id(i["file_id"]), "filename": i.get("name", ""),
                               "start_time": i.get("created_at_show_ms", 0),
                               "duration": i.get("duration_ms", 0)})
        self.cursor = d.get("next_cursor")
        if not self.cursor or not d.get("items"):
            self.done = True

    def page(self, skip, limit):
        while len(self.items) < skip + limit and not self.done:
            self._more()
        return self.items[skip:skip + limit]


def detail(token, fid, http=None):
    """旧 /file/detail の data の形（content_list に要約の data_link）で返す"""
    d = _ok((http or requests).get(f"{API}/file-app/v4/files/detail/{full_id(fid)}",
                                   headers=_h(token), timeout=30), "録音の詳細の読み出し")
    content = []
    for o in d.get("objects", []):
        kind = {"SUMMARY": "auto_sum_note", "TRANSCRIPT": "transaction",
                "POLISHED_TRANSCRIPT": "transaction_polish"}.get(o.get("object_type"))
        if kind and o.get("content_url"):
            content.append({"data_type": kind, "data_id": o.get("content_id", ""),
                            "data_link": o["content_url"]})
    node, meta = d.get("node") or {}, d.get("meta") or {}
    return {"id": short_id(meta.get("file_id", fid)), "filename": node.get("name", ""),
            "start_time": meta.get("start_time", 0), "content_list": content}


def share_url(token, fid, http=None):
    """要約だけの公開リンクを返す（無ければ作る。音声・文字起こしが出ていれば要約だけに直す）"""
    h, http = _h(token), (http or requests)
    body = {"object_id": full_id(fid), "object_type": "file"}
    r = http.post(f"{API}/share/public/get", headers=h, json=body, timeout=30)
    r.raise_for_status()
    j = r.json()
    if j.get("status", 0) == 0 and (j.get("data") or {}).get("share_url"):
        data = j["data"]
        cfg = data.get("content_config") or {}
        shown = {k for k, v in cfg.items() if v is True}
        if shown != {"summary"}:  # 要約以外（音声・文字起こし等。項目名は問わない）が出ている／要約が無い
            _ok(http.post(f"{API}/share/public/update", headers=h,
                          json={**body, "content_config": SUMMARY_ONLY}, timeout=30), "共有の設定")
        return data["share_url"]
    if j.get("status") not in (0, 40400):
        raise PlaudError(f"PLAUDの共有リンクの確認に失敗（status {j.get('status')}・{j.get('msg', '')}）")
    d = _ok(http.post(f"{API}/share/public/create", headers=h,
                      json={**body, "content_config": SUMMARY_ONLY}, timeout=30), "共有リンクの作成")
    if not d.get("share_url"):
        raise PlaudError("PLAUDの共有リンクの作成で、リンクが返ってきませんでした")
    return d["share_url"]
