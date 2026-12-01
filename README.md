# whisper-relay

whisper-relay is a **voice transport API** for **LifeOS**, **Hermes**, and optional **OpenClaw Agent** mode. The **client UI** is LifeOS responsive `/chat` ([ADR-005](docs/adr/005-lifeos-owned-chat-client.md)); this service handles STT, text-backend routing, and TTS only.

whisper-relay turns speech into text, submits that text to a **text backend** (LifeOS, the OpenClaw voice-adapter in [agents](https://github.com/nbramia/agents), or Hermes), then speaks the reply. It does not run an agent, duplicate orchestrator tools, or make routing decisions.

## How it fits together

whisper-relay sits between LifeOS `/chat` and local services on your Linux workstation:

| Component | Role |
|-----------|------|
| **LifeOS `/chat`** | Unified text + voice client (phone bookmark over Tailscale HTTPS) |
| **whisper-relay** (this repo) | Voice transport API — normalize audio, STT, text backend, TTS; trusted-local raw STT for Pebble ([ADR-009](docs/adr/009-trusted-local-raw-stt.md)) |
| **linux-whisper** | Local STT + polish (same pipeline as desktop dictation) |
| **LifeOS** (LifeOS mode) | Orchestrator — tools, memory, planning, engine handoffs |
| **voice-adapter** (Agent mode) | OpenClaw HTTP bridge in agents repo — session + escalation ([ADR-004](docs/adr/004-dual-text-backends.md)) |
| **Hermes** (Hermes mode) | Third text backend, same SSE contract ([ADR-004](docs/adr/004-dual-text-backends.md)) |

```mermaid
flowchart TB
  phone["Phone browser<br/>LifeOS /chat"]

  subgraph lifeos["LifeOS :8000"]
    chat["/chat UI"]
    proxy["/api/voice/* proxy"]
    chat --> proxy
  end

  subgraph relay["whisper-relay :9788"]
    direction TB
    norm["Normalize audio"]
    stt["Transcribe + polish"]
    router["Text backend router"]
    tts["Synthesize speech"]
    norm --> stt --> router --> tts
  end

  lw["linux-whisper"]
  pebble["Pebble receiver\ntrusted-local raw STT"]
  orch["LifeOS<br/>POST /api/ask/stream"]
  agent["voice-adapter<br/>:8100"]
  hermes["Hermes<br/>:8790"]

  phone --> chat
  proxy -->|"voice turn"| norm
  pebble -->|"raw recognition"| norm
  tts -->|"SSE + audio"| proxy
  stt -.-> lw
  router -->|"backend=lifeos"| orch
  router -->|"backend=agent"| agent
  router -->|"backend=hermes"| hermes
```

**One turn:** record in LifeOS voice mode → LifeOS proxies to whisper-relay → STT/TTS + text backend → spoken reply in the same conversation thread.

## What it does

- Voice turn API for LifeOS `/chat` (proxied same-origin over Tailscale HTTPS)
- Multi-turn conversations — separate `conversation_id` threads per backend (LifeOS, Agent, or Hermes)
- **LifeOS | Agent | Hermes** backend selection from the LifeOS client ([ADR-004](docs/adr/004-dual-text-backends.md))
- Per-turn `persona_id`, `modality=voice`, and `model_override` forwarded to LifeOS and Hermes ([ADR-006](docs/adr/006-hermes-third-text-backend.md)); the agent backend stays context-poor by design
- Spoken status updates during long tool rounds
- Engine handoffs in LifeOS mode (`claude_intent` → `/api/chat/handoff`)
- A voice turn runs as a server-owned task, so closing the page after sending does not lose it ([ADR-010](docs/adr/010-server-owned-voice-turns.md))
- Barge-in cancels the turn explicitly in LifeOS mode (`/api/chat/cancel`), not by dropping the stream ([ADR-007](docs/adr/007-explicit-turn-cancellation.md))
- Headless autostart via systemd (API on `127.0.0.1:9788`)

## What it does not do

whisper-relay is transport only. It does not:

- Run an agent, define tools, or classify intent
- Listen continuously or stream STT in real time
- Replace LifeOS or linux-whisper — it calls them

Not supported today: native mobile app, WebRTC, third-party voice platforms (Vapi, Retell, Twilio, LiveKit, OpenAI Realtime, etc.).

## Quick start

```bash
git clone <repository-url> whisper-relay
cd whisper-relay
pip install -e ".[dev]"
pip install -e ../linux-whisper   # sibling checkout; GPU STT

# System deps (Ubuntu)
sudo apt install ffmpeg espeak-ng

# Kokoro TTS models (see ADR-003)
bash scripts/setup-kokoro.sh

# Copy env template only on a fresh clone (skip if .env already exists):
#   test -f .env || cp .env.example .env
# If .env is a symlink, cp overwrites the link target — edit the Sync copy directly.

# Run API on localhost (LifeOS reverse-proxies /api/voice/* here)
uvicorn voice_gateway.main:app --host 127.0.0.1 --port "${VOICE_GATEWAY_PORT:-9788}"
```

**Phone:** open LifeOS `/chat` over Tailscale HTTPS — see LifeOS `scripts/setup-tailscale.sh` and `TAILNET_HTTPS_URL` in LifeOS `.env`. Example: `https://<machine>.<tailnet>.ts.net/chat`

Legacy direct hits to whisper-relay `GET /` redirect (301) to `{LIFEOS_BASE_URL}/chat`.

For CI or local dev without Kokoro models, set `TTS_BACKEND=null` in `.env`. `TTS_BACKEND=elevenlabs` speaks in an ElevenLabs voice instead, sending the spoken text to ElevenLabs and falling back to Kokoro on any failure ([ADR-011](docs/adr/011-optional-elevenlabs-tts.md)).

### LifeOS integration

LifeOS `/chat` is the client ([ADR-005](docs/adr/005-lifeos-owned-chat-client.md)). LifeOS reverse-proxies `/api/voice/*` to whisper-relay so the browser stays same-origin. Set in **LifeOS** `.env`:

```bash
VOICE_GATEWAY_URL=http://127.0.0.1:9788
```

whisper-relay listens on `127.0.0.1:9788` by default (`VOICE_GATEWAY_PORT=9788`). Direct browser → whisper-relay calls with CORS are a documented fallback only, not the primary path.

### Trusted-local raw STT

Pebble's receiver may call the additive local detailed-STT route; it is not a
public webhook and does not replace existing polished voice contracts. Configure
the separate token outside Git and follow the boundary, retry, and deployment
requirements in [ADR-009](docs/adr/009-trusted-local-raw-stt.md).

### Agent mode smoke test

With [voice-adapter](https://github.com/nbramia/agents) running (`curl -s localhost:8100/healthz` → `{"ok":true,...}`):

1. Set `AGENT_BACKEND_URL=http://127.0.0.1:8100` in `.env`
2. Open LifeOS `/chat` over Tailscale HTTPS, select **Agent**, use voice mode
3. Optional: `curl -s localhost:9788/health/backends`

### Hermes mode smoke test

Check **reachability, not configuration** — `configured: true` only means a URL is set,
and a URL pointing at a port nothing serves reports exactly that ([#35](https://github.com/nbramia/whisper-relay/issues/35)).

1. Set `HERMES_BACKEND_URL` to the adapter's listen address (its own default is `http://127.0.0.1:8790`) and `HERMES_BACKEND_TOKEN` to the adapter's `LIFEOS_ADAPTER_AUTH_TOKEN`
2. Restart whisper-relay, then confirm the backend answers:

   ```bash
   curl -s localhost:9788/health/backends | python3 -m json.tool
   # hermes → {"configured": true, "reachable": true, "url": "http://127.0.0.1:8790"}
   ```

   `reachable: false` with `configured: true` means the URL is wrong or the adapter is
   down — fix that before driving a turn; a spoken turn against it goes nowhere.
3. Drive one real turn: open LifeOS `/chat` over Tailscale HTTPS, select **Hermes**, use voice mode

## Prerequisites

- Linux workstation on your tailnet (GPU recommended for linux-whisper)
- **linux-whisper** installed and configured (`~/.config/linux-whisper/config.yaml`)
- **LifeOS** running and reachable — set `LIFEOS_BASE_URL` explicitly (required, no default: a same-host default risks silently answering as another operator's LifeOS on a shared host, [#49](https://github.com/nbramia/whisper-relay/issues/49)); a fresh install is typically `http://127.0.0.1:8000`
- **agents voice-adapter** (optional) for Agent mode — `docker compose --profile voice up` in [agents](https://github.com/nbramia/agents); set `AGENT_BACKEND_URL=http://127.0.0.1:8100` (see [ADR-004](docs/adr/004-dual-text-backends.md))
- **Hermes** (optional) for Hermes mode — set `HERMES_BACKEND_URL` explicitly to the adapter's listen address (its own default is `http://127.0.0.1:8790`, i.e. `LIFEOS_ADAPTER_PORT`, not a number chosen here); whisper-relay itself has no default for this setting, so an enabled-but-unset address is treated as unavailable rather than guessed ([#41](https://github.com/nbramia/whisper-relay/issues/41)). Set `HERMES_BACKEND_TOKEN` to the adapter's `LIFEOS_ADAPTER_AUTH_TOKEN` (see [ADR-006](docs/adr/006-hermes-third-text-backend.md))
- `ffmpeg` for audio normalization
- Tailscale for phone → Linux access
- Kokoro TTS — see [ADR-003](docs/adr/003-kokoro-tts-bm-george.md)

### Autostart on boot (headless)

Set `DEPLOY_*` paths in `.env`, then install user systemd units and enable linger (starts at boot without a graphical login — same pattern as sibling services on a linger-enabled workstation):

```bash
bash scripts/install-autostart.sh
```

This enables `whisper-relay.service` (uvicorn on localhost). Tailscale HTTPS is configured in **LifeOS** (`lifeos-tailscale.service`), not whisper-relay.

```bash
systemctl --user status whisper-relay
journalctl --user -u whisper-relay -f
```

Manual install:

```bash
bash scripts/install-systemd-user.sh
sudo loginctl enable-linger "$USER"   # once per machine
systemctl --user enable --now whisper-relay
```

`scripts/setup-tailscale.sh` is **deprecated** — do not expose whisper-relay UI on the tailnet (ADR-005).

System-wide service alternative (set `DEPLOY_SYSTEMD_USER` in `.env`):

```bash
bash scripts/install-systemd.sh
sudo systemctl enable --now whisper-relay
```

### Co-located instances (two people, one checkout)

Running a second instance from the same checkout (e.g. a second unit for another
person on the same host, per [ADR-008](docs/adr/008-per-tenant-backend-routing.md))
is supported, but give each unit its own `WorkingDirectory=` — a distinct
directory per instance (a second clone, or a bind mount) rather than pointing
both at the same repo path. `Settings()` reads only the process environment by
default (see `VOICE_GATEWAY_DOTENV` above), so each instance's own
`EnvironmentFile=` is authoritative regardless of `WorkingDirectory` — but a
shared directory commonly also holds a `.env` symlink for local dev, and two
instances sharing one `WorkingDirectory` share that file's presence too. A
distinct `WorkingDirectory` per instance removes the ambiguity entirely (issue
#46).

## Documentation

**Contributing / AI agents:** start with [AGENTS.md](AGENTS.md).

| Document | Purpose |
|----------|---------|
| [docs/README.md](docs/README.md) | Documentation index |
| [docs/development-principles.md](docs/development-principles.md) | Engineering principles |
| [docs/specs/standards/code-conventions.md](docs/specs/standards/code-conventions.md) | Python and adapter conventions |
| [docs/specs/standards/testing-standards.md](docs/specs/standards/testing-standards.md) | Testing rules |
| [ADR-001](docs/adr/001-voice-transport-layer.md) | Voice transport layer — what whisper-relay is and is not |
| [ADR-002](docs/adr/002-upstream-integration-boundaries.md) | linux-whisper + LifeOS integration boundaries |
| [ADR-003](docs/adr/003-kokoro-tts-bm-george.md) | Kokoro TTS — `bm_george` voice |
| [ADR-004](docs/adr/004-dual-text-backends.md) | LifeOS vs Agent backend toggle |
| [ADR-006](docs/adr/006-hermes-third-text-backend.md) | Hermes backend + per-backend context capabilities |
| [ADR-005](docs/adr/005-lifeos-owned-chat-client.md) | LifeOS-owned `/chat` client; API-only gateway (Accepted) |
| [ADR-008](docs/adr/008-per-tenant-backend-routing.md) | Per-tenant backend routing — one process serving more than one person |
| [ADR-009](docs/adr/009-trusted-local-raw-stt.md) | Trusted-local raw STT capture interface |

## License

MIT
