# Example org pack

An org pack holds what is true for every repository in one organization but must not be public:
knowledge sources, ticket conventions, compliance rules, egress policy, observability, notification
channel, and extra stack profiles. Copy this folder into a private repository, replace the placeholders,
and register it with `harness org add <git-url> --name <name>`. Projects opt in with `org = "<name>"`.
