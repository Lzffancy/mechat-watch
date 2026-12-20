# mechat-watch

微信 4.x 本地聊天记录 **增量归档 + 跑步打卡解析 + 运动员能力评估** 工具。独立项目，不依赖其它私有仓库。

> **仅限本人账号、本机数据、离线处理。** 本工具只读取你自己电脑上已登录的微信数据库副本，
> 不联网同步、不绕过登录、不调用微信服务端接口。密钥获取已内置（`key grab`，见下文），
> 归档产物包含完整隐私，**不要提交到 git、不要上传网盘**。

## 功能

- **获取密钥（已内置，开箱即用）**：`key grab` 提供两种方式——`scan` 只读指针扫描（4.1.x，纯 Python）；`hook` 启动期短时 hook（4.1.10.31+ / 4.2.x）：自动重启微信→挂 hook→点「进入微信」→捕获 32 字节密钥→page-1 HMAC 校验→DPAPI 缓存→立即卸载 hook。hook 所需的 `wx_key` 已随仓库内置（`tools/keyhook/`，cp311–cp314 win_amd64 wheel），不用另装。
- **增量抓取**：按配置抓取指定群 / 好友（可只看群内某人）的聊天消息，冷拷 `db + wal` →
  合并 WAL → 页级解密 → 写入本地 SQLite；幂等 upsert，支持 `--full` 全量重扫。
- **每日维护**：`schedule` 生成 `.cmd` + `schtasks` 命令，或 `run --interval` 常驻循环。
- **跑步打卡解析**：识别「模板型」打卡消息（日期+距离+鞋+步频+心率+配速+整体感觉…），
  拆出每人每次跑步的结构化条目；过滤休息/肌力/爬楼等非跑步内容，处理多日周汇总。
- **运动员能力评估**：7 维绝对锚点评分 + 加权综合分 + SVG 雷达图；有记录就出分，≥8 次为「完整」、5–7 次「参考」、<5 次「样本少」仅供参考。报告排行榜点姓名可平滑滚动到对应个人档案卡。
- **个人档案**：每人一份 JSON + 全量 `athletes.csv` + 单文件 HTML 报告（内联 CSS/SVG/JS，无外部依赖）。

## 目录结构

```
mechat-watch/
├── README.md
├── pyproject.toml / requirements.txt
├── config.example.toml        # 配置模板（复制为 watch_config.toml 使用）
├── docs/
│   └── ABILITY.md             # 能力评分模型（7 维锚点、公式、样本门槛、局限）
├── mechat_watch/              # 主包
│   ├── __main__.py / cli.py   # python -m mechat_watch 入口：key/sync/report/run/schedule
│   ├── config.py              # TOML 配置解析 + TargetConfig/WatchConfig
│   ├── keystore.py            # 密钥校验（page-1 HMAC）、Windows DPAPI 缓存、环境变量覆盖
│   ├── keygrab.py             # 自动取密钥：scan 只读指针扫描(4.1.x) / hook 启动期短时 hook(4.2.x，用 wx_key)
│   ├── sqlcipher.py           # SQLCipher 4 页级解密（AES-256-CBC / PBKDF2-SHA512 / HMAC-SHA512）
│   ├── wxtypes.py             # 微信消息类型映射、zstd 解压、bytes→str 工具
│   ├── wal.py                 # SQLite WAL 合并（salt/checksum/页 HMAC 校验，按提交截断/扩展）
│   ├── snapshot.py            # 冷拷 db+wal → WAL 合并 → 解密到临时目录（只读源库）
│   ├── fetch.py               # 目标解析（群/好友/群内某人）+ 消息读取规整（别名前缀、昵称映射）
│   ├── store.py               # SQLite 状态库 schema 与读写（targets/messages/cursors/sync_runs）
│   ├── sync.py                # 一次同步编排（增量窗口 + upsert + 游标 + 运行记录）
│   ├── checkin_parser.py      # 打卡文本 → 结构化跑步条目（多日拆分、异常值过滤、去重）
│   ├── ability.py             # 能力评分 rubric v1.0：7 维锚点表 + 综合分
│   ├── athlete_profile.py     # 档案导出：athletes.csv + athletes/<姓名>.json（+ 可选 .md）
│   ├── report_running.py      # 统计、SVG 图表/雷达图、单文件 HTML 报告
│   └── tests/                 # 单测：WAL 合并、打卡解析、能力评分、取密钥辅助（21 个用例）
├── tools/keyhook/            # 内置 wx_key wheel（cp311–cp314 win_amd64），key grab --method hook 自动加载
├── THIRD_PARTY_NOTICES.md     # 第三方组件来源与分发说明
├── examples/
│   └── demo_running/          # 合成数据演示
│       ├── build_demo.py      # 生成 90 条合成消息 → demo_state.db → demo_report.html
│       ├── demo_report.html   # 合成数据的报告成品（可离线打开）
│       ├── athletes.csv
│       └── demo_preview.png
├── watch_config.toml          # 本机真实配置（gitignore）
├── watch_data/                # 运行数据（gitignore）：state.db / keys / logs / sync_daily.cmd
└── reports/                   # 本地报告与档案（gitignore）：HTML / athletes.csv / athletes/*.json
```

