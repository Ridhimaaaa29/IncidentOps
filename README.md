# IncidentOps — Supervisor-Worker Incident Response Desk

IncidentOps is a Python-based incident response MVP that demonstrates how a supervisor-worker architecture can coordinate incident triage, parallel diagnostics, root-cause hypothesis ranking, runbook retrieval, and risk-controlled remediation.

The workflow is orchestrated using **LangGraph**. It combines structured LLM outputs, asynchronous diagnostic tools, retrieval-augmented runbook search, human approval checkpoints, and an append-only audit trail.

The application provides a Streamlit dashboard for initiating incidents, reviewing diagnostic evidence, approving or rejecting risky actions, and inspecting the generated postmortem.

## Problem Statement

During an operational incident, engineers need to quickly understand the severity of the issue, identify the affected service, investigate available signals, determine a probable root cause, and choose an appropriate remediation.

IncidentOps models this workflow through a coordinated supervisor-worker system. It aims to make the process structured, traceable, and safer by requiring human approval before risky remediation actions.

## Key Features

- **Incident Triage:** Classifies incoming alerts by severity and affected service.
- **Supervisor Routing:** Uses a LangGraph supervisor node to decide which workflow component should execute next.
- **Parallel Diagnostics:** Collects log, metric, and recent-change evidence concurrently using Python asyncio.
- **Hypothesis Ranking:** Generates and ranks possible root causes using structured outputs.
- **Runbook Retrieval:** Retrieves relevant operational runbooks using vector similarity search.
- **Guarded Remediation:** Creates remediation proposals and performs a dry-run simulation before execution.
- **Human-in-the-Loop Approval:** Uses LangGraph interrupts to pause risky actions until an approval decision is received.
- **Failure Handling:** Includes timeouts, bounded retries, log-size limits, routing guards, and remediation-cycle limits.
- **Escalation:** Prepares an evidence-rich escalation package when the workflow cannot safely proceed.
- **Postmortem Generation:** Produces a draft incident report with an audit timeline for human review.

## Architecture

```mermaid
flowchart TD
    A[Incoming Incident Alert] --> B[Triage Node]
    B --> C[Supervisor Node]

    C --> D[Parallel Diagnosis]
    D --> E[Logs Tool]
    D --> F[Metrics Tool]
    D --> G[Recent Changes Tool]

    E --> H[Evidence Collection]
    F --> H
    G --> H

    H --> I[Hypothesis Ranker]
    I --> C

    C --> J[Remediation Node]
    J --> K[Runbook Retrieval]
    K --> L[Proposal and Dry Run]
    L --> M{Risky Action?}

    M -->|Yes| N[Human Approval]
    M -->|No| O[Apply and Verify Simulation]
    N -->|Approved| O
    N -->|Rejected| C
    N -->|Timeout| P[Escalation]

    O --> Q{Outcome}
    Q -->|Resolved| R[Postmortem]
    Q -->|Continue or Revert| C
    Q -->|Escalate| P

    C -->|Escalation Decision| P
    P --> R
    R --> S[Audit Trail and Dashboard]
```

## Technology Stack

| Component | Technology |
|---|---|
| Programming Language | Python 3.11+ |
| Workflow Orchestration | LangGraph |
| LLM Integration | LangChain, Groq |
| Structured Validation | Pydantic |
| Asynchronous Execution | asyncio |
| Retrieval | Milvus Lite, Sentence Transformers |
| Checkpointing | SQLite, AsyncSqliteSaver |
| Frontend | Streamlit |
| Testing | Pytest |

## Project Structure

