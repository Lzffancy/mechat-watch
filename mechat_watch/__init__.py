"""mechat_watch —— 定时/增量获取指定群或人的微信聊天记录，并在此基础上做打卡解析与分析。

模块分工：
  config.py         TOML 配置
  keystore.py       密钥缓存（Windows DPAPI）与校验
  keygrab.py        自动取密钥：scan 只读扫描(4.1.x) / hook 启动期短时 hook(4.2.x，依赖可选 wx_key)
  wal.py            SQLite WAL 合并（加密页合并后再解密）
  snapshot.py       冷拷 db+wal → 合并 WAL → 页级解密
  fetch.py          目标会话解析 + 消息规整（别名前缀剥离、发送者映射）
  store.py          SQLite 状态库（messages / cursors / sync_runs）
  checkin_parser.py 打卡文本 → 结构化跑步条目
  report_running.py 跑步分析数据 + 单文件 HTML 报告
  cli.py            命令行入口：python -m mechat_watch <sync|report|key|run|schedule>
"""

__version__ = "0.3.0"
