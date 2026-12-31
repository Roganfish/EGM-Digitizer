# Development plan

## Done

- [x] Reorganized into the lab's app layout: `backend/`, `frontend/`, `docker/{dev,prod}`, `docs/`, `cli.sh`
- [x] Backend tests over the three example files and the API's error cases

## Before publishing to egm.digitizer.hitslab.app

Decisions:

- [x] **Who may use it.** People given a password (nginx basic auth).
- [ ] **Patient data.** Device reports often carry names, dates of birth or record numbers. Confirm with
      IRB/OIT whether the hosted app may receive them; if not, say so on the upload screen.
- [ ] **License.** The repository is public and has none, so others may not legally reuse the code.
      Agree on one with the code's author.
- [ ] Create the accounts: `./cli.sh prod user add <name>`.

Engineering:

- [x] Expire unused jobs and cap what is held in memory
- [x] Rate-limit requests and submissions
- [x] Fix the defects found in the pre-deployment review
- [ ] Add a Content-Security-Policy header
- [ ] Add a short privacy and research-use notice to the interface

## Open from the pre-deployment review

Affects how results are read, so decide with the code's author:

- [ ] Skipped pages are returned by the API (`ignored_pages`) but the interface never shows them.
- [ ] A page without its own calibration pulse takes the scale of another page and shows as "Calibrated to
      mV" with no note. Show where the scale came from.
- [ ] Downsampling has no anti-alias filter: at 125 Hz a PNG example lost 29% of a beat peak (5% at 250 Hz).

Other:

- [ ] Downloads need Chrome or Edge (`showSaveFilePicker`); Firefox and Safari get an error.
- [ ] A large batch still runs one document at a time under one lock, keeps its page images until the
      document ends, and cannot be cancelled. A 30-page PDF took 150 s.

## Later

- [ ] Browser tests for upload, review and download
- [ ] Tests for the other PDF layouts (`pdf_panels.py`, `pdf_chart_geometry.py` are little covered)
