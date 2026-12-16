# Deploy on the VPS (shared with the CRM)

The host nginx owns ports 80/443 and the certificates. Monitoring listens on `127.0.0.1:8081` only.

1. DNS: an A record `monitor.kjsindia.com` -> the VPS.
2. `docker network create kjs_mon` (once; the CRM backend joins it too).
3. `cp .env.example .env` and fill it in. Two keys must match the CRM's `.env`:

   | Here | CRM |
   |---|---|
   | `CRM_API_KEY` | `MONITORING_FEED_KEY` |
   | `CRM_INBOUND_API_KEY` | `MONITORING_API_KEY` |

4. Dashboard: `cd ../dashboard && npm ci && npm run build`, then copy `dist/*` to `deploy/www/`.
5. `mkdir -p config www /data/screenshots /data/backups && chown 1000:1000 config /data/screenshots && chmod 700 /data/backups`
   (the API runs as user 1000),
   `docker compose up -d --build`, then
   `docker compose exec api python -m app.cli create-admin --email you@company.com --name "Owner" --role owner`.
6. Host nginx:

   ```bash
   cp nginx/host-monitor.conf.example /etc/nginx/conf.d/monitor.kjsindia.com.conf
   nginx -t && systemctl reload nginx
   certbot --nginx -d monitor.kjsindia.com --redirect
   ```

7. Check: `https://monitor.kjsindia.com/api/health` answers, `https://monitor.kjsindia.com/api/crm/live-status` gives 404.

## Backups

What has to survive the loss of this server:

| What | Where | How |
|---|---|---|
| The database | `/data/backups/monitoring-*.dump` | the `backup` service, every night at 21:00 UTC (02:30 IST); the last 14 are kept |
| Screenshots (encrypted) | `/data/screenshots` | copy the folder |
| The screenshot key | `SCREENSHOT_KEY` in `deploy/.env` | keep it **apart** from the screenshots (a password manager). Without it no screenshot can be opened; with it, anyone holding the copied pictures can open them |
| The other secrets and the config | `deploy/.env`, `deploy/config/monitoring.yaml` | with the key |

The dumps on this server only help if the database is damaged, not if the server is lost. **Copy them off the server
every day**, from another machine (it pulls, so this server holds no login to it), for example a cron job at 04:00:

```bash
rsync -a --chmod=D700,F600 vps:/data/backups/ /srv/kjs-monitor/backups/
rsync -a vps:/data/screenshots/ /srv/kjs-monitor/screenshots/
```

The backup log: `docker compose logs backup` (`backup: wrote ...` every night, `pg_dump FAILED` otherwise).
A backup right now (for example before an upgrade), not counted in the 14:

```bash
docker compose exec backup sh -c 'pg_dump -Fc -f /backups/manual-$(date -u +%Y%m%d-%H%M%S).dump'
```

### Restore

```bash
docker compose stop api scheduler                       # nothing writes meanwhile
docker compose exec backup pg_restore -d monitoring --clean --if-exists --no-owner /backups/monitoring-YYYYMMDD-HHMMSS.dump
docker compose start api scheduler                      # migrations run on start (alembic upgrade head)
```

On a new server: install as above with the **same** `.env` (above all the same `SCREENSHOT_KEY` and
`POSTGRES_PASSWORD`), copy the dump into `/data/backups/` and the pictures into `/data/screenshots/`
(`chown -R 1000:1000 /data/screenshots`), `docker compose up -d postgres backup`, restore as above, then
`docker compose up -d`.

### Restore drill (once a month)

Restores the newest dump into a scratch database next to the real one and counts some rows:

```bash
docker compose exec backup sh -c '
  f=$(ls -1t /backups/monitoring-*.dump | head -1) && echo "$f" &&
  createdb monitoring_drill && pg_restore -d monitoring_drill --no-owner "$f" &&
  psql -d monitoring_drill -c "select count(*) as employees from employees" -c "select max(started_at) as last_activity from activity_events";
  dropdb monitoring_drill'
```

Also open one copied screenshot with the saved key (restore it on a test machine and view it in the dashboard).
