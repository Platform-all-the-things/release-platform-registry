# release-platform-registry

Agent and skill registry for the agentic platform, as plain files in git (D15: our own file format stays
the stable interface, whatever registry software sits behind it). Owned by `platform-foundation`.

An **agent inventory** means agent as code: every agent is a versioned `agents/<name>/agent.yaml` file declaring
its owner, skills, tool grants, model route, guardrails, and allowed handoffs. Anything running without a file
here is outside the inventory.

| Path | Purpose |
|---|---|
| `agents/<name>/agent.yaml` | Agent-as-code declaration (owner, skills, toolGrants, modelRoute, guardrails, handoffTo) |
| `schemas/agent.schema.json` | JSON Schema (Draft 2020-12) for `agents/<name>/agent.yaml` |
| `skills/<stage>/skill.yaml` | One skill per Hold Desk stage: metadata, ToolGrant (allowed MCP tools), model route name, output contract, guardrails |
| `skills/<stage>/prompt.md` | The prompt pack for that stage |
| `skills/<stage>/examples.yaml` | Golden cases against the mock ERP seed data |
| `stages.yaml` | Stage list; a stage is live only when `enabled` and a skill exists |
| `tools.yaml` | Catalogue of MCP tools a skill or agent may be granted (mirrors `release-hold-desk-mcp`) |
| `generated/kagent/<name>.yaml` | Generated kagent `api.kagent.dev/v1alpha3` manifests (checked for drift in CI) |
| `inventory/index.html` | Generated single-file static inventory page (no external assets; checked for drift and published as a CI artifact) |
| `scripts/validate.py` | Registry validator (skills, agents, schema, grants, stages, golden cases) |
| `scripts/gen-kagent.py` | Generates `generated/kagent/*.yaml` from `agents/*/agent.yaml` (`--check` fails on drift) |
| `scripts/gen-inventory-page.py` | Generates `inventory/index.html` (`--check` fails on drift) |
| `scripts/gen-scorecard.py` | Generates the per-agent readiness scorecard `scorecard/index.html` and `scorecard.json` (`--check` fails on drift) |
| `scorecard.yaml` | Thresholds for the scorecard (tests, minimum decisions, acceptance, optional cost limit) |

The **credit** and **pricing** stages are live, and `hold-desk-agent` serves both. Inventory, compliance and
shipping are listed and disabled; adding one means adding `skills/<stage>/` and flipping `enabled`.

## Rules the validator enforces

- A skill can only use tools it is granted, and every granted tool must exist in `tools.yaml`.
- No tool may be a release tool; `humanApprovalRequired` (skills) and `humanDecides` (agents) must stay `true`: agents recommend, people release.
- Skills and agents name a model *route* (resolved by LiteLLM), never a vendor model id.
- Versions are `x.y.z`; an enabled stage must have a matching skill; golden-case outcomes must be valid.
- Every `agents/<name>/agent.yaml` conforms to `schemas/agent.schema.json` with a present `owner` (`team` and `contact`) and unique `name` matching its directory.
- Every skill referenced by an agent exists and matches its declared version range; a disabled skill marks dependent enabled agents as `degraded` (warning, not error).
- An agent's `toolGrants` must be a subset of the union of its skills' ToolGrants.
- Every write tool in `guardrails.writeTools` must be marked `writes: true` in `tools.yaml` and present in `toolGrants`; every write-capable tool in `toolGrants` must appear in `guardrails.writeTools`.
- Every `handoffTo` target must exist in `agents/` and cannot reference itself.

## How to add an agent in one PR

1. Create `agents/<name>/agent.yaml` conforming to `schemas/agent.schema.json` (set `kind: Agent`, `name` matching the directory, semver `version`, `owner.{team,contact}`, `description`, `enabled`, `modelRoute`, `skills`, `toolGrants`, `guardrails`, and `handoffTo`).
2. Confirm every skill in `skills` exists under `skills/`, every tool in `toolGrants` is granted by at least one of those skills, and any tool with `writes: true` in `tools.yaml` is explicitly listed in `guardrails.writeTools`.
3. Regenerate derived artifacts:
   ```
   python3 scripts/gen-kagent.py .
   python3 scripts/gen-inventory-page.py .
   ```
