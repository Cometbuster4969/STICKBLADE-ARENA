# examples/

Runnable, self-contained things a researcher can copy without reading the
engine. Everything here works offline with no API key.

## `minimal_bot.py` — the bot interface in ~40 lines

The smallest complete fighter. It shows the whole contract: subclass
`BotBrain`, set `label`, implement `decide(state)`, draw from `self._rng`,
return `_sanitize(...)`.

```bash
SDL_VIDEODRIVER=dummy PYTHONPATH=stickblade python3 examples/minimal_bot.py
SDL_VIDEODRIVER=dummy PYTHONPATH=stickblade \
    python3 examples/minimal_bot.py --opponent bot:pro --weapon spear --seed 7
```

To put it on the roster permanently, register it in `_BOT_REGISTRY` in
`stickblade/bots.py` (the script's `register()` shows the one-liner).

This is an interface template, not a validated competitive baseline.
Outcomes depend on the seed, weapon and protocol revision; inspect a fresh
run rather than relying on historical win/loss anecdotes.

## Fixtures

- **Display fixture:** `stickblade-web/public/demo_replay.json` is a stored
  scripted replay, not live provider evidence. Check its metadata before
  comparing it with the current spec; older fixtures may not reconstruct.
- **Generate and reconstruct a new fight** (from the repository root):

  ```bash
  python tools/run_match.py simulate --a mock:duelist --b bot:pro --seed 42 --out /tmp/stickblade-match.json
  python tools/verify_replay.py /tmp/stickblade-match.json
  ```

  This uses explicit offline fighters. The verifier re-simulates physics
  from decisions and timing; it does not repeat LLM inference.
- **Structural audit:** `python tools/run_match.py verify <raw-replay.json>`
  checks integrity/anti-gaming, not physics reconstruction. It expects a raw
  replay, not the simulate command's `{summary, replay}` wrapper.
- **Python API tour:** `python tools/run_match.py spec --json`, then
  `GET /api/benchmark/spec` on a running backend.

See [docs/LOCAL_DEV.md](../docs/LOCAL_DEV.md) for the full tool inventory and
troubleshooting.
