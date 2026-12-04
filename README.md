# YouTube Uploader

A general-purpose command-line uploader for video files. It derives each video title from its filename, uploads with the YouTube Data API, records results in a CSV log, and can schedule future publication in a selected timezone. It contains no API keys, OAuth credentials, or game-specific metadata.

The existing script and credential files outside this folder are not used or changed by this project.

## Requirements and setup

- Python 3.10 or later
- A Google Cloud project with the YouTube Data API v3 enabled
- OAuth 2.0 **Desktop app** client credentials, downloaded as a JSON file
- A YouTube account authorized to upload videos

From this folder, install dependencies:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Place the downloaded OAuth client JSON somewhere local and private. On the first real upload, the uploader prompts for its path when `--client-secrets` and `YOUTUBE_CLIENT_SECRETS` are not set, then saves that path in the ignored `.env` file for later runs. You can also set `YOUTUBE_CLIENT_SECRETS` in the process environment or provide `--client-secrets PATH` for a one-run override. The first authorization opens a browser for consent; the resulting OAuth token is saved locally and refreshed when possible. Uploads require OAuth credentials; an API key alone cannot authorize them. The uploader requests only the YouTube upload scope. Never commit the OAuth JSON, token JSON, or upload log.

## File discovery and titles

The uploader checks only the selected folder (not subfolders) and supports `.avi`, `.m4v`, `.mkv`, `.mov`, `.mp4`, and `.webm`. Files are processed alphabetically, case-insensitively. The title is the filename without its extension, with underscores and repeated whitespace converted to spaces, and truncated to YouTube's 100-character title limit.

## Arguments

| Argument | Default | Description |
| --- | --- | --- |
| `--folder PATH` | Required | Folder containing videos to upload. |
| `--client-secrets PATH` | Prompt / `YOUTUBE_CLIENT_SECRETS` | Google OAuth Desktop app JSON. Omit to use the saved path or configure it on first run. |
| `--token-file PATH` | `token.json` | Local OAuth token path. Created or refreshed by the uploader. |
| `--log-file PATH` | `upload_log.csv` | CSV upload history; successful filenames are skipped on later runs. |
| `--limit N` | No limit | Process at most N pending videos. Must be positive when supplied. |
| `--dry-run` | Off | Print the selected videos and schedule without authenticating or uploading. |
| `--schedule` | Off | Upload as private and set future publication times. |
| `--start-date YYYY-MM-DD` | Today | First date used by `--schedule`. Older dates are advanced to the next available future slot. |
| `--timezone IANA_NAME` | `UTC` | Timezone used for scheduling, e.g. `America/New_York` or `Asia/Kolkata`. |
| `--publish-time HH:MM` | `10:00` | First publication time on each scheduled day, in 24-hour local time. |
| `--interval-minutes N` | `60` | Spacing between scheduled videos on each day. |
| `--daily-limit N` | `3` | Maximum number of videos scheduled per calendar day. Remaining videos roll over to following days. |
| `--minimum-lead-minutes N` | `15` | Earliest allowed slot is this many minutes from the run time; avoids scheduling a video too close to upload time. |
| `--privacy-status VALUE` | `public` | Visibility for immediate uploads: `public`, `unlisted`, or `private`. Ignored for scheduled uploads (which must be private until publication). |
| `--description TEXT` | Empty | Description applied to each video. |
| `--tags TAG [TAG ...]` | None | Space-separated tags without `#`. |
| `--category-id ID` | `22` | YouTube video category ID. `22` is People & Blogs. |
| `--help` | — | Display all options. |

Scheduling validates the timezone, publication time, positive interval/capacity, and that all daily slots fit within one local calendar day. Past or near-immediate slots are skipped; videos are queued into the next future slots. Times that do not exist because of a daylight-saving transition produce a clear error rather than being silently shifted. For an ambiguous repeated local time, the earlier occurrence is selected.

## Examples

Preview an immediate upload (no credentials or network calls):

```powershell
python .\upload_videos.py --folder "D:\Videos\Ready" --dry-run
```

Upload up to five videos publicly, with local OAuth files outside the project:

```powershell
python .\upload_videos.py --folder "D:\Videos\Ready" --limit 5 `
  --client-secrets "D:\YouTubeAuth\client_secret.json" `
  --token-file "D:\YouTubeAuth\token.json" `
  --log-file "D:\YouTubeAuth\upload_log.csv"
```

Preview a schedule in India time, starting on a selected date, at most three videos daily:

```powershell
python .\upload_videos.py --folder "D:\Videos\Ready" --schedule --dry-run `
  --start-date 2026-12-10 --timezone Asia/Kolkata `
  --publish-time 10:00 --interval-minutes 120 --daily-limit 3
```

Run the same command without `--dry-run` to upload the files and schedule publication. Scheduled videos remain private until their assigned YouTube publication time.

## Reliable recurring runs

The uploader is designed to be run repeatedly. It skips filenames already marked `uploaded` or `scheduled` in its log; a failed upload is not marked complete and can be retried. Keep the log on persistent local storage and do not run two uploader processes against the same log/folder simultaneously. A log is a local checkpoint, not a transaction ledger: if a process stops after YouTube accepts an upload but before the log row is written, check YouTube Studio before retrying that file.

For unattended Windows operation, use **Task Scheduler** to run `python.exe` on a daily or hourly trigger, with the working directory set to this project and arguments containing the same `--folder`, OAuth paths, and schedule options. Use `--schedule` to queue future publication slots. Since already scheduled filenames are skipped, later runs pick up new files without rescheduling old ones. Keep the machine awake and the video folder and OAuth token available to the task. First run manually with `--dry-run`, then test a real upload privately before enabling a public workflow.

## Tests

Run the automated, network-free tests:

```powershell
python -m unittest discover -s tests -v
```

Tests cover folder discovery, title derivation, completion tracking, schedule rollover/future-slot selection, invalid schedules, and CLI dry-run behavior. They do not authenticate or upload videos.
