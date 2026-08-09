"""模型发现、默认缓存位置和本地模型选择。

模型文件体积较大，不随源码仓库或 Windows 程序一起提交。内置模型名称
（例如 ``small``）第一次使用时由 faster-whisper 下载到用户缓存目录；
用户也可以把已经下载好的模型放在程序旁边的 ``models`` 目录中。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Iterable


APP_NAME = "MediaTranscriber"
DEFAULT_MODEL_NAME = "small"
BUILTIN_MODEL_NAMES = ("tiny", "base", "small", "medium", "large-v3")
MODEL_REQUIRED_FILES = ("config.json", "model.bin")


def application_dir() -> Path:
    """返回源码目录或打包后的 exe 所在目录。"""

    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def app_data_dir() -> Path:
    """返回保存用户设置、日志和模型缓存的目录。"""

    # Windows 使用 LOCALAPPDATA，避免把下载缓存写入需要管理员权限的
    # Program Files；其他系统保留一个简单的 XDG 风格回退路径。
    if os.name == "nt":
        raw_root = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if raw_root:
            return Path(raw_root).expanduser() / APP_NAME

    raw_root = os.environ.get("XDG_DATA_HOME")
    if raw_root:
        return Path(raw_root).expanduser() / APP_NAME
    return Path.home() / ".local" / "share" / APP_NAME


def default_model_cache_dir() -> Path:
    """返回内置模型的默认下载缓存目录。"""

    return app_data_dir() / "models"


def model_search_roots(app_dir: Path | None = None) -> list[Path]:
    """返回程序旁边和用户缓存中的模型搜索目录。"""

    executable_dir = (app_dir or application_dir()).expanduser().resolve()
    roots = [executable_dir / "models", default_model_cache_dir()]
    result: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        resolved = root.resolve()
        if resolved not in seen:
            result.append(resolved)
            seen.add(resolved)
    return result


def is_builtin_model_name(value: str) -> bool:
    """判断输入是否为 faster-whisper 支持的内置模型名称。"""

    return value.strip().casefold() in BUILTIN_MODEL_NAMES


def is_usable_model_dir(path: Path) -> bool:
    """判断目录是否至少包含可加载模型所需的核心文件。"""

    candidate = path.expanduser()
    return candidate.is_dir() and all(
        (candidate / filename).is_file() for filename in MODEL_REQUIRED_FILES
    )


def discover_local_models(root: Path) -> list[Path]:
    """递归查找可直接交给 faster-whisper 的模型目录。"""

    root = root.expanduser().resolve()
    if not root.is_dir():
        return []
    if is_usable_model_dir(root):
        return [root]

    discovered: set[Path] = set()
    try:
        model_files = root.rglob("model.bin")
        for model_file in model_files:
            candidate = model_file.parent
            if is_usable_model_dir(candidate):
                discovered.add(candidate.resolve())
    except OSError:
        # 缓存目录中个别文件不可访问时，仍保留已经找到的模型。
        pass
    return sorted(discovered, key=lambda path: str(path).casefold())


def discover_models_in_roots(roots: Iterable[Path]) -> list[Path]:
    """合并多个目录中的模型，并去除重复路径。"""

    discovered: set[Path] = set()
    for root in roots:
        discovered.update(discover_local_models(root))
    return sorted(discovered, key=lambda path: str(path).casefold())


def find_local_model(
    model_name: str, roots: Iterable[Path] | None = None
) -> Path | None:
    """按模型名称查找本地模型，找不到时返回 ``None``。"""

    requested = model_name.strip().casefold()
    if not is_builtin_model_name(requested):
        candidate = Path(model_name).expanduser()
        return candidate.resolve() if is_usable_model_dir(candidate) else None

    search_roots = list(roots or model_search_roots())
    models = discover_models_in_roots(search_roots)
    exact_names = {
        requested,
        f"faster-whisper-{requested}",
    }

    for model in models:
        if model.name.casefold() in exact_names:
            return model

    # Hugging Face 缓存通常把模型仓库名放在上级目录中，例如
    # models--Systran--faster-whisper-small\snapshots\<revision>。
    marker = f"faster-whisper-{requested}"
    for model in models:
        if any(marker in part.casefold() for part in model.parts):
            return model
    return None


def resolve_model_reference(
    model_name: str, roots: Iterable[Path] | None = None
) -> str:
    """优先把内置模型名称解析为本地目录，否则保留名称供下载。"""

    local_model = find_local_model(model_name, roots)
    return str(local_model) if local_model else model_name.strip()


def looks_like_download_error(error: BaseException) -> bool:
    """判断模型加载异常是否主要由下载/网络问题引起。"""

    message = str(error).casefold()
    markers = (
        "connecttimeout",
        "readtimeout",
        "connecterror",
        "winerror 10060",
        "localentrynotfound",
        "unable to locate",
        "cannot find the appropriate snapshot",
        "please check your internet connection",
        "offline",
    )
    return any(marker in message for marker in markers)

