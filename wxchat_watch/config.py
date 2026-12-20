"""TOML 配置加载。所有相对路径按配置文件所在目录解析。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore


DEFAULT_DBS = ["contact/contact.db"] + [f"message/message_{i}.db" for i in range(6)]


@dataclass
class TargetConfig:
    id: str
    kind: str = "group"            # group | person
    name: str | None = None        # 群名 / 好友昵称备注 关键词
    wxid: str | None = None        # 直接指定 username / wxid
    filter_sender: str | None = None  # 只保留该发送者的消息（wxid 或昵称/备注关键词）


@dataclass
class WatchConfig:
    config_path: Path
    base_dir: Path
    data_root: Path
    account: str | None
    state_db: Path
    key_file: Path
    overlap_hours: int
    coach_name: str | None
    targets: list[TargetConfig]
    message_dbs: list[str]
    raw: dict = field(default_factory=dict)


def _abs(base: Path, value: str) -> Path:
    p = Path(os.path.expandvars(os.path.expanduser(str(value))))
    return p if p.is_absolute() else (base / p).resolve()


def load_config(path: str | os.PathLike | None = None) -> WatchConfig:
    cfg_path = Path(path or os.environ.get("WXCHAT_WATCH_CONFIG") or "watch_config.toml").resolve()
    if not cfg_path.is_file():
        raise FileNotFoundError(f"找不到配置文件: {cfg_path}")
    raw = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    base = cfg_path.parent

    data_root_raw = raw.get("data_root")
    if not data_root_raw:
        raise ValueError("配置缺少 data_root（xwechat_files 目录）")

    targets: list[TargetConfig] = []
    for i, t in enumerate(raw.get("targets", []) or []):
        tid = str(t.get("id") or f"target-{i + 1}")
        kind = str(t.get("kind") or "group")
        if kind not in ("group", "person"):
            raise ValueError(f"target[{tid}].kind 只能是 group 或 person")
        if not (t.get("name") or t.get("wxid")):
            raise ValueError(f"target[{tid}] 需要 name 或 wxid")
        targets.append(TargetConfig(id=tid, kind=kind, name=t.get("name"), wxid=t.get("wxid"),
                                    filter_sender=t.get("filter_sender")))

    msg_dbs = list(raw.get("message_dbs") or DEFAULT_DBS)
    return WatchConfig(
        config_path=cfg_path,
        base_dir=base,
        data_root=_abs(base, data_root_raw),
        account=raw.get("account") or None,
        state_db=_abs(base, raw.get("state_db", "watch_data/state.db")),
        key_file=_abs(base, raw.get("key_file", "watch_data/keys/passphrase.dpapi")),
        overlap_hours=int(raw.get("overlap_hours", 48)),
        coach_name=raw.get("coach_name") or None,
        targets=targets,
        message_dbs=msg_dbs,
        raw=raw,
    )