## 数据流

```
%xwechat_files/<账号>/db_storage/
  contact/contact.db + message/message_0..5.db (+ -wal)
        │  ① snapshot.py：冷拷 → wal.py 合并已提交帧 → sqlcipher.py 逐页 HMAC 校验并解密
        ▼
临时明文目录（用完即删）
        │  ② fetch.py：目标表 Msg_<md5(wxid)> → 解析发送者昵称/别名前缀 → 消息列表
        ▼
watch_data/state.db
  targets / messages（全量消息归档）/ cursors / sync_runs
        │  ③ checkin_parser.py：type=text 模板打卡 → 结构化跑步条目
        ▼
report_running.py：compute_report() 按人统计 → 人群统计、标签、评估文字
        │            ability.py：score_athlete() → 7 维分数 + 综合分
        ├── report_running.py：render_html() → reports/跑步分析报告.html（内联 SVG 雷达图/图表）
        └── athlete_profile.py：export_profiles() → reports/athletes.csv + reports/athletes/<姓名>.json
```

## 安装与快速开始

要求 Python 3.11+，Windows（密钥缓存用 DPAPI；其它平台可用环境变量 `MECHAT_DB_KEY`）。

```bash
pip install -r requirements.txt          # pycryptodome, zstandard
cp config.example.toml watch_config.toml # 改 data_root / account / targets

# 1) 密钥：自动获取（校验通过后 DPAPI 缓存；auto = 先只读扫描再 hook）
python -m mechat_watch key grab --config watch_config.toml
#    也可手动写入 / 只检查状态
python -m mechat_watch key set  --config watch_config.toml --hex <64位hex>
python -m mechat_watch key status --config watch_config.toml

# 2) 首次同步（initial 全量 upsert）；日常增量
python -m mechat_watch sync --config watch_config.toml
python -m mechat_watch sync --config watch_config.toml --full   # 可选：忽略游标全量重扫

# 3) 生成报告 + 每人档案（HTML 同目录写出 athletes.csv 与 athletes/）
python -m mechat_watch report --config watch_config.toml -o reports/跑步分析报告.html
#    加 --markdown 额外为每人输出一份 Markdown 档案卡

# 4) 每日自动同步（二选一）
python -m mechat_watch schedule --config watch_config.toml --time 08:30   # 打印 schtasks 命令
python -m mechat_watch run --config watch_config.toml --interval 3600     # 常驻循环

# 5) 单测 & 合成数据演示（不接触真实数据）
python -m unittest discover -s mechat_watch/tests -t .
python examples/demo_running/build_demo.py
```

`report` 也可只传 `--config`，默认写 `reports/跑步分析报告.html`。

## 密钥获取（key grab）

```bash
python -m mechat_watch key grab --config watch_config.toml                  # auto：先 scan，失败再 hook
python -m mechat_watch key grab --config watch_config.toml --method scan    # 仅只读扫描
python -m mechat_watch key grab --config watch_config.toml --method hook    # 仅启动期 hook
```

| 方式 | 原理 | 适用版本 | 依赖 | 对微信的影响 |
|---|---|---|---|---|
| `scan`（只读） | 从 `Weixin.dll` 机器码提取 32 字节内部 key；只读扫描 `Weixin.exe` 私有内存里的 `GetKeyAddrStub` 结构，取指针所指 32 字节候选，与内部 key 异或后用 page-1 HMAC 校验 | 4.1.x（旧结构） | 无（纯 ctypes/psutil） | 无，不写目标进程、不重启 |
| `hook`（启动期短时） | 重启微信 → 找主窗口/主进程 → `wx_key.initialize_hook(pid)` → 自动点登录窗「进入微信」→ 轮询捕获 32 字节密钥 → page-1 HMAC 校验 → 保存 → `cleanup_hook()` 卸载 | 4.1.10.31+ / 4.2.x（本机 4.2.1.53 实测通过，约 4 秒捕获） | psutil + 仓库内置的 `wx_key` wheel（`tools/keyhook/`，自动解压加载；已安装 `wx_key` 时优先用已安装的） | **会重启微信**并在启动时短暂挂 hook，随后卸载；可能需要重新登录（无密码时点「进入微信」即可） |
| `key set --hex` | 手动粘贴 64 位 hex | 任意 | 无 | 无 |

