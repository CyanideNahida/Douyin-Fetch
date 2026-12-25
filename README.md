# 抖音下载器

给链接直出：视频 / 音频 / 图片 / 动图 GIF。带一个本地 WebUI，双击就能用，不用敲命令。

## 快速开始（WebUI）

双击 `启动WebUI.bat`，浏览器会自动打开 <http://127.0.0.1:8848>。

1. 把分享文案、短链、作品链接或 19 位作品 ID 粘进输入框，一行一个，自动识别；
2. 右边按需开「MP3 / GIF / 保留 MP4」，选输出目录，点「开始下载」；
3. 任务卡里实时显示进度和日志，完成后可在卡片里直接预览视频/音频/图片、下载文件、在资源管理器中定位。

任务列表存在服务端内存里，刷新页面不会丢；关掉服务就清空（文件仍在硬盘上）。

命令行启动（换端口 / 不自动开浏览器）：

```powershell
python webui.py                      # 默认 8848，自动开浏览器
python webui.py --port 8849 --no-browser
python webui.py --host 127.0.0.1
```

## CLI 用法

```powershell
python dy_downloader.py "链接"                        # 直接下
python dy_downloader.py "链接1" "链接2"                # 批量串行
python dy_downloader.py                               # 交互模式，粘一条回车一条
```

双击 `抖音下载器.bat` 即进交互模式，也可以把链接直接拖到 bat 上。

## 选项

| 参数 | 作用 |
|---|---|
| 默认 | 视频 → MP4；图文 → JPG（图床给 webp 会自动转）；动图 → GIF + MP4 |
| `--audio` | 视频额外抽一条 mp3 |
| `--width` / `--fps` | GIF 宽度与帧率（默认 400 / 12） |
| `--no-gif` | 动图只留 MP4 |
| `--drop-mp4` | 转完 GIF 删掉原 MP4，体积减半 |
| `-o DIR` | 输出根目录，默认 `douyin_dl/` |
| `--show` | 弹出浏览器窗口，卡验证时手动过 |
| `--cookies FILE` | Netscape 格式 cookies.txt，下登录可见内容 |

WebUI 里的开关和这些参数一一对应，选项会记在浏览器 localStorage 里，下次不用重设。

## 吃的链接形态

`/video/xxx`、`/note/xxx`、`v.douyin.com/xxx` 短链、带 `modal_id=` 的主页链接、纯 19 位 id，以及整段抖音分享文案（自动从里面抠链接），都会解析。

## 原理

抖音的 `aweme/v1/web/aweme/detail/` 接口不带 `a_bogus` 签名会直接 403。所以这里不硬算签名，而是用 Playwright 驱动真实 Chrome 打开作品页，截获它自己发出的那个 detail 响应，读出 `play_addr` / `url_list` 等无水印源，再用 ffmpeg 转 GIF / MP3。

短链（`v.douyin.com`）先做 HTTP 跳转解析；解不出来再由浏览器兜底。分享页 HTML 抓取不可行（抖音会跳 SPA 壳），所以不走那条路。

好处是抗改版，接口字段变了只是解析那层要调；坏处是每个作品要开一次页面，约 3–8 秒。

## 依赖

- `playwright`（复用系统 Chrome，不下载内核）：`python -m pip install playwright`
- `ffmpeg` 在 PATH 里（转 GIF / MP3 用）

WebUI 只用 Python 标准库，没有 Flask/FastAPI 之类的依赖。

## 限制

- **主页作品列表 / 点赞列表批量**：需要登录态，用 `--cookies` 传 cookies.txt。脚本不直接读浏览器的 cookie 库（被浏览器进程锁着）。
- 私密、好友可见、已删除的作品拿不到 detail，会报错退出。
- 转出的 GIF 是重编码的，原画质请留 MP4（默认就留）。
- WebUI 的任务列表只在内存里，重启服务后消失（下载好的文件不受影响）。

## 每个作品的附带产物

会存一份 `_meta.json`，内含完整 detail 原始数据，以后想换清晰度或取别的字段不必重新抓。封面存为 `_cover.jpg`。

## 已有产出

`douyin_gif/` 是「一只小肥鱼OvO」那条表情包作品的 7 张动图（400px GIF + 720×720 原始 MP4 + 总览图）。
