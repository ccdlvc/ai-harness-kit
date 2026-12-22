# Retrieval corpus

A fixed, synthetic corpus for measuring retrieval: twenty short documents about a made-up parcel-locker
network under `docs/`, and twelve cases in `.harness/evals/retrieval.toml`, each naming the document a query
should find. Nothing in it is real.

Copy it into an empty git repository and measure there, so the kit's own documents do not mix in:

```bash
cp -R examples/retrieval-corpus /tmp/rc && git -C /tmp/rc init -q && cd /tmp/rc
ahk eval retrieval --runs 3          # hit rate, recall, MRR; p50 / p95 of prepare and expand; engines, fallbacks
```

With the local RAG installed the first run also syncs `docs/` into the index. Keep the corpus unchanged
between a measurement before a change and one after it; add cases rather than edit them.
