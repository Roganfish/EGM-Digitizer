# Deployment

Production is two containers: nginx (web app and `/api` proxy) and the API. Only nginx is reachable from
outside. No secrets or database are needed.

## Local

```bash
./cli.sh prod up       # http://localhost:8473
./cli.sh prod smoke    # digitizes the PNG example through the running stack
./cli.sh prod down
```

Settings are in `docker/prod/.env`, created from `.env.example` on first use.

## Public: https://egm.digitizer.hitslab.app

The site is public: there is no sign-in, so anyone can upload. Job expiry, server-wide caps and nginx rate
limits bound the load; see [architecture.md](architecture.md) for the values.

The lab server runs `nginx-proxy` with `acme-companion` on the Docker network `smart_network`.
DNS for `egm.digitizer.hitslab.app` points to it, and the proxy's request-size limit is already above the
app's 250 MB batch limit.

1. In `docker/prod/.env`, set `SITE_HOST=egm.digitizer.hitslab.app`.
2. `./cli.sh prod up`. With `SITE_HOST` set, the script adds `docker-compose.proxy.yml`: the web container
   publishes no host port, joins the proxy network, and gets a Let's Encrypt certificate.
3. `./cli.sh prod smoke` checks the public address.

To take it offline: `./cli.sh prod down`.

## Operating notes

- A restart or redeploy drops all jobs and results (they are held in memory). Unused jobs expire after an
  hour; limits are set in `docker/prod/.env` and listed in [architecture.md](architecture.md).
- The API container is capped at `API_MEM_LIMIT` (default 4 GB). Going over it restarts the container.
- Keep one API process; see [architecture.md](architecture.md).
- Logs: `./cli.sh prod logs`.
