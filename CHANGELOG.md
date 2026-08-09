# 更新日志

## 后续预留

- 预留 `speaker_diarization.py`、可选依赖清单和客户端设置位置，当前版本不启用说话人分离，避免增加安装包体积。

## 0.4.0 - 2026-08-09

- 将模型发现、默认缓存目录和模型下载错误处理集中到 `model_manager.py`。
- 默认使用 `small` 模型；首次找不到本地模型时，图形界面会提示下载。
- 内置模型默认缓存到 `%LOCALAPPDATA%\MediaTranscriber\models`，不写入程序安装目录。
- 支持优先发现程序旁边的 `models` 目录和用户模型缓存。
- 将 Windows 构建脚本和桌面快捷方式脚本整理到 `scripts/`。
- 将 PyInstaller 配置整理到 `packaging/`。
- 增加用户手册、模型安装、故障排除和 Windows 发布文档。

## 0.3.2 - 2026-08-09

- 打包版 worker 发生错误时只显示友好的错误信息，不再输出完整 Python traceback。
- 修正客户端保存的模型设置，支持继续使用本地模型目录。

## 0.3.1 - 2026-08-09

- 修复 Windows 打包版后台 worker 输出中文乱码的问题。

## 0.3.0 - 2026-08-09

- 增加 Windows Tkinter 图形客户端 `media-transcriber-gui`。
- 图形客户端支持扫描模型根目录，自动发现可用的本地模型。
- 增加 `build_windows.ps1`，可使用 PyInstaller 生成 Windows 文件夹版程序。
- 客户端增加设置记忆、FFmpeg/模型环境检查和批量剩余时间估算。
- 增加 `create_desktop_shortcut.ps1`，可创建桌面快捷方式。
- 支持文件/文件夹选择、设置输出目录、后台转写、进度显示和取消任务。
- 支持直接打开输出位置。

## 0.2.0 - 2026-08-09

- 增加 `--skip-existing`，支持批量任务按文件续传。
- 批量输出遇到同名媒体时自动生成稳定后缀，避免覆盖。
- 增加 JSONL 批量处理日志：`--log-file`。
- 增加 `--initial-prompt`，可为人名、书名等专有名词提供上下文提示。
- 增加 `--version`。
- 交互模式增加重复文件处理、专有名词提示和日志设置。