4. Validate and run tests:
   ```
   python3 scripts/validate.py .
   python3 -m unittest discover -s tests
   python3 scripts/gen-kagent.py . --check
   python3 scripts/gen-inventory-page.py . --check
   ```
5. Commit:
   - `agents/<name>/agent.yaml`
   - `generated/kagent/<name>.yaml` (for enabled agents)
   - `inventory/index.html`
6. Open one PR against `main`. CI validates the declaration, checks generated files for drift, runs the golden-set evals, and uploads `inventory/index.html` as the `agent-inventory-page` artifact.

## How `release-hold-desk-deploy` consumes generated kagent manifests

Today, `release-hold-desk-deploy` keeps the kagent configuration in four places:

- `agents/hold-desk-agent.yaml` — hand-maintained `api.kagent.dev/v1alpha3` manifests (`ModelConfig`, `RemoteMCPServer`, `AgentTemplate`, `Harness`, `Agent`).
- `scripts/validate_agents.py` — offline CRD schema validator for `agents/*.yaml` against pinned kagent 1.1.0 CRDs.
- `overlays/kagent.yaml` — backend Helm values overlay setting `AGENT_URL=http://agent-bridge` when `AGENT=kagent`.
- `charts/agent-bridge/` — translates `POST /v1/recommend` to kagent A2A calls.

To switch deploy to consume the generated file from this registry (without editing deploy in Task A), mirror the existing `scripts/sync_skill_prompts.py` pattern:

1. Check out `release-platform-registry` (at a pinned ref/tag) and copy `generated/kagent/<name>.yaml` into `release-hold-desk-deploy/agents/<name>.yaml` via a sync script (or verify equality in CI with `diff`).
2. Run `release-hold-desk-deploy/scripts/validate_agents.py` against the pinned kagent 1.1.0 CRDs on the synced file.
3. Keep `release-hold-desk-deploy/agents/` as generated output only so any drift against `release-platform-registry` fails CI.

## Readiness scorecard

`scorecard/index.html` answers "is this agent ready to trust?" for every agent in `agents/`, with four measures:

| Measure | Source | Shown as |
|---|---|---|
| Owner | `agents/<name>/agent.yaml` (`owner.team` and `owner.contact`) | team and contact, or "missing" |
| Golden tests | `scripts/run_evals.py --json results.json`, counted per skill the agent uses | passed / total |
| Cost per recommendation | backend `/metrics`: `holddesk_model_cost_usd_total` / `holddesk_model_calls_total` | dollars, "no data" with no calls, "price not configured" when calls were made but no price is set |
| Advice accepted | backend `/metrics`: `holddesk_agent_decisions_total` (release approved or keep_hold rejected counts as agreeing; expired decisions are never counted) | percentage, or "not enough decisions yet" below `minDecisions` |

The verdict is `ready` (every measure present and passing), `not ready` (a present measure fails) or `unproven` (a measure has no data yet). Nothing is estimated: a missing input shows "no data". The committed page is built with no inputs, so it shows `unproven` until real data is fed in. Thresholds live in `scorecard.yaml`.

```
python3 scripts/gen-scorecard.py .                      # committed form: no inputs
python3 scripts/run_evals.py http://127.0.0.1:8083 . --json /tmp/evals.json
curl -s http://127.0.0.1:8083/metrics > /tmp/metrics.txt  # from a running Hold Desk backend
python3 scripts/gen-scorecard.py . --evals /tmp/evals.json --metrics /tmp/metrics.txt --metrics-agent hold-desk-agent --out-dir /tmp/scorecard
```

The backend does not label metrics by agent, so `--metrics` needs `--metrics-agent` to say which agent they belong to. CI runs the golden evals with `--json` and uploads a scorecard with real test results as the `agent-scorecard` artifact; cost and acceptance stay "no data" there.

## Develop

```
python3 -m pip install pyyaml==6.0.3
python3 scripts/validate.py .
python3 -m unittest discover -s tests
python3 scripts/gen-kagent.py . --check
python3 scripts/gen-inventory-page.py . --check
python3 scripts/gen-scorecard.py . --check
```
