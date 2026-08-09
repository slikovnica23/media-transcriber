#!/usr/bin/env python3
"""Media Transcriber 的 Windows 图形界面。

界面通过后台进程调用现有的 media_transcriber.py，因此不会阻塞窗口，
并且可以安全地取消正在运行的长时间转写任务。
"""

from __future__ import annotations

import os
import json
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from media_transcriber import collect_media_files
from model_manager import (
    BUILTIN_MODEL_NAMES,
    DEFAULT_MODEL_NAME,
    default_model_cache_dir,
    discover_local_models,
    discover_models_in_roots,
    find_local_model,
    is_builtin_model_name,
    is_usable_model_dir,
    model_search_roots,
)
from web_media import is_web_url, yt_dlp_available


SOURCE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else SOURCE_DIR
)
CLI_SCRIPT = SOURCE_DIR / "media_transcriber.py"
SETTINGS_PATH = (
    Path(os.environ.get("APPDATA", str(PROJECT_DIR)))
    / "MediaTranscriber"
    / "settings.json"
)
PROGRESS_PATTERN = re.compile(r"\[(\d+)/(\d+)\]")
TOTAL_PATTERN = re.compile(r"共找到\s+(\d+)\s+个媒体文件")


def clean_path_text(value: str) -> str:
    """清理从资源管理器复制进来的路径。"""

    return value.strip().strip('"').strip("'")


def choose_preferred_model(models: list[Path]) -> Path:
    """从扫描结果中优先选择 small 模型，其他情况按路径稳定选择。"""

    preference = (
        "faster-whisper-small",
        "small",
        "faster-whisper-base",
        "base",
        "faster-whisper-medium",
        "medium",
        "faster-whisper-large-v3",
        "large-v3",
        "tiny",
    )
    ranked = sorted(models, key=lambda path: str(path).casefold())
    for name in preference:
        for model in ranked:
            if model.name.casefold() == name:
                return model
    return ranked[0]


def build_command(options: Mapping[str, Any]) -> list[str]:
    """把界面设置转换为 CLI 参数，便于测试和复用。"""

    if getattr(sys, "frozen", False):
        command = [sys.executable, "--cli-worker", str(options["input_path"])]
    else:
        command = [sys.executable, str(CLI_SCRIPT), str(options["input_path"])]
    command.extend(["--model", str(options["model"])])
    command.extend(["--format", str(options["format"])])
    command.extend(["--media-type", str(options["media_type"])])
    optional_values = (
        ("language", "--language"),
        ("output_dir", "--output-dir"),
        ("initial_prompt", "--initial-prompt"),
        ("log_file", "--log-file"),
        ("ffmpeg", "--ffmpeg"),
    )
    for key, flag in optional_values:
        raw_value = options.get(key, "")
        value = "" if raw_value is None else str(raw_value).strip()
        if value:
            command.extend([flag, value])

    input_value = str(options.get("input_path") or "").strip()
    if is_web_url(input_value):
        command.append("--allow-web")
    elif not str(options.get("output_dir") or "").strip():
        command.append("--output-to-source")

    for key, flag in (("device", "--device"), ("compute_type", "--compute-type")):
        value = str(options.get(key, "auto")).strip()
        if value and value != "auto":
            command.extend([flag, value])

    if options.get("skip_existing"):
        command.append("--skip-existing")
    if options.get("word_timestamps"):
        command.append("--word-timestamps")
    return command


