#!/usr/bin/env python3
"""将视频或音频中的语音转成文字。

程序在本地运行：先使用 FFmpeg 抽取音频，再使用 faster-whisper 识别。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from model_manager import (
    DEFAULT_MODEL_NAME,
    default_model_cache_dir,
    discover_models_in_roots,
    is_builtin_model_name,
    looks_like_download_error,
    model_search_roots,
    resolve_model_reference,
)
from web_media import DownloadedMedia, download_public_media, is_web_url

VERSION = "0.5.0"


VIDEO_EXTENSIONS = {
    ".avi",
    ".mkv",
    ".mov",
    ".mp4",
    ".mpeg",
    ".mpg",
    ".webm",
}

AUDIO_EXTENSIONS = {
    ".aac",
    ".flac",
    ".m4a",
    ".mp3",
    ".oga",
    ".ogg",
    ".opus",
    ".wav",
    ".wma",
}

SUPPORTED_MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS


def collect_media_files(path: Path, media_type: str = "all") -> list[Path]:
    """返回单个媒体文件，或目录下递归找到的所有常见媒体文件。"""

    allowed_extensions = {
        "video": VIDEO_EXTENSIONS,
        "audio": AUDIO_EXTENSIONS,
        "all": SUPPORTED_MEDIA_EXTENSIONS,
    }.get(media_type, SUPPORTED_MEDIA_EXTENSIONS)

    if path.is_file():
        return [path] if path.suffix.lower() in allowed_extensions else []
    if not path.is_dir():
        return []

    return sorted(
        (
            candidate
            for candidate in path.rglob("*")
            if candidate.is_file()
            and candidate.suffix.lower() in allowed_extensions
        ),
        key=lambda candidate: str(candidate).lower(),
    )


def build_output_paths(
    output_dir: Path, output_stem: str, format_name: str
) -> list[Path]:
    """根据输出格式返回预计生成的文件路径。"""

    formats = ("txt", "srt", "json") if format_name == "all" else (format_name,)
    return [output_dir / f"{output_stem}.{suffix}" for suffix in formats]


def outputs_exist(paths: Iterable[Path]) -> bool:
    """判断一组输出文件是否都已存在且非空。"""

    return all(path.is_file() and path.stat().st_size > 0 for path in paths)


def build_output_stems(
    input_files: list[Path], output_dirs: dict[Path, Path]
) -> dict[Path, str]:
    """为同一输出目录中的同名媒体生成稳定且不重复的输出文件名。"""

    groups: dict[tuple[Path, str], list[Path]] = {}
    for input_path in input_files:
        key = (output_dirs[input_path], input_path.stem.casefold())
        groups.setdefault(key, []).append(input_path)

    result: dict[Path, str] = {}
    for paths in groups.values():
        if len(paths) == 1:
            result[paths[0]] = paths[0].stem
            continue

        for input_path in paths:
            stable_key = str(input_path.expanduser().resolve()).casefold().encode(
                "utf-8", errors="replace"
            )
            suffix = hashlib.sha1(stable_key).hexdigest()[:8]
            result[input_path] = f"{input_path.stem}__{suffix}"
    return result


def append_log_record(
    log_path: Path | None,
    *,
    status: str,
    input_path: Path,
    outputs: Iterable[Path] = (),
    error: str | None = None,
    elapsed_seconds: float | None = None,
) -> None:
    """以 JSONL 格式追加一条批量处理记录。"""

    if log_path is None:
        return

    record: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "status": status,
        "input": str(input_path),
        "outputs": [str(path) for path in outputs],
    }
    if error:
        record["error"] = error
    if elapsed_seconds is not None:
        record["elapsed_seconds"] = round(elapsed_seconds, 3)

    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        print(f"警告：无法写入处理日志 {log_path}：{exc}", file=sys.stderr)


def format_timestamp(seconds: float, *, srt: bool = False) -> str:
    """把秒数格式化为普通时间或 SRT 时间。"""

    total_milliseconds = max(0, int(round(float(seconds) * 1000)))
    hours, remainder = divmod(total_milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole_seconds, milliseconds = divmod(remainder, 1000)
    separator = "," if srt else "."
    return f"{hours:02d}:{minutes:02d}:{whole_seconds:02d}{separator}{milliseconds:03d}"


def resolve_ffmpeg(explicit_path: str | None) -> str:
    """查找 FFmpeg 可执行文件。"""

    ffmpeg = explicit_path or shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError(
            "未找到 FFmpeg。请安装 FFmpeg，并将 ffmpeg 加入 PATH，"
            "或使用 --ffmpeg 指定可执行文件路径。"
        )
    return ffmpeg


def extract_audio(input_path: Path, output_path: Path, ffmpeg: str) -> None:
    """使用 FFmpeg 把媒体转换为 Whisper 友好的 WAV。"""

    command = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(input_path),
        "-map",
        "0:a:0",
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        str(output_path),
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        detail = (result.stderr or "").strip()
        raise RuntimeError(f"FFmpeg 无法读取媒体文件。{detail}")


def resolve_device(requested: str) -> str:
    if requested != "auto":
        return requested

    try:
        import ctranslate2

        return "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
    except Exception:
        return "cpu"


def resolve_compute_type(device: str, requested: str) -> str:
    if requested != "auto":
        return requested
    return "float16" if device == "cuda" else "int8"


def create_model(model_name: str, device: str, compute_type: str, model_dir: str | None):
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise RuntimeError(
            "未安装 faster-whisper。请先运行：python -m pip install -r requirements.txt"
        ) from exc

    kwargs: dict[str, Any] = {
        "device": device,
        "compute_type": compute_type,
    }

    is_downloadable_name = is_builtin_model_name(model_name)
    download_root = (
        Path(model_dir).expanduser()
        if model_dir
        else default_model_cache_dir()
    )
    if is_downloadable_name:
        download_root.mkdir(parents=True, exist_ok=True)
        kwargs["download_root"] = str(download_root)
        print(
            f"模型缓存目录：{download_root}",
            file=sys.stderr,
        )
        print(
            f"如果本地没有 {model_name}，首次使用会从 Hugging Face 下载模型文件。",
            file=sys.stderr,
        )

    try:
        return WhisperModel(model_name, **kwargs)
    except Exception as exc:
        if device == "cuda":
            raise RuntimeError(
                "CUDA 模型加载失败。可以改用 --device cpu，或检查显卡驱动与 CTranslate2 CUDA 环境。"
            ) from exc
        if is_downloadable_name and looks_like_download_error(exc):
            raise RuntimeError(
                f"默认模型 {model_name} 尚未下载或下载失败。\n"
                f"模型缓存目录：{download_root}\n"
                "请检查网络后重试；也可以手动下载模型并放入程序旁边的 "
                "models\\faster-whisper-"
                f"{model_name} 文件夹，再重新运行。\n"
                f"原始信息：{exc}"
            ) from exc
        raise RuntimeError(f"Whisper 模型加载失败：{exc}") from exc


def segment_to_dict(segment: Any, index: int) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": index,
        "start": round(float(segment.start), 3),
        "end": round(float(segment.end), 3),
        "text": segment.text.strip(),
    }

    for name in ("avg_logprob", "compression_ratio", "no_speech_prob"):
        value = getattr(segment, name, None)
        if value is not None:
            result[name] = round(float(value), 5)

    words = getattr(segment, "words", None)
    if words:
        result["words"] = [
            {
                "start": round(float(word.start), 3),
                "end": round(float(word.end), 3),
                "word": word.word,
                "probability": round(float(word.probability), 5),
            }
            for word in words
        ]
    return result


def transcribe_audio(
    model: Any,
    audio_path: Path,
    *,
    language: str | None,
    task: str,
    beam_size: int,
    vad_filter: bool,
    word_timestamps: bool,
    condition_on_previous_text: bool,
    initial_prompt: str | None,
) -> tuple[list[dict[str, Any]], Any]:
    options: dict[str, Any] = {
        "language": language,
        "task": task,
        "beam_size": beam_size,
        "vad_filter": vad_filter,
        "word_timestamps": word_timestamps,
        "condition_on_previous_text": condition_on_previous_text,
    }
    if initial_prompt:
        options["initial_prompt"] = initial_prompt

    segments, info = model.transcribe(str(audio_path), **options)

    collected: list[dict[str, Any]] = []
    for index, segment in enumerate(segments, start=1):
        item = segment_to_dict(segment, index)
        if item["text"]:
            collected.append(item)
    return collected, info


def write_txt(path: Path, segments: Iterable[dict[str, Any]]) -> None:
    text = "\n".join(segment["text"] for segment in segments if segment["text"])
    path.write_text(text + ("\n" if text else ""), encoding="utf-8")


def write_srt(path: Path, segments: Iterable[dict[str, Any]]) -> None:
    blocks = []
    for index, segment in enumerate(segments, start=1):
        blocks.append(
            "\n".join(
                [
                    str(index),
                    f"{format_timestamp(segment['start'], srt=True)} --> "
                    f"{format_timestamp(segment['end'], srt=True)}",
                    segment["text"],
                ]
            )
        )
    path.write_text("\n\n".join(blocks) + ("\n" if blocks else ""), encoding="utf-8")


def write_json(
    path: Path,
    input_path: Path,
    segments: list[dict[str, Any]],
    info: Any,
    options: dict[str, Any],
) -> None:
    payload = {
        "input": str(input_path),
        "language": getattr(info, "language", None),
        "language_probability": getattr(info, "language_probability", None),
        "duration_seconds": getattr(info, "duration", None),
        "options": options,
        "segments": segments,
    }
    if options.get("source_url"):
        payload["source"] = {
            "url": options["source_url"],
            "title": options.get("source_title"),
            "id": options.get("source_id"),
        }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=float) + "\n",
        encoding="utf-8",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="将视频或音频中的语音转成 TXT、SRT 和 JSON。默认在本地运行。"
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {VERSION}",
    )
    parser.add_argument(
        "input",
        type=str,
        nargs="?",
        help="输入的视频/音频文件路径或公开网页 URL；不填写时进入交互模式",
    )
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="交互式选择设置并输入媒体文件路径",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="输出目录，默认是输入文件旁的 transcripts 目录；网页 URL 默认使用当前目录 transcripts",
    )
    parser.add_argument(
        "--output-to-source",
        action="store_true",
        help="将文字稿写到每个媒体文件所在的源目录",
    )
    parser.add_argument(
        "--allow-web",
        action="store_true",
        help="允许从公开网页 URL 下载媒体；不会处理登录、付费墙、验证码或 DRM",
    )
    parser.add_argument(
        "--format",
        choices=("txt", "srt", "json", "all"),
        default="all",
        help="输出格式，默认 all",
    )
    parser.add_argument(
        "--skip-existing",
        action="store_true",
        help="如果所选格式的输出文件都已存在，则跳过该媒体文件",
    )
    parser.add_argument(
        "--media-type",
        choices=("video", "audio", "all"),
        default="all",
        help="处理视频、音频，或两者全部；默认 all",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL_NAME,
        help=(
            "Whisper 模型名或本地模型目录；默认 small，首次使用时会提示并下载，"
            "例如 tiny/base/small/medium/large-v3"
        ),
    )
    parser.add_argument(
        "--language",
        default=None,
        help="语言代码，例如 zh、en；不填写时自动检测",
    )
    parser.add_argument(
        "--initial-prompt",
        default=None,
        help="可选的专有名词或上下文提示，用于提高人名、书名等识别率",
    )
    parser.add_argument(
        "--task",
        choices=("transcribe", "translate"),
        default="transcribe",
        help="transcribe 保持原语言，translate 翻译为英文",
    )
    parser.add_argument("--device", choices=("auto", "cpu", "cuda"), default="auto")
    parser.add_argument(
        "--compute-type",
        choices=("auto", "int8", "float16", "int8_float16", "float32"),
        default="auto",
        help="推理精度，默认按设备自动选择",
    )
    parser.add_argument(
        "--model-dir",
        default=None,
        help="内置模型下载缓存目录；默认使用用户数据目录下的 MediaTranscriber\\models",
    )
    parser.add_argument("--ffmpeg", default=None, help="ffmpeg 可执行文件路径")
    parser.add_argument("--beam-size", type=int, default=5, help="搜索宽度，默认 5")
    parser.add_argument(
        "--vad-filter",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="过滤无语音片段，默认开启；可用 --no-vad-filter 关闭",
    )
    parser.add_argument(
        "--word-timestamps",
        action="store_true",
        help="在 JSON 中额外保存逐词时间戳",
    )
    parser.add_argument(
        "--condition-on-previous-text",
        action="store_true",
        help="让相邻片段参考前文，长音频可能更连贯，但幻觉风险略高",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        default=None,
        help="将批量处理结果追加写入 JSONL 日志文件",
    )
    parser.add_argument("--quiet", action="store_true", help="不显示逐段转写进度")
    return parser


def ask_choice(
    prompt: str,
    options: list[tuple[str, str]],
    default_index: int = 0,
) -> str:
    """在交互模式中让用户从有限选项中选择。"""

    print(f"\n{prompt}")
    for index, (_, label) in enumerate(options, start=1):
        print(f"  {index}. {label}")

    while True:
        answer = input(f"请输入编号 [默认 {default_index + 1}]：").strip()
        if not answer:
            return options[default_index][0]
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return options[int(answer) - 1][0]
        print("输入无效，请输入列表中的编号。")


def interactive_setup(args: argparse.Namespace) -> argparse.Namespace:
    """收集交互模式设置，并默认把文字稿写到视频所在目录。"""

    print("\n=== 媒体转文字交互模式 ===")
    print("直接按回车可使用方括号中的默认值。")

    project_dir = Path(__file__).resolve().parent
    local_models = discover_models_in_roots(model_search_roots(project_dir))
    if local_models:
        preferred_local_model = next(
            (
                model
                for model in local_models
                if model.name.casefold() in {"small", "faster-whisper-small"}
            ),
            local_models[0],
        )
        model_options = [
            (str(preferred_local_model), "本地模型（推荐，不需要联网）"),
            (DEFAULT_MODEL_NAME, "small（本地没有时首次使用会下载）"),
            ("base", "base（更快，准确率略低）"),
            ("medium", "medium（更慢，准确率更高）"),
        ]
    else:
        model_options = [
            (DEFAULT_MODEL_NAME, "small（推荐，首次使用会下载）"),
            ("base", "base（更快，准确率略低）"),
            ("medium", "medium（更慢，准确率更高）"),
            ("tiny", "tiny（最快，准确率最低）"),
        ]

    args.model = ask_choice("选择模型：", model_options)
    language = input("\n语言代码 [zh]（输入 auto 可自动识别）：").strip().lower()
    args.language = None if language == "auto" else (language or "zh")
    initial_prompt = input(
        "专有名词提示词（可选，例如人名、书名，用逗号分隔）："
    ).strip()
    args.initial_prompt = initial_prompt or None
    args.format = ask_choice(
        "选择输出格式：",
        [
            ("txt", "TXT 纯文字（推荐）"),
            ("all", "TXT + SRT + JSON"),
            ("srt", "SRT 字幕"),
            ("json", "JSON 详细数据"),
        ],
    )
    args.media_type = ask_choice(
        "选择处理目标类型：",
        [
            ("all", "视频和音频（推荐）"),
            ("video", "只处理视频"),
            ("audio", "只处理音频"),
        ],
    )
    raw_output_dir = input(
        "\n请输入统一文本输出目录（直接回车=每个文件所在目录）："
    ).strip().strip('"').strip("'")
    args.output_dir = (
        Path(raw_output_dir).expanduser().resolve() if raw_output_dir else None
    )
    args.output_to_source = not raw_output_dir
    args.skip_existing = (
        ask_choice(
            "已有输出文件如何处理：",
            [
                ("skip", "跳过已有完整输出（推荐）"),
                ("overwrite", "重新转写并覆盖"),
            ],
        )
        == "skip"
    )
    if args.log_file is None:
        raw_log_file = input(
            "\n批量处理日志文件（直接回车=不记录）："
        ).strip().strip('"').strip("'")
        args.log_file = (
            Path(raw_log_file).expanduser().resolve() if raw_log_file else None
        )

    while True:
        raw_input = input(
            "\n请输入视频/音频文件、文件夹或公开网页 URL："
        ).strip().strip('"').strip("'")
        if not raw_input:
            print("路径不能为空。")
            continue
        if is_web_url(raw_input):
            if not args.allow_web:
                confirmation = input(
                    "确认您有权处理此公开网页内容吗？请输入 yes 继续："
                ).strip().lower()
                if confirmation != "yes":
                    print("未确认权限，已取消网页来源输入。")
                    continue
                args.allow_web = True
            if args.output_to_source:
                print("网页来源需要指定一个本地输出目录，不能写回临时下载目录。")
                while True:
                    raw_output_dir = input("请输入本地文本输出目录：").strip().strip('"').strip("'")
                    if raw_output_dir:
                        args.output_dir = Path(raw_output_dir).expanduser().resolve()
                        args.output_to_source = False
                        break
            args.input = raw_input
            args.input_files = []
            break
        input_path = Path(raw_input).expanduser().resolve()
        input_files = collect_media_files(input_path, args.media_type)
        if not input_files:
            print(f"找不到媒体文件：{input_path}")
            continue
        args.input = input_path
        args.input_files = input_files
        break

    if args.output_to_source:
        print("\n输出目录：每个文件所在目录")
    else:
        print(f"\n统一输出目录：{args.output_dir}")
    if isinstance(args.input, Path) and args.input.is_dir():
        print(f"找到 {len(args.input_files)} 个媒体文件，将依次处理。")
    return args


def transcribe_one_file(
    input_path: Path,
    output_dir: Path,
    model: Any,
    ffmpeg: str,
    args: argparse.Namespace,
    device: str,
    compute_type: str,
    index: int,
    total: int,
    output_stem: str | None = None,
) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    if not args.quiet:
        print(f"\n[{index}/{total}] 输入：{input_path}", file=sys.stderr)

    with tempfile.TemporaryDirectory(prefix="media-transcriber-") as temp_dir:
        wav_path = Path(temp_dir) / "audio.wav"
        if not args.quiet:
            print("正在抽取音频……", file=sys.stderr)
        extract_audio(input_path, wav_path, ffmpeg)

        if not args.quiet:
            print("正在转写……", file=sys.stderr)
        segments, info = transcribe_audio(
            model,
            wav_path,
            language=args.language,
            task=args.task,
            beam_size=args.beam_size,
            vad_filter=args.vad_filter,
            word_timestamps=args.word_timestamps,
            condition_on_previous_text=args.condition_on_previous_text,
            initial_prompt=args.initial_prompt,
        )

    base_path = output_dir / (output_stem or input_path.stem)
    formats = ("txt", "srt", "json") if args.format == "all" else (args.format,)
    options = {
        "model": args.model,
        "device": device,
        "compute_type": compute_type,
        "language_requested": args.language,
        "task": args.task,
        "media_type": args.media_type,
        "initial_prompt": args.initial_prompt,
        "vad_filter": args.vad_filter,
        "word_timestamps": args.word_timestamps,
        "condition_on_previous_text": args.condition_on_previous_text,
    }
    source_url = getattr(args, "source_url", None)
    if source_url:
        options.update(
            {
                "source_url": source_url,
                "source_title": getattr(args, "source_title", None),
                "source_id": getattr(args, "source_id", None),
            }
        )

    written: list[Path] = []
    if "txt" in formats:
        path = base_path.with_suffix(".txt")
        write_txt(path, segments)
        written.append(path)
    if "srt" in formats:
        path = base_path.with_suffix(".srt")
        write_srt(path, segments)
        written.append(path)
    if "json" in formats:
        path = base_path.with_suffix(".json")
        write_json(path, input_path, segments, info, options)
        written.append(path)

    language = getattr(info, "language", "未知")
    if not args.quiet:
        print(f"识别语言：{language}", file=sys.stderr)
        print(f"共得到 {len(segments)} 个片段", file=sys.stderr)
        for path in written:
            print(f"已写入：{path}", file=sys.stderr)
    return written


def _run_transcription(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """处理已经准备好的本地媒体文件。"""

    input_path = args.input.expanduser().resolve()
    input_files = getattr(args, "input_files", None) or collect_media_files(
        input_path, args.media_type
    )
    if not input_files:
        parser.error(f"找不到可处理的媒体文件：{input_path}")
    if args.beam_size < 1:
        parser.error("--beam-size 必须大于等于 1")

    explicit_output_dir = (
        args.output_dir.expanduser().resolve() if args.output_dir else None
    )
    if explicit_output_dir:
        explicit_output_dir.mkdir(parents=True, exist_ok=True)
    elif not getattr(args, "output_to_source", False):
        explicit_output_dir = (
            input_path if input_path.is_dir() else input_path.parent / "transcripts"
        )
        explicit_output_dir.mkdir(parents=True, exist_ok=True)

    log_file = args.log_file.expanduser().resolve() if args.log_file else None
    output_dirs = {
        current_input: explicit_output_dir or current_input.parent
        for current_input in input_files
    }
    output_stems = build_output_stems(input_files, output_dirs)
    custom_output_stem = getattr(args, "output_stem", None)
    if custom_output_stem and len(input_files) == 1:
        output_stems[input_files[0]] = custom_output_stem
    work_items: list[tuple[int, Path]] = []
    skipped = 0
    for index, current_input in enumerate(input_files, start=1):
        output_dir = output_dirs[current_input]
        expected_outputs = build_output_paths(
            output_dir, output_stems[current_input], args.format
        )
        if args.skip_existing and outputs_exist(expected_outputs):
            skipped += 1
            if not args.quiet:
                print(
                    f"[{index}/{len(input_files)}] 跳过已有输出：{current_input}",
                    file=sys.stderr,
                )
            append_log_record(
                log_file,
                status="skipped",
                input_path=current_input,
                outputs=expected_outputs,
            )
            continue
        work_items.append((index, current_input))

    if not work_items:
        if not args.quiet:
            print(f"没有需要转写的文件，已跳过 {skipped} 个文件。", file=sys.stderr)
        return 0

    device = resolve_device(args.device)
    compute_type = resolve_compute_type(device, args.compute_type)
    ffmpeg = resolve_ffmpeg(args.ffmpeg)

    if not args.quiet:
        print(f"共找到 {len(input_files)} 个媒体文件", file=sys.stderr)
        print(f"设备：{device}，精度：{compute_type}，模型：{args.model}", file=sys.stderr)
        print("正在加载模型；本地没有时首次运行会下载模型文件……", file=sys.stderr)

    resolved_model = resolve_model_reference(args.model)
    if resolved_model != args.model and not args.quiet:
        print(f"发现本地模型，使用：{resolved_model}", file=sys.stderr)
    model = create_model(resolved_model, device, compute_type, args.model_dir)
    failures = 0
    for index, current_input in work_items:
        output_dir = output_dirs[current_input]
        started_at = time.monotonic()
        try:
            written = transcribe_one_file(
                current_input,
                output_dir,
                model,
                ffmpeg,
                args,
                device,
                compute_type,
                index,
                len(input_files),
                output_stem=output_stems[current_input],
            )
        except Exception as exc:
            failures += 1
            append_log_record(
                log_file,
                status="failed",
                input_path=current_input,
                error=str(exc),
                elapsed_seconds=time.monotonic() - started_at,
            )
            print(f"处理失败：{current_input}\n原因：{exc}", file=sys.stderr)
            if len(input_files) == 1:
                raise
        else:
            append_log_record(
                log_file,
                status="success",
                input_path=current_input,
                outputs=written,
                elapsed_seconds=time.monotonic() - started_at,
            )

    if failures:
        print(
            f"批量处理完成：成功 {len(work_items) - failures} 个，"
            f"跳过 {skipped} 个，失败 {failures} 个。",
            file=sys.stderr,
        )
        return 1
    if not args.quiet and len(input_files) > 1:
        print(
            f"批量处理完成：成功 {len(work_items)} 个，跳过 {skipped} 个。",
            file=sys.stderr,
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.interactive or args.input is None:
        args = interactive_setup(args)

    raw_input = str(args.input).strip().strip('"').strip("'")
    if is_web_url(raw_input):
        if not args.allow_web:
            parser.error(
                "检测到网页 URL。只有在确认拥有处理权限时，才可添加 --allow-web。"
            )
        if args.output_to_source:
            parser.error("网页来源不能使用 --output-to-source，请用 --output-dir 指定本地目录。")
        if args.output_dir is None:
            args.output_dir = Path.cwd() / "transcripts"

        # 下载文件只在本次任务中使用，任务结束后自动清理临时媒体。
        ffmpeg = resolve_ffmpeg(args.ffmpeg)
        with tempfile.TemporaryDirectory(prefix="media-transcriber-web-") as temp_dir:
            if not args.quiet:
                print("正在下载公开网页媒体……", file=sys.stderr)
            downloaded: DownloadedMedia = download_public_media(
                raw_input,
                Path(temp_dir),
                ffmpeg=ffmpeg,
            )
            args.input = downloaded.path
            args.input_files = [downloaded.path]
            args.source_url = downloaded.webpage_url
            args.source_title = downloaded.title
            args.source_id = downloaded.media_id
            args.output_stem = downloaded.path.stem
            return _run_transcription(args, parser)

    args.input = Path(raw_input).expanduser().resolve()
    return _run_transcription(args, parser)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\n已取消。", file=sys.stderr)
        raise SystemExit(130)
    except Exception as exc:
        print(f"错误：{exc}", file=sys.stderr)
        raise SystemExit(1)
