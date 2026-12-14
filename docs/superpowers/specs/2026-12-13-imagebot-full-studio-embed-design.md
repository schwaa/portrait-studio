# Full Portrait Studio inside the ImageBot PWA (embedded)

Status: design for approval. Date: 2026-12-13. Follows `2026-12-13-imagebot-studio-tab-design.md` (step one, merged).

## Intent

The owner wants everything Portrait Studio does on the desktop to be usable from the ImageBot phone PWA, as the same screens, as if Portrait Studio were embedded. That includes searching characters, opening a character, and seeing its original photos, saved looks and poses (reference sets), plus editing, sheets, casting, batches and the rest. The PWA shows Portrait Studio's own pages; it does not reimplement them.

Portrait Studio and ImageBot stay two independent code bases and Git repositories. They share two documented network contracts and nothing else: the step-one client API contract, and the session-ticket protocol below.

## Goals

- A **Full Studio** view in ImageBot's Studio tab that fills the PWA with Portrait Studio's own pages in an iframe.
- Every Portrait Studio page and action works there, unchanged.
- The ImageBot login is the only login the owner uses. Opening Full Studio mints a short-lived ticket that signs the iframe in.
- The ImageBot token and saved password (origin-wide `localStorage`) stay unreadable to Portrait Studio's scripts.

## Non-goals

- Rebuilding any Portrait Studio feature natively in ImageBot.
- Making Portrait Studio's pages phone-optimised. They are shown as they are; layout fixes come after the owner sees them on the phone.
- HTTPS, certificates or the router. The owner runs ImageBot over plain HTTP behind a port forward and has said that is theirs to manage.
- Send to Studio from the gallery and export back (a later step, reuses the step-one proxy).
- Changing how ImageBot stores its own token.

## Anti-goals

- Portrait Studio's scripts able to read ImageBot's token or password.
- Anything reaching Portrait Studio's remote port without a valid session, including from the tailnet or the LAN.
- A loopback or source-address exemption on the remote port.
- ImageBot importing, reading or editing any Portrait Studio file, or the reverse.

## Constraints

- **Cleartext.** The PWA is `http://therowebots.com:8080`. Tickets and the session cookie cross the internet unencrypted, so anyone on the path can take a session. The owner has accepted this. Cookies are therefore not `Secure`. The design must still work if the owner later adds HTTPS (cookie flag becomes configurable).
- **Separate origin.** Portrait Studio's remote listener is on the same host name and a different port, for example `http://therowebots.com:8081`. A different port is a different origin, so `localStorage` is isolated. It is the same site, so a `SameSite=Lax` cookie is sent inside the iframe.
- **Router.** The owner adds a forward from the external port (proposed 8081) to this host's remote port (proposed 8092). Neither repository touches the router.
- **Secrets.** One shared signing secret, read by both services from `/home/browe/.hermes/profiles/general/.env` under the variable name `PORTRAIT_STUDIO_TICKET_SECRET` (mode 0600, never in Git, logs or docs). ImageBot reads it with its existing credential loader (`required=False`); Portrait Studio reads only that key (see below). The owner adds the variable; no value is written by this work.
- Portrait Studio's existing local listener (`127.0.0.1:8091`) behaves exactly as today. That keeps step one's proxy, the desktop browser and every current test unchanged.
- ImageBot listens on 8090; the browser-visible origin is `http://therowebots.com:8080` (the router forward). `frame_ancestors` and `PORTRAIT_STUDIO_PUBLIC_URL` use browser-visible origins, never 8090.
- **Same hostname only.** The `SameSite=Lax` cookie works only when ImageBot is opened at `therowebots.com`. Opening the PWA through the LAN IP or the tailnet address makes the iframe cross-site and Full Studio will not stay signed in there. The native tab works from any address.
- **iOS limit.** Package import uses a folder picker (`webkitdirectory`, `index.html:78`) with no file fallback, so it will not work on an iPhone. Everything else uses ordinary file inputs.
- **Secret loading.** Portrait Studio reads only `PORTRAIT_STUDIO_TICKET_SECRET` from the `.env` file (path in its config) and ignores every other line. It does not use `EnvironmentFile=` for the whole file, so the General credentials never enter its environment.

