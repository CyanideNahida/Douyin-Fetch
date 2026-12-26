<div align="center">

# Douyin Downloader · 抖音本地下载器

**先解析预览、按需勾选下载、全局防重命名的本地抖音媒体下载工具（WebUI + CLI）**

支持无水印视频（MP4）、音频抽取（MP3）、高清图集（JPG/PNG）与实况动图（GIF / MP4）

[![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![WebUI](https://img.shields.io/badge/WebUI-Zero%20Framework-0F766E?style=flat-square)](#快速开始webui)
[![License](https://img.shields.io/badge/License-MIT-blue?style=flat-square)](./LICENSE)

</div>

---

## 核心特性

| 特性 | 说明 |
| :--- | :--- |
| **先解析预览，再按需保存** | 默认先走「解析预览」，仅获取作品详情进内存，**零创建目录、零写盘**；通过受限本地代理直接在浏览器看图、播视频/动图，图集可逐张勾选后再落盘保存 |
| **全局防重命名** | 作品目录与全部媒体文件统一采用 `作者_标题_作品ID末6位`（图集附加原序号 `_01` / `_02`），并提供 `unique_path` 冲突递增兜底（`_2` / `_3`），彻底告别满屏 `01.jpg` 撞名 |
| **全形态链接识别** | 直接粘贴整段抖音分享文案、`v.douyin.com` 短链、`/video/`、`/note/`、带 `modal_id=` 的主页链接或纯 19 位作品 ID，一行一条自动提取 |
| **极简本地架构** | WebUI 基于 Python 标准库内置 HTTP 服务（无 Flask/FastAPI 等后端依赖），解析层使用 Playwright 复用本机 Chrome，转码调用本地 `ffmpeg` |
| **本地隐私安全** | 仅监听本机回环地址；预览代理严格绑定服务端已解析作品的媒体白名单并逐跳校验重定向，杜绝开放代理风险 |

---

## 快速开始（WebUI）

### 1. 安装依赖

- **Python 3.9+**
- **Playwright**（复用本机已安装的 Chrome / Edge，无需单独下载浏览器内核）：
  ```powershell
  python -m pip install -r requirements.txt
  ```
- **ffmpeg**：在系统 `PATH` 中可用（用于动图转 GIF、WebP 转 JPG 与视频抽 MP3）

### 2. 启动界面

Windows 直接双击 **`启动WebUI.bat`**，或命令行运行：

```powershell
python webui.py                      # 默认 http://127.0.0.1:8848，自动打开浏览器
python webui.py --port 8849 --no-browser
python webui.py --host 127.0.0.1
```

### 3. 使用流程

1. **粘贴链接**：将分享文案、短链、作品链接或 19 位作品 ID 粘进输入框（支持多行批量）。
2. **解析预览（推荐，`Ctrl + Enter`）**：
   - 仅拉取作品元数据，不会提前写入硬盘；
   - 点击缩略图可直接弹窗查看大图或播放视频/动图；
   - 点击视频或图集卡片上的 **「下载封面」**，只将封面和作品元数据保存到输出目录，无需勾选图片或重新解析。没有可用封面时隐藏此按钮。
   - 图集默认全选，支持取消全选并逐张勾选，确认后点击 **「下载所选」** 或 **「保存到本地」**（直接复用内存详情，不重复打开浏览器）；
   - 多条链接解析完成后，也可一键点击 **「全部下载」**。
3. **直接下载**：若无需挑选，点击 **「直接下载」** 跳过预览直接批量落盘。

开启 **「保存封面图」** 后，下载视频或图集时会额外保存一张独立的 JPG 封面。默认关闭，完整下载时仅保留内部缩略图。点击已完成任务的封面可放大查看，再点「下载」可用作品专属文件名保存到浏览器下载目录。

优先使用原始封面，其次使用视频封面、作品封面，最后回退到图集首张原图。WebP 等格式转 JPG 需要 ffmpeg。

> 选项（保存封面图、MP3、GIF、保留 MP4、输出目录等）自动保存在浏览器 `localStorage` 中；任务队列驻留于服务端内存，重启服务后清空，已保存的文件不受影响。

---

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

```powershell
# 运行离线单元测试（无需联网与真实浏览器）
python -m unittest discover -s tests -v

# 构建干净发行包（输出 dist/douyin-downloader-v<version>.zip）
python scripts/package.py
```

发行包仅收录运行代码、WebUI 静态资源、文档、许可证、依赖清单与 Windows 启动脚本，不包含缓存、测试或本地下载产物。

---

## 免责声明与许可

- 本工具仅限本机个人学习与合法备份使用，请勿将 WebUI 暴露至公网，妥善保管个人 `cookies.txt` 与元数据文件，仅下载你有权保存的内容。
- 本项目基于 [MIT License](./LICENSE) 开源。
