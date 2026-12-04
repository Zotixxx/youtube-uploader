import argparse
import csv
import mimetypes
import os
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


SUPPORTED_EXTENSIONS = {".avi", ".m4v", ".mkv", ".mov", ".mp4", ".webm"}
SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
LOG_FIELDS = ["filename", "title", "status", "video_id", "publish_at", "error"]
CLIENT_SECRETS_ENV = "YOUTUBE_CLIENT_SECRETS"
ENV_FILE = Path(__file__).with_name(".env")


@dataclass(frozen=True)
class Job:
    filename: str
    path: Path
    title: str


def discover_jobs(folder: Path) -> list[Job]:
    folder = folder.expanduser().resolve()
    if not folder.is_dir():
        raise ValueError(f"Video folder does not exist: {folder}")

    jobs = []
    for path in sorted(folder.iterdir(), key=lambda item: item.name.casefold()):
        if not path.is_file() or path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            continue
        title = re.sub(r"[_\s]+", " ", path.stem).strip()
        if not title:
            raise ValueError(f"Could not derive a title from filename: {path.name}")
        jobs.append(Job(path.name, path, title[:100]))
    return jobs


def load_completed(log_file: Path) -> set[str]:
    completed = set()
    if not log_file.exists():
        return completed
    with log_file.open("r", encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file):
            if row.get("status") in {"uploaded", "scheduled"} and row.get("filename"):
                completed.add(row["filename"])
    return completed


def append_log(
    log_file: Path,
    job: Job,
    status: str,
    video_id: str = "",
    publish_at: str = "",
    error: str = "",
) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    write_header = not log_file.exists() or log_file.stat().st_size == 0
    with log_file.open("a", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=LOG_FIELDS)
        if write_header:
            writer.writeheader()
        writer.writerow(
            {
                "filename": job.filename,
                "title": job.title,
                "status": status,
                "video_id": video_id,
                "publish_at": publish_at,
                "error": error,
            }
        )


def plan_publish_times(
    count: int,
    start_date: date | None,
    timezone_name: str,
    publish_time: str,
    interval_minutes: int,
    daily_limit: int,
    minimum_lead_minutes: int = 15,
    now: datetime | None = None,
) -> list[datetime]:
    if count < 0:
        raise ValueError("count cannot be negative")
    if interval_minutes < 1 or daily_limit < 1 or minimum_lead_minutes < 0:
        raise ValueError(
            "interval-minutes and daily-limit must be positive and "
            "minimum-lead-minutes cannot be negative"
        )
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ValueError(f"Unknown IANA timezone: {timezone_name}") from error
    try:
        hour, minute = map(int, publish_time.split(":"))
        start_time = time(hour, minute)
    except (ValueError, TypeError) as error:
        raise ValueError("publish-time must use 24-hour HH:MM format") from error
    if publish_time != start_time.strftime("%H:%M"):
        raise ValueError("publish-time must use 24-hour HH:MM format")
    if (daily_limit - 1) * interval_minutes >= 24 * 60 - (
        start_time.hour * 60 + start_time.minute
    ):
        raise ValueError(
            "The daily schedule does not fit within one day; reduce daily-limit "
            "or interval-minutes, or choose an earlier publish-time"
        )

    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    current_time = current_time.astimezone(zone)
    earliest_publish_time = current_time + timedelta(minutes=minimum_lead_minutes)
    schedule_date = max(start_date or current_time.date(), current_time.date())
    planned = []

    while len(planned) < count:
        for slot in range(daily_limit):
            local_naive = datetime.combine(
                schedule_date,
                start_time,
            ) + timedelta(minutes=slot * interval_minutes)
            candidate = local_naive.replace(tzinfo=zone)
            round_trip = candidate.astimezone(timezone.utc).astimezone(zone)
            if round_trip.replace(tzinfo=None) != local_naive:
                raise ValueError(
                    f"Scheduled time {local_naive} does not exist in {timezone_name} "
                    "because of a daylight-saving transition"
                )
            if candidate > earliest_publish_time:
                planned.append(candidate)
                if len(planned) == count:
                    break
        schedule_date += timedelta(days=1)
    return planned