说明：

- `hook` 用到的 `wx_key`（H3CoF6/py_wx_key v2.0.1）wheel 已放在 `tools/keyhook/`（cp311–cp314，Windows x64）：`load_wx_key()` 在没有安装 `wx_key` 时自动解压到 `tools/keyhook/_extracted/` 并加载，**clone 仓库后直接 `key grab` 即可用**。Python 3.10 或非 Windows 平台请手动安装 `wx_key` 或用 `scan` / `key set`。来源与分发说明见 `tools/keyhook/README.md` 与 `THIRD_PARTY_NOTICES.md`。
- `hook` 常用参数：`--no-restart`（不重启微信，等你自己触发数据库打开）、`--no-click`（不自动点「进入微信」）、`--wait 45`（等待秒数）、`--exe <Weixin.exe>`。
- 两种方式最终都要求通过 `page-1 HMAC` 校验才写入 `watch_data/keys/passphrase.dpapi`（DPAPI 当前用户加密）。缓存后日常 `sync` 不再需要微信登录态，也不需要再次取 key。
- 微信退出登录、换号或大版本升级后旧密钥可能失效，重新执行 `key grab` 即可。

## 配置（watch_config.toml）

```toml
data_root = "C:/Users/<you>/xwechat_files"   # xwechat_files 根目录
account = "wxid_xxxxxxxxxxxxxxxx_xxxx"       # 账号目录名；留空自动取最近修改的
state_db = "watch_data/state.db"
key_file = "watch_data/keys/passphrase.dpapi"
overlap_hours = 48                           # 增量回看窗口
coach_name = "教练昵称"                       # 可选；不填自动取引用回复（app:quote）最多的人
message_dbs = ["contact/contact.db", "message/message_0.db", "message/message_1.db",
               "message/message_2.db", "message/message_3.db", "message/message_4.db",
               "message/message_5.db"]

[[targets]]
id = "my-group"          # 任意标识，用于 state.db 的 target_id
kind = "group"           # group（群）| person（好友私聊）
name = "群名关键词"       # 关键词匹配群名/备注；也可用 wxid = "xxx@chatroom" 精确指定
# filter_sender = "某人" # 可选：只保留该发送者的消息（wxid 或昵称关键词）
```

相对路径按配置文件所在目录解析。`MECHAT_DB_KEY` 环境变量优先于 DPAPI 缓存。

## 数据说明

### `watch_data/state.db`（SQLite，WAL 模式）

| 表 | 关键字段 | 说明 |
|---|---|---|
| `targets` | target_id, kind, wxid, name, filter_wxid | 已解析的目标会话 |
| `messages` | target_id, msg_key(PK), server_id, db, local_id, ts, time, sort_seq, sender_id, sender_wxid, sender, type, local_type, content, first_seen_at, updated_at | 全量消息归档；`msg_key = server_id`（无 server_id 时 `db:local_id`）；`content` 已剥离发送者别名前缀 |
| `cursors` | target_id, last_ts, last_time, updated_at | 每个目标的增量游标 |
| `sync_runs` | id, mode(initial/incremental/full), fetched, inserted, updated, unchanged, wal_json, status, error | 每次同步的审计记录 |

- 增量语义：每次同步读取目标会话**全部**消息（单会话毫秒级），只把 `cursor.last_ts - overlap_hours` 之后的消息交给幂等 upsert，既避免漏掉迟到消息，也不依赖 `server_id` 严格递增。
- WAL：拷贝 `db + -wal`，按 SQLite 帧 checksum + SQLCipher 页 HMAC 校验后合并已提交帧，按 `db_size` 截断/扩展；失败重试 3 次，仍失败退回主库并记 `wal_skipped=true`。

### `watch_data/keys/passphrase.dpapi`

Windows DPAPI 加密的 32 字节数据库密钥（当前用户可解）。**丢失后重新 `key set` 即可**；不要提交、不要拷给别人。
微信退出登录、换号或大版本升级后旧密钥可能失效，需要重新取一次。

