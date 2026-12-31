# Architecture

```
browser ──► nginx (egm-web) ──► /            compiled React app
                           └──► /api/v1/*    FastAPI (egm-api) ──► job registry ──► algorithm
```

In development the Vite server takes nginx's place and proxies `/api` to the backend. Without Docker,
FastAPI serves `frontend/dist` itself (`STATIC_DIR`).

## Backend (`backend/app`)

| Module | Contents |
| --- | --- |
| `main.py` | `create_app()`: middleware, the v1 router, static files |
| `core/config.py` | Upload limits, CORS origins, paths |
| `api/v1/` | `health`, `jobs`, `results`, `exports` routes |
| `api/deps.py`, `api/errors.py` | Session header and upload validation; error mapping |
| `schemas/` | Public response models |
| `services/registry.py` | `JobRegistry`: queueing, processing, session isolation, expiry and caps |
| `services/` (others) | Summaries, display downsampling, source overlay, export packaging |
| `algorithm/` | The digitization pipeline. No web imports; version in `algorithm/config.py` |

## Frontend (`frontend/src`)

`App.tsx` holds the workspace state. `features/{upload,results,history}` hold the screens,
`api/` the HTTP client and types, `lib/` file helpers and the pending-upload store.

## State and limits

There is no database. Jobs, uploaded files and results live in the API process's memory and are lost on
restart, so the API must run as **one process**. The browser sends a random `X-Session-ID`, and a session
sees only its own jobs. This separates users; it is not authentication. There is no sign-in: the public
site is open to anyone.

| Limit | Value | Where |
| --- | --- | --- |
| One file | 25 MB | `core/config.py` |
| One batch | 64 files, 250 MB | `core/config.py` |
| PDF pages | 100 | `algorithm/uploads.py` |
| Decoded page | 25 million pixels, 12,000 px per side | `algorithm/uploads.py` |
| Pages in one batch | 200 | `MAX_BATCH_PAGES` |
| Samples in one download | 10 million over all leads | `services/exports.py` |
| Finished jobs kept | 20 per session | `services/registry.py` |
| Processing threads | 2 | `services/registry.py` |
| Job lifetime after last use | 60 min | `JOB_TTL_MINUTES` |
| Jobs queued or processing | 8 | `MAX_ACTIVE_JOBS` |
| ... of which from one client address | 3 | `MAX_ACTIVE_JOBS_PER_ADDRESS` |
| Jobs held | 100 | `MAX_STORED_JOBS` |
| Uploaded bytes held | 1024 MB | `MAX_STORED_MB` |
| Submissions per client address | 10 per minute, bursts of 6 | `docker/prod/nginx.conf` |
| Requests per client address | 20 per second, bursts of 80 | `docker/prod/nginx.conf` |

Over a server-wide cap, the least recently used finished jobs are deleted first. Queued and running jobs
are never deleted; when they fill the caps, a new submission gets `429 server_busy`. The byte cap counts
uploaded files, not the reconstructed signals.
