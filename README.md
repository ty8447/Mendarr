<img src="unraid/icon.png" width="96" alt="">

# Mendarr

Mends the media you already have, next to Sonarr, Radarr and Seerr, with a web UI in the same style:
- **Audio order:** Plex "Original quality" downloads copy the file as-is, and the offline player plays the **first** audio track.
  Mendarr puts the tracks in the order of your languages (MKV via mkvmerge, MP4 via ffmpeg; lossless remux, nothing re-encoded).
- **Reported issues:** when someone reports a bad file in Seerr, it has Sonarr or Radarr download a different release and closes the
  issue once the new file is in place.
- **Primary language:** finds files that lack the language you want, and has Sonarr or Radarr replace them with a release that has it.
- **Broken files:** finds files that can't be read and can ask for a new copy.

How it runs on its own:
- **New imports:** Sonarr/Radarr send a webhook, and the file is fixed seconds after import.
- **Everything else:** an hourly scan picks up new or changed files (the first run covers the whole library).
- **Seeding torrents:** files hardlinked to qBittorrent are left alone until the torrent is removed
  (qui share limits, cleanuperr, manual), then fixed on the next scan automatically.
- **Plex:** asked to rescan each fixed folder. Optional notifications by email, Discord, Telegram, ntfy, Pushover, Slack and 14 other services.

## Web UI
Open `http://<UNRAID-IP>:8787`. The first visit asks you to create the one account that protects it, so do
that right after installing.

- **Library:** posters or a table, search, and filters such as Needs fixing, Errors or audio language. Open a title to see every
  file's audio tracks in playing order.
- **Tabs:** link Movies, TV Shows and tabs of your own to as many folders as you want, for example one for Broadway and one for
  Masterclass. Press **Tabs** in the library, or see Settings > Media Management. Without folders, Movies and TV Shows show
  everything of their kind. **Keep Separate** leaves a tab's titles out of those two. Library always shows everything.
- **Courses:** numbered lessons in numbered folders (`Course/2. Basics/1 Intro.mp4`) are one title with chapters.
- **Per title:** different preferred languages (for example Japanese for one anime), or stop monitoring it.
- **Per file:** pick which track plays first, correct a missing or wrong language tag, ignore the file, see its history.
- **Wanted:** single files that need fixing, wait for a torrent, lack your language or have errors, with actions for many at once. **Detect** under
  Language Not Found listens to every track, so a wrong label is found too.
