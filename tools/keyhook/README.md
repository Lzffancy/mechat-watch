# tools/keyhook — 内置 wx_key wheel（启动期 hook 取密钥用）

`wx_key` 是第三方预编译模块（[H3CoF6/py_wx_key](https://github.com/H3CoF6/py_wx_key) v2.0.1），
用于在微信启动期对 WCDB 密钥设置函数做一次短时 hook，捕获 32 字节数据库密钥后立即卸载。

- 这里的 wheel 取自 `WeChatDataAnalysis` 仓库的 `tools/key_wheels/`（原样未改），只包含对应 Python 版本的 `wx_key.cp3xx-win_amd64.pyd` 与 `__init__.py`。
- `mechat_watch/keygrab.py::load_wx_key()` 会优先使用当前环境已安装的 `wx_key`；未安装时自动把匹配当前 Python 版本（3.11–3.14，Windows x64）的 wheel 解压到 `_extracted/` 并加载，无需手动 `pip install`。
- 目录里没有 Python 3.10 的 wheel（项目要求 Python ≥ 3.11）。其它平台（macOS / Linux）不支持该 hook 方式。
- 上游仓库未声明 LICENSE；如果分发政策不允许携带第三方二进制，删除本目录即可，此时 `key grab --method hook` 会提示手动安装 `wx_key`，或改用 `--method scan`（4.1.x）/ `key set --hex`。

`_extracted/` 是运行时解压目录，已在 `.gitignore` 中排除。