## Approaches

| | Design | Verdict |
|---|---|---|
| A | Proxy everything under a path prefix on ImageBot's origin | Rejected. Same origin as ImageBot, so an iframe's scripts could read the token and saved password, and every root-relative URL in Portrait Studio breaks. |
| B | Rewrite Portrait Studio's HTML/JS inside the proxy | Rejected. Fragile. |
| **C** | **Portrait Studio on its own origin (second port on the same host), authenticated by a ticket, framed by ImageBot** | **Chosen.** Real isolation, no path rewriting, no change to the local listener. |
| D | Rebuild each feature natively | Rejected. Duplicated code, and not "the exact application". |

## Design

### Portrait Studio

1. **Two listeners, one process, one app.** The existing local listener is unchanged. When `--remote-port` and the secret are configured, the process also serves the same app on a second socket (bound to `--remote-host`, default `0.0.0.0`, because auth is enforced on that port). One process matters: the library locks are in-process.
2. **Port-keyed authentication.** A middleware reads the listening port from the request scope. On the local port nothing changes. On the remote port every request except `GET /session` must carry a valid `ps_session` cookie, otherwise 401. Browser navigations get a short HTML page ("Session expired. Close Full Studio and open it again."); API calls get JSON. There is no source-IP rule anywhere.
3. **Host allowlist for the remote port.** New config `remote_hosts` (full `Host` values including external port, for example `therowebots.com:8081`). The remote port accepts only those. The local port keeps today's pattern. With no `remote_hosts`, the remote listener does not start.
4. **Ticket exchange: `GET /session?ticket=<t>&next=<path>`** on the remote port only. Ticket format and verification are specified in `contracts/session-ticket-v1.md` with test vectors. A ticket is valid for 30 s, single use (an in-memory nonce set), audience `portrait-studio`, signed with HMAC-SHA256 over a canonical string. On success it sets `ps_session` (stateless, signed, 8 hour lifetime, `HttpOnly`, `SameSite=Lax`, `Path=/`, `Secure` only if configured) and redirects to `next`. `next` must start with `/`, must not start with `//`, and must contain no backslash or control character; anything else becomes `/`. The route replies with `Cache-Control: no-store` and `Referrer-Policy: no-referrer`, and the access log never records the `ticket` query value (access log off for that route or the value redacted). Failures return one generic 401 and count toward a rate limit (10 per minute per client address, in memory).
5. **Framing.** On the remote port the CSP `frame-ancestors` lists the configured ImageBot origins (`frame_ancestors`, for example `http://therowebots.com:8080`). The local port keeps `frame-ancestors 'none'`. Nothing else in the CSP changes.
6. Rotating `PORTRAIT_STUDIO_TICKET_SECRET` invalidates every ticket and session. That is the revocation mechanism. There is no per-session logout; the nonce set resets on restart, which the 30 s lifetime makes acceptable.
7. **Config.** A `[remote]` table in `config.toml` holds `port`, `host` (default `0.0.0.0`, with its own validator because the local `--host` rule rejects it), `remote_hosts`, `frame_ancestors`, `secure_cookie` (default false) and `secret_env_file`. The host check, CSP and 401 page become per-port; the 401 page must itself be framable on the remote port. Cookies are not port-isolated, so `ps_session` is also sent to ImageBot and other services on the host; it is `HttpOnly`, uniquely named, and ImageBot ignores cookies.
8. **Settings are blocked on the remote port** (owner decision; `[remote] allow_settings = false` by default, `true` removes the block). With the block on, the remote port answers 403 (HTML for pages, JSON for API) for exactly these requests, whatever the method:
   - pages `/studio`, `/workflows`, `/vision`;
   - everything under `/api/settings/` except `POST /api/settings/vision/backfill` (the library page's scan button uses it);
   - `GET /api/studio/config` and `POST /api/studio/test`.
   `GET /api/studio/films` stays open because casting needs it. The pages and their links remain visible on the phone but show the 403 message; hiding the links is not required. The local port is never blocked.

### ImageBot

1. **`POST /api/studio/ticket`**, protected by the existing bearer-token login. It is declared on the studio router before the allowlist catch-all (`studio.py:110`), or the catch-all would 404 it. It returns `{url}` of the form `<PORTRAIT_STUDIO_PUBLIC_URL>/session?ticket=…&next=/`. `PORTRAIT_STUDIO_PUBLIC_URL` is a non-secret setting in `runtime.conf`. If the secret or URL is not configured it returns 503 with a clear message.
2. **Studio tab.** A **Full Studio** button next to **New character**. It requests a ticket, then loads the returned URL in an iframe that fills the view, with a Back button. It requests a fresh ticket on every open and removes the iframe when the owner leaves the tab, so Portrait Studio's polling stops. The iframe has no `sandbox` attribute (an opaque origin would drop the cookie). Failure shows the server's message in the view.
3. The step-one native tab and its loopback proxy are unchanged. ImageBot still never imports Portrait Studio code. The ticket minter is ImageBot's own implementation of the written protocol, checked against the shared test vectors.

## Testing

- **No spike needed.** uvicorn sets `scope['server']` from each connection's own socket (`h11_impl.py:98,211`), so two sockets served by one `uvicorn.Server(Config(...)).serve(sockets=[local, remote])` report different ports. The port comes from `scope['server'][1]`, never from the `Host` header, and `proxy_headers=False` stays.
- Portrait Studio: settings block (every listed route returns 403 on the remote port with a valid session, and works on the local port; `allow_settings = true` lifts it; `POST /api/settings/vision/backfill` and `GET /api/studio/films` stay open); local port unchanged without a cookie; remote port 401 without a cookie on every route (pages, API, stills); host allowlist; ticket expired, reused, tampered, wrong audience; `next` forms (`//evil`, `http://…`, `\\`) become `/`; rate limit; cookie attributes; `frame-ancestors` per port; the protocol test vectors.
- ImageBot: ticket route needs the login, matches the shared vectors, 503 when unconfigured; Playwright for the Full Studio view (button, iframe src from the mocked ticket route, error display, Back), on desktop and phone projects.
- **Two-origin acceptance test (real browser, real services).** It lives in its own small project, `projects/studio-embed-acceptance/`, outside both repositories, so neither repo references the other. It starts ImageBot and Portrait Studio on distinct loopback HTTP ports against a temporary library and a throwaway secret, drives Chromium with Playwright on the phone viewport, and asserts:
  1. ImageBot's real `POST /api/studio/ticket` returns a URL, the iframe loads it, and `ps_session` is set.
  2. A real in-frame `fetch('/api/people')` carries the cookie and returns 200; the same request from a fresh browser context without the cookie returns 401.
  3. Replaying the same ticket returns 401; a tampered ticket returns 401.
  4. A page on an unapproved parent origin (a different host name, for example `localhost` against `127.0.0.1`) cannot frame the remote port: the frame does not load and the CSP `frame-ancestors` rule is what refused it.
  5. A script inside the frame cannot read the parent's `localStorage` (`SecurityError`) and the ImageBot token is not present in the frame's origin storage.
  6. The local port still serves the app with no cookie.
  It runs before any deploy and in the verification step of the plan. The unit and mocked tests remain, but they do not replace it.
- Manual, on the phone after deploy: open Full Studio, search, open a character, photos/looks/poses, upload a photo, the video-frame dialog, a package download, and an expired session.

## Left to the builder

- The nonce store size cap (the plan pins 4096 and fail-closed when full). The HMAC string and config keys are pinned by the plan and `contracts/session-ticket-v1.md`.
- Iframe sizing and Back behaviour.
- How the acceptance project starts ImageBot with a temporary configuration (ports, library, secret), and how it finds Playwright (for example reusing ImageBot's installed copy through an environment variable).
- Response wording for the expired-session page.

## Owner decisions

- Settings pages and routes are blocked on the remote port by default.
- The PWA is always opened at `therowebots.com:8080`, so the same-hostname limit is accepted.

## My calls (owner may override)

- Native quick-create tab stays alongside Full Studio.
- External port 8081 to this host's 8092; the remote listener binds `0.0.0.0` because every request is authenticated.
- 30 s single-use tickets, 8 hour session, 10 failed exchanges per minute.
- Cookie `Secure` flag configurable, off by default because the site is HTTP.
