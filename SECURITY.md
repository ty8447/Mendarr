# Security policy

## Reporting a problem
Please don't open a public issue. Use **Security > Report a vulnerability** on
[GitHub](https://github.com/ty8447/mendarr/security/advisories/new) instead, with the version (System > Status) and the steps
that show the problem. Leave out your own keys, addresses and file names.

## Supported versions
Only the newest version gets fixes. The image is rebuilt every week, so that it includes updates to Alpine, ffmpeg and MKVToolNix.

## Using Mendarr safely
- Don't forward its port to the internet. Use a VPN such as WireGuard or Tailscale, or a reverse proxy with https and a sign-in of its own.
- Start the container with the limits from the Unraid template or `docker-compose.yml`: read-only, without extra privileges.
- Map only the folders with your media instead of the whole server.
- Choose a password you use nowhere else, and turn on **On Security Event** for a notification in Settings > Connect.
- Fill in **Allowed Networks** and **Allowed Hosts** in Settings > General if only some devices need it.

## If you think someone got in
1. Cut it off from the internet: close the forwarded port, or stop the reverse proxy.
2. Run `docker exec -it mendarr python3 /app/mendarr.py reset-password`. This signs everyone out.
3. Replace the keys it knew: the API key in Settings > Connect, your Plex token (sign out of all devices at plex.tv), and the API keys of
   Sonarr, Radarr, Seerr, Jellyfin and Emby, and of your notifications.
4. System > Log Files shows who signed in and what was changed.

## Some things it is built to withstand
| If this goes wrong | this limits it |
|---|---|
| A manipulated video takes over ffmpeg or mkvmerge | The program reaches one file, and no network, keys or other programs |
| A web site tries to use your browser | Strict cookies, a required header, and refusal of requests from other sites |
| Someone gets hold of your session | Security settings, root folders, keys and backups need the password; sessions end by themselves |
| Someone guesses passwords | Waiting times per address or network, slow hashing, and a notification |
| The database leaks | Passwords and sessions are stored as hashes. Keys of other apps are readable in it, so replace them |
| Mendarr itself is taken over | No root, no privileges, a read-only container, and only the folders you mapped |
