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
| `services/registry.py` | `JobRegistry`: queueing, processing, session isolation |
| `services/` (others) | Summaries, display downsampling, source overlay, export packaging |
| `algorithm/` | The digitization pipeline. No web imports; version in `algorithm/config.py` |

## Frontend (`frontend/src`)

`App.tsx` holds the workspace state. `features/{upload,results,history}` hold the screens,
`api/` the HTTP client and types, `lib/` file helpers and the pending-upload store.

## State and limits

There is no database. Jobs, uploaded files and results live in the API process's memory and are lost on
restart, so the API must run as **one process**. The browser sends a random `X-Session-ID`, and a session
sees only its own jobs. This separates users; it is not authentication.

| Limit | Value | Where |
| --- | --- | --- |
| One file | 25 MB | `core/config.py` |
| One batch | 64 files, 250 MB | `core/config.py` |
| PDF pages | 100 | `algorithm/uploads.py` |
| Decoded page | 25 million pixels | `algorithm/uploads.py` |
| Finished jobs kept | 20 per session | `services/registry.py` |
| Processing threads | 2 | `services/registry.py` |
