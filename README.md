# 抖音下载器 · Douyin Downloader

Windows 64 位桌面应用，支持视频、图集、实况动图、音频和高清封面。先预览再勾选，也可以直接批量保存。

## 快速开始

1. 下载 `DouyinDownloader-v1.0.3-win64.zip`，将整个压缩包解压到可写目录。请保留 `_internal` 及其内容。
2. 双击 `DouyinDownloader/DouyinDownloader.exe`。无需安装 Python。窗口使用 Microsoft Edge WebView2 运行时，作品解析需要本机 Chrome。转 GIF、抽取 MP3 或将 WebP 转为 JPG 时还需将 `ffmpeg` 加入 PATH。
3. 默认下载到 EXE 同级的 `douyin_dl`。点击「浏览」可选择输出文件夹或可选的 `cookies.txt` 文件。关闭窗口会停止服务并取消未完成的下载。

## 使用流程

1. **粘贴链接**：将分享文案、短链、作品链接或 19 位作品 ID 粘进输入框（支持多行批量）。
2. **解析预览（推荐，`Ctrl + Enter`）**：
   - 仅拉取作品元数据，不会提前写入硬盘；
   - 点击缩略图可直接弹窗查看大图或播放视频/动图；
   - 点击视频或图集卡片上的 **「下载封面」**，只将封面和作品元数据保存到输出目录，无需勾选图片或重新解析。没有可用封面时隐藏此按钮。
   - 图集默认全选，支持取消全选并逐张勾选，确认后点击 **「下载所选」** 或 **「保存到本地」**（直接复用内存详情，不重复打开浏览器）；
   - 多条链接解析完成后，也可一键点击 **「全部下载」**。
3. **直接下载**：若无需挑选，点击 **「直接下载」** 跳过预览直接批量落盘。

开启 **「保存封面图」** 后，下载视频或图集时会额外保存一张独立的 JPG 封面。默认关闭，完整下载时仅保留内部缩略图。点击已完成任务的封面可放大查看，再点「下载」可用作品专属文件名保存到下载目录。

优先使用原始封面，其次使用视频封面、作品封面，最后回退到图集首张原图。WebP 等格式转 JPG 需要 ffmpeg。

下载选项会自动保存在程序同级的 `settings.json`（源码运行时位于项目根目录）。该文件包含输出目录和 Cookie 文件路径，不包含 Cookie 内容。任务列表仅在本次会话内保留。图集预览可用左右方向键切换，按 Esc 关闭。

## 从源码运行

在 Windows 64 位 Python 3.12 环境中进入项目目录运行以下命令。

```powershell
python -m pip install -r requirements.txt
python desktop_app.py
python desktop_app.py --smoke-test
```

## 命令行用法（CLI）

Windows 也可直接双击 **`抖音下载器.bat`**（或把链接拖到脚本上）进入交互模式。

```powershell
python dy_downloader.py "链接"                  # 下载单条作品
python dy_downloader.py "链接1" "链接2"          # 批量串行下载
python dy_downloader.py                         # 交互模式，粘一条回车一条，输入 q 退出
```

### 常用参数

| 参数 | 说明 |
| :--- | :--- |
| 默认行为 | 视频 → `MP4`；图文 → `JPG`（图床返回 WebP 自动转码）；动图 → `GIF` + `MP4` |
| `--cover` | 下载作品时一并保存独立 JPG 封面 |
| `--cover-only` | 仅保存封面和元数据，跳过视频、音频和图集 |
| `--audio` | 视频作品额外抽取一条 `MP3` 音频 |
| `--width N` / `--fps N` | GIF 输出宽度与帧率（默认 `400` / `12`） |
| `--no-gif` | 动图仅保留原始 `MP4`，不转 `GIF` |
| `--drop-mp4` | 动图转完 `GIF` 后删除原 `MP4` |
| `-o DIR` | 指定输出根目录（默认 `douyin_dl/`） |
| `--show` | 显示浏览器窗口（遇到验证码时可手动通过） |
| `--cookies FILE` | 传入 Netscape 格式 `cookies.txt`，用于访问需要登录的作品 |

---

## 文件命名规范

每个作品独立归档，且单个文件即便复制到同一目录或通过浏览器直接下载也不会重名：

| 类型 | 命名规则 | 示例 |
| :--- | :--- | :--- |
| 作品目录 | `作者_标题_作品ID末6位` | `小明_日落_123456/` |
| 视频 / 音频 | `作者_标题_作品ID末6位.mp4` / `.mp3` | `小明_日落_123456.mp4` |
| 图文 | `作者_标题_作品ID末6位_序号.jpg` | `小明_日落_123456_02.jpg` |
| 动图（Live） | `作者_标题_作品ID末6位_序号.mp4` / `.gif` | `小明_日落_123456_02.gif` |
| 独立封面 | `作者_标题_作品ID末6位_cover.jpg` | `小明_日落_123456_cover.jpg` |
| 附带文件 | `_meta.json`、`_cover.jpg` | 保存独立封面时不会重复生成内部缩略图 |

- 作者名与标题清理非法字符、表情及话题标签后，分别截断至 20 / 36 字符；
- 若出现不同作品末 6 位碰撞，自动升格为完整作品 ID；同名文件落盘自动追加 `_2`、`_3`，绝不静默覆盖既有文件。

---

## 工作原理

抖音 `aweme/v1/web/aweme/detail/` 接口校验 `a_bogus` 等动态签名。本项目不逆向硬算签名，而是通过 Playwright 驱动本机真实 Chrome 打开作品页，直接截获页面自身发出的 `detail` 响应并提取无水印媒体源，再配合本地 `ffmpeg` 完成封装与格式转换。

- **优点**：抗平台参数改版，维护成本低；
- **代价**：单条作品需开启一次页面，解析耗时约 3–8 秒；
- **边界**：私密、好友可见或已删除作品无法拉取；需登录可见的作品请通过 `--cookies` 传入导出的 `cookies.txt`（程序不会直接读取系统浏览器锁定的 Cookie 库）。

---

## 测试与发行打包

在 Git 仓库根目录运行以下命令。

```powershell
python -m unittest discover -s tests -v
python -m pip install pyinstaller
python scripts/build_exe.py
python scripts/package.py
```

桌面包和源码包均生成在 `dist/`，版本取自 `webui.py` 中的 `VERSION`。桌面包包含程序、运行库、说明及许可证。源码包包含桌面与命令行运行文件。打包时请先退出运行中的程序。

使用以下命令捕获无控制台程序的自检 JSON 和退出状态。

```powershell
python -c "import subprocess; p=subprocess.run([r'dist\DouyinDownloader\DouyinDownloader.exe','--smoke-test'],capture_output=True); print(p.stdout.decode()); raise SystemExit(p.returncode)"
```

## 免责声明与许可

- 本工具仅限本机个人学习与合法备份使用，妥善保管个人 `cookies.txt` 与元数据文件，仅下载你有权保存的内容。
- 本项目基于 [MIT License](./LICENSE) 开源。
