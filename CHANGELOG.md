# Changelog

## Unreleased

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
