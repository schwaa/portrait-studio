# Full Studio embed Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show the whole Portrait Studio app inside the ImageBot phone PWA, on its own authenticated origin, with ImageBot's token and password unreadable from it.

**Architecture:** Portrait Studio serves its one app on a second, authenticated socket (the "remote port") next to the unchanged local socket; every request there needs a session cookie obtained by exchanging a short-lived signed ticket that ImageBot mints. ImageBot gets a ticket route and a Full Studio iframe view. A third project runs both real services in a real browser to prove it. No source is shared between the repositories; only `contracts/session-ticket-v1.md` and its test vectors.

**Tech Stack:** Python 3 / FastAPI / uvicorn / `unittest` (Portrait Studio); FastAPI / pytest / vanilla JS / Playwright (ImageBot); Node + Playwright (acceptance project).

**Spec:** `docs/superpowers/specs/2026-12-13-imagebot-full-studio-embed-design.md`

## Global Constraints

- Two repositories stay independent: Portrait Studio `/home/browe/generalchannel/projects/portrait-studio` (branch `feat/remote-session` from `main`), ImageBot `/home/browe/generalchannel/imagebot` (develop in a worktree `scratch/imagebot/full-studio`, branch `feat/full-studio` from `master`; never edit the live tree). The acceptance project `projects/studio-embed-acceptance/` is its own tiny Git repo. No file in one repo may reference another's path or import its code; the setting names `PORTRAIT_STUDIO_PUBLIC_URL` and `PORTRAIT_STUDIO_TICKET_SECRET` are allowed.
- Python: use each project's `venv/bin/python` explicitly; never install into system Python or Hermes. ImageBot: `UV_PROJECT_ENVIRONMENT=venv`.
- Secret: variable name `PORTRAIT_STUDIO_TICKET_SECRET`, at least 32 characters, only in `/home/browe/.hermes/profiles/general/.env` (mode 0600). Never write a real value into code, tests, docs, logs or commits; tests use a throwaway constant. Do not edit that `.env`, any service unit, the router, `runtime.conf` or Tailscale during this plan.
- Ticket: `TICKET_TTL = 30` s, single use, audience `portrait-studio`. Session cookie: name `ps_session`, 28800 s (8 h), `HttpOnly`, `SameSite=Lax`, `Path=/`, `Secure` only when `[remote] secure_cookie = true`. `/session` failures: one generic 401 body `{"status": "unauthorized"}`; more than 10 failures per client address in 60 s gives 429.
- Remote port is decided by `scope['server'][1]` equal to `[remote] port`, never by the `Host` header or source address. `proxy_headers=False` stays.
- CSP: local port keeps `frame-ancestors 'none'`; remote port uses the configured `frame_ancestors` origins. The rest of the CSP string is unchanged.
- Settings block (remote port, `allow_settings = false`): 403 for pages `/studio`, `/workflows`, `/vision`; everything under `/api/settings/` except `POST /api/settings/vision/backfill`; `GET /api/studio/config`; `POST /api/studio/test`. `GET /api/studio/films` stays open. Local port never blocked.
- Existing local behaviour and all existing tests stay green: Portrait Studio `venv/bin/python -m unittest discover -s tests -q` and `venv/bin/ruff check .`; ImageBot `venv/bin/python tools/check.py`.
- Remote-port evaluation order: host check (403) → session cookie (401) → settings block (403).

## Review Focus

1. The same ticket exchanged twice at once: exactly one exchange succeeds (Task 1 `NonceStore` thread test).
2. `next` values that browsers read as another origin: `//evil`, `/\evil`, `/%5Cevil`, `/%2F/evil`, `/x\ty`, `http://evil`, empty, over-long all become `/` (Task 1 `safe_next`).
3. Odd `Host` headers on the remote port: two Host headers, upper-case, trailing dot, missing port, wrong port all 403 (Task 3).
4. Garbage credentials: empty, 100 KB, non-ASCII, bad padding, wrong signature, expired, wrong audience in the ticket or cookie give 401, never 500 (Tasks 1 and 3).
5. Settings block bypasses: `HEAD`/`OPTIONS`/`PUT`/`DELETE`, trailing slash (`/workflows/`, `/api/settings/vision/`), doubled slash, and a valid session still get 403; `POST /api/settings/vision/backfill` and `GET /api/studio/films` stay open (Task 4).

