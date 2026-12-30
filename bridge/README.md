# agent-inbox-bridge

Local bridge API server for the [Agent Inbox](https://github.com/ethereal-kardia/agent-inbox) Android client.

It exposes your local AI coding agent sessions (`agy`, `hermes`, `opencode`) over your private network (LAN / Tailscale) with QR-code pairing and JWT authentication.

## Quick Start

```bash
# Run directly with uvx (no manual virtualenv needed)
uvx agent-inbox-bridge start
```

Or install with `pip`:

```bash
pip install agent-inbox-bridge
agent-inbox-bridge start
```

## Useful Commands

```bash
# Check detected agents and environment health
agent-inbox-bridge doctor

# Print a fresh pairing QR code for the Android app
agent-inbox-bridge pair
```

## Links

- Source & Documentation: https://github.com/ethereal-kardia/agent-inbox
- Getting Started Guide: https://github.com/ethereal-kardia/agent-inbox/blob/main/docs/GETTING_STARTED.md
- License: MIT