### `reports/`（每次 `report` 生成）

| 文件 | 内容 |
|---|---|
| `跑步分析报告.html` | 单文件报告：个人排行榜（可点表头排序，点姓名跳到对应档案卡）、全员个人档案与能力卡（38 人全部带 7 维雷达图与综合分，低样本标「样本少」）、能力评分口径、群体参照、数据边界 |
| `athletes.csv` | 一行一人：排名、等级、综合分、各维分数、打卡次数/跑量/配速/心率/步频/强度课/长距离/活跃周/教练点评/标签 |
| `athletes/<姓名>.json` | 单运动员档案：`schema / ranks / sample / metrics / ability(axes 原始值+得分+依据) / tags / evaluation / monthly_km / training_types / longest_run / coach / notes` |
| `athletes/<姓名>.md`（可选 `--markdown`） | 便于转发的 Markdown 档案卡 |

各档案含真实昵称与 wxid，属于隐私数据：`reports/` 已被 `.gitignore` 排除。

### 能力评分（详见 [docs/ABILITY.md](docs/ABILITY.md)）

7 维 0–100：跑量基础 15% · 长距离耐力 20% · 速度能力 20% · 有氧效率 20% · 跑步技术 10% · 训练结构 10% · 训练稳定性 5%。
绝对锚点线性插值；综合分 = 可用维度加权平均；有记录就出综合分，≥8 次「完整」，5–7 次「参考」，<5 次「样本少」仅供参考。

## 调度

```powershell
# schedule 生成的 .cmd 会 cd 到仓库根目录并写日志到 watch_data/logs/sync.log
schtasks /Create /TN "mechat_watch_daily" /SC DAILY /ST 08:30 /TR "\"<repo>\watch_data\sync_daily.cmd\"" /F
```

定时任务不要求微信处于登录态（缓存密钥可解库），但新消息需要微信运行并落盘后才会被下一次同步拿到。

## 隐私与合规

- 只处理本人账号、本机数据；不提供服务端自动化、不修改微信客户端、不绕过登录/加密。
- 本仓库**不包含**真实聊天记录、成员名单、真实群名、真实 wxid、报告成品或密钥；`examples/` 是合成数据。
- `.gitignore` 已排除：`watch_data/`、`reports/`、`watch_config.toml`、`*.dpapi`、`*.db`、`.scratch/`。
- 明文库 = 完整隐私：临时明文目录用完即删，`watch_data/state.db` 仍含完整聊天内容，请勿外传。
- 仅用于个人训练记录整理；分析结论（尤其健康/伤病相关）不构成医疗或专业教练建议。

## 已知限制

- **取密钥的版本依赖**：`scan` 只读扫描只对 4.1.x 的旧密钥结构有效；4.2.x（本机 4.2.1.53）实测只读扫描失效，`hook` 方式已验证可用（内置 `wx_key` wheel，Python 3.11–3.14 / Windows x64）。微信升级后若 hook 特征失效，需要更新 `tools/keyhook/` 里的 `wx_key` wheel，或改用 `key set --hex`。
- 微信大版本升级后 SQLCipher 参数或表结构可能变化，需重跑取 key 与适配。
- 打卡解析基于文本模板（多日汇总、编号/非编号写法）；语音、图片里的配速/心率/步频/触地时间等进阶指标尚未并入报告与能力分。
- 能力评分来自自报打卡数据，受填写准确度、天气、缺席未打卡等影响；不包含性别/年龄/最大心率等个体校正。
- 平台：DPAPI 仅 Windows；其他系统请设置环境变量 `MECHAT_DB_KEY`。

## 参考与致谢

- 微信 4.x 本地库结构与 SQLCipher 4 参数、`Msg_<md5(wxid)>` / `Name2Id` / zstd 压缩等实测结论参考了 [mechat](https://github.com/Lzffancy/mechat) 项目。
- WAL 合并的校验思路参考了社区项目 `WeChatDataAnalysis` 的 `sqlite_wal.py`（SQLite 官方 WAL 格式 + SQLCipher 页 HMAC）。
- 只读指针扫描（scan）参考了 WeChatDataAnalysis 的 key_v4 思路并去除 YARA/pefile 依赖；启动期 hook（hook）使用 H3CoF6/py_wx_key v2.0.1（wheel 随仓库放在 `tools/keyhook/`，经 WeChatDataAnalysis 原样拷贝），详见 `THIRD_PARTY_NOTICES.md`。