---

### Task 1: Ticket and session protocol

**Files:**
- Create: `remote_access.py`, `contracts/session-ticket-v1.md`, `contracts/session-ticket-v1-vectors.json`
- Test: `tests/test_remote_access.py`

**Interfaces:**
- Produces (in `remote_access.py`):
  - `TICKET_TTL = 30`, `SESSION_TTL = 28800`, `COOKIE_NAME = 'ps_session'`, `class TicketError(Exception)`
  - `mint_ticket(secret: bytes, *, now: int, nonce: str) -> str`
  - `verify_ticket(secret: bytes, ticket: str, *, now: int) -> tuple[str, int]` returns `(nonce, exp)`; raises `TicketError` for every defect
  - `mint_session(secret: bytes, *, now: int) -> str`
  - `session_valid(secret: bytes, cookie: str, *, now: int) -> bool` (never raises)
  - `safe_next(value: str | None) -> str`
  - `class NonceStore(limit: int = 4096)` with `claim(nonce: str, exp: int, now: int) -> bool`
  - `class FailureLimiter(limit: int = 10, window: int = 60)` with `blocked(client: str, now: float) -> bool` and `record(client: str, now: float) -> None`
  - `class RedactTicket(logging.Filter)`: rewrites `ticket=<value>` to `ticket=REDACTED` in a `uvicorn.access` record's args
- Wire format (write it into `contracts/session-ticket-v1.md` exactly): `payload` = `json.dumps({"aud": "portrait-studio", "exp": <int unix seconds>, "nonce": "<32 lowercase hex>"}, sort_keys=True, separators=(",", ":"))` UTF-8; `ticket = b64url(payload) + "." + b64url(HMAC_SHA256(secret, b"ticket.v1:" + payload))`, URL-safe base64 with no padding. Session cookie value: same shape with payload `{"aud": "portrait-studio-session", "exp": <int>}` and MAC input `b"session.v1:" + payload`. `exp = now + TTL`; valid while `now < exp`. The two MAC prefixes keep a ticket from working as a cookie.

- [ ] **Step 1: Write the failing tests** in `tests/test_remote_access.py`: `test_vectors_match` (loads `contracts/session-ticket-v1-vectors.json`; for each `mint` vector asserts `mint_ticket`/`mint_session` output equals `expected`; for each `verify` vector asserts accepted or the expected rejection); `test_ticket_expiry_boundary` (valid at `exp - 1`, rejected at `exp`); `test_tampered_and_wrong_kind_rejected` (changed payload byte, changed MAC byte, a session cookie presented as a ticket, a ticket presented as a cookie, wrong secret); `test_garbage_never_raises` (empty, 100 KB, non-ASCII, `a.b.c`, bad base64: `verify_ticket` raises only `TicketError`, `session_valid` returns False); `test_safe_next` (the Review Focus 2 values map to `/`; `/`, `/character?id=ada` and `/library` pass through); `test_nonce_claim_once_under_threads` (32 threads claim one nonce, exactly one gets True); `test_nonce_store_expiry_and_cap` (expired entries are purged; when full of unexpired entries `claim` returns False); `test_limiter_blocks_after_ten_failures_and_recovers` (11th check blocked, free again after 60 s); `test_redact_ticket_filter` (a `LogRecord` whose args contain `/session?ticket=abc.def&next=/` is rewritten, other records untouched).
- [ ] **Step 2: Run** `venv/bin/python -m unittest tests.test_remote_access -q`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement `remote_access.py`** to the interfaces above with `hmac.compare_digest` for MAC checks, `secrets`-free (nonces are supplied). Generate the vectors file by running the implementation once with `secret = b"vector-secret-0123456789abcdef0123456789abcdef"`, `now = 1700000000`, nonce `00112233445566778899aabbccddeeff`; then check each value by hand against the wire format in the contract (the vectors are reviewed documentation, not echo of the code) and add rejection vectors for expired, wrong audience, tampered MAC, ticket-as-cookie.
- [ ] **Step 4: Write `contracts/session-ticket-v1.md`** with the wire format, lifetimes, the single-use rule, `safe_next` rules, and the statement that ImageBot's implementation must reproduce the vectors file.
- [ ] **Step 5: Run** the tests and `venv/bin/ruff check .`. Expected: PASS, clean.
- [ ] **Step 6: Commit** `git add remote_access.py contracts tests/test_remote_access.py && git commit -m "Add the session ticket protocol and its test vectors"`.