- **Issues:** what people reported in Seerr, what is being done about it and what needs you.
- **Unlabeled Audio** (under Wanted): tracks that Plex shows as Unknown, with a suggested language and the reason for it. Press
  **Listen** to hear a short clip. Nothing is written until you set it. If only the label changes, a few bytes in the file are
  edited and checked, which takes a moment; files shared with a torrent get their own copy instead.
  **Detect** lets Mendarr listen: it averages up to 20 parts of 30 seconds from all over the file, skips music and silence, and
  lists the languages that score well, best first. When nobody speaks, it suggests **No Language**, the label for music only. Only clear results count as suggested. It runs on your own server with the
  small [whisper.cpp](https://github.com/ggml-org/whisper.cpp) model in the image, so no sound is sent anywhere.
  It listens to three files at once; **Detect at Once** under Settings > Media Management (advanced) changes that.
- **Activity:** live progress, speed and time left for the current file, pause, cancel, and history. Drag files in the queue to
  change their order, or select some (Shift selects a range) and move them to the top or bottom.
- **Settings:** laid out like Sonarr: Media Management (root folders, dry run), Profiles (languages), Connect (Plex, the
  Sonarr/Radarr webhook, notifications), General (host, security, proxy, logging, updates, backups) and UI (language, theme, dates).
- **System:** health, disk space, scheduled tasks you can run by hand, backups, updates, events and log files to download.

Press `?` for keyboard shortcuts.

Posters come from Plex, Jellyfin or Emby when connected, or from `poster.jpg` in the title's folder.

### Language of the interface
Settings > UI, or the icon next to your name: English, Spanish, French or German. **Auto** follows the browser. To add one, copy
`server/static/lang/es.json` to a file named after its code (such as `it.json`), and translate the texts on the right. Details of
errors, the event log and some messages are only in English.

### Language ranking
Settings > Profiles holds a list you put in order by dragging. Each file's tracks are put in that order, skipping languages it
doesn't have; everything else follows in its old order. A root folder or a single title can have its own ranking. **Original
Language** stands for the language a title was made in, and needs Sonarr or Radarr to be connected. If a track doesn't say which
language it is, open the file (or use **Set Language** on the title or under Wanted) to write the right one into it.

### Monitoring
Works like Sonarr and Radarr: a filled bookmark on a title, season or episode means it is fixed automatically. New episodes
follow their season, and an upgraded file keeps the choice you made. **Select Titles** in the library changes many at once.

### Finding your primary language
**Wanted > Primary Language** lists the movies and seasons without a track in the language at the top of their ranking (commentary
doesn't count). **Find**, for one, a selection or all, has Sonarr or Radarr search for a release that has it, download it and put it
in place of the file you have. Connect Sonarr and Radarr first; Mendarr recognizes files by their path, so the path map has to be right.
- A release is only used if it says it has the language, its quality and custom format score are at least as good as those of your
  file, and Sonarr or Radarr has no other objection. What was found and why nothing fit is listed per title.
- Your file is never deleted by Mendarr. It stays until Sonarr or Radarr has imported the new one.
- Names of releases are often wrong, so the new file is read when it arrives. If it doesn't have the language, the title is marked
  **Needs You**, and that release isn't used again.
- Files with unlabeled audio are left out, because that audio may be the language you want. Use **Detect** under Unlabeled Audio first.
- Settings > Profiles limits it to 50 searches a day and 3 downloads at once. **Find Automatically** goes through every monitored
  title by itself; it is off by default, and waits while dry run is on.
- If a language is set in the quality profile in Radarr, such as Original, Radarr refuses other releases. Set it to Any there. To keep
  Sonarr or Radarr from later upgrading to a release without your language, give the language a score with a custom format.

### Reported issues
Connect Seerr (or Jellyseerr or Overseerr) with Sonarr and Radarr, and open issues show up under **Issues**. Open one and choose
**Find Another Copy** or **Fix Audio Order**, or choose in Settings > Issues what happens when one comes in: only list it, ask
for approval, or repair it automatically.
- **Approvals** (under Issues, with a number in the menu): **Approve** goes ahead with the repair. **Reject** closes the issue and
  leaves the file alone; a reason is optional and is added to the issue in Seerr as a comment.
- **Rules** decide per issue, like the rules of a mailbox: for example, ask for approval when a season or whole show is reported or
  the files are larger than 50 GB, and repair the rest. They can look at the root folder, type, movie or show, title, who reported
  it, the description, and the number and size of the files. The first rule that fits decides; drag to change their order, and
  press **Try on Open Issues** to see what they would do. Something Mendarr doesn't know never fits a condition.
- **Daily Limit** holds back automatic repairs after a number of them in 24 hours.
- It searches for a release you didn't have yet, of at least the same quality, that replaces only what was reported.
- The file you have is never deleted. It stays until the new one is imported, and only then is the issue closed.
- An audio issue about a file whose tracks are just in the wrong order is solved without a download. While dry run is on, that waits for you.
- A report about a whole show waits for you, unless you allow it in Settings > Issues.
- After 3 searches without a result the issue is left to you.

For new issues to show up at once, copy the webhook address from Settings > Connect > Seerr into Seerr (Settings > Notifications >
Webhook) and turn on Issue Reported and Issue Reopened. Without it, Seerr is checked every 10 minutes.

### Files with errors
Open the file and press **Check File**. It tells an empty, damaged or missing file apart from a permission or disk problem, and
clears the error if the file works. If it is broken and Sonarr or Radarr manages it, **Download a New Copy** has them delete it,
block that release and search again. This never happens on its own, and is refused for files that can be read.

## Install (Unraid template, recommended)
1. Create a GitHub repo named `mendarr`, push this folder to `main`. The Actions workflow tests and builds
   `ghcr.io/<you>/mendarr:latest` (and rebuilds weekly for security updates).
2. GitHub > your profile > Packages > mendarr > Package settings > change visibility to **Public**
   (so Unraid can pull without a login).
3. Copy `unraid/my-mendarr.xml` to
   `/boot/config/plugins/dockerMan/templates-user/` on the Unraid flash drive.
4. Docker tab > Add Container > Template: **mendarr**. Leave Dry run = true, Apply.
5. Open the web UI, create your account, and look at Library > Needs fixing once the first scan is done.
   If it looks right, press **Turn off dry run**.

No GitHub? Copy the folder to `/mnt/user/appdata/mendarr/src` and use `docker-compose.yml` with the
Compose Manager plugin (or `docker compose up -d --build`).

## Connect other apps
Settings > Connect takes an address and API key for each. **Test All** checks every connection at once; notification services get a
test message.
- **Plex, Jellyfin, Emby:** posters, and they read a file again after it was fixed.
- **Sonarr, Radarr:** original languages, reading fixed files again, and new copies of broken files.
- **Seerr** (also Jellyseerr and Overseerr): reported issues, and titles somebody requested are fixed first.

## Sonarr and Radarr webhook
In Mendarr, copy the address from Settings > Connect > Webhook. Then in Sonarr/Radarr: Settings > Connect > + > **Webhook**
- Name: `mendarr`
- Triggers: **On Import**, **On Upgrade** (On Rename optional)
- URL: the copied address. If they share a custom Docker network, you can use `http://mendarr:8787/api/webhook?apikey=...`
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
- ffmpeg, mkvmerge and the language listener read files that came from the internet, so they run isolated (Landlock and seccomp).
  Each one reaches only the file it works on, and has no network, no keys and no hold on other programs. System > Status says
  whether your system supports all of it ("Media Tools Isolated"); file isolation needs Linux 5.13 or newer.
- A new installation can only be set up from the local network, so that a stranger can't claim it first.
- Root folders, backups, the API key and every security setting need the password again when it wasn't typed in the last 15
  minutes. A stolen session can't open the server further or download your keys.
- **On Security Event** in a notification warns about sign-ins from a new address, password guessing, a changed password and
  downloaded backups.
- One account, password hashed with scrypt, sign-in attempts limited per address. Easy passwords are refused. Sessions are `HttpOnly`, `SameSite=Strict`
  cookies that you can end from Settings. Changing the password signs out every other device.
- Tokens, API keys and notification secrets are never sent back to the browser, and a saved one is only sent to the address it was
  saved for. Backups do contain them.
- The API key only opens the webhook and `GET /api/summary` (counts for dashboards such as Homepage, header `X-Api-Key`).
- **Allowed Networks** (Settings > General, `ALLOWED_NETWORKS`) limits which devices get an answer at all, for example
  `192.168.1.0/24`. Include Sonarr, Radarr and Seerr. If you lock yourself out, run
  `docker exec mendarr python3 /app/mendarr.py reset-access`.
- **Trusted Proxies** (`TRUSTED_PROXIES`) are the only ones believed about who is visiting. Entering everyone is refused.
- **Certificate Validation** is on for everything. It can only be turned off for addresses in your own network.
- An outgoing **Proxy** only carries https, as a sealed tunnel, so it never sees a key. Your own network is always reached directly.
- **Log files** (`/config/logs`) leave out keys and passwords, and forget files of a root folder that you remove.
- **Backup Folder** can't be a media folder, because backups contain keys.
- **Allowed Hosts** (Settings > General, `ALLOWED_HOSTS`) limits the names and addresses the app answers to, which stops other web
  sites from posing as it. Include the ones Sonarr and Radarr use for the webhook.
- Once a day it asks GitHub whether there is a newer version. Turn that off with **Check for Updates** (`CHECK_UPDATES=false`).
- Traffic on port 8787 is plain HTTP. To reach it from outside your network, use a VPN or put it behind an HTTPS reverse
  proxy (Nginx Proxy Manager, SWAG, Caddy) instead of forwarding the port, and set **Trusted Proxies** to the proxy's
  address so sign-in limits see real visitors and cookies are marked `Secure`.
- Forgot the password? `docker exec -it mendarr python3 /app/mendarr.py reset-password`

## Settings
Container variables are the starting values. Anything you save in the web UI takes priority over its variable, and Settings
shows where the two differ. `NOTIFY_URL` is turned into a connection under Settings > Connect once. Ranking variables: `FOLDER_LANGUAGES` (`/data/media/anime=jpn,eng;/data/media/kids=spa`), `SAME_LANGUAGE` (file, most, fewest), `COMMENTARY_LAST`, `UNTAGGED_LANGUAGE`. Only in the container: `TZ`, `PUID`, `PGID`, `UMASK`, `EXTENSIONS`,
`BIND_ADDRESS`, `WEBHOOK_PORT` (0 = no web UI or webhook).

Other variables, named after their setting: `SET_PERMISSIONS`, `CHMOD_FILES`, `CHOWN_GROUP`, `MIN_FREE_SPACE_GB`, `URL_BASE`, `INSTANCE_NAME`, `APPLICATION_URL`,
`SESSION_HOURS`, `SESSION_DAYS`, `LOGIN_ATTEMPTS`, `PROXY_ENABLED`, `PROXY_HOST`, `PROXY_PORT`, `PROXY_USERNAME`, `PROXY_PASSWORD`, `PROXY_IGNORED`,
`LOG_SIZE_LIMIT`, `BACKUP_FOLDER`, `UI_LANGUAGE`.

## Command line (optional)
```bash
docker exec mendarr python3 /app/mendarr.py probe "/data/media/tv/Show/Season 01/ep.mkv"
docker exec mendarr python3 /app/mendarr.py fix   "/data/media/tv/Show/Season 01/ep.mkv"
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
docker build -t mendarr .
docker run --rm -v "$PWD/tests:/app/tests:ro" --entrypoint python3 mendarr -m unittest discover -s /app/tests -v
```