def resolve_client_secrets(client_secrets: Path | None) -> Path:
    if client_secrets is not None:
        return client_secrets.expanduser()

    try:
        from dotenv import load_dotenv, set_key
    except ImportError as error:
        raise RuntimeError(
            "python-dotenv is missing. Install requirements.txt first."
        ) from error

    load_dotenv(dotenv_path=ENV_FILE)
    configured_path = os.environ.get(CLIENT_SECRETS_ENV)
    if configured_path:
        return Path(configured_path).expanduser()

    try:
        entered_path = input("Path to Google OAuth client-secrets JSON: ").strip()
    except EOFError as error:
        raise RuntimeError(
            f"Set {CLIENT_SECRETS_ENV} or run interactively to configure OAuth."
        ) from error
    if (
        len(entered_path) >= 2
        and entered_path[0] == entered_path[-1]
        and entered_path[0] in "\"'"
    ):
        entered_path = entered_path[1:-1]
    if not entered_path:
        raise RuntimeError("OAuth client-secrets path cannot be empty.")

    resolved_path = Path(entered_path).expanduser().resolve()
    if not resolved_path.is_file():
        raise FileNotFoundError(f"OAuth client secrets file not found: {resolved_path}")

    set_key(str(ENV_FILE), CLIENT_SECRETS_ENV, str(resolved_path))
    os.environ[CLIENT_SECRETS_ENV] = str(resolved_path)
    return resolved_path


def authenticate(client_secrets: Path, token_file: Path):
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as error:
        raise RuntimeError(
            "Google API dependencies are missing. Install requirements.txt first."
        ) from error

    credentials = None
    if token_file.is_file():
        credentials = Credentials.from_authorized_user_file(str(token_file), SCOPES)
    if credentials and credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
    if not credentials or not credentials.valid or not credentials.has_scopes(SCOPES):
        if not client_secrets.is_file():
            raise FileNotFoundError(
                f"OAuth client secrets file not found: {client_secrets}"
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(client_secrets), SCOPES)
        credentials = flow.run_local_server(
            host="localhost",
            port=0,
            open_browser=True,
        )
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text(credentials.to_json(), encoding="utf-8")
    return credentials