---

### Task 2: Remote configuration and two-listener startup

**Files:**
- Modify: `remote_access.py`, `portrait_studio.py` (`create_app` signature, `main`), `config.example.toml`
- Test: `tests/test_remote_config.py`

**Interfaces:**
- Consumes: Task 1 module.
- Produces:
  - `@dataclass(frozen=True) class RemoteConfig`: `port: int`, `host: str = '0.0.0.0'`, `remote_hosts: tuple[str, ...]`, `frame_ancestors: tuple[str, ...]`, `secure_cookie: bool = False`, `allow_settings: bool = False`, `secret: bytes = field(repr=False)`
  - `load_remote(path: Path) -> RemoteConfig | None` — `None` when the file has no `[remote]` table; `ValueError` whose message names the offending key (never the secret) otherwise
  - `create_app(config, library, *, bind_host='127.0.0.1', remote: RemoteConfig | None = None)` (behaviour with `remote=None` unchanged). Until Task 3 lands, when `remote` is set a first middleware answers every request whose `scope['server'][1] == remote.port` with 503 `{"status": "unavailable"}` plus the `X-Content-Type-Options: nosniff` and `Cache-Control: no-store` headers, so the wildcard socket never serves the app unauthenticated at any commit. Task 3 replaces this branch with the real authentication.
  - `main()` always serves with `uvicorn.Server(uvicorn.Config(app, proxy_headers=False)).run(sockets=[...])`: the local socket (`--host`/`--port`) plus, when configured, the remote socket

- [ ] **Step 1: Write the failing tests:** `test_no_remote_table_returns_none`; `test_valid_remote_table` (`port=8092`, `remote_hosts=["therowebots.com:8081"]`, `frame_ancestors=["http://therowebots.com:8080"]`, `secret_env_file` pointing at a temp env file containing `OTHER=x` and `PORTRAIT_STUDIO_TICKET_SECRET=<40 chars>`; asserts every field and that the secret equals the 40 chars); each of these raises `ValueError` mentioning the key: missing `port`, port out of 1–65535, port equal to the local port, empty `remote_hosts`, a `remote_hosts` entry without `:port` or with a path, a `frame_ancestors` entry that is not an http(s) origin, missing or short (<32) secret, missing env file, non-boolean `allow_settings`; `test_secret_never_in_repr_or_error`; `test_remote_port_fails_closed_until_authenticated` (with `remote` set, a client arriving at the remote port gets 503 for `/`, `/api/people`, a still path and `/session` with or without any cookie or ticket, while a client at the local port still gets 200 for `/api/people`; the app instance is built with the same `create_app` call `main` uses).
- [ ] **Step 2: Run** `venv/bin/python -m unittest tests.test_remote_config -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `RemoteConfig` and `load_remote` in `remote_access.py` (reuse `urls.validated_origin` for origins; parse the env file line by line, only the `PORTRAIT_STUDIO_TICKET_SECRET` key, ignore all others, strip one pair of quotes). Add the `remote` parameter to `create_app`. Replace `uvicorn.run` in `main` by binding sockets (`SO_REUSEADDR`) and `Server(...).run(sockets=[...])`; the remote host does not use `_private_bind_host`. Call `load_remote(args.config)` next to `load_connection` with the same `parser.error` handling. Install `RedactTicket` on the `uvicorn.access` logger in `main`. Add the fail-closed 503 middleware described under Interfaces.
- [ ] **Step 4: Document** the `[remote]` table in `config.example.toml` (all keys, with `secret_env_file = "/home/browe/.hermes/profiles/general/.env"` and a comment that the secret itself lives only there).
- [ ] **Step 5: Run** the new tests, the full suite once and `venv/bin/ruff check .`. Expected: PASS (existing 96+ tests unchanged), clean.
- [ ] **Step 6: Commit** `git commit -m "Load the remote access settings and serve both sockets"` with the touched files added.

---

### Task 3: Session exchange and port-keyed authentication

**Files:**
- Modify: `portrait_studio.py` (`create_app`: host check, `guarded`, `/session` route, middleware), `remote_access.py` (small helpers if needed)
- Test: `tests/test_remote_session.py`; `tests/support.py` gains `remote_app()` and `remote_client()` helpers

**Interfaces:**
- Consumes: `RemoteConfig`, ticket functions, `NonceStore`, `FailureLimiter`.
- Produces: `tests.support.remote_client(app, host='therowebots.com:8081', port=8092) -> TestClient` (base URL `http://127.0.0.1:<port>` with a `Host` header override) and `tests.support.REMOTE` (a `RemoteConfig` for tests with a throwaway secret, `frame_ancestors=("http://therowebots.com:8080",)`, `allow_settings=False`).

