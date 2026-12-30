# Chapter 14: Multi-User Mode and Authentication

For shared or public deployments, Consensus supports multi-user mode with full authentication.

## Enabling Multi-User Mode

```bash
consensus --web --multi-user
```

In multi-user mode:
- Users must sign in before they can use the application (every `/api/` call needs a signed-in user)
- Each browser session gets its own isolated `ConsensusApp` instance and SQLite database
- Sessions are identified by a `consensus_sid` cookie
- Sessions expire after 24 hours of inactivity, and **the session's database is deleted when it expires**. The database belongs to the browser session, not to the account: signing in from another browser starts with an empty workspace. Export anything you want to keep (see [Chapter 13](13_history_and_export.md))
- At most 100 sessions are live at once; beyond that new visitors get "Server is at capacity. Please try again later."
- The evaluation UI (`/eval/`) is not available in multi-user mode

## Authentication Methods

### Email and Password

Users can register (**Create one** on the sign-in screen) with:
- Display Name
- Email
- Password (minimum 8 characters)

Passwords are hashed using PBKDF2-SHA256 with 600,000 iterations (OWASP 2023 recommendation). Each stored hash records its own iteration count, so if a later version raises the count, a user's hash is upgraded automatically at their next successful sign-in. (Hashes in this format cannot be read by older versions of Consensus, so downgrading after an upgrade locks out password users.) Brute-force protection limits login attempts to 5 per email address per 5-minute window. A sign-in attempt with an unknown email takes as long as one with a wrong password, so timing does not reveal which emails have accounts.

An account's email cannot be changed after registration.

#### Confirming the address by email

By default Consensus does not verify the address, and registering with one that already has an account says so. To verify addresses, let Consensus send mail:

```bash
export CONSENSUS_BASE_URL="https://consensus.example.com"   # the links point here
export CONSENSUS_SMTP_HOST="smtp.example.com"
export CONSENSUS_SMTP_FROM="noreply@example.com"
export CONSENSUS_SMTP_USERNAME="your-smtp-user"
export CONSENSUS_SMTP_PASSWORD="your-smtp-password"
# CONSENSUS_SMTP_SECURITY: starttls (default, port 587), ssl (465) or none (25)
# CONSENSUS_SMTP_PORT: only if your server uses another port
```

