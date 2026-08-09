"""可选的说话人分离功能预留模块。

本模块不会被当前 CLI/GUI 入口导入，因此普通版本不会加载 torch、pyannote.audio
或额外模型。未来启用说话人分离时，可以直接复用这里的 pipeline 和标注逻辑。
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from typing import Any, Iterable

from model_manager import app_data_dir


DIARIZATION_MODEL_NAME = "pyannote/speaker-diarization-community-1"


def default_diarization_cache_dir() -> Path:
    """返回未来说话人模型的独立缓存目录。"""

    return app_data_dir() / "models" / "pyannote"


def is_diarization_available() -> bool:
    """判断当前环境是否安装了说话人分离依赖。"""

    if importlib.util.find_spec("torch") is None:
        return False
    if importlib.util.find_spec("pyannote") is None:
        return False
    return importlib.util.find_spec("pyannote.audio") is not None


def diarization_dependency_message() -> str:
    return (
        "说话人分离需要额外安装 pyannote.audio 和 PyTorch。\n"
        "请运行：python -m pip install -r requirements-diarization.txt"
    )


def _resolve_token(explicit_token: str | None) -> str | None:
    token = (explicit_token or "").strip()
    if token:
        return token
    for variable_name in ("HF_TOKEN", "HUGGINGFACE_TOKEN", "HUGGINGFACE_ACCESS_TOKEN"):
        value = os.environ.get(variable_name, "").strip()
        if value:
            return value
    return None


def _configure_huggingface_cache(cache_dir: Path) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("HF_HOME", str(cache_dir))
    os.environ.setdefault("HF_HUB_CACHE", str(cache_dir / "hub"))


def create_diarization_pipeline(
    model_name: str = DIARIZATION_MODEL_NAME,
    *,
    token: str | None = None,
    device: str = "cpu",
    cache_dir: str | None = None,
) -> Any:
    """加载本地或 Hugging Face 说话人分离 pipeline。"""

    if not is_diarization_available():
        raise RuntimeError(diarization_dependency_message())

    try:
        import torch
        from pyannote.audio import Pipeline
    except ImportError as exc:  # pragma: no cover - 可选依赖未安装时触发
        raise RuntimeError(diarization_dependency_message()) from exc

    model_path = Path(model_name).expanduser()
    is_local_model = model_path.is_dir()
    resolved_token = _resolve_token(token)
    if not is_local_model and not resolved_token:
        raise RuntimeError(
            "说话人分离模型需要 Hugging Face Token。请接受模型使用条件，"
            "然后设置 HF_TOKEN 或传入 Token。"
        )

    if not is_local_model:
        _configure_huggingface_cache(
            Path(cache_dir).expanduser() if cache_dir else default_diarization_cache_dir()
        )

    try:
        pipeline = Pipeline.from_pretrained(
            str(model_path) if is_local_model else model_name,
            token=resolved_token,
        )
    except Exception as exc:
        raise RuntimeError(
            "说话人分离模型加载失败。\n"
            f"模型：{model_name}\n"
            f"缓存目录：{cache_dir or default_diarization_cache_dir()}\n"
            f"原始信息：{exc}"
        ) from exc

    if device == "cuda":
        if not torch.cuda.is_available():
            raise RuntimeError("已选择 CUDA，但 PyTorch 没有检测到可用的 NVIDIA GPU。")
        pipeline.to(torch.device("cuda"))
    return pipeline


def run_diarization(
    pipeline: Any,
    audio_path: Path,
    *,
    num_speakers: int | None = None,
    min_speakers: int | None = None,
    max_speakers: int | None = None,
) -> list[dict[str, Any]]:
    """运行 pipeline，返回按时间排序的说话人片段。"""

    options: dict[str, int] = {}
    if num_speakers is not None:
        options["num_speakers"] = num_speakers
    else:
        if min_speakers is not None:
            options["min_speakers"] = min_speakers
        if max_speakers is not None:
            options["max_speakers"] = max_speakers

    output = pipeline(str(audio_path), **options)
    annotation = getattr(output, "exclusive_speaker_diarization", None)
    if annotation is None:
        annotation = getattr(output, "speaker_diarization", output)

    turns: list[dict[str, Any]] = []
    for turn, _, speaker in annotation.itertracks(yield_label=True):
        turns.append(
            {
                "start": round(float(turn.start), 3),
                "end": round(float(turn.end), 3),
                "speaker_id": str(speaker),
            }
        )
    return sorted(turns, key=lambda item: (item["start"], item["end"]))


def annotate_segments_with_speakers(
    segments: Iterable[dict[str, Any]], turns: Iterable[dict[str, Any]]
) -> list[dict[str, Any]]:
    """把说话人时间段合并到文字片段中。"""

    diarization_turns = list(turns)
    display_names: dict[str, str] = {}
    annotated: list[dict[str, Any]] = []

    def display_name(speaker_id: str) -> str:
        if speaker_id not in display_names:
            display_names[speaker_id] = f"说话人 {len(display_names) + 1}"
        return display_names[speaker_id]

    for segment in segments:
        start = float(segment["start"])
        end = float(segment["end"])
        overlaps: list[tuple[float, dict[str, Any]]] = []
        for turn in diarization_turns:
            overlap = max(
                0.0,
                min(end, float(turn["end"])) - max(start, float(turn["start"])),
            )
            if overlap > 0:
                overlaps.append((overlap, turn))

        selected_turn: dict[str, Any] | None = None
        if overlaps:
            selected_turn = max(overlaps, key=lambda item: item[0])[1]
        else:
            midpoint = (start + end) / 2
            selected_turn = next(
                (
                    turn
                    for turn in diarization_turns
                    if float(turn["start"]) <= midpoint <= float(turn["end"])
                ),
                None,
            )

        item = dict(segment)
        if selected_turn is not None:
            speaker_id = str(selected_turn["speaker_id"])
            item["speaker_id"] = speaker_id
            item["speaker"] = display_name(speaker_id)
        else:
            item["speaker"] = "说话人未知"
        annotated.append(item)
    return annotated