Behaviour (spec design items 2–5): on the remote port the Host header must be exactly one value that, lower-cased, equals an entry of `remote_hosts`, else 403 `{"status": "forbidden"}`; `GET /session?ticket=…&next=…` exchanges a ticket (verify, claim nonce, set `ps_session`, 303 redirect to `safe_next(next)`, headers `Cache-Control: no-store`, `Referrer-Policy: no-referrer`); every other request needs a valid `ps_session`, else 401 (HTML page "Session expired. Close Full Studio and open it again." when `Sec-Fetch-Dest` is `document`/`iframe` or `Accept` contains `text/html`, otherwise `{"status": "unauthorized"}`); the CSP `frame-ancestors` is per port and the 401 page carries it too. On the local port `/session` returns 404 and a presented cookie is ignored.

- [ ] **Step 1: Write the failing tests** in `tests/test_remote_session.py`. First `test_scope_port_reaches_the_app` (guards the harness: the remote client really arrives with port 8092 and a local client with 8091; make this assertion through observable behaviour, e.g. `/session` answers 404 on the local client and 401 on the remote one). Then: `test_local_port_needs_no_cookie` (`/api/people` 200 with no cookie, existing CSP `frame-ancestors 'none'`); `test_remote_requires_session_on_every_route` (pages, `/api/people`, a still, `/api/studio/films`, `/session` without a ticket: 401, JSON for API, HTML for a navigation); `test_exchange_sets_cookie_and_redirects` (303 to `/`, `Set-Cookie` has `ps_session`, `HttpOnly`, `SameSite=Lax`, `Path=/`, `Max-Age=28800`, no `Secure`; with `secure_cookie=True` it has `Secure`; the cookie then returns 200 for `/api/people`); `test_ticket_single_use` (second exchange 401); `test_bad_tickets_401_not_500` (Review Focus 4 values for ticket and cookie, including a ticket presented as a cookie); `test_host_allowlist` (Review Focus 3 values all 403; the exact configured host passes; no response leaks the configured hosts); `test_next_is_sanitised_in_redirect` (`next=//evil` redirects to `/`); `test_rate_limit` (10 bad exchanges then 429, a different client address unaffected); `test_remote_csp_frame_ancestors` (remote responses, including 401 and 403, carry `frame-ancestors http://therowebots.com:8080`; local carries `'none'`; nothing else in the CSP differs); `test_cookie_ignored_on_local_port`.
- [ ] **Step 2: Run** `venv/bin/python -m unittest tests.test_remote_session -q`. Expected: FAIL.
- [ ] **Step 3: Implement** in `create_app`: replace the `host_pattern` middleware by one that classifies the request by `scope['server'][1]`; keep the local branch byte-for-byte behaviour; replace the Task 2 fail-closed 503 branch with the remote branch with the evaluation order from Global Constraints (host → session; the settings block comes in Task 4), and delete `test_remote_port_fails_closed_until_authenticated` from `tests/test_remote_config.py` because `test_remote_requires_session_on_every_route` now covers the same ground with the real behaviour. Add the `/session` route (404 on the local port). `guarded` takes the port kind and builds the CSP from the config. Client address for the limiter is `request.client.host`.
- [ ] **Step 4: Run** the new tests, then the full suite and ruff. Expected: PASS, clean.
- [ ] **Step 5: Commit** `git commit -m "Authenticate the remote port with ticket-signed sessions"`.

---

### Task 4: Settings block, docs and Portrait Studio hand-off

**Files:**
- Modify: `portrait_studio.py` (remote branch of the middleware), `README.md`, `docs/architecture.md`
- Test: `tests/test_remote_settings_block.py`

