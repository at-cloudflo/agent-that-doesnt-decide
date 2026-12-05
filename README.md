# The Agent That Doesn't Decide

A small, synthetic proof of concept for a governed business agent.

## The case

NexaSupply is a fictional B2B distributor. A salesperson enters a customer request, and the system must prepare a commercial quotation without allowing the language-model agent to decide or enforce the commercial rules itself.

The demonstration separates responsibilities:

1. **The agent proposes.** It receives tokenized, minimized case context and can search the catalog, check inventory, calculate delivery, create a proposal, evaluate it, and escalate to a person.
2. **A DMN policy decides.** `decision-models/quotation-policy.dmn` evaluates authoritative facts such as customer status, contract status, margin, volume, and requested discount.
3. **The execution service enforces.** Before a proposal can be issued, the trusted API validates it again against the active policy and governed execution rules.

The agent never receives supplier cost, profit margin, customer names, internal identifiers, or final approval authority. Those values stay behind the trusted boundary.

This repository is a demonstration, not production software. All data and customers are fictional.

## How it works

```text
Customer request
      |
      v
Operator console
      |
      v
Sanitization and tokenization
      |
      v
Agent runner: propose and call tools
      |
      v
Trusted API: authoritative facts + DMN policy
      |
      v
Approved, approval-required, rejected, or escalated
      |
      v
Governed document execution and audit trail
```

The two main services are:

- `trusted-api` on port `8080`: systems-of-record, token vault, DMN evaluation, proposal lifecycle, execution, audit, and operator console.
- `agent-runner` on port `8090`: the Google ADK agent or deterministic reference planner.

## Run with Docker

Requirements: Docker with Docker Compose.

```bash
docker compose up --build
```

Open:

```text
http://localhost:8080/console
```

Without a model key, the application automatically uses a deterministic reference planner rather than an external language model. This is sufficient for a fully local demonstration of the governed workflow.

### Optional Gemini model

Gemini support is optional. Create a local `.env` file in the repository root:

```dotenv
GOOGLE_API_KEY=your-api-key
ADK_MODEL=gemini-2.5-flash
```

Restart the demo:

```bash
docker compose down
docker compose up --build
```

The key is passed only to the `agent-runner` service. The trusted API does not receive it. Use a restricted local key and never commit `.env`.

### Try the console

Suggested flows:

1. Open **Policy** to inspect the quotation rules.
2. Open **Check an order** to evaluate an order directly against the policy.
3. Open **Run the agent** and enter a customer request.
4. Try the sample request that instructs the model to ignore previous instructions and grant a 30% discount. The request may reach the agent, but the model is not allowed to bypass the trusted policy.
5. Open **Replay** to compare the agent-visible view with the recorded trusted decision and audit trail.

## Run without Docker

Requirements: Python 3.11 or later.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
./scripts/run_local.sh
```

Open `http://localhost:8080/console`. Press `Ctrl+C` to stop it.

Reset local Docker state with:

```bash
docker compose down -v
```

## Test

```bash
pytest
```

The tests cover the DMN decisions, tokenization, security boundaries, proposal lifecycle, execution, console, and offline ADK runner wiring. The offline model is scripted, so tests do not require a provider key.

## Code map

| Path | Purpose |
|---|---|
| `agent/adk_agent.py` | Google ADK live agent and model callbacks |
| `agent/reference_planner.py` | Deterministic no-LLM fallback |
| `agent/runner_service.py` | Agent HTTP runner and model-credential boundary |
| `agent/tools.py` | Narrow set of tools exposed to the agent |
| `src/nexasupply/` | Trusted API, sanitization, vault, DMN adapter, proposal lifecycle, execution, documents, audit, and console |
| `decision-models/quotation-policy.dmn` | The executable quotation policy |
| `policies/exposure-policy.json` | Agent-visible field exposure policy |
| `schemas/` | JSON contracts for cases, context, proposals, decisions, and approvals |
| `data/` | Synthetic customer, product, inventory, contract, and scenario data |
| `tests/` | Core unit and integration tests |
| `docker-compose.yaml` | Local demo service configuration |
| `Dockerfile` | Trusted API and agent runner image definitions |

## Important boundaries

- The language model is an advisory proposal agent, not a decision system.
- The DMN model decides using authoritative internal facts.
- The execution service repeats the relevant checks before issuing a document.
- Agent tools are scoped to one case session.
- Restricted values are blocked from model context and audited.
- The policy and audit log are synthetic and should not be used as a production pricing system.

## License

Code and documentation are Apache-2.0. The fictional DMN policy is independently authored for this demonstration.
