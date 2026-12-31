# Changelog

## Unreleased

### Security and limits

- The public site is open to anyone, without sign-in.
- One client address can have at most 3 jobs queued or running.
- Jobs expire 60 minutes after their last use, and the number of jobs and uploaded bytes are capped.
  A submission the server has no room for gets `429 server_busy`.
- nginx limits submissions and requests per client address.
- A file that fails unexpectedly is reported as failed; the job no longer stays "processing", and the other
  files in the batch are kept.
- Images longer than 12,000 px on a side, batches over 200 pages, and downloads over 10 million samples are
  refused.
- Selections that closed tabs left in the browser are removed after an hour, at the next visit.

### Fixed

- Downloads failed for file names with characters such as dashes or non-Latin text. Such characters are now
  replaced in the download name.
- One failed status request no longer stops the progress display.
- A slow source overlay can no longer replace the one for the page now shown.

### Tests

- Unit tests, including digitization accuracy on synthetic strips with a known waveform.

### Changed

- New layout: the API is in `backend/app/` (with the pipeline in `backend/app/algorithm/`), Docker files in
  `docker/{dev,prod}/`, examples in `examples/` (was `dataset/`), the demo video in `docs/media/`.
- Dependencies are managed with uv (`backend/pyproject.toml`, `uv.lock`) instead of `requirements.txt`.
- `./cli.sh` replaces `docker compose up` and `python app.py`. The Docker default port is now 8473
  (`APP_PORT`, was `EGM_PORT` and 8000).
- Production serves the web app with nginx in front of the API.

The API, the exported files and the interface are unchanged.

### Added

- Development stack with reload, backend tests, deployment docs.