**Interfaces:**
- Consumes: Task 3 helpers.
- Produces: `remote_access.is_blocked_setting(method: str, path: str) -> bool` implementing the Global Constraints block list (path normalised by stripping trailing slashes and collapsing repeated slashes before matching; case-sensitive like the router).

- [ ] **Step 1: Write the failing tests:** `test_blocked_requests_get_403_with_session` for every listed page and API route and every method in `GET, HEAD, OPTIONS, PUT, POST, PATCH, DELETE` (pages answer HTML, API paths JSON `{"status": "forbidden"}`), including trailing-slash and doubled-slash forms from Review Focus 5; `test_open_routes_stay_open` (`POST /api/settings/vision/backfill` reaches its handler — assert it is not 403 — and `GET /api/studio/films`, `/api/people`, `/api/people/<id>/vision` stay reachable); `test_allow_settings_lifts_the_block` (same requests are not 403 when `allow_settings=True`); `test_local_port_never_blocked`; `test_block_comes_after_authentication` (no cookie on a blocked path gives 401, not 403); `test_is_blocked_setting_table` (direct unit table).
- [ ] **Step 2: Run** `venv/bin/python -m unittest tests.test_remote_settings_block -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `is_blocked_setting` and call it in the remote branch after the session check unless `allow_settings`.
- [ ] **Step 4: Docs.** `README.md`: a short "Remote access (embedded in ImageBot)" section (what the remote port is, that it is HTTP-only unless the owner adds TLS, the settings block, where the secret lives by variable name, link to the contract). `docs/architecture.md`: the two-listener model, the evaluation order, the ticket flow. State the cleartext limitation plainly.
- [ ] **Step 5: Run** the full suite and ruff; push the branch (`git push -u origin feat/remote-session`). Expected: all PASS, clean, push accepted.
- [ ] **Step 6: Commit** `git commit -m "Block the settings pages on the remote port and document remote access"`.

---

### Task 5: ImageBot ticket route

**Files (in the ImageBot worktree):**
- Create: `studio_ticket.py`, `tests/fixtures/session-ticket-v1-vectors.json` (byte-identical copy of Portrait Studio's `contracts/session-ticket-v1-vectors.json`, verified with `cmp`), `tests/unit/test_studio_ticket.py`
- Modify: `settings.py` (add `PORTRAIT_STUDIO_PUBLIC_URL = _runtime_setting("PORTRAIT_STUDIO_PUBLIC_URL")`), `studio.py` (new route), `README.md` (short Full Studio section)

**Interfaces:**
- Produces: `studio_ticket.mint_ticket(secret: bytes, *, now: int, nonce: str) -> str` implemented independently from the written wire format in the contract (read `contracts/session-ticket-v1.md` from the Portrait Studio checkout once, then do not import or path-reference it); `TICKET_TTL = 30`; `POST /api/studio/ticket` (bearer-token protected like the rest of the router) returning `{"url": "<PUBLIC_URL>/session?ticket=<ticket>&next=%2F"}`, 503 `{"detail": "Full Studio is not configured."}` when the public URL or secret is missing. The route is declared before the catch-all `/{path:path}` in `studio.py` and never forwards upstream. Secret read via `credentials.credential("PORTRAIT_STUDIO_TICKET_SECRET", required=False)` at request time; nonce from `secrets.token_hex(16)`.

- [ ] **Step 1: Write the failing tests** in `tests/unit/test_studio_ticket.py`: `test_mint_matches_vectors` (every `mint` vector with `kind: ticket` in the fixture); `test_ticket_route_requires_login` (401 without a token); `test_ticket_route_returns_url` (with `PORTRAIT_STUDIO_PUBLIC_URL=http://studio.test:8081` and a throwaway secret patched in, the URL starts `http://studio.test:8081/session?ticket=`, the ticket verifies with an in-test decoder of the wire format, `exp - now == 30`, `next=%2F`); `test_two_calls_give_different_tickets`; `test_unconfigured_returns_503` (no URL; no secret; neither), `test_ticket_route_is_not_proxied` (the fake upstream transport sees zero calls); `test_trailing_slash_in_public_url_is_trimmed`; `test_secret_never_in_response_or_logs`.
- [ ] **Step 2: Run** `venv/bin/python -m pytest tests/unit/test_studio_ticket.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** the module, setting and route as specified.
- [ ] **Step 4: Run** the new tests plus `tests/unit/test_studio_proxy.py`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Add the Full Studio ticket route"`.

