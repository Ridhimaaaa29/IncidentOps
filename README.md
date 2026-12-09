# IncidentOps

IncidentOps is scaffolded as a Python package for incident triage, diagnosis,
runbook retrieval, and guarded remediation.

## Project layout

- `src/incidentops/` contains the application package, graph nodes, tools, and
  Milvus-backed runbook retrieval.
- `runbooks/` contains Markdown operational runbooks.
- `scripts/` contains the runbook seeding and incident CLI entry points.
- `tests/` contains replay and failure-drill test modules.

Copy `.env.example` to `.env` and add the provider API key(s) you intend to use.
The local `.env` file is ignored by Git. Runtime implementation is not yet
provided in the scaffold modules.