# ☁️ Deployment: Momentum API on AWS EC2 (next to the other APIs)

> **Goal:** run this API and its worker on the same EC2 instance as SpendWise and the other APIs, at its own path:
> **`https://<domain>/momentum/`** (SpendWise: `/spendwise/`, Movie Explorer: `/movieexplorer/`, Evently: `/evently/`).
>
> **Stack:** git pull + Python venv + systemd + Nginx + HTTPS, the same scripts-over-SSH setup as the other APIs, plus Redis on the server. The instance itself and every concept are explained in SpendWise-APi's [docs/DEPLOY_EC2.md](https://github.com/MuhammadFaheemAkram/SpendWise-APi/blob/main/docs/DEPLOY_EC2.md). This page covers what's different for Momentum.

---

## 🏗 The picture

```
 phone ──HTTPS──► Nginx :443  (one site, one certificate: /etc/nginx/sites-available/apis)
                    ├─ /spendwise/...  ──► spendwise-api.service   127.0.0.1:8000
                    ├─ ...
                    └─ /momentum/...   ──► momentum-api.service    127.0.0.1:8004 ──┬─► Neon (Momentum DB)
                                           momentum-worker.service (arq jobs)  ─────┤
                                                                                     └─► Redis 127.0.0.1:6379, database 1
```

| File | Role |
|---|---|
| `deploy/ec2/setup_server.sh` | **Once per server:** packages (now with **Redis**, localhost only), swap and uv (skipped if another API already did them), the `momentum` user, clone + venv in `/opt/momentum/momentum-api`, the `var/exports` folder, secrets file, both systemd units, this API's Nginx path, first deploy. Safe to run again |
| `deploy/ec2/deploy.sh` | **Every deploy:** `git pull --ff-only` → `uv pip install -r requirements.txt` → `alembic upgrade head` → restart the API **and** the worker → wait for `/health` |
| `deploy/ec2/run.sh` | **One-off commands** with the server's settings, as the `momentum` user: seed demo data, backfill achievements, `alembic current` |
| `deploy/ec2/momentum-api.service` | systemd unit: `uvicorn app.main:app` on `127.0.0.1:8004 --root-path /momentum`, one process, restart on crash, sandboxed |
| `deploy/ec2/momentum-worker.service` | systemd unit: `arq app.jobs.worker.WorkerSettings` (notifications, exports, account deletion, nightly purge); 40 s to stop so running jobs can finish |
| `deploy/ec2/nginx-apis.conf` | The shared Nginx site (same file as in the other repos; whichever API is set up first creates it) |
| `deploy/ec2/nginx-location-momentum.conf` | This API's path: `/momentum/` → `127.0.0.1:8004` (`/etc/nginx/apis.d/momentum.conf`) |
| `deploy/ec2/momentum.env.example` | Template for `/etc/momentum/momentum.env` (`DATABASE_URL`, `PGSSLMODE`, `REDIS_URL`, `JWT_SECRET_KEY`, `METRICS_TOKEN`, `EXPORT_DIR`) |

**How the path works:** Nginx strips `/momentum` before passing the request on, so the API's routes don't change (`/momentum/api/v1/habits` reaches the app as `/api/v1/habits`). `--root-path /momentum` makes the URLs the app builds itself include the prefix: Swagger at `/momentum/docs` loads `/momentum/openapi.json`, and a finished export's `downloadPath` is `/momentum/api/v1/me/exports/<id>/file`.

**What runs, compared with docker-compose.yml:** the API (one process instead of two, for memory) and the worker. Neon replaces the `db` container, the server's Redis replaces `redis`, and `migrate` is a step of `deploy.sh`. The fake push provider (`push`) doesn't run: notifications are still created and listed in the app, but the push attempt fails and ends as `FAILED` until a real provider's URL is in `PUSH_PROVIDER_URL`.

---

## 🛠 Deploy it (once)

**0. Order matters on the existing server.** SpendWise must be on the shared site first (its `setup_server.sh` moves it from `/` to `/spendwise/`). This script checks and stops with that instruction if SpendWise still has its old site. On a fresh server it doesn't matter.

**1. A Neon database for Momentum** (its own project or database, not another API's). Copy its **direct** connection string (the host without `-pooler`).

**2. Log in and run the setup:**

```bash
ssh spendwise-ec2
curl -fsSLO https://raw.githubusercontent.com/MuhammadFaheemAkram/Momentum-APi/main/deploy/ec2/setup_server.sh
sudo bash setup_server.sh
```

It installs Redis if it isn't there yet (`redis-cli ping` → `PONG`), and reuses the shared site's domain and HTTPS certificate.

**3. Fill in the secrets:**

```bash
sudo nano /etc/momentum/momentum.env
```

- `DATABASE_URL`: Neon's URL **changed in two places**, because Momentum's async driver (asyncpg) refuses Neon's `?sslmode=require&channel_binding=require`:

  ```
  Neon gives:  postgresql://USER:PASSWORD@ep-xxxx.eu-central-1.aws.neon.tech/neondb?sslmode=require&channel_binding=require
  Use:         postgresql+asyncpg://USER:PASSWORD@ep-xxxx.eu-central-1.aws.neon.tech/neondb
  ```

  Keep `PGSSLMODE=require` (already in the file): asyncpg reads it, so every connection still uses TLS.
- `JWT_SECRET_KEY` and `METRICS_TOKEN`: generate each with the command in the file. `/momentum/metrics` answers only with `Authorization: Bearer <METRICS_TOKEN>`.
- `REDIS_URL` and `EXPORT_DIR` are already right for this server.

**4. First deploy:**

```bash
sudo bash /opt/momentum/momentum-api/deploy/ec2/deploy.sh
```

→ `Healthy: {"status":"ok","database":"ok"}` and the public URL. From your Mac: `https://<domain>/momentum/docs`, and `https://<domain>/momentum/ready` should say `"redis":"ok"`.

Optional, demo data: add `DEMO_USER_PASSWORD=...` to the env file, then `sudo bash /opt/momentum/momentum-api/deploy/ec2/run.sh scripts.seed_demo_data`.

---

## 🔁 Every deploy after that

Push to GitHub, then:

```bash
ssh spendwise-ec2 'sudo bash /opt/momentum/momentum-api/deploy/ec2/deploy.sh'
```

It only restarts `momentum-api` and `momentum-worker`; the other APIs keep running. A job cut off by the restart runs again later (they're all safe to repeat).

| Task | Command |
|---|---|
| Status | `sudo systemctl status momentum-api momentum-worker` |
| Live logs (API / worker) | `sudo journalctl -u momentum-api -f` / `sudo journalctl -u momentum-worker -f` |
| Restart without deploying | `sudo systemctl restart momentum-api momentum-worker` |
| Ready? (Postgres + Redis) | `curl -s http://127.0.0.1:8004/ready` |
| Jobs waiting in the queue | `redis-cli -n 1 zcard arq:queue` |
| Which migration the database is on | `sudo bash /opt/momentum/momentum-api/deploy/ec2/run.sh alembic current` |
| All APIs' paths | `ls /etc/nginx/apis.d/` |
| Memory with all APIs | `free -h` |

**The app:** the base URL for the EC2 server is `https://<domain>/momentum/`.
