"""从公开网页 URL 获取媒体文件。

该模块只接受 http/https URL，并且不处理登录、Cookie、付费墙、验证码或 DRM。
下载能力通过 yt-dlp 提供，导入采用延迟方式，避免基础模块在缺少可选依赖时无法启动。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse


ProgressCallback = Callable[[dict[str, Any]], None]


@dataclass(frozen=True)
class DownloadedMedia:
    """一次网页下载的结果及来源信息。"""

    path: Path
    title: str
    webpage_url: str
    media_id: str | None = None


def is_web_url(value: str) -> bool:
    """判断输入是否为可接受的公开网页 URL。"""

    try:
        parsed = urlparse(value.strip())
    except ValueError:
        return False
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


def yt_dlp_available() -> bool:
    """返回 yt-dlp 是否已安装。"""

    try:
        import yt_dlp  # noqa: F401
    except ImportError:
        return False
    return True


def _safe_stem(value: str) -> str:
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    return (value or "downloaded-media")[:160]


def _find_downloaded_file(
    info: dict[str, Any], ydl: Any, destination: Path, before: set[Path]
) -> Path:
    candidates: list[Path] = []
    for key in ("filepath", "_filename"):
        value = info.get(key)
        if value:
            candidates.append(Path(str(value)))

    try:
        candidates.append(Path(str(ydl.prepare_filename(info))))
    except Exception:
        pass

    # 合并音视频后，prepare_filename 的扩展名可能仍是视频流扩展名。
    for candidate in list(candidates):
        candidates.extend(
            candidate.with_suffix(suffix)
            for suffix in (".mp4", ".mkv", ".webm", ".mov", ".mp3", ".m4a")
        )

    for candidate in candidates:
        resolved = candidate.expanduser().resolve()
        if resolved.is_file() and not resolved.name.endswith(".part"):
            return resolved

    new_files = sorted(
        (
            path.resolve()
            for path in destination.iterdir()
            if path.is_file() and path.resolve() not in before
        ),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    if new_files:
        return new_files[0]
    raise RuntimeError("网页视频已下载，但找不到生成的媒体文件。")


def download_public_media(
    url: str,
    destination: Path,
    *,
    ffmpeg: str | None = None,
    progress_callback: ProgressCallback | None = None,
) -> DownloadedMedia:
    """下载一个公开网页媒体并返回本地文件。

    不传递浏览器 Cookie，也不启用绕过登录、付费墙、验证码或 DRM 的选项。
    """

    if not is_web_url(url):
        raise ValueError("只支持以 http:// 或 https:// 开头的网页 URL。")

    try:
        import yt_dlp
    except ImportError as exc:
        raise RuntimeError(
            "网页视频功能需要 yt-dlp。请运行：python -m pip install -r requirements.txt"
        ) from exc

    destination = destination.expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)
    before = {path.resolve() for path in destination.iterdir()}

    options: dict[str, Any] = {
        "format": "bv*+ba/b",
        "outtmpl": str(destination / "%(title).180s [%(id)s].%(ext)s"),
        "noplaylist": True,
        "windowsfilenames": True,
        "restrictfilenames": False,
        "overwrites": False,
        "continuedl": True,
        "retries": 3,
        "merge_output_format": "mp4",
        "progress_hooks": [progress_callback] if progress_callback else [],
    }
    if ffmpeg:
        options["ffmpeg_location"] = ffmpeg

    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=True)
            if not isinstance(info, dict):
                raise RuntimeError("网页没有返回可下载的媒体信息。")
            path = _find_downloaded_file(info, ydl, destination, before)
    except Exception as exc:
        message = str(exc).strip() or exc.__class__.__name__
        raise RuntimeError(
            f"网页视频下载失败：{message}\n"
            "请确认网页公开可访问、您拥有处理权限，且该网站未要求登录或 DRM。"
        ) from exc

    title = str(info.get("title") or path.stem)
    media_id = str(info["id"]) if info.get("id") is not None else None
    return DownloadedMedia(
        path=path,
        title=title,
        webpage_url=str(info.get("webpage_url") or url),
        media_id=media_id,
    )

