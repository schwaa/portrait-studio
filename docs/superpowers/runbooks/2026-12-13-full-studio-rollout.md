# Full Studio rollout

Do these in order. Do not push. Do not edit `/home/browe/generalchannel/scratch/imagebot/full-studio`. That worktree stays on `feat/full-studio` until the live tree is merged.

Checked against `config.example.toml` and `load_remote`: `[remote]` keys are `port` (integer, not the local port 8091), `host` (IPv4 string, default `0.0.0.0`), `remote_hosts` (non-empty list of `host:port` strings), `frame_ancestors` (non-empty list of `http`/`https` origins; an empty list is rejected), `secure_cookie` (boolean, default false), `allow_settings` (boolean, default false), `secret_env_file` (path string). The secret is not a config key.

## 1. Signing secret

Add `PORTRAIT_STUDIO_TICKET_SECRET` to `/home/browe/.hermes/profiles/general/.env`. The file must stay mode `0600`. The value must be at least 32 characters. `openssl rand -hex 32` writes 64 hex characters. Do not print the file or the value.

Rotating `PORTRAIT_STUDIO_TICKET_SECRET` later invalidates every ticket and session. Restart both Portrait Studio and ImageBot after changing it. Restarting only one leaves the other side on the old value.

The check below runs in a subshell. A failed check stops that step. It does not close the interactive shell.

```bash
(
set -e
cd /home/browe/.hermes/profiles/general
test "$(stat -c '%a' .env)" = 600
if grep -q '^PORTRAIT_STUDIO_TICKET_SECRET=' .env; then
  echo 'PORTRAIT_STUDIO_TICKET_SECRET is already set; do not append a second line' >&2
  false
fi
printf 'PORTRAIT_STUDIO_TICKET_SECRET=%s\n' "$(openssl rand -hex 32)" >> .env
chmod 600 .env
)
```

## 2. Portrait Studio `[remote]` table

`/home/browe/generalchannel/projects/portrait-studio/config.toml` has no `[remote]` table. Append this block. Do not put the secret in the file. A failed check stops the subshell only.

```bash
(
set -e
cd /home/browe/generalchannel/projects/portrait-studio
if grep -q '^\[remote\]' config.toml; then
  echo '[remote] is already present; do not add a second table' >&2
  false
fi
cat >> config.toml << 'EOF'

[remote]
port = 8092
host = "0.0.0.0"
remote_hosts = ["therowebots.com:8081"]
frame_ancestors = ["http://therowebots.com:8080"]
secret_env_file = "/home/browe/.hermes/profiles/general/.env"
allow_settings = false
secure_cookie = false
EOF
)
```

## 3. ImageBot public URL

Add the browser-visible origin to the live `runtime.conf`. This is not a secret. Do not use port 8090 or 8092 here.

`runtime.conf` is tracked in ImageBot's git. This append leaves `/home/browe/generalchannel/imagebot` dirty. Leave that line uncommitted through the merge in step 5. `feat/full-studio` does not touch `runtime.conf`, so a dirty working tree does not block `git merge --ff-only`. Do not commit it before step 5: live `master` is the merge-base, and a commit on `master` before the fast-forward makes `--ff-only` fail. Do not discard the line.

```bash
(
set -e
if grep -q '^PORTRAIT_STUDIO_PUBLIC_URL=' /home/browe/generalchannel/imagebot/runtime.conf; then
  echo 'PORTRAIT_STUDIO_PUBLIC_URL is already set; do not append a second line' >&2
  false
fi
printf 'PORTRAIT_STUDIO_PUBLIC_URL=http://therowebots.com:8081\n' >> /home/browe/generalchannel/imagebot/runtime.conf
)
```

## 4. Router forward

On the router, add a TCP forward: external port 8081 to this host's LAN address `192.168.5.161` (`eno1`) port 8092. That LAN address must be a DHCP reservation or a static address. If DHCP hands out a different address, the forward misses this host. Do not change the existing 8080 forward.

## 5. Merge locally

Both branches fast-forward onto their base as of this runbook (`main`..`feat/remote-session`, `master`..`feat/full-studio`). `--ff-only` stops if that is no longer true. Do not push.

Portrait Studio, in the checkout the service runs:

```bash
cd /home/browe/generalchannel/projects/portrait-studio
git switch main
git merge --ff-only feat/remote-session
```

ImageBot, in the live tree only. `imagebot-pwa.service` runs `/home/browe/generalchannel/imagebot` on `master`. Leave the worktree `/home/browe/generalchannel/scratch/imagebot/full-studio` on `feat/full-studio`. Do not merge, switch, or edit it. A dirty `runtime.conf` from step 3 does not block `--ff-only`. Leave it uncommitted. Do not commit it before this merge.

