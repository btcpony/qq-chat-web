# QQ 聊天网页查看器

在 Windows、macOS 和 Linux 本地查看已解密的 QQ 聊天。支持按备份目录直接打开、搜索聊天、预览图片和动画表情，并可按天筛选。需要 Python 3.11 或更新版本，只用标准库。

## 启动

- **Windows**：双击 `start.cmd`。
- **macOS**：在终端运行 `./start.sh`。
- **Linux**：在仓库目录运行 `./start.sh`。

启动时默认打开同级 `data/qq` 备份目录。也可选择其他目录并点击 **直接打开**，成功后会记住该路径。关闭启动窗口或按 `Ctrl+C` 即可退出。

旅行日历的「聊天记录」页可以直接双击打开。QQ 备份更新后，在此目录运行 `./start.sh --refresh-calendar` 重新生成 `../data/qq/travel-chat-data.js`，然后刷新日历页面。此命令生成只读网页索引，用完即退出。索引包含聊天正文，保存在本地备份目录。

macOS 和 Linux 下也可以直接指定备份目录：

```sh
./start.sh "/path/to/你的QQ备份目录"
```

如果系统默认的 `python3` 版本过旧，可以用 `QQ_CHAT_PYTHON` 指定 Python 3.11 或更新版本。无图形界面时可用 `./start.sh --no-browser`，再打开终端显示的本机地址。若系统缺少 Tk 文件选择器，可在网页中粘贴文件夹路径。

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

`NT_MSG` 也可以是一个无扩展名的明文 SQLite 文件。`LOGIN.DB` 可省略。备份目录也可包含 `nt_msg_plain.db` 或 `qq_archive.sqlite3`。

## 查找聊天

日期筛选使用北京时间，可与关键词和会话筛选一起使用。点击聊天中的图片可放大，点图片弹窗外的区域即可关闭。

## 源码

- `qq_chat_viewer/server.py` 负责本机服务、数据库读取与离线打包。
- `qq_chat_viewer/message_codec.py` 解码 QQ 消息中的 Protobuf 字段。
- `qq_chat_viewer/media.py` 查找本地媒体。
- `qq_chat_viewer/viewer.html` 是实时查看使用的网页。

