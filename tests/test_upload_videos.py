import argparse
import csv
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import upload_videos


class DiscoverJobsTests(unittest.TestCase):
    def test_discovers_video_files_and_derives_general_titles(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / "My__Game-Clip.MP4").write_bytes(b"")
            (folder / "not-a-video.txt").write_text("skip", encoding="utf-8")
            (folder / "nested").mkdir()
            (folder / "nested" / "ignored.mp4").write_bytes(b"")

            jobs = upload_videos.discover_jobs(folder)

            self.assertEqual(len(jobs), 1)
            self.assertEqual(jobs[0].title, "My Game-Clip")
            self.assertEqual(jobs[0].filename, "My__Game-Clip.MP4")

    def test_title_is_limited_to_youtube_title_length(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / (("long-title-" * 12) + ".mp4")).write_bytes(b"")

            self.assertEqual(len(upload_videos.discover_jobs(folder)[0].title), 100)

    def test_nonexistent_folder_is_reported(self):
        with self.assertRaisesRegex(ValueError, "Video folder does not exist"):
            upload_videos.discover_jobs(Path("missing-folder-for-test"))


class LogTests(unittest.TestCase):
    def test_successful_files_are_skipped_but_failed_files_can_retry(self):
        with tempfile.TemporaryDirectory() as temporary:
            log = Path(temporary) / "history.csv"
            job = upload_videos.Job("clip.mp4", Path(temporary) / "clip.mp4", "clip")
            upload_videos.append_log(log, job, "failed", error="temporary")
            upload_videos.append_log(log, job, "scheduled", video_id="abc")

            self.assertEqual(upload_videos.load_completed(log), {"clip.mp4"})
            with log.open(encoding="utf-8", newline="") as file:
                rows = list(csv.DictReader(file))
            self.assertEqual([row["status"] for row in rows], ["failed", "scheduled"])


class UploadRequestTests(unittest.TestCase):
    def test_scheduled_upload_uses_private_status_and_publish_time(self):
        class FakeRequest:
            def next_chunk(self):
                return None, {"id": "test-video-id"}

        class FakeVideos:
            def insert(self, **kwargs):
                self.request = kwargs
                return FakeRequest()

        class FakeYouTube:
            def __init__(self):
                self.resource = FakeVideos()

            def videos(self):
                return self.resource

        class FakeMediaUpload:
            def __init__(self, path, mimetype, resumable):
                self.path = path
                self._mimetype = mimetype
                self.resumable = resumable

            def mimetype(self):
                return self._mimetype

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "clip.mp4"
            path.write_bytes(b"video")
            job = upload_videos.Job(path.name, path, "A clip")
            args = argparse.Namespace(
                privacy_status="public",
                description="",
                tags=["general"],
                category_id="22",
            )
            youtube = FakeYouTube()
            publish_at = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)

            with patch("googleapiclient.http.MediaFileUpload", FakeMediaUpload):
                video_id = upload_videos.upload_one(youtube, job, args, publish_at)

            request = youtube.resource.request
            self.assertEqual(video_id, "test-video-id")
            self.assertEqual(request["body"]["status"]["privacyStatus"], "private")
            self.assertEqual(
                request["body"]["status"]["publishAt"],
                "2026-12-05T10:00:00+00:00",
            )
            self.assertEqual(request["body"]["snippet"]["title"], "A clip")
            self.assertEqual(request["body"]["snippet"]["description"], "")
            self.assertEqual(request["media_body"].mimetype(), "video/mp4")


class ClientSecretsTests(unittest.TestCase):
    def test_prompts_once_then_reuses_saved_environment_setting(self):
        with tempfile.TemporaryDirectory() as temporary:
            secrets_file = Path(temporary) / "client secret.json"
            secrets_file.write_text("{}", encoding="utf-8")
            env_file = Path(temporary) / ".env"

            with (
                patch.object(upload_videos, "ENV_FILE", env_file),
                patch.dict(os.environ, {}, clear=True),
                patch("builtins.input", return_value=str(secrets_file)) as prompt,
            ):
                resolved = upload_videos.resolve_client_secrets(None)
                self.assertEqual(resolved, secrets_file.resolve())
                prompt.assert_called_once()

                os.environ.pop(upload_videos.CLIENT_SECRETS_ENV)
                with patch("builtins.input") as second_prompt:
                    reused = upload_videos.resolve_client_secrets(None)

                self.assertEqual(reused, secrets_file.resolve())
                second_prompt.assert_not_called()

    def test_explicit_client_secrets_path_skips_prompt(self):
        secrets_file = Path("client_secret.json")

        with patch("builtins.input") as prompt:
            resolved = upload_videos.resolve_client_secrets(secrets_file)

        self.assertEqual(resolved, secrets_file)
        prompt.assert_not_called()


class SchedulingTests(unittest.TestCase):
    def test_skips_past_slots_and_rolls_over_to_next_day(self):
        now = datetime(2026, 12, 4, 10, 30, tzinfo=timezone.utc)

        result = upload_videos.plan_publish_times(
            3,
            date(2026, 12, 4),
            "UTC",
            "10:00",
            60,
            2,
            now=now,
        )

        self.assertEqual(
            result,
            [
                datetime(2026, 12, 4, 11, 0, tzinfo=timezone.utc),
                datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc),
                datetime(2026, 12, 5, 11, 0, tzinfo=timezone.utc),
            ],
        )

    def test_rejects_slots_that_cross_midnight(self):
        with self.assertRaisesRegex(ValueError, "does not fit within one day"):
            upload_videos.plan_publish_times(
                1,
                date(2026, 12, 4),
                "UTC",
                "23:00",
                60,
                3,
                now=datetime(2026, 12, 4, 0, 0, tzinfo=timezone.utc),
            )

    def test_minimum_lead_time_skips_too_close_slot(self):
        result = upload_videos.plan_publish_times(
            1,
            date(2026, 12, 4),
            "UTC",
            "11:00",
            60,
            1,
            minimum_lead_minutes=15,
            now=datetime(2026, 12, 4, 10, 50, tzinfo=timezone.utc),
        )

        self.assertEqual(
            result,
            [datetime(2026, 12, 5, 11, 0, tzinfo=timezone.utc)],
        )

    def test_rejects_nonexistent_daylight_saving_time(self):
        with self.assertRaisesRegex(ValueError, "does not exist"):
            upload_videos.plan_publish_times(
                1,
                date(2026, 3, 8),
                "America/New_York",
                "02:30",
                60,
                1,
                now=datetime(2026, 3, 7, tzinfo=timezone.utc),
            )


class CliTests(unittest.TestCase):
    def test_dry_run_needs_no_credentials_and_prints_schedule(self):
        project = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / "videos"
            folder.mkdir()
            (folder / "A_general_clip.mp4").write_bytes(b"")
            completed = subprocess.run(
                [
                    sys.executable,
                    str(project / "upload_videos.py"),
                    "--folder",
                    str(folder),
                    "--dry-run",
                    "--schedule",
                    "--start-date",
                    "2026-12-05",
                    "--timezone",
                    "UTC",
                    "--publish-time",
                    "10:00",
                ],
                cwd=temporary,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("A general clip", completed.stdout)
            self.assertIn("publish at", completed.stdout)
            self.assertFalse((Path(temporary) / "token.json").exists())


if __name__ == "__main__":
    unittest.main()