def upload_one(youtube, job: Job, args, publish_at: datetime | None) -> str:
    from googleapiclient.http import MediaFileUpload

    mime_type = mimetypes.guess_type(job.path.name)[0] or "application/octet-stream"
    status = {
        "privacyStatus": "private" if publish_at else args.privacy_status,
        "selfDeclaredMadeForKids": False,
    }
    if publish_at:
        status["publishAt"] = publish_at.isoformat(timespec="seconds")
    body = {
        "snippet": {
            "title": job.title,
            "description": args.description,
            "tags": args.tags,
            "categoryId": args.category_id,
        },
        "status": status,
    }
    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=MediaFileUpload(str(job.path), mimetype=mime_type, resumable=True),
    )
    response = None
    while response is None:
        progress, response = request.next_chunk()
        if progress:
            print(f"  Progress: {int(progress.progress() * 100)}%", flush=True)
    return response["id"]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Upload videos from a folder to YouTube, optionally scheduling publication."
    )
    parser.add_argument("--folder", required=True, type=Path, help="Folder of videos to upload")
    parser.add_argument(
        "--client-secrets",
        type=Path,
        default=None,
        help=(
            "Path to Google OAuth client-secrets JSON; when omitted, read "
            f"{CLIENT_SECRETS_ENV} or prompt and save it to .env"
        ),
    )
    parser.add_argument(
        "--token-file",
        type=Path,
        default=Path("token.json"),
        help="Local path used to save the OAuth token (never commit this file)",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        default=Path("upload_log.csv"),
        help="CSV file used to skip completed uploads and record results",
    )
    parser.add_argument("--limit", type=int, help="Maximum number of videos to process")
    parser.add_argument("--dry-run", action="store_true", help="Show the plan without authenticating")
    parser.add_argument(
        "--schedule",
        action="store_true",
        help="Upload as private videos and schedule their future publication",
    )
    parser.add_argument(
        "--start-date",
        type=date.fromisoformat,
        default=None,
        metavar="YYYY-MM-DD",
        help="First date to schedule (default: today in the selected timezone)",
    )
    parser.add_argument("--timezone", default="UTC", help="IANA timezone, e.g. America/New_York")
    parser.add_argument(
        "--publish-time",
        default="10:00",
        metavar="HH:MM",
        help="First daily publication time in 24-hour format (default: 10:00)",
    )
    parser.add_argument(
        "--interval-minutes",
        type=int,
        default=60,
        help="Minutes between scheduled videos on the same day (default: 60)",
    )
    parser.add_argument(
        "--daily-limit",
        type=int,
        default=3,
        help="Maximum scheduled videos per calendar day (default: 3)",
    )
    parser.add_argument(
        "--minimum-lead-minutes",
        type=int,
        default=15,
        help="Minimum time from now to a scheduled slot (default: 15)",
    )
    parser.add_argument(
        "--privacy-status",
        choices=("public", "unlisted", "private"),
        default="public",
        help="Visibility for non-scheduled uploads (default: public)",
    )
    parser.add_argument("--description", default="", help="Video description")
    parser.add_argument(
        "--tags",
        nargs="*",
        default=[],
        help="Video tags as space-separated values (do not include #)",
    )
    parser.add_argument(
        "--category-id",
        default="22",
        help="YouTube category ID (default: 22, People & Blogs)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    if (
        args.daily_limit < 1
        or args.interval_minutes < 1
        or args.minimum_lead_minutes < 0
    ):
        parser.error(
            "--daily-limit and --interval-minutes must be positive; "
            "--minimum-lead-minutes cannot be negative"
        )

    try:
        jobs = discover_jobs(args.folder)
        completed = load_completed(args.log_file)
        pending = [job for job in jobs if job.filename not in completed]
        if args.limit is not None:
            pending = pending[: args.limit]
        publish_times = (
            plan_publish_times(
                len(pending),
                args.start_date,
                args.timezone,
                args.publish_time,
                args.interval_minutes,
                args.daily_limit,
                args.minimum_lead_minutes,
            )
            if args.schedule
            else [None] * len(pending)
        )
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2

    print(
        f"Found {len(jobs)} supported videos; {len(completed)} already complete; "
        f"{len(pending)} pending."
    )
    if args.dry_run:
        for job, publish_at in zip(pending, publish_times):
            suffix = f" — publish at {publish_at.isoformat()}" if publish_at else ""
            print(f"Would upload: {job.path} — {job.title}{suffix}")
        return 0
    if not pending:
        print("No pending uploads.")
        return 0

    try:
        from googleapiclient.discovery import build

        client_secrets = resolve_client_secrets(args.client_secrets)
        credentials = authenticate(client_secrets, args.token_file)
        youtube = build("youtube", "v3", credentials=credentials)
    except (FileNotFoundError, RuntimeError, OSError, ValueError) as error:
        print(f"Authentication/setup failed: {error}", file=sys.stderr)
        return 1

    failed = False
    for index, (job, publish_at) in enumerate(zip(pending, publish_times), 1):
        print(f"[{index}/{len(pending)}] Uploading: {job.title}", flush=True)
        try:
            video_id = upload_one(youtube, job, args, publish_at)
            result_status = "scheduled" if publish_at else "uploaded"
            timestamp = publish_at.isoformat(timespec="seconds") if publish_at else ""
            append_log(args.log_file, job, result_status, video_id, timestamp)
            print(f"  {result_status.title()}: https://youtube.com/watch?v={video_id}", flush=True)
        except Exception as error:
            failed = True
            message = str(error)
            append_log(
                args.log_file,
                job,
                "failed",
                publish_at=publish_at.isoformat(timespec="seconds") if publish_at else "",
                error=message,
            )
            print(f"  Failed: {message}", file=sys.stderr, flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
