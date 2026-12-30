# Intracardiac EGM Digitizer

This local web application reconstructs intracardiac electrograms (EGMs) from PNG images and PDF reports. It detects waveform regions, separates leads, and reconstructs each trace on a uniform time axis. When the reference provides a readable voltage label and calibration pulse for each lead, the app converts amplitude to millivolts.

The application is intended for research. Review the reconstructed signals against the original report before using them for analysis.

## Demo

[Watch the demo (37 seconds)](https://github.com/user-attachments/assets/83ab6728-1067-4082-8a51-43ee33dc8cfe) · [Try the same examples](#try-the-examples)

See how to calibrate a PNG recording with its reference image, inspect and export both leads, and switch between EGM pages in a PDF report.

## Run with Docker Compose

Install Docker with the Compose plugin. From the directory containing `compose.yaml`, run

```sh
docker compose up --build
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000) in Chrome or Edge. The first build downloads the dependencies and OCR models. The container serves both the web interface and the API on the local machine.

If port 8000 is in use, set `EGM_PORT` to another port, for example `EGM_PORT=8080 docker compose up --build` on macOS or Linux. Use the corresponding port in the browser.

To stop the application, press Ctrl+C and run `docker compose down`.

## Try the examples

Run the two examples separately. Select **Clear all** between runs.

| Example | EGM recordings | Shared reference | Expected result |
| --- | --- | --- | --- |
| PDF | [multipage_report.pdf](dataset/multipage_report.pdf) | Leave empty | The app skips the interval plot on page 1 and reconstructs two leads on each of pages 2 and 3. |
| PNG | [egm.png](dataset/egm.png) | [egm_reference.png](dataset/egm_reference.png) | The app uses the reference to label and calibrate both leads in mV. |

The PDF contains three pages of charts from one report. The page headings and episode number are illustrative. The two PNG files form a separate example.

## Reconstruct and export signals

1. Add PNG images or PDF reports under **EGM recordings**. The app supports two or four waveform leads.
2. If the recordings share a reference, add it under **Shared reference**. Leave this field empty for reports that already contain a reference.
3. Select **Process recordings**. In **Workspace**, inspect the detected pages, lead traces, and source overlays. The app joins compatible panels on the same page and keeps discontinuous segments as separate parts.
4. Check the amplitude unit. When the app cannot establish a complete calibration, the waveform can remain in grid divisions. A separate reference must match the lead count and provide a complete calibration.
5. Set the sweep speed to match the report and select the output sampling rate. The defaults are 25 mm/s and 500 Hz.
6. Download a single lead, a recording, or the full batch. Available formats are CSV, MATLAB (.mat), and WFDB (.hea and .dat).

Each file can be up to 25 MiB. A batch accepts up to 64 files totaling 250 MiB, including the optional reference. PDFs can contain up to 100 pages.

## Local storage

The browser keeps pending uploads in IndexedDB so it can restore them after a refresh. Use **Clear all** to remove these selections. To remove completed jobs, delete them from **History** or stop the server. Downloaded files remain in the location you choose.

The server keeps jobs in memory. The Compose configuration uses a read-only application directory and a temporary in-memory filesystem for uploads. It does not mount a host folder. Keep the service bound to localhost. Browser session IDs separate jobs but do not authenticate users.

## Run without Docker

Use Python 3.13, Node.js 24, and npm. On macOS or Linux, run the following commands from the project root.

```sh
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
python app.py
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). Rebuild the frontend after editing the interface.

## Code layout

| Directory | Responsibility |
| --- | --- |
| `frontend/` | React and TypeScript interface for uploads, signal review, and downloads |
| `backend/` | FastAPI routes, session history, in-memory jobs, and export requests |
| `algorithm/` | Page rendering, grid estimation, lead separation, trace extraction, OCR, calibration, and signal export |

The main processing path starts in `backend/service.py`. It passes each upload to `analyze_document` in `algorithm/automatic.py`. The API health endpoint is `GET /api/v1/health`.
