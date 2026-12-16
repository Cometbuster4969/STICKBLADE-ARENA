"""Public analytics/voting contract shared by SQLite and Supabase.

Runtime conformance checks method presence; tests additionally exercise real
SQLite, PostgreSQL SQL transactions and projected HTTP adapter responses.
This is not a replacement for hosted Supabase end-to-end deployment tests.
"""

from typing import Protocol, runtime_checkable


@runtime_checkable
class StorageContract(Protocol):
    def metrics_snapshot(self) -> dict: ...
    def quality_rows(
        self,
        sharp=None,
        weapon=None,
        mode=None,
        arena=None,
        blindfolded=None,
        limit=None,
        spec_fingerprint=None,
        public_only=False,
        metrics_only=False,
    ) -> list: ...
    def model_stats(
        self,
        sharp=None,
        weapon=None,
        mode=None,
        arena=None,
        blindfolded=None,
        spec_fingerprint=None,
        public_only=False,
    ) -> list: ...
    def objective_leaderboard(
        self,
        sharp=None,
        weapon=None,
        mode=None,
        arena=None,
        blindfolded=None,
        spec_fingerprint=None,
        public_only=False,
    ) -> list: ...
    def leaderboard(
        self,
        sharp=None,
        weapon=None,
        mode=None,
        arena=None,
        blindfolded=None,
        spec_fingerprint=None,
        public_only=False,
        pooled=False,
    ) -> list: ...
    def preference_pairs(
        self,
        sharp=None,
        weapon=None,
        mode=None,
        arena=None,
        blindfolded=None,
        tier=None,
        spec_fingerprint=None,
        public_only=False,
    ) -> list: ...
    def export_matches(
        self, since=None, until=None, limit=10000, include_votes=True, public_only=False
    ) -> list: ...
    def record_vote(self, mid, choice, **kwargs) -> dict: ...
    def create_match(self, model_a, model_b, sharp, blind=True, weapon="sword", **kwargs) -> str: ...
    def get_match(self, mid) -> dict | None: ...
    def get_replay(self, mid) -> dict | None: ...
    def cancel_match(self, mid) -> bool: ...
    def is_cancelled(self, mid) -> bool: ...
    def finish_match(self, mid, winner_side, method, turns, replay, commentary=None, provenance=None) -> bool: ...
    def recent_matches(self, limit=20) -> list: ...
    def vote_rate_stats(self, window_days=7) -> dict: ...
    def head_to_head(self, a, b, limit=50) -> dict: ...
