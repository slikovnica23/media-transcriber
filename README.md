# Media Transcriber

Media Transcriber 是一个本地运行的 Windows 视频/音频转文字工具，使用 `faster-whisper` 识别语音，支持 TXT、SRT、JSON、批量处理、公开网页来源和图形界面。

项目将逐步从转写工具扩展为本地优先、证据可追溯的研究资料库，支持观点整理、时间线分析和基于指定资料的问答。详细规划见[项目路线图](ROADMAP.md)。

## 重要说明：模型单独下载

程序本身不包含体积较大的 Whisper 模型。

- 默认模型是 `small`。
- 第一次使用图形界面时，程序会提示下载模型；命令行会显示下载提示并继续加载。
- 下载完成后，模型会缓存到 `%LOCALAPPDATA%\MediaTranscriber\models`，之后可以重复使用。
- 也可以手动下载模型，放到程序旁边的 `models\faster-whisper-small`，或者在界面中选择其他模型目录。
- 模型文件不会提交到 GitHub。

模型文件和目录格式见[模型安装说明](docs/模型安装.md)。

## 后续扩展预留

客户端设置中预留了“说话人分离（后续版本）”位置，当前不会加载 PyTorch、pyannote.audio 或额外模型，也不会增加普通版本的安装体积。相关可选依赖清单和独立模块已保留，未来可以直接接入。

## 直接使用 Windows 程序

发布目录示例：

```text
MediaTranscriber/
├─ MediaTranscriber.exe
├─ _internal/
└─ models/                         # 可选，手动放置本地模型
   └─ faster-whisper-small/
```

双击 `MediaTranscriber.exe`，选择媒体文件或文件夹，然后点击“开始转写”。如果没有本地模型，程序会先弹出首次下载提示。

## 处理公开网页视频

程序支持将公开网页 URL 下载到临时目录后进行转写。网页下载由 `yt-dlp` 提供，常见支持站点可参考其[支持列表](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md)，但网站规则变化可能导致某个 URL 暂时不可用。

使用前请确认您有权处理该内容。程序不会读取浏览器 Cookie，也不处理需要登录、付费墙、验证码或 DRM 的内容；网页媒体在任务完成后会从临时目录清理，JSON 输出会保留来源 URL。

命令行示例：

```powershell
# 需要先安装 requirements.txt 中的 yt-dlp；必须指定本地输出目录
python .\media_transcriber.py "https://example.com/video" `
  --allow-web --language zh --model small --format txt `
  --output-dir "E:\文本"
```

图形界面中，将网页 URL 粘贴到“媒体路径或网页 URL”，勾选“我确认有权处理此公开网页内容”，并指定文本输出目录即可。

## 从源码运行

```powershell
cd "C:\Users\18845\Documents\New project\media-transcriber"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python .\media_transcriber_gui.py
```

还需要安装 FFmpeg，并确保以下命令可以执行：

```powershell
ffmpeg -version
```

命令行示例：

```powershell
# 使用默认 small 模型；首次使用会下载模型
python .\media_transcriber.py "D:\media\lecture.mp4" --language zh --format txt

# 批量处理文件夹并输出到指定目录
python .\media_transcriber.py "D:\media" --format txt --output-dir "E:\文本" --skip-existing

# 直接使用手动下载的本地模型
python .\media_transcriber.py "D:\media\lecture.mp4" `
  --model ".\models\faster-whisper-small" --language zh --format txt

```

不带输入路径运行时，会进入交互模式：

```powershell
python .\media_transcriber.py
```

## 项目结构

```text
media-transcriber/
├─ README.md
├─ CHANGELOG.md
├─ LICENSE
├─ CONTRIBUTING.md
├─ pyproject.toml
├─ requirements.txt
├─ requirements-dev.txt
├─ media_transcriber.py          # 命令行入口和转写核心流程
├─ media_transcriber_gui.py      # Windows 图形界面
├─ web_media.py                  # 公开网页媒体下载与来源信息
├─ model_manager.py              # 模型发现、缓存和首次下载规则
├─ speaker_diarization.py        # 为后续说话人分离预留的独立模块
├─ tests/                         # 自动测试
├─ docs/                          # 用户和开发文档
├─ scripts/                       # Windows 构建和快捷方式脚本
├─ packaging/                     # PyInstaller 配置
└─ .github/workflows/             # CI 测试
```

## 文档

- [用户手册](docs/用户手册.md)
- [模型安装与下载](docs/模型安装.md)
- [故障排除](docs/故障排除.md)
- [Windows 打包发布](docs/打包发布.md)
- [项目路线图](ROADMAP.md)
- [更新日志](CHANGELOG.md)

## 开发和测试

```powershell
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
python -m py_compile media_transcriber.py media_transcriber_gui.py model_manager.py
```

## Windows 打包

```powershell
.\scripts\build_windows.ps1
.\scripts\create_desktop_shortcut.ps1
```

生成的程序位于：

```text
dist\MediaTranscriber\MediaTranscriber.exe
```

构建脚本不会把模型复制进程序。发布时只需要发布 `dist\MediaTranscriber` 文件夹；用户首次使用时再下载模型。

## 许可

本项目采用 [MIT License](LICENSE)。
