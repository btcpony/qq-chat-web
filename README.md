# QQ 聊天网页查看器

在 Windows、macOS 和 Linux 本地查看已解密的 QQ 聊天。支持按备份目录直接打开、搜索聊天、预览图片和动画表情，以及打包成可离线打开的文件夹。需要 Python 3.12 或更新版本，只用标准库。

## 启动

- **Windows**：双击 `启动QQ聊天网页.cmd`。
- **macOS**：双击 `启动QQ聊天网页.command`，或在终端运行 `./start.sh`。
- **Linux**：在仓库目录运行 `./start.sh`。

首次打开时选择备份目录，点击 **直接打开**。成功后会记住路径。关闭启动窗口或按 `Ctrl+C` 即可退出。

macOS 和 Linux 下也可以直接指定备份目录：

```sh
./start.sh "/path/to/你的QQ备份目录"
```

如果系统默认的 `python3` 版本过旧，可以用 `QQ_CHAT_PYTHON` 指定 Python 3.12 或更新版本。无图形界面时可用 `./start.sh --no-browser`，再打开终端显示的本机地址。若系统缺少 Tk 文件选择器，可在网页中粘贴文件夹路径。

Windows 下可在仓库根目录运行：

```powershell
python -m qq_chat_viewer "D:\你的QQ备份目录"
```

## 备份目录

```text
备份目录/
├── LOGIN.DB
├── NT_MSG/
│   └── nt_msg_plain.db
└── NT_DATA/
```

`NT_MSG` 也可以是一个无扩展名的明文 SQLite 文件。`LOGIN.DB` 可省略。网页支持手动选择 `nt_msg_plain.db` 或 `qq_archive.sqlite3`，并可选填图片文件夹或归档数据库。

## 离线打包

点击 **打包到文件夹**，选择保存位置。生成的文件夹包含：

- `index.html`，双击即可离线浏览。
- `messages.json` 和 `messages.txt`，包含解码后的聊天正文。
- `data/`，保存数据库的 SQLite 快照和找到的相关资料库。
- `media/`，保存从图片库、归档库或本机缓存找到的图片和表情。
- `manifest.json`，记录消息数和媒体缺失统计。

找不到原始文件的媒体会保留占位。聊天内容和图片均在本机处理。默认目录保存在本机的 `qq_viewer_settings.json`，已列入 Git 忽略规则。

## 源码

- `qq_chat_viewer/server.py` 负责本机服务、数据库读取与离线打包。
- `qq_chat_viewer/message_codec.py` 解码 QQ 消息中的 Protobuf 字段。
- `qq_chat_viewer/media.py` 查找本地媒体。
- `qq_chat_viewer/viewer.html` 是实时查看和离线打包共用的网页。

