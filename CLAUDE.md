# EGM Digitizer: notes for developers and coding agents

Web app that reconstructs intracardiac electrograms from PNG and PDF device reports. Research use.
Plan and open items: `docs/dev_plan.md`. Structure: `docs/architecture.md`. Deployment: `docs/deployment.md`.

## Rules that must not break

- Never commit real recordings or exports. `.gitignore` blocks those file types; only `examples/` is allowed.
- Never log uploaded file contents or file names that may identify a patient.
- A change that alters digitized output bumps `PIPELINE_VERSION` in `backend/app/algorithm/config.py`.
- The API runs as one process: jobs are held in memory.
- The public site has no sign-in: keep the job expiry, caps and rate limits in place.
- `backend/app/algorithm/` imports nothing from the web layers.

## Working

- `./cli.sh dev up | test | lint`; `./cli.sh prod up | smoke`. No GitHub Actions.
- With `SITE_HOST` set in `docker/prod/.env`, `prod up` puts the app on the public internet. Ask first.
- Prod Compose service names stay prefixed (`egm-api`, `egm-web`): the proxy network is shared.
- Dependencies: edit `backend/pyproject.toml` and run `uv lock`, or `npm install` in `frontend/`, then `./cli.sh dev up`.
- Add user-visible changes to `CHANGELOG.md`.
