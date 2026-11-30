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
5. `mkdir -p config www /data/screenshots && chown 1000:1000 config /data/screenshots` (the API runs as user 1000),
   `docker compose up -d --build`, then
   `docker compose exec api python -m app.cli create-admin --email you@company.com --name "Owner" --role owner`.
6. Host nginx:

   ```bash
   cp nginx/host-monitor.conf.example /etc/nginx/conf.d/monitor.kjsindia.com.conf
   nginx -t && systemctl reload nginx
   certbot --nginx -d monitor.kjsindia.com --redirect
   ```

7. Check: `https://monitor.kjsindia.com/api/health` answers, `https://monitor.kjsindia.com/api/crm/live-status` gives 404.
