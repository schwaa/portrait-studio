# Session ticket v1

Portrait Studio and ImageBot share this document and `session-ticket-v1-vectors.json`. They do not share code. ImageBot's implementation must reproduce the vectors file.

The `secret` in the vectors file is a throwaway constant (`vector-secret-0123456789abcdef0123456789abcdef`). It is not a deployment secret.

## Wire format

`payload` = `json.dumps({"aud": "portrait-studio", "exp": <int unix seconds>, "nonce": "<32 lowercase hex>"}, sort_keys=True, separators=(",", ":"))` UTF-8; `ticket = b64url(payload) + "." + b64url(HMAC_SHA256(secret, b"ticket.v1:" + payload))`, URL-safe base64 with no padding. Session cookie value: same shape with payload `{"aud": "portrait-studio-session", "exp": <int>}` and MAC input `b"session.v1:" + payload`. `exp = now + TTL`; valid while `now < exp`. The two MAC prefixes keep a ticket from working as a cookie.

`b64url` is base64 with the URL-safe alphabet (`-` and `_` instead of `+` and `/`) and the `=` padding stripped. The HMAC is raw 32 bytes, not hex. Key order in the payload is `aud`, `exp`, `nonce` (session payload: `aud`, `exp`). No spaces.

A token has exactly two non-empty segments separated by one `.`. Verification checks the MAC with a constant-time compare before trusting the payload. Wrong audience, a non-integer `exp`, a nonce that is not 32 lowercase hex, a non-canonical payload, a bad encoding, a bad MAC, or `now >= exp` is rejection. A session cookie has no nonce.

## Lifetimes

- Ticket TTL is 30 seconds. Audience is `portrait-studio`.
- Session TTL is 28800 seconds (8 hours). Audience is `portrait-studio-session`.
- Portrait Studio stores the session in a cookie named `ps_session`.

Minting a ticket does not draw a nonce. The caller supplies it. Rotating the shared secret invalidates every outstanding ticket and session.

## Single use

Portrait Studio keeps an in-memory nonce store (cap 4096). `claim` purges entries whose `exp <= now` (the same moment the ticket stops being valid), then accepts a nonce only if it is absent and the store is not full. A second claim of a live nonce returns false. When the store is full of unexpired entries, `claim` returns false and the exchange fails closed. The store is process-local and resets on restart; the 30 second lifetime makes that acceptable. ImageBot does not keep a nonce store.

## `next`

Portrait Studio's exchange redirects to `safe_next(next)`. The result is `/` unless every rule below holds:

- the value is a string of at most 2048 characters
- it starts with `/` and does not start with `//`
- it contains no backslash and no ASCII control character (code points 0–31 and 127)
- it contains no `%2F` or `%5C` in any letter case (a browser or proxy can decode those into `//` or `/\`)

`/`, `/character?id=ada`, and `/library` pass through. `//evil`, `/\evil`, `/%5Cevil`, `/%2F/evil`, `/x\ty`, `http://evil`, an empty value, and an over-long value become `/`.
