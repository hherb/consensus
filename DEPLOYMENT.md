# Consensus — Oracle Cloud Free Tier Deployment Plan

## Overview

Deploy Consensus as a public BYOK (Bring Your Own Key) service on Oracle Cloud's Always Free Tier. Users provide their own LLM API keys, and the server never stores those. Set no provider key in the server's environment or `.env`: one that is set serves every visitor who uses the unmodified built-in provider, at your expense. Zero ongoing cost.

> **Status:** this was the original plan. Every code change in section 2 has
> since been implemented (see "Implemented as" under each phase), and
> authentication (`--multi-user` sign-in with email/password or OAuth) was
> added on top. For the current step-by-step procedure, including Cloudflare
> and OAuth setup, follow [docs/deployment-guide.md](docs/deployment-guide.md).

---

## 1. Oracle Cloud Free Tier Resources

| Resource | Allocation |
|----------|-----------|
| **ARM A1 VM** | 1 instance: 2 OCPU / 12 GB RAM (half the free allowance — room to grow) |
| **Boot volume** | 47 GB (minimum, preserves storage budget) |
| **Load Balancer** | 1 Flexible LB (10 Mbps, free — handles TLS termination) |
| **Outbound data** | 10 TB/month |
| **Public IP** | 1 reserved IP |
| **VCN** | 1 virtual cloud network |

**Recommended region:** A less popular region (e.g., ap-chuncheon-1, me-jeddah-1) to avoid ARM capacity shortages.

**Critical first step:** Upgrade to Pay-As-You-Go (PAYG) immediately after account creation. This:
- Prevents idle instance reclamation (the biggest gotcha)
- Does NOT incur charges while staying within Always Free limits
- Set a budget alert at $0.01 as a safety net

---

## 2. Architecture Changes Required

### Phase 1: Multi-User Session Isolation (Critical)

**Problem:** Current `ConsensusApp` is a single shared instance — all web users see the same state.

**Solution:** Cookie-based session management with per-session app instances.

```
Browser ──cookie──→ aiohttp session middleware
                      │
                      ├─ Session A → ConsensusApp instance A → SQLite A
                      ├─ Session B → ConsensusApp instance B → SQLite B
                      └─ Session C → ConsensusApp instance C → SQLite C
```

**Implementation:**
- Add `aiohttp-session` with encrypted cookie storage
- Create a `SessionManager` class that maps session IDs to `ConsensusApp` instances
- Each session gets its own SQLite database file in a temp/data directory
- Sessions expire after configurable inactivity (e.g., 24 hours) — cleanup removes DB files
- Cap maximum concurrent sessions (e.g., 50) to prevent resource exhaustion

**Files to modify:**
- `server/` — add session middleware, replace single `ConsensusApp` with `SessionManager`
- New: `session.py` — `SessionManager` class with TTL-based expiry and cleanup

**Implemented as:** `consensus/session.py` `SessionManager`, enabled by
`--web --multi-user`. No `aiohttp-session`: a random session id
(`secrets.token_urlsafe(32)`) in an httpOnly `SameSite=Lax` cookie
(`consensus_sid`). Each session gets its own `ConsensusApp` and SQLite file
in `CONSENSUS_SESSION_DIR` (default `<data dir>/sessions`); at most
`DEFAULT_MAX_SESSIONS` (100) at once, expired after `DEFAULT_SESSION_TTL`
(24 h) of inactivity, checked every 5 minutes, and the expired session's
database is deleted. Only `POST /api/<method>` creates a session.

### Phase 2: Client-Side API Key Management (Critical)

**Problem:** In desktop and single-user mode, API keys are stored in `~/.consensus/.env` on the server. Multi-user deployment cannot share a server-side env file.

**Solution:** Keys stay in the browser, sent per-request via HTTP headers.

**Backend changes:**
- API endpoints accept an `X-API-Key` header (or keys in the JSON body per-provider)
- `ConsensusApp` and `Moderator` pass per-request keys to `AIClient` instead of reading from env
- Remove server-side key persistence for web mode (keep for desktop mode)
- Keys are **never logged, never persisted, never cached** on the server

**Frontend changes:**
- Store API keys in `sessionStorage` (cleared when tab closes) or `localStorage` (persists)
- Add a "Provider Keys" UI section where users enter their keys
- Attach keys to every API request that triggers AI generation
- Show clear indicators of which providers have keys configured

**Files to modify:**
- `ai_client.py` — accept per-call API key override
- `moderator/core.py` — pass keys from request context to AI client
- `app.py` — add key parameter to methods that trigger AI calls
- `server/` — extract keys from request headers, pass through to app
- `static/app.js` — key management UI, attach keys to requests

**Implemented as:** keys live in the browser's `sessionStorage` and travel
in one `X-API-Keys` header (a JSON map of provider id → key). `handle_api`
(`server/routes_api.py`) puts them in a request-scoped `ContextVar`
(`app_api/request_keys.py`) and clears it after the request;
`ConsensusApp.resolve_provider_api_key()` prefers them over environment
keys. They are never logged or written to disk.

