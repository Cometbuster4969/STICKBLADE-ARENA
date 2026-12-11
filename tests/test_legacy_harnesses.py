"""Keep standalone regression scripts in the real test gate, not print-only."""

import os
import runpy
import subprocess
import sys

import pytest
import conftest


@pytest.mark.parametrize(
    "name", ["test_model_stats_supabase", "test_preference_pairs_supabase"]
)
def test_storage_harnesses(name, tmp_path, monkeypatch):
    conftest.init_pygame()
    monkeypatch.chdir(tmp_path)
    runpy.run_path(str(conftest.ENGINE / (name + ".py")), run_name="__main__")


@pytest.mark.parametrize(
    "name", ["test_audit_fixes", "test_bow_mobility", "test_headless", "test_phases"]
)
def test_physics_harnesses(name, tmp_path):
    result = subprocess.run(
        [sys.executable, str(conftest.ENGINE / (name + ".py"))],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=90,
        env={**os.environ, "SDL_VIDEODRIVER": "dummy", "SDL_AUDIODRIVER": "dummy"},
    )
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