```bash
cd /home/browe/generalchannel/imagebot
git merge --ff-only feat/full-studio
```

If the owner wants the public URL tracked, commit `runtime.conf` only after that merge completes. Do not discard the line.

## 6. Restart

These are user units, not system units. Restart Portrait Studio first, then ImageBot.

A bad `[remote]` table, or a secret shorter than 32 characters, makes `portrait-studio.service` exit and restart-loop. That takes the local port down too, so the native Studio tab stops with it. If the service does not stay up, read the error, then roll back (section 9):

```bash
journalctl --user -u portrait-studio -n 20 --no-pager
```

Rotating `PORTRAIT_STUDIO_TICKET_SECRET` needs a restart of both Portrait Studio and ImageBot.

```bash
systemctl --user restart portrait-studio.service
systemctl --user restart imagebot-pwa.service
```

## 7. Checks from this host

`http://127.0.0.1:8091/api/people` must print `200`.

```bash
curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8091/api/people
```

The remote port checks `Host` before the session. A request to `127.0.0.1:8092` sends `Host: 127.0.0.1:8092`, which is not in `remote_hosts`, so this command prints `403`, not `401` and not `200`:

```bash
curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8092/api/people
```

`403` means the allowlist refused the host. `200` means the remote port is open without that check; stop and roll back.

The session check itself is a missing cookie on an allowed host. This prints `401`:

```bash
curl -s -o /dev/null -w '%{http_code}' -H 'Host: therowebots.com:8081' http://127.0.0.1:8092/api/people
```

## 8. Phone checks

On the phone, close the PWA and open `http://therowebots.com:8080` again (pull to refresh or reload if it is in a browser tab) so the new shell loads. Do not wait for an **Update ready** button: that prompt only exists after a service worker registers, and browsers do not register one on plain HTTP at a public address, so it will not appear here. Until the page reloads the Studio tab has no **Full Studio** button.

Then open `http://therowebots.com:8080`. Do not open the PWA by the LAN address or the tailnet name. A different host name is a different site, and the session cookie will not stay signed in. The native Studio tab still works from any address.

Log in. On the Studio tab, open **Full Studio** (next to **New character**). Then:

- search
- open a character
- open photos, looks, and poses
- upload a photo
- open the video-frame dialog
- download a package
- expired session: the frame shows "Session expired. Close Full Studio and open it again." Close Full Studio and open it again. A new ticket signs in. The session lasts 8 hours; a missing cookie shows the same page.

Package import uses a folder picker and does not work on an iPhone. The check is a download, not an import.

Settings links on the phone show "Settings are not available in Full Studio." That is the block in section 10, not a failed sign-in.

## 9. Rollback

Remove the `[remote]` table from `/home/browe/generalchannel/projects/portrait-studio/config.toml` and the `PORTRAIT_STUDIO_PUBLIC_URL` line from `/home/browe/generalchannel/imagebot/runtime.conf`. Restart Portrait Studio, then ImageBot. The remote port disappears. The native tab keeps working.

```bash
python3 - << 'PY'
from pathlib import Path
path = Path('/home/browe/generalchannel/projects/portrait-studio/config.toml')
text = path.read_text(encoding='utf-8')
marker = '\n[remote]\n'
start = text.find(marker)
if start == -1:
    raise SystemExit('no [remote] table to remove')
if text.find('\n[', start + len(marker)) != -1:
    raise SystemExit('[remote] is not the last table; delete it by hand')
path.write_text(text[:start].rstrip() + '\n', encoding='utf-8')
PY
sed -i '/^PORTRAIT_STUDIO_PUBLIC_URL=/d' /home/browe/generalchannel/imagebot/runtime.conf
systemctl --user restart portrait-studio.service
systemctl --user restart imagebot-pwa.service
```

`curl` to `http://127.0.0.1:8092/api/people` fails to connect. `curl` to `http://127.0.0.1:8091/api/people` still prints `200`. The secret line and the router forward can stay: nothing reads the secret without the table, and 8081 reaches a closed port. Remove the forward if you do not want that port published.

## 10. Cleartext and settings

The connection is cleartext HTTP. Nothing on 8081 or 8092 is TLS. An observer on the path (the router, the network between the phone and this host) can read the ticket, the `ps_session` cookie, and the pages and photos in the frame, and can reuse a captured cookie as that session until it expires (8 hours). The signing secret does not cross that path. It stays in the env file on this host.

`allow_settings = false` blocks the remote port: 403 for `/studio`, `/workflows`, and `/vision`; 403 for `/api/settings/` except `POST /api/settings/vision/backfill`; 403 for every method on `/api/studio/config` and `/api/studio/test`. Those pages stay available on the desktop at `http://127.0.0.1:8091` only. The local port is never blocked.
