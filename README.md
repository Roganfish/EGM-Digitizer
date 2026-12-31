# Intracardiac EGM Digitizer

This local web application reconstructs intracardiac electrograms (EGMs) from PNG images and PDF reports. It detects waveform regions, separates leads, and reconstructs each trace on a uniform time axis. When the reference provides a readable voltage label and calibration pulse for each lead, the app converts amplitude to millivolts.

The application is intended for research. Review the reconstructed signals against the original report before using them for analysis.

## Demo

<div align="center">

https://github.com/user-attachments/assets/2e73c598-8b35-4572-bffe-2a821c83ddea

[Download MP4](https://raw.githubusercontent.com/Roganfish/EGM-Digitizer/main/docs/media/demo.mp4) · [Try the same examples](#try-the-examples)

</div>

See how to calibrate a PNG recording with its reference image, inspect and export both leads, and switch between EGM pages in a PDF report.

## Run the app

### With Docker Compose

Install Docker with the Compose plugin. From the project root, run

```sh
./cli.sh prod up
```

Or, without the helper script (for example on Windows),

```sh
docker compose -f docker/prod/docker-compose.yml up --build
```

Open [http://127.0.0.1:8473](http://127.0.0.1:8473) in Chrome or Edge. The first build downloads the dependencies and OCR models. The app listens on the local machine only.

If port 8473 is in use, set `APP_PORT` in `docker/prod/.env`. To stop the application, run `./cli.sh prod down`, or press Ctrl+C and run `docker compose -f docker/prod/docker-compose.yml down`.

To host it on a public address, see [deployment](docs/deployment.md).

### Without Docker

Use Python 3.13, [uv](https://docs.astral.sh/uv/), Node.js 24, and npm. On macOS or Linux, run the following commands from the project root.

```sh
npm --prefix frontend ci
npm --prefix frontend run build
cd backend
uv run --no-dev uvicorn app.main:app --port 8000
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). Rebuild the frontend after editing the interface.

## Develop

```sh
./cli.sh dev up      # API and Vite with reload, at http://localhost:5473
./cli.sh dev test    # backend tests
./cli.sh dev lint    # ruff and TypeScript checks
./cli.sh help        # everything else
```

## Try the examples

Run the two examples separately. Select **Clear all** between runs.

| Example | EGM recordings | Shared reference | Expected result |
| --- | --- | --- | --- |
| PDF | [multipage_report.pdf](examples/multipage_report.pdf) | Leave empty | The app skips the interval plot on page 1 and reconstructs two leads on each of pages 2 and 3. |
| PNG | [egm.png](examples/egm.png) | [egm_reference.png](examples/egm_reference.png) | The app uses the reference to label and calibrate both leads in mV. |

## Reconstruct and export signals

1. Add PNG images or PDF reports under **EGM recordings**. The app supports two or four waveform leads.
2. If the recordings share a reference, add it under **Shared reference**. Leave this field empty for reports that already contain a reference.
3. Select **Process recordings**. In **Workspace**, inspect the detected pages, lead traces, and source overlays. The app joins compatible panels on the same page and keeps discontinuous segments as separate parts.
4. Check the amplitude unit. When the app cannot establish a complete calibration, the waveform can remain in grid divisions. A separate reference must match the lead count and provide a complete calibration.
5. Set the sweep speed to match the report and select the output sampling rate. The defaults are 25 mm/s and 500 Hz.
6. Download a single lead, all leads from the selected recording segment, or the entire batch. Available formats are CSV, MATLAB (.mat), and WFDB (.hea and .dat).

## Code layout

| Path | Responsibility |
| --- | --- |
| `frontend/` | React and TypeScript interface for uploads, signal review, and downloads |
| `backend/app/api/` | FastAPI routes and request validation |
| `backend/app/services/` | Session history, in-memory jobs and their limits, overlays, and export packaging |
| `backend/app/algorithm/` | Page rendering, grid estimation, lead separation, trace extraction, OCR, calibration, and signal export |
| `docker/dev/`, `docker/prod/` | Compose stacks |
| `examples/` | The example recordings above |
| `docs/` | [Architecture](docs/architecture.md), [deployment](docs/deployment.md), [development plan](docs/dev_plan.md) |
