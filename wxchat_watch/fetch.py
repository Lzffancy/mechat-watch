"""目标会话解析 + 消息读取与规整。

- 目标：群（按群名/备注关键词或 wxid）/ 好友私聊；可选 filter_sender 只看某人发言
- 昵称：备注 > 昵称 > wxid
- 正文前缀：群聊里他人消息带 "<wxid>:/<自定义微信号>:" 前缀，按发送者别名剥离
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone

from .wxtypes import maybe_zstd, text_of, type_label

TZ = timezone(timedelta(hours=8))
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
# 标准 wxid / 群 / 公众号前缀
_CANON_PREFIX = re.compile(
    r"^((?:wxid_[A-Za-z0-9_-]+)|(?:\d+@chatroom)|(?:gh_[A-Za-z0-9_-]+)|(?:\d+@openim)):\s*"
)
# 自定义微信号前缀（contact.username 就是自定义微信号，后面跟换行）
_CUSTOM_PREFIX = re.compile(r"^([A-Za-z0-9_\-\.]{2,40}):\s*\n")


def clean_name(name: str | None, fallback: str) -> str:
    c = _CTRL.sub("", name or "").strip()
    return c or fallback


def load_contacts(contact_db: str | os.PathLike) -> dict:
    """读取联系人：nicks(显示名)、aliases(自定义微信号)、groups、people。"""
    con = sqlite3.connect(f"file:{contact_db}?mode=ro", uri=True)
    try:
        nicks: dict[str, str] = {}
        aliases: dict[str, set[str]] = {}
        groups: list[dict] = []
        for username, remark, nick, alias in con.execute(
                "select username, remark, nick_name, alias from contact"):
            if not username:
                continue
            nicks[username] = (remark or "").strip() or (nick or "").strip() or username
            al = set()
            if alias:
                al.add(alias.strip())
            if not username.startswith("wxid_"):
                al.add(username)  # 自定义微信号
            aliases[username] = al
            if username.endswith("@chatroom"):
                groups.append({"wxid": username, "nick": (nick or "").strip(), "remark": (remark or "").strip()})
    finally:
        con.close()
    return {"nicks": nicks, "aliases": aliases, "groups": groups}


def resolve_target(contact_db: str | os.PathLike, tcfg, contacts: dict | None = None) -> dict:
    """把 TargetConfig 解析成 {target_id, kind, wxid, name, filter_wxid}。"""
    contacts = contacts or load_contacts(contact_db)
    nicks = contacts["nicks"]

    if tcfg.wxid:
        wxid = tcfg.wxid
        name = nicks.get(wxid, wxid)
    else:
        kw = tcfg.name or ""
        if tcfg.kind == "group":
            hits = [g for g in contacts["groups"] if kw in g["nick"] or kw in g["remark"]]
            if not hits:
                raise LookupError(f"没找到匹配 '{kw}' 的群")
            if len(hits) > 1:
                # 精确优先，其次最短昵称
                exact = [g for g in hits if g["nick"] == kw or g["remark"] == kw]
                hits = exact or sorted(hits, key=lambda g: len(g["nick"] or g["remark"]))
            g = hits[0]
            wxid, name = g["wxid"], g["nick"] or g["remark"] or g["wxid"]
        else:
            hits = [(u, n) for u, n in nicks.items()
                    if not u.endswith("@chatroom") and kw and (kw in n or kw == u)]
            if not hits:
                raise LookupError(f"没找到匹配 '{kw}' 的联系人")
            wxid, name = hits[0]

    filter_wxid = None
    if tcfg.filter_sender:
        fs = tcfg.filter_sender
        if fs in nicks:
            filter_wxid = fs
        else:
            hits = [(u, n) for u, n in nicks.items() if fs in n]
            if not hits:
                raise LookupError(f"filter_sender '{fs}' 匹配不到联系人")
            filter_wxid = hits[0][0]
    return {"target_id": tcfg.id, "kind": tcfg.kind, "wxid": wxid, "name": name, "filter_wxid": filter_wxid}


def _message_dbs(plain_dir: str | os.PathLike) -> list[str]:
    names = sorted(
        (f for f in os.listdir(plain_dir) if f.startswith("message_") and f.endswith(".db")),
        key=lambda n: int(re.sub(r"\D", "", n) or 0),
    )
    return [os.path.join(plain_dir, n) for n in names]


def _decode_content(content, ctype) -> str:
    raw = content or b""
    if isinstance(raw, (bytes, bytearray)):
        if ctype == 4 or raw.startswith(_ZSTD_MAGIC):
            raw = maybe_zstd(bytes(raw), ctype or 0)
        return raw.decode("utf-8", "replace")
    return raw or ""


def read_target_messages(plain_dir: str | os.PathLike, target: dict, contacts: dict) -> list[dict]:
    """从明文库读取目标全部消息（跨分库、按 server_id / (db,local_id) 去重）。"""
    wxid = target["wxid"]
    target_table = "Msg_" + hashlib.md5(wxid.encode("utf-8")).hexdigest()
    nicks: dict[str, str] = contacts["nicks"]
    aliases: dict[str, set[str]] = contacts["aliases"]
    filter_wxid = target.get("filter_wxid")
    db_files = _message_dbs(plain_dir)

    seen: set[str] = set()
    rows: list[dict] = []
    for db in db_files:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        con.text_factory = bytes
        try:
            tabs = {text_of(r[0]) for r in con.execute("select name from sqlite_master where type='table'")}
            if target_table not in tabs:
                continue
            id2name: dict[int, str] = {}
            empty_ids: set[int] = set()
            if "Name2Id" in tabs:
                for rowid, uname in con.execute("select rowid, user_name from Name2Id"):
                    uname = text_of(uname)
                    if uname:
                        id2name[rowid] = uname
                    else:
                        empty_ids.add(rowid)
            nick_of = {rid: nicks.get(u, u) for rid, u in id2name.items()}
            sql = (f'select local_id, local_type, real_sender_id, create_time, sort_seq, '
                   f'message_content, WCDB_CT_message_content, server_id from "{target_table}" '
                   f'order by create_time, sort_seq')
            for local_id, ltype, sid, ctime, sort_seq, content, ctype, server_id in con.execute(sql):
                text = _decode_content(content, ctype)
                prefix_wxid = ""
                m = _CANON_PREFIX.match(text)
                if m:
                    prefix_wxid = m.group(1)
                    text = text[m.end():]
                sender_wxid = prefix_wxid or id2name.get(sid or 0, "")
                # 自定义微信号前缀：只在等于发送者本人 username/alias 时剥离
                cm = _CUSTOM_PREFIX.match(text)
                if cm and sender_wxid and cm.group(1) in ({sender_wxid} | aliases.get(sender_wxid, set())):
                    text = text[cm.end():]
                label = type_label(ltype)
                raw_name = nicks.get(sender_wxid) or nick_of.get(sid or 0) or sender_wxid
                if label == "system" or (not prefix_wxid and (sid or 0) in empty_ids):
                    sender, raw_name, sender_wxid = "（系统）", "（系统）", ""
                else:
                    sender = clean_name(raw_name, sender_wxid or f"id:{sid}")
                if filter_wxid and sender_wxid != filter_wxid:
                    continue
                msg_key = str(server_id) if server_id else f"{os.path.basename(db)}:{local_id}"
                if msg_key in seen:
                    continue
                seen.add(msg_key)
                rows.append({
                    "msg_key": msg_key,
                    "server_id": int(server_id or 0),
                    "db": os.path.basename(db),
                    "local_id": int(local_id or 0),
                    "ts": int(ctime or 0),
                    "time": datetime.fromtimestamp(ctime, TZ).strftime("%Y-%m-%d %H:%M:%S") if ctime else "",
                    "sort_seq": int(sort_seq or 0),
                    "sender_id": int(sid or 0),
                    "sender_wxid": sender_wxid,
                    "sender": sender,
                    "type": label,
                    "local_type": int(ltype or 0),
                    "content": text,
                })
        finally:
            con.close()
    rows.sort(key=lambda r: (r["ts"], r["sort_seq"]))
    return rows