```text
IncidentOps/
│
├── src/
│   └── incidentops/
│       ├── nodes/
│       │   ├── triage.py
│       │   ├── supervisor.py
│       │   ├── diagnosis.py
│       │   ├── ranker.py
│       │   ├── remediation.py
│       │   ├── escalate.py
│       │   └── postmortem.py
│       │
│       ├── tools/
│       │   ├── observability.py
│       │   └── executor.py
│       │
│       ├── rag/
│       │   └── milvus_store.py
│       │
│       ├── graph.py
│       ├── state.py
│       ├── schemas.py
│       ├── guards.py
│       ├── config.py
│       └── llm.py
│
├── ui/
│   └── app.py
│
├── runbooks/
│   ├── api_gateway_5xx.md
│   └── checkout_db_pool.md
│
├── scripts/
│   ├── run_incident.py
│   └── seed_milvus.py
│
├── tests/
│   ├── test_replay.py
│   └── test_failure_drills.py
│
├── .env.example
├── pyproject.toml
└── README.md
```

## Workflow Overview

1. An incident is initiated through the Streamlit dashboard.
2. The triage node classifies the alert and identifies the affected service.
3. The supervisor selects the next workflow component.
4. The parallel diagnosis node invokes log, metric, and recent-change tools concurrently.
5. The hypothesis ranker evaluates the collected evidence and produces candidate root causes.
6. The supervisor routes the workflow towards remediation.
7. The remediation node retrieves relevant runbooks, creates a proposal, and performs a dry-run simulation.
8. Risky actions pause at a human approval checkpoint.
9. Following approval, the system simulates remediation and verification.
10. The workflow either resolves, continues, reverts, or escalates the incident.
11. A postmortem draft and audit trail are displayed in the dashboard.

## Getting Started

### Prerequisites

- Python 3.11 or later
- pip
- Git
- A Groq API key (optional; deterministic fallback logic is available)

### 1. Clone the repository

```bash
git clone https://github.com/Ridhimaaaa29/IncidentOps.git
cd IncidentOps
```

### 2. Create a virtual environment

```bash
python -m venv .venv
```

Activate it on Windows PowerShell:

```powershell
.venv\Scripts\Activate.ps1
```

### 3. Install dependencies

```bash
python -m pip install --upgrade pip
pip install -e .
```

### 4. Configure environment variables

Copy the example environment file:

```powershell
Copy-Item .env.example .env
```

Add your Groq API key to `.env` if you want to enable LLM-backed structured outputs.

```env
GROQ_API_KEY=your_groq_api_key_here
LLM_MODEL=llama-3.3-70b-versatile
```

The remaining configuration values have defaults in `.env.example`.

Keep your actual `.env` file private and never commit API keys.

### 5. Run the application

```bash
streamlit run ui/app.py
```

Open the local URL provided by Streamlit in your browser.

The application seeds the runbooks when the dashboard starts and provides controls to start an incident or load and resume an existing incident thread.

## Testing

Run the test suite from the repository root:

```bash
pytest -v
```

The test modules cover:

- Runbook retrieval scenarios
- Supervisor routing and repeat-route protection
- Incident replay scenarios
- Log-size truncation
- Tool timeouts and retry behaviour
- Human approval and rejection paths
- Approval timeout escalation
- Remediation-cycle limits
- Revert handling

Test outcomes should be verified in the local environment before treating the suite as passing.

## Current MVP Scope and Limitations

IncidentOps is a controlled demonstration environment, not a production-connected incident response platform.

- Diagnostic tools currently use predefined sample fixtures rather than live observability providers.
- Dry-run, apply, verification, and revert operations are simulated; commands are not executed against a real Kubernetes cluster.
- Runbook retrieval uses Milvus Lite when available, with local fallback behaviour when the vector database cannot be initialized.
- LLM-backed operations use Groq when configured; deterministic fallback logic is available when the provider is unavailable.
- Human approval is implemented through LangGraph interrupts and dashboard controls.
- Escalation currently prepares an evidence package; it does not send notifications to external paging or ticketing systems.
- Postmortems are generated as drafts and require human review.

## Future Improvements

- Integrate real observability platforms such as Prometheus and Grafana.
- Connect remediation execution to a controlled Kubernetes environment.
- Add external incident notification and ticketing integrations.
- Improve evidence-to-hypothesis traceability and retrieval evaluation.
- Add authentication, role-based approval permissions, and deployment monitoring.
- Introduce production-grade persistence and operational telemetry.

---

**IncidentOps — Structured incident investigation with guarded, human-approved remediation.**