import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from media_transcriber import (
    append_log_record,
    build_output_paths,
    build_output_stems,
    collect_media_files,
    format_timestamp,
    main,
    outputs_exist,
    transcribe_audio,
    write_json,
    write_srt,
    write_txt,
)
from model_manager import (
    default_model_cache_dir,
    find_local_model,
    is_usable_model_dir,
    resolve_model_reference,
)
from speaker_diarization import annotate_segments_with_speakers
from web_media import is_web_url


class MediaTranscriberTests(unittest.TestCase):
    def test_format_timestamp(self):
        self.assertEqual(format_timestamp(0), "00:00:00.000")
        self.assertEqual(format_timestamp(3661.234, srt=True), "01:01:01,234")

    def test_write_outputs(self):
        segments = [
            {"id": 1, "start": 0.0, "end": 1.25, "text": "你好"},
            {"id": 2, "start": 1.25, "end": 2.5, "text": "世界"},
        ]

        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            txt_path = tmp_path / "result.txt"
            srt_path = tmp_path / "result.srt"
            json_path = tmp_path / "result.json"
            write_txt(txt_path, segments)
            write_srt(srt_path, segments)

            info = SimpleNamespace(
                language="zh", language_probability=0.99, duration=2.5
            )
            write_json(json_path, tmp_path / "input.mp4", segments, info, {"model": "tiny"})

            self.assertEqual(txt_path.read_text(encoding="utf-8"), "你好\n世界\n")
            self.assertIn(
                "00:00:00,000 --> 00:00:01,250",
                srt_path.read_text(encoding="utf-8"),
            )
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["language"], "zh")
            self.assertEqual(payload["segments"][1]["text"], "世界")


    def test_collect_media_files_by_type(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            directory = Path(temp_dir)
            (directory / "video.mp4").write_bytes(b"")
            (directory / "audio.m4a").write_bytes(b"")
            (directory / "notes.txt").write_text("not media", encoding="utf-8")

            self.assertEqual(
                [path.name for path in collect_media_files(directory, "video")],
                ["video.mp4"],
            )
            self.assertEqual(
                [path.name for path in collect_media_files(directory, "audio")],
                ["audio.m4a"],
            )
            self.assertEqual(
                [path.name for path in collect_media_files(directory, "all")],
                ["audio.m4a", "video.mp4"],
            )

    def test_output_names_skip_check_and_log(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            first = root / "first" / "lesson.mp4"
            second = root / "second" / "lesson.mkv"
            output_dir = root / "out"
            output_dirs = {first: output_dir, second: output_dir}

            stems = build_output_stems([first, second], output_dirs)
            self.assertNotEqual(stems[first], stems[second])

            outputs = build_output_paths(output_dir, stems[first], "txt")
            self.assertFalse(outputs_exist(outputs))
            output_dir.mkdir()
            outputs[0].write_text("已完成\n", encoding="utf-8")
            self.assertTrue(outputs_exist(outputs))

            log_path = root / "run.jsonl"
            append_log_record(
                log_path,
                status="success",
                input_path=first,
                outputs=outputs,
                elapsed_seconds=1.25,
            )
            record = json.loads(log_path.read_text(encoding="utf-8").strip())
            self.assertEqual(record["status"], "success")
            self.assertEqual(record["outputs"], [str(outputs[0])])

    def test_initial_prompt_is_passed_to_model(self):
        class FakeModel:
            def __init__(self):
                self.options = None

            def transcribe(self, _audio_path, **options):
                self.options = options
                segment = SimpleNamespace(start=0, end=1, text="测试")
                info = SimpleNamespace(language="zh")
                return iter([segment]), info

        model = FakeModel()
        segments, info = transcribe_audio(
            model,
            Path("audio.wav"),
            language="zh",
            task="transcribe",
            beam_size=5,
            vad_filter=True,
            word_timestamps=False,
            condition_on_previous_text=False,
            initial_prompt="北冥学社，李鲲",
        )
        self.assertEqual(segments[0]["text"], "测试")
        self.assertEqual(info.language, "zh")
        self.assertEqual(model.options["initial_prompt"], "北冥学社，李鲲")

    def test_main_skips_existing_without_loading_model(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            input_path = root / "lecture.mp4"
            output_dir = root / "out"
            input_path.write_bytes(b"not decoded because output already exists")
            output_dir.mkdir()
            (output_dir / "lecture.txt").write_text("已有文字稿\n", encoding="utf-8")

            result = main(
                [
                    str(input_path),
                    "--format",
                    "txt",
                    "--output-dir",
                    str(output_dir),
                    "--skip-existing",
                    "--quiet",
                ]
            )
            self.assertEqual(result, 0)

    def test_local_model_resolution(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "models"
            model_dir = root / "faster-whisper-small"
            model_dir.mkdir(parents=True)
            (model_dir / "config.json").write_text("{}", encoding="utf-8")
            (model_dir / "model.bin").write_bytes(b"model")

            self.assertTrue(is_usable_model_dir(model_dir))
            self.assertEqual(find_local_model("small", [root]), model_dir.resolve())
            self.assertEqual(
                resolve_model_reference("small", [root]), str(model_dir.resolve())
            )
            self.assertEqual(resolve_model_reference("base", [root]), "base")

    def test_default_model_cache_is_under_app_data(self):
        self.assertEqual(default_model_cache_dir().name, "models")
        self.assertEqual(default_model_cache_dir().parent.name, "MediaTranscriber")

    def test_speaker_turns_are_added_to_segments(self):
        segments = [
            {"id": 1, "start": 0.0, "end": 1.0, "text": "第一句"},
            {"id": 2, "start": 1.0, "end": 2.0, "text": "第二句"},
        ]
        turns = [
            {"start": 0.0, "end": 0.9, "speaker_id": "SPEAKER_A"},
            {"start": 0.9, "end": 2.0, "speaker_id": "SPEAKER_B"},
        ]

        annotated = annotate_segments_with_speakers(segments, turns)

        self.assertEqual(annotated[0]["speaker"], "说话人 1")
        self.assertEqual(annotated[1]["speaker"], "说话人 2")
        self.assertEqual(annotated[1]["speaker_id"], "SPEAKER_B")

    def test_web_url_validation(self):
        self.assertTrue(is_web_url("https://example.com/video/123"))
        self.assertTrue(is_web_url("http://example.com/video"))
        self.assertFalse(is_web_url("ftp://example.com/video"))
        self.assertFalse(is_web_url("C:/media/video.mp4"))
        self.assertFalse(is_web_url("https:///video"))

    def test_web_input_requires_explicit_permission(self):
        with self.assertRaises(SystemExit) as context:
            main(["https://example.com/video", "--quiet"])
        self.assertEqual(context.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
