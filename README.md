<img src="unraid/icon.png" width="96" alt="">

# plex-audiofix

Plex "Original quality" downloads copy the file as-is, and the offline player plays the **first**
audio track. This container makes your preferred-language track the first and default audio track
(MKV via mkvmerge, MP4 via ffmpeg; lossless remux, nothing re-encoded), with a web UI in the style of
Sonarr and Radarr to see and control it.

How it runs on its own:
- **New imports:** Sonarr/Radarr send a webhook, and the file is fixed seconds after import.
- **Everything else:** an hourly scan picks up new or changed files (the first run covers the whole library).
- **Seeding torrents:** files hardlinked to qBittorrent are left alone until the torrent is removed
  (qui share limits, cleanuperr, manual), then fixed on the next scan automatically.
- **Plex:** asked to rescan each fixed folder. Optional Discord, Telegram, ntfy or webhook notifications.

## Web UI
Open `http://<UNRAID-IP>:8787`. The first visit asks you to create the one account that protects it, so do
that right after installing.

- **Library:** posters or a table, search, and filters such as Needs fixing or Errors. Open a title to see every
  file's audio tracks in playing order.
- **Per title:** different preferred languages (for example Japanese for one anime), or stop monitoring it.
- **Per file:** pick which track plays first, correct a missing or wrong language tag, ignore the file, see its history.
- **Activity:** live progress, speed and time left for the current file, the queue, pause, cancel, and history.
- **Settings:** laid out like Sonarr: Media Management (root folders, dry run), Profiles (languages), Connect (Plex, the
  Sonarr/Radarr webhook, notifications), General (sign-in, API key, log level, backups) and UI (theme, dates).
- **System:** health, disk space, scheduled tasks you can run by hand, backups and logs.

Posters come from Plex, Jellyfin or Emby when connected, or from `poster.jpg` in the title's folder.

### Language ranking
Settings > Profiles holds a list you put in order by dragging. Each file's tracks are put in that order, skipping languages it
doesn't have; everything else follows in its old order. A root folder or a single title can have its own ranking. **Original
Language** stands for the language a title was made in, and needs Sonarr or Radarr to be connected. If a track doesn't say which
language it is, open the file (or use **Set Language** on the title) to write the right one into it.

### Monitoring
Works like Sonarr and Radarr: a filled bookmark on a title, season or episode means it is fixed automatically. New episodes
follow their season, and an upgraded file keeps the choice you made. **Select Titles** in the library changes many at once.

### Files with errors
Open the file and press **Check File**. It tells an empty, damaged or missing file apart from a permission or disk problem, and
clears the error if the file works. If it is broken and Sonarr or Radarr manages it, **Download a New Copy** has them delete it,
block that release and search again. This never happens on its own, and is refused for files that can be read.

## Install (Unraid template, recommended)
1. Create a GitHub repo named `plex-audiofix`, push this folder to `main`. The Actions workflow tests and builds
   `ghcr.io/<you>/plex-audiofix:latest` (and rebuilds weekly for security updates).
2. GitHub > your profile > Packages > plex-audiofix > Package settings > change visibility to **Public**
   (so Unraid can pull without a login).
3. Copy `unraid/my-plex-audiofix.xml` to
   `/boot/config/plugins/dockerMan/templates-user/` on the Unraid flash drive.
4. Docker tab > Add Container > Template: **plex-audiofix**. Leave Dry run = true, Apply.
5. Open the web UI, create your account, and look at Library > Needs fixing once the first scan is done.
   If it looks right, press **Turn off dry run**.

No GitHub? Copy the folder to `/mnt/user/appdata/plex-audiofix/src` and use `docker-compose.yml` with the
Compose Manager plugin (or `docker compose up -d --build`).

### Upgrading from the version without a web UI
Keep your container settings and `/config` folder. The first scan re-reads every file once (read only) to learn its
tracks. Existing Sonarr/Radarr webhooks keep working without a key; System shows a warning until you switch them to
the address with the key and turn on **Require API key**. The container runs as `PUID`:`PGID`, 99:100 unless you set them.

Unraid doesn't apply template changes to a container you already have. To add the icon and the WebUI menu entry, edit the
container, switch to Advanced View and set:
- Icon URL: `https://raw.githubusercontent.com/ty8447/plex-audiofix/main/unraid/icon.png`
- WebUI: `http://[IP]:[PORT:8787]/`

## Connect other apps
Settings > Connect takes an address and API key for each:
- **Plex, Jellyfin, Emby:** posters, and they read a file again after it was fixed.
- **Sonarr, Radarr:** original languages, reading fixed files again, and new copies of broken files.
- **Seerr** (also Jellyseerr and Overseerr): titles somebody requested are fixed first.

