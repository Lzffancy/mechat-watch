# Third-party notices / 第三方组件说明

本仓库源码以仓库根目录的说明为准（当前未附 LICENSE，由仓库所有者决定）。以下第三方组件被引用或随仓库分发：

## 随仓库分发的二进制

| 组件 | 位置 | 来源 | 说明 |
|---|---|---|---|
| `wx_key` 2.0.1（cp311 / cp312 / cp313 / cp314，win_amd64） | `tools/keyhook/wx_key-2.0.1-cp3xx-cp3xx-win_amd64.whl` | https://github.com/H3CoF6/py_wx_key （经 WeChatDataAnalysis 的 `tools/key_wheels/` 原样拷贝） | 仅用于 `key grab --method hook` 在微信启动期捕获一次数据库密钥并立即卸载 hook。上游仓库未附 LICENSE 文件；如分发政策不允许，删除 `tools/keyhook/*.whl` 即可（届时需手动安装 `wx_key` 或使用 `--method scan` / `key set`）。 |

## 运行时 Python 依赖（不随仓库分发，由 pip 安装）

| 包 | 用途 |
|---|---|
| pycryptodome | AES-256-CBC / PBKDF2 / HMAC-SHA512（SQLCipher 页级解密） |
| zstandard | 微信 `WCDB_CT_message_content == 4` 的 zstd 内容解压 |
| psutil | `key grab` 进程枚举与重启、微信进程定位 |

## 思路参考（未拷贝代码或仅参考公开格式）

- SQLite WAL 文件格式：https://sqlite.org/fileformat2.html
- WAL 合并校验思路：WeChatDataAnalysis `sqlite_wal.py`
- 只读指针扫描（scan）：WeChatDataAnalysis `key_v4.py` 指针结构思路，去除了 YARA/pefile 依赖并用 Python 重写
- 微信 4.x 本地库表结构/类型映射：mechat (`Lzffancy/mechat`) 的实测记录
