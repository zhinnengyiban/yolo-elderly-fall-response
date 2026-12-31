"""检测工作进程的摄像头档案解析与参数校验测试（标准库 unittest）。"""

from __future__ import annotations

import argparse
import contextlib
import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from worker_config import (  # noqa: E402
    apply_camera_profile,
    should_fetch_camera_profile,
    validate_args,
)

EXISTING_FILE = str(Path(__file__).resolve())


def _args(**overrides: object) -> argparse.Namespace:
    values: dict[str, object] = {
        "video": None,
        "stream_source": None,
        "camera_id": 1,
        "elder_id": None,
        "weights": EXISTING_FILE,
        "stride": 3,
        "cooldown_seconds": 60.0,
        "reconnect_seconds": 3.0,
        "heartbeat_interval_seconds": 10.0,
        "duration_seconds": None,
        "api_url": "http://127.0.0.1:8010",
        "api_username": "admin1",
        "api_password": "admin123",
        "api_token": None,
        "save_jsonl": None,
        "evidence_dir": Path("."),
        "no_snapshot": True,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def _validate(args: argparse.Namespace) -> int | None:
    with contextlib.redirect_stderr(io.StringIO()):
        return validate_args(args)


def _apply(args: argparse.Namespace, profile: dict[str, object]) -> bool:
    with (
        contextlib.redirect_stdout(io.StringIO()),
        contextlib.redirect_stderr(io.StringIO()),
    ):
        return apply_camera_profile(args, profile)


def _profile(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "id": 1,
        "elder_id": 3,
        "name": "客厅摄像头",
        "status": "OFFLINE",
        "stream_url": "rtsp://demo:secret@192.0.2.10:554/stream1",
    }
    values.update(overrides)
    return values


class ValidateArgsTests(unittest.TestCase):
    def test_camera_resolution_can_supply_elder_and_source(self) -> None:
        args = _args(elder_id=None, stream_source=None, camera_id=1)
        self.assertIsNone(_validate(args))
        self.assertTrue(should_fetch_camera_profile(args))

    def test_camera_without_api_requires_explicit_elder_and_source(self) -> None:
        args = _args(elder_id=None, stream_source=None, camera_id=1, api_url=None)
        self.assertEqual(_validate(args), 2)
        args = _args(elder_id=1, stream_source="0", camera_id=1, api_url=None)
        self.assertIsNone(_validate(args))
        self.assertFalse(should_fetch_camera_profile(args))

    def test_stream_without_camera_requires_elder_and_source(self) -> None:
        args = _args(elder_id=None, stream_source="0", camera_id=None)
        self.assertEqual(_validate(args), 2)
        args = _args(elder_id=1, stream_source="0", camera_id=None)
        self.assertIsNone(_validate(args))

    def test_offline_video_requires_elder_id(self) -> None:
        args = _args(video=EXISTING_FILE, elder_id=None, camera_id=1)
        self.assertEqual(_validate(args), 2)
        args = _args(video=EXISTING_FILE, elder_id=1, camera_id=1)
        self.assertIsNone(_validate(args))
        self.assertFalse(should_fetch_camera_profile(args))

    def test_save_jsonl_is_offline_only(self) -> None:
        args = _args(elder_id=1, stream_source="0", camera_id=None, save_jsonl=Path("out.jsonl"))
        self.assertEqual(_validate(args), 2)

    def test_missing_source_and_camera_is_rejected(self) -> None:
        args = _args(elder_id=1, stream_source=None, camera_id=None)
        self.assertEqual(_validate(args), 2)

    def test_heartbeat_interval_must_be_positive(self) -> None:
        args = _args(
            elder_id=1,
            stream_source="0",
            camera_id=None,
            heartbeat_interval_seconds=0,
        )
        self.assertEqual(_validate(args), 2)

    def test_worker_token_can_replace_login_credentials(self) -> None:
        args = _args(api_username=None, api_password=None, api_token=None)
        self.assertEqual(_validate(args), 2)
        args = _args(api_username=None, api_password=None, api_token="signed-token")
        self.assertIsNone(_validate(args))

    def test_duration_seconds_must_be_positive_and_stream_only(self) -> None:
        args = _args(
            elder_id=1,
            stream_source="0",
            camera_id=None,
            duration_seconds=0,
        )
        self.assertEqual(_validate(args), 2)
        args = _args(
            video=EXISTING_FILE,
            elder_id=1,
            camera_id=1,
            duration_seconds=5,
        )
        self.assertEqual(_validate(args), 2)
        args = _args(
            elder_id=1,
            stream_source="0",
            camera_id=None,
            duration_seconds=5,
        )
        self.assertIsNone(_validate(args))


class ApplyCameraProfileTests(unittest.TestCase):
    def test_profile_fills_missing_elder_and_source(self) -> None:
        args = _args(elder_id=None, stream_source=None)
        self.assertTrue(_apply(args, _profile()))
        self.assertEqual(args.elder_id, 3)
        self.assertEqual(args.stream_source, "rtsp://demo:secret@192.0.2.10:554/stream1")

    def test_cli_source_overrides_profile(self) -> None:
        args = _args(elder_id=None, stream_source="local-demo.mp4")
        self.assertTrue(_apply(args, _profile()))
        self.assertEqual(args.elder_id, 3)
        self.assertEqual(args.stream_source, "local-demo.mp4")

    def test_elder_conflict_is_rejected(self) -> None:
        args = _args(elder_id=2, stream_source="0")
        self.assertFalse(_apply(args, _profile(elder_id=3)))
        self.assertEqual(args.elder_id, 2)
        self.assertEqual(args.stream_source, "0")

    def test_disabled_camera_is_rejected(self) -> None:
        args = _args(elder_id=None, stream_source=None)
        self.assertFalse(_apply(args, _profile(status="DISABLED")))
        self.assertIsNone(args.elder_id)

    def test_missing_stream_url_is_rejected_without_cli_source(self) -> None:
        args = _args(elder_id=None, stream_source=None)
        self.assertFalse(_apply(args, _profile(stream_url=None)))
        self.assertIsNone(args.elder_id)

    def test_missing_stream_url_is_allowed_with_cli_source(self) -> None:
        args = _args(elder_id=None, stream_source="0")
        self.assertTrue(_apply(args, _profile(stream_url=None)))
        self.assertEqual(args.elder_id, 3)
        self.assertEqual(args.stream_source, "0")


if __name__ == "__main__":
    unittest.main()