## Sonarr and Radarr webhook
In plex-audiofix, copy the address from Settings > Connect > Webhook. Then in Sonarr/Radarr: Settings > Connect > + > **Webhook**
- Name: `plex-audiofix`
- Triggers: **On Import**, **On Upgrade** (On Rename optional)
- URL: the copied address. If they share a custom Docker network, you can use `http://plex-audiofix:8787/api/webhook?apikey=...`
- Method: POST > Test > Save

Map `/data` the same way Sonarr/Radarr do (TRaSH layout: `/mnt/user/data` -> `/data`) and no path
mapping is needed. If they use `/tv` or `/movies`, set the path map to `/tv:/data/media/tv` and `/movies:/data/media/movies`.

## Security
- The app only reads, lists and changes files inside the root folders. Files elsewhere are refused, including through symbolic
  links, and removing a root folder erases its files from the library, queue and history at once. The container's own folders
  can't be root folders.
- For a limit the app itself can't cross, map only the folders it needs instead of all of `/data`, for example
  `/mnt/user/data/media/movies` -> `/data/media/movies`. Docker then hides everything else from it.
- It never runs as root unless you set `PUID=0`. The Unraid template and `docker-compose.yml` also make the container
  read-only and drop its privileges. For a container you already have, add this under Extra Parameters (Advanced View):
  `--read-only --tmpfs /tmp --security-opt=no-new-privileges:true --cap-drop=ALL --cap-add=CHOWN --cap-add=SETUID --cap-add=SETGID --cap-add=DAC_OVERRIDE --pids-limit=200`
- One account, password hashed with scrypt, sign-in attempts limited per address. Sessions are `HttpOnly`, `SameSite=Strict`
  cookies that you can end from Settings. Changing the password signs out every other device.
- Tokens, API keys and notification secrets are never sent back to the browser, and a saved one is only sent to the address it was
  saved for. Backups do contain them.
- The API key only opens the webhook and `GET /api/summary` (counts for dashboards such as Homepage, header `X-Api-Key`).
- Traffic on port 8787 is plain HTTP. To reach it from outside your network, use a VPN or put it behind an HTTPS reverse
  proxy (Nginx Proxy Manager, SWAG, Caddy) instead of forwarding the port, and set `TRUSTED_PROXIES` to the proxy's
  address so sign-in limits see real visitors and cookies are marked `Secure`.
- Forgot the password? `docker exec -it plex-audiofix python3 /app/audiofix.py reset-password`

## Settings
Container variables are the starting values. Anything you save in the web UI takes priority over its variable, and Settings
shows where the two differ. `NOTIFY_URL` is turned into a connection under Settings > Connect once. Ranking variables: `FOLDER_LANGUAGES` (`/data/media/anime=jpn,eng;/data/media/kids=spa`), `SAME_LANGUAGE` (file, most, fewest), `COMMENTARY_LAST`, `UNTAGGED_LANGUAGE`. Only in the container: `TZ`, `PUID`, `PGID`, `UMASK`, `TRUSTED_PROXIES`, `EXTENSIONS`,
`WEBHOOK_PORT` (0 = no web UI or webhook).

## Command line (optional)
```bash
docker exec plex-audiofix python3 /app/audiofix.py probe "/data/media/tv/Show/Season 01/ep.mkv"
docker exec plex-audiofix python3 /app/audiofix.py fix   "/data/media/tv/Show/Season 01/ep.mkv"
```
To prove it works, fix one file, delete the download on your phone, download it again, and play it in airplane mode.

## Notes
- The first real run rewrites every affected file (full read + write, parity writes). Let it run overnight, or pause it in Activity.
- Needs free space equal to the file being fixed. Every remux is verified before the original is replaced.
- Files whose preferred-language track isn't tagged (`und`) are left alone and listed under Language not found. Open one to
  pick the right track and tag it.
- Torrents you cross-seed forever never drop their hardlink. Turn off Wait for torrents to fix them
  anyway, at the cost of the seed copy and library copy using separate disk space.
- State: `/config/state.db`. Automatic backups go to `/config/backups` weekly and are kept for 28 days (Settings > General).
  To restore one: stop the container, delete `state.db`, `state.db-wal` and `state.db-shm`, unzip the backup there, start it again.

## Tests
```bash
docker build -t plex-audiofix .
docker run --rm -v "$PWD/tests:/app/tests:ro" --entrypoint python3 plex-audiofix -m unittest discover -s /app/tests -v
```
