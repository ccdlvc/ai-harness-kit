# Security policy

## Reporting a vulnerability

Report it privately: on the repository's **Security** tab choose **Report a vulnerability** (GitHub private
vulnerability reporting). Do not open a public issue or pull request for it.

Include what you can: the kit version (`ahk --version`), what an attacker needs (a cloned repository, a
skill source, a wiki page…), what they gain, and steps to reproduce.

## Scope

The kit treats a cloned repository, retrieved documents, public skills and model output as untrusted. Reports
of special interest:

- a repository's `.harness/harness.toml` or files changing where data or credentials go (see "Trusted
  configuration keys" in `docs/design/architecture.md`);
- classified or secret content leaving the machine past the egress guard;
- an agent forging evidence, verdicts or approvals that a gate accepts;
- a gate or protected path an agent can get around;
- a skill that passes the scan and still carries instructions or code it should not.

Out of scope: an attacker who already controls the user's account or the harness home (`~/.ai-harness`).

## Supported versions

The latest tagged release and `main`.