class TranscriberApp:
    """Tkinter 主窗口。"""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Media Transcriber - 视频/音频转文字")
        self.root.geometry("920x720")
        self.root.minsize(760, 580)

        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.process: subprocess.Popen[str] | None = None
        self.reader_thread: threading.Thread | None = None

        self.model_var = tk.StringVar()
        self.model_choices: list[str] = []
        self.model_combo: ttk.Combobox | None = None
        self.language_var = tk.StringVar(value="zh")
        self.media_type_var = tk.StringVar(value="all")
        self.format_var = tk.StringVar(value="txt")
        self.device_var = tk.StringVar(value="auto")
        self.compute_type_var = tk.StringVar(value="auto")
        self.input_var = tk.StringVar()
        self.output_dir_var = tk.StringVar()
        self.initial_prompt_var = tk.StringVar()
        self.log_file_var = tk.StringVar()
        self.ffmpeg_var = tk.StringVar()
        self.skip_existing_var = tk.BooleanVar(value=True)
        self.word_timestamps_var = tk.BooleanVar(value=False)
        self.diarization_var = tk.BooleanVar(value=False)
        self.web_permission_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="请选择要转写的视频或音频")
        self.environment_var = tk.StringVar(value="正在检查环境……")
        self.run_started_at: float | None = None
        self.completed_count = 0

        self._load_settings()
        self._set_default_model()
        self._build_ui()
        self._check_environment()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(100, self._poll_events)

    def _load_settings(self) -> None:
        try:
            data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return

        string_values = {
            "model": self.model_var,
            "language": self.language_var,
            "media_type": self.media_type_var,
            "format": self.format_var,
            "device": self.device_var,
            "compute_type": self.compute_type_var,
            "input_path": self.input_var,
            "output_dir": self.output_dir_var,
            "initial_prompt": self.initial_prompt_var,
            "log_file": self.log_file_var,
            "ffmpeg": self.ffmpeg_var,
        }
        for key, variable in string_values.items():
            value = data.get(key)
            if isinstance(value, str):
                variable.set(value)

        if isinstance(data.get("skip_existing"), bool):
            self.skip_existing_var.set(data["skip_existing"])
        if isinstance(data.get("word_timestamps"), bool):
            self.word_timestamps_var.set(data["word_timestamps"])
        if isinstance(data.get("diarization"), bool):
            # 保留配置字段，为未来版本兼容；当前功能未启用。
            self.diarization_var.set(False)

    def _save_settings(self) -> None:
        data = {
            "model": self.model_var.get(),
            "language": self.language_var.get(),
            "media_type": self.media_type_var.get(),
            "format": self.format_var.get(),
            "device": self.device_var.get(),
            "compute_type": self.compute_type_var.get(),
            "input_path": self.input_var.get(),
            "output_dir": self.output_dir_var.get(),
            "initial_prompt": self.initial_prompt_var.get(),
            "log_file": self.log_file_var.get(),
            "ffmpeg": self.ffmpeg_var.get(),
            "skip_existing": self.skip_existing_var.get(),
            "word_timestamps": self.word_timestamps_var.get(),
            "diarization": False,
        }
        try:
            SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
            SETTINGS_PATH.write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except OSError:
            # 设置保存失败不应影响转写任务或关闭窗口。
            pass

    def _set_default_model(self) -> None:
        local_models = discover_models_in_roots(model_search_roots(PROJECT_DIR))
        saved_model = self.model_var.get().strip()
        self.model_choices = [str(path) for path in local_models] + list(
            BUILTIN_MODEL_NAMES
        )

        if saved_model in self.model_choices:
            return
        saved_model_path = Path(saved_model).expanduser()
        if saved_model and is_usable_model_dir(saved_model_path):
            self.model_choices.insert(0, str(saved_model_path.resolve()))
            self.model_var.set(str(saved_model_path.resolve()))
            return

        self.model_var.set(
            str(choose_preferred_model(local_models))
            if local_models
            else DEFAULT_MODEL_NAME
        )

    def _build_ui(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(2, weight=1)

        settings = ttk.LabelFrame(self.root, text="转写设置", padding=10)
        settings.grid(row=0, column=0, padx=12, pady=(12, 6), sticky="ew")
        settings.columnconfigure(1, weight=1)

        self._add_model_row(settings, 0)
        self._add_path_row(
            settings,
            1,
            "媒体路径或网页 URL",
            self.input_var,
            "选择文件",
            self._choose_file,
            extra_button=("选择文件夹", self._choose_folder),
        )
        self._add_path_row(
            settings,
            2,
            "文本输出目录（空=源目录）",
            self.output_dir_var,
            "选择目录",
            self._choose_output_dir,
        )
        self._add_path_row(
            settings,
            3,
            "处理日志（可选）",
            self.log_file_var,
            "选择日志文件",
            self._choose_log_file,
        )
        self._add_path_row(
            settings,
            4,
            "FFmpeg（可选）",
            self.ffmpeg_var,
            "选择 ffmpeg.exe",
            self._choose_ffmpeg,
        )

        ttk.Label(settings, text="环境检查").grid(
            row=5, column=0, padx=(0, 8), pady=5, sticky="w"
        )
        ttk.Label(settings, textvariable=self.environment_var).grid(
            row=5, column=1, columnspan=3, padx=0, pady=5, sticky="w"
        )

        ttk.Label(settings, text="语言").grid(row=6, column=0, padx=(0, 8), pady=5, sticky="w")
        ttk.Entry(settings, textvariable=self.language_var, width=12).grid(
            row=6, column=1, padx=(0, 8), pady=5, sticky="w"
        )
        ttk.Label(settings, text="例如 zh；留空自动识别").grid(
            row=6, column=2, padx=4, pady=5, sticky="w"
        )

        self._add_combo_row(
            settings,
            7,
            "处理类型",
            self.media_type_var,
            [("all", "视频和音频"), ("video", "只处理视频"), ("audio", "只处理音频")],
        )
        self._add_combo_row(
            settings,
            8,
            "输出格式",
            self.format_var,
            [("txt", "TXT 纯文字"), ("srt", "SRT 字幕"), ("json", "JSON 数据"), ("all", "全部格式")],
        )
        self._add_combo_row(
            settings,
            9,
            "运行设备",
            self.device_var,
            [("auto", "自动"), ("cpu", "CPU"), ("cuda", "NVIDIA CUDA")],
        )
        self._add_combo_row(
            settings,
            10,
            "计算精度",
            self.compute_type_var,
            [("auto", "自动"), ("int8", "int8（CPU 推荐）"), ("float16", "float16（GPU 推荐）")],
        )

        ttk.Label(settings, text="专有名词提示").grid(
            row=11, column=0, padx=(0, 8), pady=5, sticky="w"
        )
        ttk.Entry(settings, textvariable=self.initial_prompt_var).grid(
            row=11, column=1, columnspan=2, padx=0, pady=5, sticky="ew"
        )
        ttk.Label(settings, text="可填写人名、书名、课程名").grid(
            row=11, column=3, padx=(8, 0), pady=5, sticky="w"
        )

        checks = ttk.Frame(settings)
        checks.grid(row=12, column=1, columnspan=3, pady=(6, 0), sticky="w")
        ttk.Checkbutton(
            checks,
            text="跳过已有完整输出",
            variable=self.skip_existing_var,
        ).pack(side="left", padx=(0, 18))
        ttk.Checkbutton(
            checks,
            text="JSON 保存逐词时间戳",
            variable=self.word_timestamps_var,
        ).pack(side="left")
        ttk.Checkbutton(
            checks,
            text="说话人分离（后续版本）",
            variable=self.diarization_var,
            state="disabled",
        ).pack(side="left", padx=(18, 0))

        web_checks = ttk.Frame(settings)
        web_checks.grid(row=13, column=1, columnspan=3, pady=(4, 0), sticky="w")
        ttk.Checkbutton(
            web_checks,
            text="我确认有权处理此公开网页内容",
            variable=self.web_permission_var,
        ).pack(side="left")
        ttk.Label(
            web_checks,
            text="不处理登录、付费墙、验证码或 DRM 内容",
        ).pack(side="left", padx=(10, 0))

        actions = ttk.Frame(self.root, padding=(12, 6))
        actions.grid(row=1, column=0, sticky="ew")
        self.start_button = ttk.Button(actions, text="开始转写", command=self._start)
        self.start_button.pack(side="left")
        self.cancel_button = ttk.Button(
            actions, text="取消任务", command=self._cancel, state="disabled"
        )
        self.cancel_button.pack(side="left", padx=8)
        self.open_button = ttk.Button(
            actions, text="打开输出位置", command=self._open_output, state="disabled"
        )
        self.open_button.pack(side="left")
        ttk.Label(actions, textvariable=self.status_var).pack(
            side="left", padx=18, fill="x", expand=True
        )

        output_frame = ttk.LabelFrame(self.root, text="运行日志", padding=8)
        output_frame.grid(row=2, column=0, padx=12, pady=(0, 12), sticky="nsew")
        output_frame.columnconfigure(0, weight=1)
        output_frame.rowconfigure(1, weight=1)
        self.progress = ttk.Progressbar(output_frame, mode="determinate")
        self.progress.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        scrollbar = ttk.Scrollbar(output_frame, orient="vertical")
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.log_text = tk.Text(
            output_frame,
            height=16,
            wrap="word",
            state="disabled",
            yscrollcommand=scrollbar.set,
        )
        self.log_text.grid(row=1, column=0, sticky="nsew")
        scrollbar.configure(command=self.log_text.yview)

    def _add_path_row(
        self,
        parent: ttk.LabelFrame,
        row: int,
        label: str,
        variable: tk.StringVar,
        button_text: str,
        command: Any,
        extra_button: tuple[str, Any] | None = None,
    ) -> None:
        ttk.Label(parent, text=label).grid(
            row=row, column=0, padx=(0, 8), pady=5, sticky="w"
        )
        ttk.Entry(parent, textvariable=variable).grid(
            row=row, column=1, padx=0, pady=5, sticky="ew"
        )
        button_frame = ttk.Frame(parent)
        button_frame.grid(row=row, column=2, columnspan=2, padx=(8, 0), pady=5, sticky="w")
        ttk.Button(button_frame, text=button_text, command=command).pack(side="left")
        if extra_button:
            ttk.Button(
                button_frame, text=extra_button[0], command=extra_button[1]
            ).pack(side="left", padx=(6, 0))

    def _add_model_row(self, parent: ttk.LabelFrame, row: int) -> None:
        ttk.Label(parent, text="模型目录或名称").grid(
            row=row, column=0, padx=(0, 8), pady=5, sticky="w"
        )
        self.model_combo = ttk.Combobox(
            parent,
            textvariable=self.model_var,
            values=self.model_choices,
            state="readonly",
            width=42,
        )
        self.model_combo.grid(row=row, column=1, padx=0, pady=5, sticky="ew")
        self.model_combo.bind(
            "<<ComboboxSelected>>", lambda _event: self._check_environment()
        )
        button_frame = ttk.Frame(parent)
        button_frame.grid(row=row, column=2, columnspan=2, padx=(8, 0), pady=5, sticky="w")
        ttk.Button(
            button_frame,
            text="选择目录并扫描",
            command=self._choose_model,
        ).pack(side="left")
        ttk.Button(
            button_frame,
            text="扫描项目模型",
            command=lambda: self._scan_model_root(PROJECT_DIR / "models"),
        ).pack(side="left", padx=(6, 0))
        ttk.Button(
            button_frame,
            text="打开模型缓存",
            command=self._open_model_cache,
        ).pack(side="left", padx=(6, 0))

    def _add_combo_row(
        self,
        parent: ttk.LabelFrame,
        row: int,
        label: str,
        variable: tk.StringVar,
        values: list[tuple[str, str]],
    ) -> None:
        ttk.Label(parent, text=label).grid(
            row=row, column=0, padx=(0, 8), pady=5, sticky="w"
        )
        display_values = [label_text for _, label_text in values]
        combo = ttk.Combobox(
            parent,
            values=display_values,
            state="readonly",
            width=24,
        )
        combo.grid(row=row, column=1, columnspan=3, padx=0, pady=5, sticky="w")
        selected_index = next(
            (index for index, (value, _) in enumerate(values) if value == variable.get()),
            0,
        )
        combo.current(selected_index)

        def update_value(_event: tk.Event[tk.Misc]) -> None:
            variable.set(values[combo.current()][0])

        combo.bind("<<ComboboxSelected>>", update_value)

    @staticmethod
    def _media_filetypes(media_type: str) -> list[tuple[str, str]]:
        video = "*.avi *.mkv *.mov *.mp4 *.mpeg *.mpg *.webm"
        audio = "*.aac *.flac *.m4a *.mp3 *.oga *.ogg *.opus *.wav *.wma"
        if media_type == "video":
            pattern = video
        elif media_type == "audio":
            pattern = audio
        else:
            pattern = f"{video} {audio}"
        return [("支持的媒体文件", pattern), ("所有文件", "*.*")]

    def _choose_file(self) -> None:
        path = filedialog.askopenfilename(
            title="选择视频或音频",
            filetypes=self._media_filetypes(self.media_type_var.get()),
        )
        if path:
            self.input_var.set(path)

    def _choose_folder(self) -> None:
        path = filedialog.askdirectory(title="选择媒体文件夹")
        if path:
            self.input_var.set(path)

    def _choose_model(self) -> None:
        path = filedialog.askdirectory(title="选择 faster-whisper 模型目录")
        if path:
            self._scan_model_root(Path(path))

    def _scan_model_root(self, root: Path) -> None:
        models = discover_local_models(root)
        if not models:
            messagebox.showwarning(
                "未找到可用模型",
                "所选目录中没有找到同时包含 config.json 和 model.bin 的模型目录。",
            )
            return

        self.model_choices = [str(path) for path in models] + list(BUILTIN_MODEL_NAMES)
        if self.model_combo is not None:
            self.model_combo.configure(values=self.model_choices)
        selected_model = choose_preferred_model(models)
        self.model_var.set(str(selected_model))
        self._check_environment()
        self._append_log(
            f"模型扫描完成：找到 {len(models)} 个本地模型，已自动选择：{selected_model}"
        )

    def _open_model_cache(self) -> None:
        cache_dir = default_model_cache_dir()
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("无法打开模型缓存", str(exc))
            return
        if hasattr(os, "startfile"):
            os.startfile(str(cache_dir))

    def _choose_output_dir(self) -> None:
        path = filedialog.askdirectory(title="选择文字输出目录")
        if path:
            self.output_dir_var.set(path)

    def _choose_log_file(self) -> None:
        path = filedialog.asksaveasfilename(
            title="选择处理日志文件",
            defaultextension=".jsonl",
            filetypes=[("JSONL 日志", "*.jsonl"), ("所有文件", "*.*")],
        )
        if path:
            self.log_file_var.set(path)

    def _choose_ffmpeg(self) -> None:
        path = filedialog.askopenfilename(
            title="选择 ffmpeg.exe",
            filetypes=[("FFmpeg", "ffmpeg.exe"), ("所有文件", "*.*")],
        )
        if path:
            self.ffmpeg_var.set(path)
            self._check_environment()

    def _find_ffmpeg(self) -> str | None:
        selected = clean_path_text(self.ffmpeg_var.get())
        if selected:
            selected_path = Path(selected).expanduser()
            if selected_path.is_file():
                return str(selected_path.resolve())

        detected = shutil.which("ffmpeg")
        if detected:
            return str(Path(detected).resolve())
        return None

    def _check_environment(self) -> None:
        ffmpeg = self._find_ffmpeg()
        selected_ffmpeg = Path(clean_path_text(self.ffmpeg_var.get())).expanduser()
        if ffmpeg and not selected_ffmpeg.is_file():
            self.ffmpeg_var.set(ffmpeg)

        model = clean_path_text(self.model_var.get())
        model_path = Path(model).expanduser()
        if is_usable_model_dir(model_path):
            model_status = f"本地模型可用：{model_path.name}"
        elif is_builtin_model_name(model):
            local_model = find_local_model(model, model_search_roots(PROJECT_DIR))
            if local_model:
                model_status = f"默认模型已下载：{local_model}"
            else:
                model_status = (
                    f"首次使用将下载默认模型 {model} 到：{default_model_cache_dir()}"
                )
        else:
            model_status = "模型目录不可用，请选择模型目录并扫描"

        ffmpeg_status = f"FFmpeg 已找到：{Path(ffmpeg).name}" if ffmpeg else "未找到 FFmpeg"
        web_status = "网页下载组件已找到" if yt_dlp_available() else "网页下载组件未安装（需要 yt-dlp）"
        self.environment_var.set(
            f"{ffmpeg_status}；{model_status}；{web_status}；说话人分离功能将在后续版本加入"
        )

    def _validate(self) -> dict[str, Any] | None:
        if not getattr(sys, "frozen", False) and not CLI_SCRIPT.is_file():
            messagebox.showerror("项目文件缺失", f"找不到：\n{CLI_SCRIPT}")
            return None

        input_text = clean_path_text(self.input_var.get())
        if not input_text:
            messagebox.showwarning("缺少输入", "请选择视频、音频文件、文件夹或输入网页 URL。")
            return None
        media_type = self.media_type_var.get()
        input_is_web = is_web_url(input_text)
        if input_is_web:
            if not self.web_permission_var.get():
                messagebox.showwarning(
                    "需要确认权限",
                    "处理网页内容前，请确认您有权使用该公开网页视频。",
                )
                return None
            if not yt_dlp_available():
                messagebox.showerror(
                    "缺少网页下载组件",
                    "网页 URL 功能需要 yt-dlp。请在项目环境中运行：\n"
                    "python -m pip install -r requirements.txt",
                )
                return None
            input_path: Path | str = input_text
        else:
            input_path = Path(input_text).expanduser().resolve()
            if not input_path.exists():
                messagebox.showerror("输入不存在", f"找不到：\n{input_path}")
                return None
            if not collect_media_files(input_path, media_type):
                messagebox.showerror("没有可处理的媒体", "当前路径中没有符合所选类型的媒体文件。")
                return None

        model = clean_path_text(self.model_var.get())
        if not model:
            messagebox.showwarning("缺少模型", "请输入模型名称或选择本地模型目录。")
            return None
        model_path = Path(model).expanduser()
        if model_path.exists() and not model_path.is_dir():
            messagebox.showerror("模型路径无效", "模型必须是目录或模型名称，例如 small。")
            return None
        if model_path.exists() and not is_usable_model_dir(model_path):
            messagebox.showerror(
                "模型不完整",
                "模型目录中至少需要 config.json 和 model.bin。请重新选择模型目录。",
            )
            return None
        if not model_path.exists() and not is_builtin_model_name(model):
            messagebox.showerror(
                "模型不可用",
                "请输入 tiny、base、small、medium、large-v3，或选择一个本地模型目录。",
            )
            return None

        if is_builtin_model_name(model) and not find_local_model(
            model, model_search_roots(PROJECT_DIR)
        ):
            should_download = messagebox.askyesno(
                "首次下载模型",
                (
                    f"本机尚未找到 {model} 模型。\n\n"
                    "第一次使用需要从 Hugging Face 下载模型文件，"
                    "下载完成后可以反复离线使用。\n\n"
                    f"下载位置：\n{default_model_cache_dir()}\n\n"
                    "现在开始下载吗？"
                ),
            )
            if not should_download:
                return None

        ffmpeg = self._find_ffmpeg()
        if not ffmpeg:
            messagebox.showerror(
                "未找到 FFmpeg",
                "请安装 FFmpeg，加入 PATH，或点击“选择 ffmpeg.exe”。",
            )
            return None

        output_dir = clean_path_text(self.output_dir_var.get())
        if input_is_web and not output_dir:
            messagebox.showwarning(
                "需要输出目录",
                "网页视频会下载到临时目录，请先指定文本输出目录。",
            )
            return None
        if output_dir and Path(output_dir).expanduser().exists() and not Path(output_dir).expanduser().is_dir():
            messagebox.showerror("输出目录无效", "输出路径必须是文件夹。")
            return None

        log_file = clean_path_text(self.log_file_var.get())
        return {
            "input_path": input_path,
            "model": model,
            "language": self.language_var.get().strip(),
            "media_type": media_type,
            "format": self.format_var.get(),
            "device": self.device_var.get(),
            "compute_type": self.compute_type_var.get(),
            "output_dir": output_dir,
            "initial_prompt": self.initial_prompt_var.get().strip(),
            "log_file": log_file,
            "ffmpeg": ffmpeg,
            "skip_existing": self.skip_existing_var.get(),
            "word_timestamps": self.word_timestamps_var.get(),
        }

    def _start(self) -> None:
        if self.process and self.process.poll() is None:
            return
        options = self._validate()
        if options is None:
            return

        self._save_settings()

        command = build_command(options)
        try:
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            child_environment = os.environ.copy()
            child_environment["PYTHONUTF8"] = "1"
            child_environment["PYTHONIOENCODING"] = "utf-8"
            self.process = subprocess.Popen(
                command,
                cwd=str(PROJECT_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
                env=child_environment,
            )
        except OSError as exc:
            self.process = None
            messagebox.showerror("无法启动任务", str(exc))
            return

        self._clear_log()
        self._append_log("命令已启动：" + " ".join(command))
        self.status_var.set("正在处理……")
        self.progress.configure(value=0, maximum=1)
        self.run_started_at = time.monotonic()
        self.completed_count = 0
        self.start_button.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        self.open_button.configure(state="disabled")

        self.reader_thread = threading.Thread(
            target=self._read_process_output,
            args=(self.process,),
            daemon=True,
        )
        self.reader_thread.start()

    def _read_process_output(self, process: subprocess.Popen[str]) -> None:
        try:
            if process.stdout is not None:
                for line in process.stdout:
                    self.events.put(("line", line.rstrip()))
            self.events.put(("exit", process.wait()))
        except Exception as exc:  # pragma: no cover - 仅处理后台进程异常
            self.events.put(("error", str(exc)))

    def _poll_events(self) -> None:
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "line":
                    self._handle_output_line(value)
                elif kind == "exit":
                    self._finish(int(value))
                elif kind == "error":
                    self._append_log(f"后台进程错误：{value}")
                    self._finish(1)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_events)

    def _handle_output_line(self, line: str) -> None:
        if not line:
            return
        self._append_log(line)

        total_match = TOTAL_PATTERN.search(line)
        if total_match:
            total = int(total_match.group(1))
            self.progress.configure(maximum=total, value=0)
            self.status_var.set(f"已找到 {total} 个媒体文件")
            return

        match = PROGRESS_PATTERN.search(line)
        if match:
            current, total = int(match.group(1)), int(match.group(2))
            skipped = "跳过已有输出" in line
            self.completed_count = max(
                self.completed_count,
                current if skipped else max(current - 1, 0),
            )
            self.progress.configure(
                maximum=total,
                value=self.completed_count if not skipped else current,
            )

            status = f"正在处理第 {current}/{total} 个文件"
            if self.run_started_at is not None and self.completed_count > 0:
                elapsed = time.monotonic() - self.run_started_at
                remaining = elapsed / self.completed_count * (
                    total - self.completed_count
                )
                if remaining > 0:
                    status += f"，预计剩余 {self._format_duration(remaining)}"
            self.status_var.set(status)
        elif "批量处理完成" in line:
            self.progress.configure(value=self.progress["maximum"])
            self.status_var.set(line)
        elif line.startswith("错误：") or line.startswith("处理失败："):
            self.status_var.set("处理中出现错误")

    @staticmethod
    def _format_duration(seconds: float) -> str:
        seconds = max(0, int(seconds))
        minutes, seconds = divmod(seconds, 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"{hours} 小时 {minutes} 分钟"
        if minutes:
            return f"{minutes} 分钟 {seconds} 秒"
        return f"{seconds} 秒"

    def _finish(self, code: int) -> None:
        self.process = None
        self.start_button.configure(state="normal")
        self.cancel_button.configure(state="disabled")
        self.open_button.configure(state="normal")
        elapsed_text = ""
        if self.run_started_at is not None:
            elapsed_text = f"，用时 {self._format_duration(time.monotonic() - self.run_started_at)}"
        if code == 0:
            self.status_var.set(f"处理完成{elapsed_text}")
            self.progress.configure(value=self.progress["maximum"])
        elif code == 130:
            self.status_var.set("已取消")
        else:
            self.status_var.set(f"处理结束，返回码：{code}{elapsed_text}")
        self.run_started_at = None

    def _cancel(self) -> None:
        process = self.process
        if process is None or process.poll() is not None:
            return
        self.status_var.set("正在取消任务……")
        self.cancel_button.configure(state="disabled")
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            process.terminate()

    def _open_output(self) -> None:
        output_text = clean_path_text(self.output_dir_var.get())
        input_text = clean_path_text(self.input_var.get())
        target = Path(output_text or input_text).expanduser()
        if target.is_file():
            target = target.parent
        if not target.exists():
            messagebox.showinfo("输出位置", "输出目录尚未创建，或输入路径不存在。")
            return
        if hasattr(os, "startfile"):
            os.startfile(str(target))

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _append_log(self, message: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", message + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _on_close(self) -> None:
        if self.process and self.process.poll() is None:
            if not messagebox.askyesno("确认退出", "转写任务仍在运行，确定要取消并退出吗？"):
                return
            self._cancel()
        self._save_settings()
        self.root.destroy()


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "--cli-worker":
        for stream_name in ("stdout", "stderr"):
            stream = getattr(sys, stream_name, None)
            if stream is not None and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")

        from media_transcriber import main as cli_main

        try:
            raise SystemExit(cli_main(sys.argv[2:]))
        except KeyboardInterrupt:
            print("\n已取消。", file=sys.stderr)
            raise SystemExit(130)
        except Exception as exc:
            print(f"错误：{exc}", file=sys.stderr)
            raise SystemExit(1)

    root = tk.Tk()
    TranscriberApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