---

### Task 6: Full Studio view in the Studio tab

**Files:**
- Modify: `static/js/studio.js`, `static/css/app.css`, `static/sw.js` (release stamp only, via the tool)
- Test: `tests/browser/studio.spec.js` (extend; reuse its mock pattern)

**Interfaces:**
- Consumes: `POST /api/studio/ticket` → `{url}`.
- Produces (DOM ids the tests use): `#studio-full` button labelled `Full Studio` beside `#studio-new`; `#studio-frame` iframe (`title="Portrait Studio"`, `referrerpolicy="no-referrer"`, no `sandbox`, fills the view); `#studio-frame-back` button labelled `Back`; `#studio-full-error` text container.

- [ ] **Step 1: Write the failing Playwright tests** (desktop and phone projects): `Full Studio requests a ticket and loads the returned URL in the frame` (route `**/api/studio/ticket` to `{url: 'http://studio.test:8081/session?ticket=t&next=%2F'}`, route that URL to a small HTML page; assert the iframe `src` equals the returned URL and no other `/api/studio/*` call preceded it); `each open mints a fresh ticket` (open, Back, open: two ticket requests, different frame `src`); `ticket failure shows the server message and no frame` (mock 503 with the detail text; `#studio-full-error` shows it, no `#studio-frame`); `network failure shows a readable message`; `Back removes the frame and shows the list`; `leaving the Studio tab removes the frame` (navigate to another section; frame gone); `the native New character flow still works` (existing tests stay green).
- [ ] **Step 2: Run** `npx --prefix tests playwright test --config tests/playwright.config.js tests/browser/studio.spec.js`. Expected: new tests FAIL.
- [ ] **Step 3: Implement** the button and view in `studio.js` (use the file's existing `el`/`TEXT`/request helpers; add the new strings to `TEXT`), the CSS for a full-height borderless frame, and tear the frame down whenever `#view-studio` is no longer the active section. Run `venv/bin/python tools/release.py` then `venv/bin/python tools/release.py --check`.
- [ ] **Step 4: Run** the Playwright specs `studio.spec.js` and `app.spec.js` on both projects and `node --check static/js/studio.js`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Add the Full Studio view to the Studio tab"` including the release stamp.

---

### Task 7: Two-origin acceptance project

**Files (new project `/home/browe/generalchannel/projects/studio-embed-acceptance/`, `git init`, no remote):**
- Create: `README.md`, `package.json` (no dependencies; scripts only), `run.mjs`, `lib/services.mjs`, `lib/checks.mjs`

**Interfaces:**
- Consumes: env `PS_REPO` (Portrait Studio checkout, uses its `venv/bin/python portrait_studio.py`), `IB_REPO` (ImageBot checkout or worktree, uses its `venv/bin/python web.py`), `PLAYWRIGHT_DIR` (a directory whose `node_modules` has `playwright`, for example ImageBot's `tests`). All three are required; the script prints the missing names and exits 2.
- Produces: `node run.mjs` exit code 0 only when every check below passes; prints one `PASS`/`FAIL` line per check.

The script: creates a temp directory; writes a throwaway secret (40 random hex characters) to a temp `.env`; writes a temp Portrait Studio `config.toml` with `[remote] port=<free>`, `remote_hosts=["127.0.0.1:<remote>"]`, `frame_ancestors=["http://127.0.0.1:<ib>"]`, `secret_env_file=<temp env>` plus an empty `[studio]`; starts Portrait Studio with `--library <temp> --config <temp> --port <free>`; starts ImageBot on `<ib>` with a temporary data directory, `PORTRAIT_STUDIO_URL=http://127.0.0.1:<local>`, `PORTRAIT_STUDIO_PUBLIC_URL=http://127.0.0.1:<remote>`, the throwaway secret and a throwaway login password via the environment mechanisms ImageBot already supports (read `web.py`, `credentials.py`, `settings.py` and `tests/playwright.config.js` for how its own browser tests start it, and reuse that approach); waits for both; always stops both and deletes the temp directory, even on failure. It never touches the real library, `.env`, ports 8080/8090/8091, or services.

- [ ] **Step 1: Write `lib/services.mjs`** (start/stop/wait helpers, free-port picker) and `run.mjs` (environment check, orchestration, result printing). Run `node run.mjs` with the checks empty. Expected: both services come up and shut down cleanly; exit 0.
- [ ] **Step 2: Write `lib/checks.mjs`** implementing these checks with Chromium on a phone viewport, each as its own `PASS`/`FAIL` line: (1) log in to ImageBot, `POST /api/studio/ticket` through the page, load the URL in an iframe and assert `ps_session` exists for the Portrait Studio origin; (2) a real `fetch('/api/people')` run inside that frame returns 200, and the same fetch from a fresh context without the cookie returns 401; (3) replaying the same ticket returns 401 and a ticket with one changed character returns 401; (4) a parent page served from `http://localhost:<third>` (different host name, same machine) cannot frame the remote origin: the frame never loads its content and a CSP violation for `frame-ancestors` is reported; (5) a script run inside the frame throws `SecurityError` when reading `parent.localStorage`, and the frame origin's `localStorage` has no ImageBot token key; (6) the local port serves `/api/people` with no cookie; (7) with the block on, a session-holding request to `/api/settings/workflows` on the remote port returns 403.
- [ ] **Step 3: Run it** against the branches: `PS_REPO=/home/browe/generalchannel/projects/portrait-studio IB_REPO=/home/browe/generalchannel/scratch/imagebot/full-studio PLAYWRIGHT_DIR=/home/browe/generalchannel/scratch/imagebot/full-studio/tests node run.mjs`. Expected: seven PASS lines, exit 0. A failure here means a real integration defect: fix it in the owning repository's task, never by weakening a check.
- [ ] **Step 4: Prove the checks can fail.** Temporarily (not committed) set the remote `frame_ancestors` to the third origin's opposite, and separately remove the cookie from the in-frame request path; confirm the matching checks go FAIL, then revert. Record both observations in the report.
- [ ] **Step 5: Write `README.md`** (purpose, the three environment names, what it starts, that it never touches real data) and commit `git add -A && git commit -m "Add the two-origin Studio embed acceptance check"`.

---

### Task 8: Release readiness and hand-off

**Files:**
- Create: `docs/superpowers/runbooks/2026-12-13-full-studio-rollout.md` (Portrait Studio repo)
- Modify: none

- [ ] **Step 1: Run every gate once on the final branches:** Portrait Studio full suite and `venv/bin/ruff check .`; ImageBot `venv/bin/python tools/check.py`; the acceptance project (Task 7 Step 3). Expected: all green.
- [ ] **Step 2: Boundary check.** In Portrait Studio: `grep -rniE 'imagebot' --include=*.py --include=*.js --include=*.json --include=*.toml . --exclude-dir=venv --exclude-dir=docs --exclude-dir=.git --exclude-dir=.superpowers` prints nothing; the doc and contract text may name ImageBot. In ImageBot: `git diff master...HEAD` added lines contain no path to `portrait-studio` and no import of its modules. Report any hit.
- [ ] **Step 3: Write the rollout runbook** listing, for the owner to approve and perform: add `PORTRAIT_STUDIO_TICKET_SECRET` (`openssl rand -hex 32`) to the profile `.env`; add the `[remote]` table to Portrait Studio's `config.toml` (`port = 8092`, `remote_hosts = ["therowebots.com:8081"]`, `frame_ancestors = ["http://therowebots.com:8080"]`, `secret_env_file`, `allow_settings = false`); add `PORTRAIT_STUDIO_PUBLIC_URL=http://therowebots.com:8081` to ImageBot's `runtime.conf`; add the router forward 8081 → this host's LAN address port 8092; merge both branches; restart `portrait-studio.service` and `imagebot-pwa.service`; the manual phone checks from the spec; rollback (remove the `[remote]` table and restart Portrait Studio; the remote port disappears). State again that the connection is cleartext HTTP.
- [ ] **Step 4: Stop.** Do not merge, deploy, edit the `.env`, change a unit, or touch the router. Commit the runbook (`git commit -m "Add the Full Studio rollout runbook"`) and report the branches, test counts and the acceptance output to the owner for approval.
