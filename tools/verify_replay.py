#!/usr/bin/env python3
"""Verify a local full (post-reveal/admin) replay without provider calls."""

import argparse
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "stickblade"))
from replay_verifier import reconstruct

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("replay", type=Path)
    args = parser.parse_args()
    import pygame

    pygame.init()
    pygame.display.set_mode((10, 10))
    data = json.loads(args.replay.read_text())
    # Match the simulate CLI's {summary, replay} envelope as well as raw API replays.
    replay = data.get("replay", data) if isinstance(data, dict) else data
    result = reconstruct(replay)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result.get("deterministic_verified") else 1)
