# Algorithm upgrades — design

Date: 2026-12-02 · Status: approved (autonomous mode) · Group D of the post-gap roadmap

Five places where the kit uses a first-cut heuristic. Each upgrade keeps its interface, is deterministic
(same inputs, same output), and is measured: retrieval changes with `ahk eval retrieval`, the forecast and
calibration with tests on known data.

## D1. Delivery forecast: Monte Carlo over real throughput

Today `plan.progress` divides features shipped by days elapsed and extrapolates a straight line. One good
week makes a milestone look safe; one slow week makes it look lost. Instead:

- History = features shipped per calendar day since the goal started (every shipped feature counts, in a
  milestone or not, as today). Forecast only with at least one shipped feature and 5 days of history.
- 2,000 simulated futures: each future day draws a day from the history (bootstrap). Seeded from the goal
  and today, so `ahk status` says the same thing twice in a day.
- For the current milestone: the probability of shipping its remaining features by its due date, and the
  dates by which that happens with 50% and 85% probability. For the goal: the probability that every
  remaining feature ships by the deadline.
- The scope-cut advice keeps as many remaining features as ship before the due date in 85% of futures and
  moves the rest (today it uses the straight line).
- `progress_text` prints the forecast line: `Forecast (N days of history): M1 on time 62% · 85% by
  2026-12-20 · goal 40%`. Velocity stays in the data for compatibility.

## D2. Judge calibration from the labelled ledger

Judge thresholds (`[judge.thresholds.<backend>]`) are fixed guesses. Shipped features label past judge
decisions good or bad (Group A), so the kit can check how well a judge's probability matches reality.

`ahk judge calibrate [--backend kev|llm]` reads labelled ledger entries:

- an `evaluate` check: p = the judge's "yes" probability, truth = the verdict was right (label good) or
  wrong (label bad), so "the check really held" = verdict passed XOR label bad;
- a `rank` call: p = the best candidate's probability, truth = label good.

A decision is wrong when its entry is labelled bad: for an evaluate entry, the failing checks when a
person overrode a catch, else the passing ones; a failing check in a good entry is a correct catch, not a
wrong decision. It reports per backend: the number of labelled decisions and wrong ones, Brier score, expected calibration
error over 10 bins with the reliability table, and suggested thresholds from an isotonic fit
(pool-adjacent-violators): the lowest p whose calibrated rate reaches 0.95 (`auto`), 0.85 (`keep`) and 0.5
(`review`), each with at least 10 decisions at or above it, rounded up to two decimals.

Labels are lopsided: a wrong "pass" is only labelled when a person marks it (`ahk ledger label … bad`).
So a suggestion that would *lower* a threshold is held back unless the data has at least 5 wrong
decisions; raising is always suggested. With fewer than 30 labelled decisions the command says so and
suggests nothing. It never writes configuration: it prints a TOML snippet to apply by hand.

## D3. Context packs: interleave sources, drop near-duplicates

Today a pack is rules, then runtime items, then every knowledge hit, then code, then experience, cut at the
token budget with a `break`: a few long knowledge chunks can starve code and experience entirely, and two
chunks of the same document can both get in.

- Rules (invariants) and live runtime items stay first and are never dropped as duplicates (two
  incidents with the same stack are two incidents). Experience items are compared on their lesson, not
  their metadata.
- The rest is fused by reciprocal rank: an item's place is its rank within its own source; ties go to the
  source with the larger share in the task's recipe. Each source's best item comes before any source's
  second.
- An item whose text is near-identical (stemmed word overlap ≥ `[context] duplicate_similarity`, default
  0.8) to one already in the pack is dropped (MMR with a hard threshold).
- An item that does not fit the remaining budget is skipped, not the end of the pack: shorter ones after it
  still get in.

## D4. Learned source shares

Recipe shares (`core/context.toml`) are starting guesses. The context log records, per pack, which items
were injected and which the agent then expanded — the agent saying "this one was useful".

- Per task type and adaptive source (rag, code, experience; rules are fixed): the expansion rate is
  estimated as a Beta posterior shrunk toward the task type's overall rate with 20 pseudo-observations.
- A source's share is multiplied by its rate over the overall rate, clamped to [0.5, 2], and the adaptive
  shares are renormalised to their original total (rules and reserve never change).
- Only after 20 packs of that task type (the last 500 count); `[context] adaptive_shares = false` turns it
  off. `ahk eval report` shows the learned shares.

## D5. Similarity and experience ranking

Word-set Jaccard misses morphological variants ("refunds rounded" vs "refund rounding").

- `util.similarity`: Jaccard over lightly stemmed words (plural, -ing, -ed, -ation, -ment…; a doubled
  final consonant is folded). Used for experience recall, feedback clustering (both only rank or group
  for a person to review) and D3's duplicate check. Not used where a match destroys or grants something:
  merging a promoted lesson into an existing one (it discards the new wording, so "invalidation after
  deploy" must not absorb "invalidations before deploys"), the judge's confirmation reuse
  (`carry_min_similarity`) and precedents keep exact words.
- Experience ranking weighs past outcomes as a Beta posterior: similarity × (0.5 + (1 + used_ok) /
  (2 + used_ok + wrong)). A lesson that was wrong once ranks below an equally similar untested one;
  repeated successes help with diminishing returns.

## Out of scope

MinHash/TF-IDF (corpora are hundreds of records), code-graph blast radius for review triggers and
symbol-level doc drift (separate work), automatic threshold changes.

## Testing

- D1: seeded forecasts on known histories (always ships → 100% on time; rarely ships → low); advice keeps
  what ships in 85% of futures; too little history → no forecast; same answer twice.
- D2: pool-adjacent-violators on known sequences; thresholds from synthetic ledgers; lowering held back
  with fewer than 5 wrong decisions; too few labels → no suggestion.
- D3: a long knowledge chunk no longer starves experience; near-duplicate chunks collapse; a too-long item
  is skipped and later ones still fit.
- D4: shares move toward the source that gets expanded, stay within bounds and sum, and do not move
  before 20 packs.
- D5: stems and similarity on variants; a wrong lesson ranks lower; paraphrased lessons dedupe.
