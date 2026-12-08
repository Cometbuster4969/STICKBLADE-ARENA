Ledger state for .github/workflows/publish-clips.yml lives here.

clips-made.json    which fights have been rendered (clip_make --ledger)
clips-posted.json  which clips have been published (clip_publish --ledger)

Both are committed by the workflow on purpose: runners have no durable disk,
and a cache miss must never become a duplicate post.
