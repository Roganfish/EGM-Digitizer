# Development plan

## Done

- [x] Reorganized into the lab's app layout: `backend/`, `frontend/`, `docker/{dev,prod}`, `docs/`, `cli.sh`
- [x] Backend tests over the three example files and the API's error cases

## Before publishing to egm.digitizer.hitslab.app

Decisions:

- [ ] **Who may use it.** There is no sign-in. Choose: open to anyone, campus/VPN only, or a password.
- [ ] **Patient data.** Device reports often carry names, dates of birth or record numbers. Confirm with
      IRB/OIT whether the hosted app may receive them; if not, say so on the upload screen.
- [ ] **License.** The repository is public and has none, so others may not legally reuse the code.
      Agree on one with the code's author.

Engineering:

- [ ] Expire old jobs and cap the total held in memory. The 20-job limit is per session ID, which the
      client chooses, so it does not bound the server.
- [ ] Rate-limit job submission in `docker/prod/nginx.conf`.
- [ ] Add a Content-Security-Policy header.
- [ ] Add a short privacy and research-use notice to the interface.

## Later

- [ ] Browser tests for upload, review and download
- [ ] Unit tests for the algorithm modules
