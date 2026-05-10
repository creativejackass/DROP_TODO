# Drop TODO

Small FastAPI file-share app: temporary uploads, share links, optional password, admin panel, invite-token upload access, folder paths, and safe media previews.

## Setup

```powershell
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python app.py create-admin admin
python app.py --host 0.0.0.0 --port 9080
```

Open `http://localhost:9080`.

## Config

- `PORT=9080`
- `BASE_URL=http://localhost:9080`; admin panel can override generated links with a public domain URL
- `APP_SECRET`: set to long random string before real use
- `DATA_DIR=./data`
- `MAX_UPLOAD_BYTES=32212254720`
- `DEFAULT_EXPIRY_DAYS=7`
- `MAX_EXPIRY_DAYS=10`
- `LOGIN_RATE_LIMIT_ATTEMPTS=6`
- `LOGIN_RATE_LIMIT_WINDOW_SECONDS=300`
- `COOKIE_SECURE=true` only when serving over HTTPS
- `TRUSTED_HOSTS=yourdomain.com,localhost,127.0.0.1` for live use

## Security Notes

- Admin passwords and share passwords use Argon2 hashes.
- Invite/share/upload tokens are random and unguessable.
- Uploaded files are stored outside static routes and downloaded as attachments.
- Image, video, audio, and PDF previews are served inline; SVG/HTML/unknown files stay download-only.
- Admin forms use CSRF tokens.
- Login is capped by IP and username; unlock and upload-init routes are also rate limited in memory.
- Public upload mode is off by default. Admin can enable it in control panel.
- Public internet use should be behind HTTPS.

## Maintenance

Run cleanup manually:

```powershell
python app.py cleanup
```

Expired transfers are also cleaned hourly while server runs.

## Reverse Proxy

Run app locally:

```powershell
python app.py --host 0.0.0.0 --port 9080
```

Point reverse proxy to:

```text
http://127.0.0.1:9080
```

For a public HTTPS domain:

- In admin panel, set Public domain URL to `https://yourdomain.com`.
- In `.env`, set `COOKIE_SECURE=true`.
- In `.env`, set `TRUSTED_HOSTS=yourdomain.com,localhost,127.0.0.1`.
- Set reverse-proxy upload/body limit above 30GB.
- Keep proxy buffering/timeouts large enough for long uploads.