### Phase 3: Rate Limiting & Abuse Prevention

**Implementation:**
- Per-session rate limiting middleware (e.g., 60 requests/minute)
- Maximum message length enforcement (e.g., 10,000 chars)
- Maximum concurrent AI calls per session (e.g., 1)
- Session count cap with informative "server busy" response
- Request size limit on aiohttp (already default 1MB, can tighten)

**Files to modify:**
- `server/` — add rate limiting middleware

**Implemented as:** a per-IP limit of 120 requests per 60 s
(`server/constants.py` `RATE_LIMIT_MAX` / `RATE_LIMIT_WINDOW`), a per-email
login limit of 5 attempts per 5 minutes, the session cap (a 503 "Server is
at capacity" when full), and aiohttp's 1 MiB body limit, lifted only for
the document and image upload routes.

### Phase 4: Production Hardening

- **CORS:** Update to allow the actual domain instead of `http://host:port`
- **Security headers:** Add CSP, X-Frame-Options, X-Content-Type-Options via middleware
- **Error handling:** Ensure stack traces are not leaked to clients in production mode
- **Logging:** Structured logging with rotation (no secrets in logs)
- **Health endpoint:** `GET /health` for load balancer health checks

**Implemented as:** `CONSENSUS_ALLOWED_ORIGINS` (comma-separated) sets the
allowed origins; security headers (`X-Content-Type-Options`,
`X-Frame-Options: DENY`, `Referrer-Policy`) come from `server/middleware.py`,
and served images get their own restrictive CSP. A POST to `/api/` or
`/auth/` must be JSON or carry `X-Consensus-Request` (CSRF). An unexpected
error is answered with a summary and the exception class only, never the
exception's message or a stack trace (in every mode). Logs go to stderr and
to a rotating file, `<data dir>/logs/consensus.log`. `GET /health` returns
`{"status": "ok", "active_sessions": N}`. URL fetches by tools refuse
non-public hosts (SSRF guard). In `--multi-user` the same holds for a
provider's base URL, an HTTP MCP server's URL and the embedding endpoint,
which a visitor enters: the server connects only to public addresses (#185,
#186). The one exception is the default embedding endpoint,
`http://localhost:11434`, the Ollama on the server itself. The Python tools
(`execute_python`, `install_python_package`) are not offered in
`--multi-user`: they would run a visitor's code as the server. An MCP config
file (`mcp_servers.json`) is not loaded in `--multi-user` either: a visitor
could read the headers and env in it. If the server reaches the internet
through an HTTP(S) proxy, hosts are still checked, but the connection is not
pinned to the checked address (the log says so once, as a warning).

---

## 3. Server Stack

```
Internet
  │
  ▼
OCI Flexible Load Balancer (free, TLS termination with Let's Encrypt cert)
  │
  ▼
Caddy (reverse proxy, auto-HTTPS for direct access)
  │   └── /*         → proxy to localhost:8080
  ▼
aiohttp (consensus --web --multi-user --host 127.0.0.1 --port 8080)
  │   ├── Security headers, CORS, rate limit, CSRF and auth middleware
  │   ├── Static frontend (served at the site root)
  │   └── API handlers → per-session ConsensusApp (session cookie)
  ▼
SQLite (per-session databases in /opt/consensus/data/sessions/,
        accounts in <data dir>/auth.db)
```

**Why Caddy instead of Nginx:**
- Zero-config automatic HTTPS via Let's Encrypt (handles cert renewal)
- Simpler configuration (3-line Caddyfile vs multi-block nginx.conf)
- Works well as a backup if you skip the OCI load balancer

---

## 4. VM Setup Procedure

### 4.1 Provision the Instance

1. Sign up for Oracle Cloud, select a less-popular home region
2. Upgrade to PAYG immediately, set $0.01 budget alert
3. Create ARM A1 Flex VM: 2 OCPU, 12 GB RAM, Ubuntu 24.04
4. Add SSH key, note the public IP
5. Configure VCN security list: allow TCP 80, 443 ingress from 0.0.0.0/0
6. Configure instance iptables:
   ```bash
   sudo iptables -I INPUT -p tcp --dport 80 -j ACCEPT
   sudo iptables -I INPUT -p tcp --dport 443 -j ACCEPT
   sudo netfilter-persistent save
   ```

### 4.2 Install Dependencies

```bash
sudo apt update && sudo apt install -y git curl debian-keyring debian-archive-keyring apt-transport-https
# Install uv (Python environments and packages; never pip directly)
curl -LsSf https://astral.sh/uv/install.sh | sh
# Install Caddy
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt update && sudo apt install caddy
```

### 4.3 Deploy Application

```bash
sudo mkdir -p /opt/consensus
sudo chown ubuntu:ubuntu /opt/consensus
cd /opt/consensus
git clone https://github.com/hherb/consensus.git .
uv venv                 # creates .venv
uv pip install -e .     # all features are default dependencies
mkdir -p data/sessions
```

### 4.4 Configure Caddy

`/etc/caddy/Caddyfile`:
```
your-domain.com {
    # The app serves its own frontend at the site root
    reverse_proxy /* localhost:8080

    header {
        X-Content-Type-Options nosniff
        X-Frame-Options DENY
        Referrer-Policy strict-origin-when-cross-origin
    }
}
```

### 4.5 Create systemd Service

`/etc/systemd/system/consensus.service`:
```ini
[Unit]
Description=Consensus Discussion Platform
After=network.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/opt/consensus
Environment=CONSENSUS_ALLOWED_ORIGINS=https://your-domain.com
Environment=CONSENSUS_BASE_URL=https://your-domain.com
Environment=CONSENSUS_SESSION_DIR=/opt/consensus/data/sessions
# Caddy runs on this machine: take each visitor's address from its header.
# Enough when DNS points at this VM; for a load balancer see below
Environment=CONSENSUS_TRUSTED_PROXIES=127.0.0.1
# Email confirmation of registrations, password reset (recommended for a
# public server)
# Environment=CONSENSUS_SMTP_HOST=smtp.example.com
# Environment=CONSENSUS_SMTP_FROM=noreply@your-domain.com
# Environment=CONSENSUS_SMTP_USERNAME=...
# Environment=CONSENSUS_SMTP_PASSWORD=...
# OAuth (optional — set client ID + secret for each provider you want)
# Environment=CONSENSUS_GITHUB_CLIENT_ID=...
# Environment=CONSENSUS_GITHUB_CLIENT_SECRET=...
# Environment=CONSENSUS_GOOGLE_CLIENT_ID=...
# Environment=CONSENSUS_GOOGLE_CLIENT_SECRET=...
# (LinkedIn and Apple likewise; callback URL: https://your-domain.com/auth/oauth/callback/<provider>)
ExecStart=/opt/consensus/.venv/bin/python -m consensus --web --multi-user --host 127.0.0.1 --port 8080
Restart=always
RestartSec=5
MemoryMax=4G

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable consensus
sudo systemctl start consensus
sudo systemctl enable caddy
sudo systemctl start caddy
```

**Behind the OCI load balancer** (section 3) Caddy sees only the balancer's
address, and all visitors would share one rate-limit count. Name the
balancer's subnet (here `10.0.0.0/24`) in both places. At the top of the
Caddyfile:

```
{
    servers {
        trusted_proxies static 10.0.0.0/24
    }
}
```

and in the service `CONSENSUS_TRUSTED_PROXIES=127.0.0.1,10.0.0.0/24`.

### 4.6 Domain & DNS

- Register a domain (or use a free subdomain service)
- Point A record to the OCI instance's public IP
- Caddy handles Let's Encrypt certificate automatically

---

## 5. Deployment Automation

Add a simple deploy script (`deploy.sh`) to the repo:

```bash
#!/bin/bash
set -e
cd /opt/consensus
git pull origin main
uv pip install -e .
sudo systemctl restart consensus
echo "Deployed $(git rev-parse --short HEAD)"
```

---

## 6. Monitoring & Maintenance

- **Health check:** OCI LB pings `GET /health` every 30s
- **Logs:** `journalctl -u consensus -f`
- **Disk usage:** Monitor session DB growth (expired sessions' databases are deleted by the `SessionManager`)
- **Updates:** SSH in, run `deploy.sh`
- **Backups:** OCI provides free boot volume backups (5 backups included)

---

## 7. Implementation Order

| # | Task | Priority | Complexity | Status |
|---|------|----------|------------|--------|
| 1 | Session isolation (`SessionManager`) | Critical | Medium | Done |
| 2 | Client-side API key management (BYOK) | Critical | Medium | Done |
| 3 | Health endpoint | High | Trivial | Done |
| 4 | Rate limiting middleware | High | Low | Done |
| 5 | Security headers middleware | High | Low | Done |
| 6 | CORS update for production domain | High | Low | Done (`CONSENSUS_ALLOWED_ORIGINS`) |
| 7 | Production logging (no secrets) | Medium | Low | Done (rotating log file) |
| 8 | Deploy script | Medium | Trivial | Documented in [docs/deployment-guide.md](docs/deployment-guide.md) |
| 9 | VM provisioning & config | Final | Manual | Per deployment |

**Tasks 1 and 2 were the only ones requiring significant code changes.** Everything else was configuration or small middleware additions.

---

## 8. Cost Summary

| Item | Cost |
|------|------|
| OCI VM (ARM A1, 2 OCPU / 12 GB) | Free |
| OCI Load Balancer | Free |
| OCI Storage (47 GB boot) | Free |
| OCI Bandwidth (10 TB/mo) | Free |
| Domain name | ~$10/year (or free with freenom/duckdns) |
| TLS certificate | Free (Let's Encrypt via Caddy) |
| LLM API costs | Paid by users (BYOK) |
| **Total** | **$0–10/year** |