**Create one** then asks for the email address alone and sends a link. Opening the link shows the address and lets the user choose a display name and password, which creates the account. The link works for 24 hours, and one address, including its `+tag` variants, gets at most 3 of these mails per hour. One client IP address can request at most 30 mails per hour; behind a reverse proxy, set `CONSENSUS_TRUSTED_PROXIES` ([below](#reverse-proxy)), or all visitors share those 30. An address that already has an account receives a mail saying so, while the page shows the same message either way, so nobody else can find out who has an account.

If one of these settings is missing or malformed (for example no `CONSENSUS_BASE_URL`), the server refuses to start and names the setting. It does not contact the mail server at startup: a wrong host or password shows only when someone registers or resets a password, with the cause in the log, so register once yourself after setting this up. Accounts that existed before are not affected.

#### Resetting a forgotten password

With mail set up as above, the sign-in form shows **Forgot your password?**. Enter the email address and click it: Consensus mails a link that opens a form to choose a new password. The link works once, within 60 minutes, and one address gets at most 3 of these mails per hour, used links included. They are counted apart from registration mails, but the 30 per client IP address cover both. Setting the password signs you in and ends every other session of the account. An account that signs in with an OAuth provider can get a password this way too, and keeps its provider sign-in.

The page shows the same message for an address without an account; that address receives a mail saying so. Without mail there is no password reset.

### OAuth Providers

Consensus supports OAuth sign-in via four providers. Each requires environment variables for the client credentials:

**GitHub:**
```bash
export CONSENSUS_GITHUB_CLIENT_ID="your-client-id"
export CONSENSUS_GITHUB_CLIENT_SECRET="your-client-secret"
```

**Google:**
```bash
export CONSENSUS_GOOGLE_CLIENT_ID="your-client-id"
export CONSENSUS_GOOGLE_CLIENT_SECRET="your-client-secret"
```

**LinkedIn:**
```bash
export CONSENSUS_LINKEDIN_CLIENT_ID="your-client-id"
export CONSENSUS_LINKEDIN_CLIENT_SECRET="your-client-secret"
```

**Apple:**
```bash
export CONSENSUS_APPLE_CLIENT_ID="your-client-id"
export CONSENSUS_APPLE_CLIENT_SECRET="your-client-secret"
```

OAuth buttons appear on the login screen only for providers that have both a client ID and a client secret configured.

Users can link multiple OAuth identities to a single account: signing in with a provider whose **verified** email matches an existing account links that provider to it. If that account had a password, the password is removed and the account's other sessions are signed out — whoever registered it may not own the address, so the provider's verification is taken as proof of who does. From then on, sign in with the provider. If the provider does not confirm that the email is verified, Consensus neither links nor creates an account: verify the address with the provider first, or sign in another way.

A provider sign-in that takes longer than 45 seconds (retries included) is abandoned with "did not answer in time. Please try again." before any account or session is created.

### Base URL Configuration

OAuth redirect URIs are derived from the `CONSENSUS_BASE_URL` environment variable. Set this to your deployment's public URL:

```bash
export CONSENSUS_BASE_URL="https://consensus.example.com"
```

### Reverse Proxy

Behind a reverse proxy, every connection reaches Consensus from the proxy's address, so all visitors share one count in the per-client limits, and a single one can use it up for everybody. Name the proxies you run, as IP addresses or networks:

```bash
export CONSENSUS_TRUSTED_PROXIES="127.0.0.1"   # several: 127.0.0.1,10.0.0.0/24
```

Consensus then takes the visitor's address from the `X-Forwarded-For` header, but only on connections from those addresses. The proxy must set that header, to a plain IP address without a port: Caddy does so by itself; nginx needs `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`. List only proxies you control, since whoever connects from a listed address can claim to be any visitor. With a CDN or load balancer in front of your proxy, the proxy must pass on the visitor's address rather than that one's; the [deployment guide](../deployment-guide.md#83-write-the-caddyfile) shows this for Cloudflare and Caddy. A malformed entry, or one that covers every address (`0.0.0.0/0`), stops the server from starting. If all visitors still share one count, the log says so once, naming the address the connections come from. Visitors with IPv6 are counted per /64 network.

## Security Features

| Feature | Details |
|---------|---------|
| **Password hashing** | PBKDF2-SHA256, 600k iterations |
| **Auth tokens** | SHA-256 hashed in storage, httpOnly cookies, 30-day TTL |
| **Brute-force protection** | 5 login attempts per email per 5 minutes |
| **CSRF protection** | POSTs to `/api/` and `/auth/` must be JSON or carry the `X-Consensus-Request` header |
| **Rate limiting** | 120 API requests per 60 seconds per client IP (behind a proxy: set `CONSENSUS_TRUSTED_PROXIES`) |
| **CORS** | API requests from an origin other than the server's own `http://<host>:<port>` are refused unless listed in `CONSENSUS_ALLOWED_ORIGINS` |
| **Security headers** | `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` and `Referrer-Policy` on all responses; served images also carry a restrictive Content-Security-Policy |
| **Path traversal protection** | Static file serving sanitisation |

### CORS Configuration

Browsers send an `Origin` header with the app's API POST requests, and only the server's own `http://<host>:<port>` origin is accepted by default. Whenever users reach Consensus at another address — in particular behind a reverse proxy with its own domain — list that public origin, or the browser's API calls are refused with "Forbidden origin":

```bash
export CONSENSUS_ALLOWED_ORIGINS="https://consensus.example.com,https://app.example.com"
```

Setting it also marks the session cookie `Secure` (HTTPS only). Multi-user mode logs a warning at startup when it is not set. See [DEPLOYMENT.md](../../DEPLOYMENT.md) for a complete production setup.

## BYOK in Multi-User Mode

In web mode, users can provide their own API keys through the browser UI (the "Set Key" button on each provider). These keys are stored in the browser's `sessionStorage` — they are sent per-request and never stored on the server. This allows a shared deployment where each user brings their own API keys.

Visitors cannot store keys on the server: the provider form has no API Key field in multi-user mode, and the server refuses one sent anyway. The server's own environment keys (for example `ANTHROPIC_API_KEY` set by the operator) are still used when a visitor has not set a key, but only for the built-in providers left exactly as seeded. Once a visitor changes a provider's Base URL or key variable name, it gets the server's key no more, so the operator's key is never sent to an address a visitor chose.

## What Visitors Cannot Do

Every visitor shares one server process, so a few things stay with the operator:

- **Store API keys on the server** — use **Set Key** (see above).
- **Use a server key with a changed provider** — see above.
- **Run local MCP servers** — MCP servers that run a command (stdio) are refused; an HTTP MCP server must have a public address.
