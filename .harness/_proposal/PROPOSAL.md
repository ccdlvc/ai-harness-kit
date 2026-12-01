# Review this proposal

The layers were detected from file paths only. Before accepting, check:
- every layer's paths, and add layers the heuristic missed;
- the verify suites and matrix (variants such as tenants or regions);
- invariants specific to this repository (migrations, masking, contracts).
An agent can refine these files with the `harness-init` skill. Then run: ahk init --accept
