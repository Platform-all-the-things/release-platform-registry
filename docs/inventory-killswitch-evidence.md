# Inventory Kill Switch & Blast-Radius Query Evidence

Recorded on `2026-12-26` (UTC) using plain local Node 22 processes (no Kubernetes cluster) and Python 3 with `pyyaml==6.0.3`, after rebasing onto `main` with Task A (`agents/hold-desk-agent/agent.yaml`) merged.

Companion implementation:
- `release-platform-registry`: `scripts/inventory-query.py`, `scripts/run-impact-evals.py`, `scripts/demo-grant-killswitch.mjs`, `scripts/gen-kagent.py` (`headersFrom`), `generated/kagent/hold-desk-agent.yaml`, `.github/workflows/impact.yml`, `tests/test_inventory_query.py`, `tests/fixtures/impact/`
- `release-hold-desk-mcp`: `src/grants.mjs`, `src/mcp.mjs`, `src/server.mjs`, `test/grants.test.mjs`, `charts/hold-desk-mcp/templates/grants-configmap.yaml`, `charts/hold-desk-mcp/values.yaml`
- `release-hold-desk-deploy`: `scripts/sync_mcp_grants.py`, `overlays/mcp-grants.yaml`, `scripts/install.sh`, `scripts/render-set.sh`, `scripts/build_umbrella.py`, `agents/hold-desk-agent.yaml` (`headersFrom`), `tests/test_sync_mcp_grants.py`, `.github/workflows/ci.yml` (`mcp-grants` job)

---

## 1. Blast-radius query (`scripts/inventory-query.py`)

### `who-can-write`

Command:
```sh
python3 scripts/inventory-query.py --root . who-can-write
```

Output:
```text
Write tools (1): add_hold_note

Skills with write access (2):
  - hold-desk-credit [stage=credit, enabled, owner=platform-foundation] tools: add_hold_note
  - hold-desk-pricing [stage=pricing, enabled, owner=platform-foundation] tools: add_hold_note

Agents with write access (1):
  - hold-desk-agent [status=enabled, owner=platform-foundation (@Platform-all-the-things/platform-foundation), via=direct,skill] tools: add_hold_note
```

### `who-uses get_customer_credit`

Command:
```sh
python3 scripts/inventory-query.py --root . who-uses get_customer_credit
```

Output:
```text
Tool: get_customer_credit (in catalogue, writes=false)

Skills (1):
  - hold-desk-credit [stage=credit, enabled, owner=platform-foundation] via: grant, context, prompt

Agents (1):
  - hold-desk-agent [status=enabled, owner=platform-foundation (@Platform-all-the-things/platform-foundation), via=direct,skill] skills: hold-desk-credit
```

### `impact get_customer_credit` (text and JSON)

Command:
```sh
python3 scripts/inventory-query.py --root . impact get_customer_credit
python3 scripts/inventory-query.py --root . --json impact get_customer_credit
```

Text output:
```text
Impact for tools: get_customer_credit [read]
Summary: 1 skill(s) (1 enabled, 0 disabled), 1 agent(s) (1 enabled, 0 degraded, 0 disabled), 5 golden case(s) (5 runnable)

Affected skills:
  - hold-desk-credit [stage=credit, enabled, owner=platform-foundation] tools=get_customer_credit via=context,grant,prompt golden_cases=5

Affected agents:
  - hold-desk-agent [status=enabled, owner=platform-foundation (@Platform-all-the-things/platform-foundation), via=direct,skill] tools=get_customer_credit

Golden cases:
  - hold-desk-credit (enabled) H-2001 expect=release
  - hold-desk-credit (enabled) H-2002 expect=keep_hold
  - hold-desk-credit (enabled) H-2003 expect=release
  - hold-desk-credit (enabled) H-2004 expect=keep_hold
  - hold-desk-credit (enabled) H-2005 expect=release
```

JSON output:
```json
{
  "affected_agents": [
    {
      "affected_skills": ["hold-desk-credit"],
      "enabled": true,
      "matched_tools": ["get_customer_credit"],
      "name": "hold-desk-agent",
      "owner": "platform-foundation (@Platform-all-the-things/platform-foundation)",
      "path": "agents/hold-desk-agent/agent.yaml",
      "stage": null,
      "status": "enabled",
      "via": ["direct", "skill"]
    }
  ],
  "affected_skills": [
    {
      "enabled": true,
      "examples_file": "skills/credit/examples.yaml",
      "golden_cases": [
        { "expect": "release", "hold": "H-2001" },
        { "expect": "keep_hold", "hold": "H-2002" },
        { "expect": "release", "hold": "H-2003" },
        { "expect": "keep_hold", "hold": "H-2004" },
        { "expect": "release", "hold": "H-2005" }
      ],
      "matched_tools": ["get_customer_credit"],
      "name": "hold-desk-credit",
      "owner": "platform-foundation",
      "path": "skills/credit/skill.yaml",
      "stage": "credit",
      "used_in": ["context", "grant", "prompt"]
    }
  ],
  "command": "impact",
  "golden_cases": [
    { "enabled": true, "expect": "release", "hold": "H-2001", "skill": "hold-desk-credit", "stage": "credit" },
    { "enabled": true, "expect": "keep_hold", "hold": "H-2002", "skill": "hold-desk-credit", "stage": "credit" },
    { "enabled": true, "expect": "release", "hold": "H-2003", "skill": "hold-desk-credit", "stage": "credit" },
    { "enabled": true, "expect": "keep_hold", "hold": "H-2004", "skill": "hold-desk-credit", "stage": "credit" },
    { "enabled": true, "expect": "release", "hold": "H-2005", "skill": "hold-desk-credit", "stage": "credit" }
  ],
  "summary": {
    "affected_agents_degraded": 0,
    "affected_agents_disabled": 0,
    "affected_agents_enabled": 1,
    "affected_agents_total": 1,
    "affected_skills_disabled": 0,
    "affected_skills_enabled": 1,
    "affected_skills_total": 1,
    "golden_cases_runnable": 5,
    "golden_cases_total": 5
  },
  "tools": [
    { "in_catalogue": true, "name": "get_customer_credit", "writes": false }
  ]
}
```

---

## 2. Impact-scoped CI evals (`scripts/run-impact-evals.py`)

Both runs executed against live local processes (`release-erp-mock` on `:18081`, `release-hold-desk-mcp` on `:18082`, `release-hold-desk-backend` on `:18083` with `STAGES=credit,pricing`).

### Positive scoped run (tool schema change on `get_customer_credit`)

Command:
```sh
cp -r . /tmp/ev-impact-pos
cp tests/fixtures/impact/tools-changed-credit.yaml /tmp/ev-impact-pos/tools.yaml
python3 scripts/run-impact-evals.py \
  --root /tmp/ev-impact-pos \
  --old-tools tools.yaml \
  --new-tools /tmp/ev-impact-pos/tools.yaml \
  --backend-url http://127.0.0.1:18083
```

Exit code: `0`

Output:
```text
Changed tools (1): get_customer_credit
Affected enabled skills: hold-desk-credit
Skipped skills: hold-desk-pricing
Affected agents: hold-desk-agent (enabled)

ok   hold-desk-credit H-2001 expected release got release
ok   hold-desk-credit H-2002 expected keep_hold got keep_hold
ok   hold-desk-credit H-2003 expected release got release
ok   hold-desk-credit H-2004 expected keep_hold got keep_hold
ok   hold-desk-credit H-2005 expected release got release
impact-evals: 5/5 passed (rate 1.00, threshold 1.0) ok
```

### Negative proof (both credit and pricing golden-case fixtures corrupted; only `get_customer_credit` changed)

Command:
```sh
cp -r . /tmp/ev-impact-neg
cp tests/fixtures/impact/tools-changed-credit.yaml /tmp/ev-impact-neg/tools.yaml
cp tests/fixtures/impact/failing-credit-examples.yaml /tmp/ev-impact-neg/skills/credit/examples.yaml
cp tests/fixtures/impact/failing-pricing-examples.yaml /tmp/ev-impact-neg/skills/pricing/examples.yaml
python3 scripts/run-impact-evals.py \
  --root /tmp/ev-impact-neg \
  --old-tools tools.yaml \
  --new-tools /tmp/ev-impact-neg/tools.yaml \
  --backend-url http://127.0.0.1:18083
```

Exit code: `1` (expected failure)

Output:
```text
Changed tools (1): get_customer_credit
Affected enabled skills: hold-desk-credit
Skipped skills: hold-desk-pricing
Affected agents: hold-desk-agent (enabled)

FAIL hold-desk-credit H-2001 expected keep_hold got release
ok   hold-desk-credit H-2002 expected keep_hold got keep_hold
ok   hold-desk-credit H-2003 expected release got release
ok   hold-desk-credit H-2004 expected keep_hold got keep_hold
ok   hold-desk-credit H-2005 expected release got release
impact-evals: 4/5 passed (rate 0.80, threshold 1.0) FAIL
Failed skills: hold-desk-credit
```

Only `hold-desk-credit` ran and failed; `hold-desk-pricing` was skipped even though its fixture was also corrupted.

---

## 3. Live grant kill switch (`scripts/demo-grant-killswitch.mjs`)

Runs against the real `agents/hold-desk-agent/agent.yaml` from `main` (no fixture agents), exercising both the **real backend header** (`x-agent-name: hold-desk-<stage>`) and the **kagent header** (`x-agent-name: hold-desk-agent`).

Command:
```sh
node scripts/demo-grant-killswitch.mjs \
  --registry-dir . \
  --erp-dir ../release-erp-mock \
  --mcp-dir ../release-hold-desk-mcp
```

Baseline checks (commit `0e4ea9f`):
- `hold-desk-credit get_customer_credit(C-1001)`: ALLOWED
- `hold-desk-pricing get_order(SO-5006)`: ALLOWED
- `hold-desk-agent get_customer_credit(C-1001)`: ALLOWED
- `hold-desk-agent list_open_holds(credit)`: DENIED (`tool_not_granted_to_agent` — Task A's `hold-desk-agent` does not grant `list_open_holds`)

Summary of commit-to-denial timings (all denials returned JSON-RPC error code `-32003` with `data.code = "GRANT_DENIED"` and zero calls to `release-erp-mock`):

| Scenario | Commit SHA | Commit applied (UTC) | First denied (UTC) | Elapsed | Reason | Unaffected calls |
|---|---|---|---|---|---|---|
| 1. Remove `get_customer_credit` from `skills/credit/skill.yaml` | `88258ba` | `2026-12-26T16:51:31.917Z` | `2026-12-26T16:51:31.925Z` | `8 ms` | `tool_not_granted` | `hold-desk-credit get_hold(H-2001): ALLOWED`, `hold-desk-pricing get_order(SO-5006): ALLOWED` |
| 2. Set `enabled: false` on stage `credit` in `stages.yaml` | `7f72211` | `2026-12-26T16:51:31.979Z` | `2026-12-26T16:51:31.984Z` | `5 ms` | `stage_disabled` | `hold-desk-pricing get_order(SO-5006): ALLOWED` |
| 3. Remove `get_customer_credit` from `hold-desk-agent` `toolGrants` | `1a7cbda` | `2026-12-26T16:51:32.041Z` | `2026-12-26T16:51:32.045Z` | `4 ms` | `tool_not_granted_to_agent` (both `hold-desk-credit` and `hold-desk-agent`) | `hold-desk-credit get_hold(H-2001): ALLOWED`, `hold-desk-pricing get_order(SO-5006): ALLOWED` |
| 4. Set `enabled: false` on `hold-desk-agent` in `agents/hold-desk-agent/agent.yaml` | `726f278` | `2026-12-26T16:51:32.083Z` | `2026-12-26T16:51:32.087Z` | `4 ms` | `agent_disabled` (`hold-desk-credit`, `hold-desk-pricing`, and `hold-desk-agent`) | (none — entire agent halted) |

### Backend-header agent gating
`release-hold-desk-backend` sends `x-agent-name: hold-desk-<stage>` (`hold-desk-credit`, `hold-desk-pricing`), matching a skill rather than `hold-desk-agent`. `release-hold-desk-mcp/src/grants.mjs` now checks owning agents whenever `agents/` is non-empty:
- no agent lists the skill -> denied (`no_owning_agent`);
- all owning agents are disabled (or their stage is disabled) -> denied (`agent_disabled`);
- no enabled owning agent lists the tool in `toolGrants` -> denied (`tool_not_granted_to_agent`).

Scenarios 3 and 4 above prove narrowing and disabling `agents/hold-desk-agent/agent.yaml` immediately denies real backend headers (`hold-desk-credit` and `hold-desk-pricing`) as well as the kagent header (`hold-desk-agent`).

### Structured audit log entries (`hold-desk-mcp` stdout)

```json
[
  {
    "msg": "mcp tool grant denied",
    "at": "2026-12-26T16:51:31.881Z",
    "correlation_id": "demo-baseline-kagent-list-open-holds",
    "tool": "list_open_holds",
    "agent": "hold-desk-agent",
    "skill": null,
    "role": "approver",
    "reason": "tool_not_granted_to_agent",
    "detail": "hold-desk-agent",
    "policy_source": "registry:/tmp/killswitch-demo-drJycz"
  },
  {
    "msg": "mcp tool grant denied",
    "at": "2026-12-26T16:51:31.923Z",
    "correlation_id": "demo-ks-1-revoke-tool",
    "tool": "get_customer_credit",
    "agent": "hold-desk-credit",
    "skill": null,
    "role": "approver",
    "reason": "tool_not_granted",
    "detail": "hold-desk-credit",
    "policy_source": "registry:/tmp/killswitch-demo-drJycz"
  },
  {
    "msg": "mcp tool grant denied",
    "at": "2026-12-26T16:51:31.982Z",
    "correlation_id": "demo-ks-2-disable-stage",
    "tool": "get_hold",
    "agent": "hold-desk-credit",
    "skill": null,
    "role": "approver",
    "reason": "stage_disabled",
    "detail": "credit",
    "policy_source": "registry:/tmp/killswitch-demo-drJycz"
  },
  {
    "msg": "mcp tool grant denied",
    "at": "2026-12-26T16:51:32.044Z",
    "correlation_id": "demo-ks-3-narrow-agent-backend",
    "tool": "get_customer_credit",
    "agent": "hold-desk-credit",
    "skill": null,
    "role": "approver",
    "reason": "tool_not_granted_to_agent",
    "detail": "hold-desk-agent",
    "policy_source": "registry:/tmp/killswitch-demo-drJycz"
  },
  {
    "msg": "mcp tool grant denied",
    "at": "2026-12-26T16:51:32.046Z",
    "correlation_id": "demo-ks-3-narrow-agent-kagent",
    "tool": "get_customer_credit",
    "agent": "hold-desk-agent",
    "skill": null,
    "role": "approver",
    "reason": "tool_not_granted_to_agent",
    "detail": "hold-desk-agent",
    "policy_source": "registry:/tmp/killswitch-demo-drJycz"
  },
  {
    "msg": "mcp tool grant denied",
    "at": "2026-12-26T16:51:32.086Z",
    "correlation_id": "demo-ks-4-disable-agent-backend-credit",
    "tool": "get_hold",
    "agent": "hold-desk-credit",
    "skill": null,
    "role": "approver",
    "reason": "agent_disabled",
    "detail": "hold-desk-agent",
    "policy_source": "registry:/tmp/killswitch-demo-drJycz"
  },
  {
    "msg": "mcp tool grant denied",
    "at": "2026-12-26T16:51:32.089Z",
    "correlation_id": "demo-ks-4-disable-agent-backend-pricing",
    "tool": "get_order",
    "agent": "hold-desk-pricing",
    "skill": null,
    "role": "approver",
    "reason": "agent_disabled",
    "detail": "hold-desk-agent",
    "policy_source": "registry:/tmp/killswitch-demo-drJycz"
  },
  {
    "msg": "mcp tool grant denied",
    "at": "2026-12-26T16:51:32.091Z",
    "correlation_id": "demo-ks-4-disable-agent-kagent",
    "tool": "get_hold",
    "agent": "hold-desk-agent",
    "skill": null,
    "role": "approver",
    "reason": "agent_disabled",
    "detail": "hold-desk-agent",
    "policy_source": "registry:/tmp/killswitch-demo-drJycz"
  }
]
```

### OpenTelemetry denial spans (received by local OTLP/HTTP JSON collector)

```json
[
  {
    "name": "mcp tools/call list_open_holds",
    "traceId": "dd19866540cd37045ff637e296ea32f4",
    "spanId": "680894ece55911be",
    "status": {
      "code": 2,
      "message": "tool grant denied (tool_not_granted_to_agent): list_open_holds"
    },
    "attributes": {
      "mcp.method.name": "tools/call",
      "gen_ai.tool.name": "list_open_holds",
      "policy.decision": "deny",
      "policy.deny_reason": "tool_not_granted_to_agent",
      "gen_ai.agent.name": "hold-desk-agent",
      "org.correlation_id": "demo-baseline-kagent-list-open-holds"
    }
  },
  {
    "name": "mcp tools/call get_customer_credit",
    "traceId": "c62392806be60e9669adb2b133c28846",
    "spanId": "b7ffd052af9d0f2f",
    "status": {
      "code": 2,
      "message": "tool grant denied (tool_not_granted): get_customer_credit"
    },
    "attributes": {
      "mcp.method.name": "tools/call",
      "gen_ai.tool.name": "get_customer_credit",
      "policy.decision": "deny",
      "policy.deny_reason": "tool_not_granted",
      "gen_ai.agent.name": "hold-desk-credit",
      "org.correlation_id": "demo-ks-1-revoke-tool"
    }
  },
  {
    "name": "mcp tools/call get_hold",
    "traceId": "b660cc41a7725429c16efbeeb09761f9",
    "spanId": "fc6da09f2f4306c1",
    "status": {
      "code": 2,
      "message": "tool grant denied (stage_disabled): get_hold"
    },
    "attributes": {
      "mcp.method.name": "tools/call",
      "gen_ai.tool.name": "get_hold",
      "policy.decision": "deny",
      "policy.deny_reason": "stage_disabled",
      "gen_ai.agent.name": "hold-desk-credit",
      "org.correlation_id": "demo-ks-2-disable-stage"
    }
  },
  {
    "name": "mcp tools/call get_customer_credit",
    "traceId": "d9703e8275410fad8cfca7a1e8ba21bb",
    "spanId": "639d567fb681343a",
    "status": {
      "code": 2,
      "message": "tool grant denied (tool_not_granted_to_agent): get_customer_credit"
    },
    "attributes": {
      "mcp.method.name": "tools/call",
      "gen_ai.tool.name": "get_customer_credit",
      "policy.decision": "deny",
      "policy.deny_reason": "tool_not_granted_to_agent",
      "gen_ai.agent.name": "hold-desk-credit",
      "org.correlation_id": "demo-ks-3-narrow-agent-backend"
    }
  },
  {
    "name": "mcp tools/call get_customer_credit",
    "traceId": "34e9755785ce2703d5b2fceb596cf9f6",
    "spanId": "3e8131707575e927",
    "status": {
      "code": 2,
      "message": "tool grant denied (tool_not_granted_to_agent): get_customer_credit"
    },
    "attributes": {
      "mcp.method.name": "tools/call",
      "gen_ai.tool.name": "get_customer_credit",
      "policy.decision": "deny",
      "policy.deny_reason": "tool_not_granted_to_agent",
      "gen_ai.agent.name": "hold-desk-agent",
      "org.correlation_id": "demo-ks-3-narrow-agent-kagent"
    }
  },
  {
    "name": "mcp tools/call get_hold",
    "traceId": "b1de085c849c85bf1b641f3e6a904794",
    "spanId": "e9da1567dc1d2d76",
    "status": {
      "code": 2,
      "message": "tool grant denied (agent_disabled): get_hold"
    },
    "attributes": {
      "mcp.method.name": "tools/call",
      "gen_ai.tool.name": "get_hold",
      "policy.decision": "deny",
      "policy.deny_reason": "agent_disabled",
      "gen_ai.agent.name": "hold-desk-credit",
      "org.correlation_id": "demo-ks-4-disable-agent-backend-credit"
    }
  },
  {
    "name": "mcp tools/call get_order",
    "traceId": "c09f450c5e7093d59bde9c7d9d25304b",
    "spanId": "bd74f0f960737cbd",
    "status": {
      "code": 2,
      "message": "tool grant denied (agent_disabled): get_order"
    },
    "attributes": {
      "mcp.method.name": "tools/call",
      "gen_ai.tool.name": "get_order",
      "policy.decision": "deny",
      "policy.deny_reason": "agent_disabled",
      "gen_ai.agent.name": "hold-desk-pricing",
      "org.correlation_id": "demo-ks-4-disable-agent-backend-pricing"
    }
  },
  {
    "name": "mcp tools/call get_hold",
    "traceId": "cf26528ead10659cbc5ac35cc006ff14",
    "spanId": "c2d2a504f97e378b",
    "status": {
      "code": 2,
      "message": "tool grant denied (agent_disabled): get_hold"
    },
    "attributes": {
      "mcp.method.name": "tools/call",
      "gen_ai.tool.name": "get_hold",
      "policy.decision": "deny",
      "policy.deny_reason": "agent_disabled",
      "gen_ai.agent.name": "hold-desk-agent",
      "org.correlation_id": "demo-ks-4-disable-agent-kagent"
    }
  }
]
```

---

## 4. Deploy wiring, propagation time, and kagent identity

### Deploy wiring
The grant enforcer remains **off by default** in `release-hold-desk-mcp` code and default chart values (so registry `evals` CI and unit tests stay green without policy env vars). Deployment turns it on from the registry:
- `release-hold-desk-deploy/scripts/sync_mcp_grants.py` generates `overlays/mcp-grants.yaml` from a `release-platform-registry` checkout (same pattern as `scripts/sync_skill_prompts.py`), emitting `GRANTS_FILE=/grants/grants.json`, a read-only `/grants` ConfigMap mount **without `subPath`**, and `grantsPolicy` JSON.
- `release-hold-desk-mcp/charts/hold-desk-mcp/templates/grants-configmap.yaml` renders `ConfigMap/hold-desk-mcp-grants` when `grantsPolicy` is non-empty (mirroring the backend's `skills-configmap.yaml`).
- `release-hold-desk-deploy/scripts/install.sh`, `scripts/render-set.sh`, and `scripts/build_umbrella.py` apply `overlays/mcp-grants.yaml` to `hold-desk-mcp` on every tier by default.
- Deploy CI job `mcp-grants` checks out `release-platform-registry` and fails on drift (`python3 scripts/sync_mcp_grants.py --check registry`).

### Revocation propagation time (registry merge to running pod)
1. **Sync and apply to cluster**: running `sync_mcp_grants.py`, committing `overlays/mcp-grants.yaml`, and running `helm upgrade` (or emergency `kubectl patch` on `ConfigMap/hold-desk-mcp-grants`). Manual today (~1–3 minutes operator time; seconds if automated via GitOps or direct patch).
2. **Kubernetes ConfigMap volume refresh**: mounted without `subPath` so kubelet atomically swaps `..data` without restarting the pod. Bounded by default kubelet `syncFrequency` (~60 s) plus watch/cache propagation (**~60–90 seconds**).
3. **In-process reload in `hold-desk-mcp`**: `src/grants.mjs` calls `statSync` (inode, mtime, ctime, size) on every request and reloads on change. Measured locally at **4–8 ms** from commit to first denied request; atomic `..data` symlink swap hot-reload is verified in `test/grants.test.mjs`.

**Honest summary**: **minutes end-to-end today** (bounded by manual sync + `helm upgrade` plus kubelet's ~60–90 s ConfigMap refresh), and **up to ~60–90 s** once `ConfigMap/hold-desk-mcp-grants` is updated in the cluster. Built, **not cluster-verified**.

### Kagent `x-agent-name` finding and fix
Previously, neither `RemoteMCPServer/hold-desk-mcp` (`release-hold-desk-deploy/agents/hold-desk-agent.yaml`, `generated/kagent/hold-desk-agent.yaml`) nor `charts/agent-bridge/files/bridge.mjs` sent an `x-agent-name` header. Enabling `GRANTS_FILE` would have denied every kagent-originated MCP call with `missing_identity`.

Fix:
- Checked the upstream kagent v1.1.0 `api.kagent.dev/v1alpha3` `RemoteMCPServerSpec` CRD (`headersFrom: []ValueRef` supporting literal `value` or `valueFrom`).
- Added `headersFrom: [{name: x-agent-name, value: hold-desk-agent}]` to `RemoteMCPServer/hold-desk-mcp` in `scripts/gen-kagent.py` (regenerating `generated/kagent/hold-desk-agent.yaml`) and in `release-hold-desk-deploy/agents/hold-desk-agent.yaml`.
- Added HTTP unit tests in `release-hold-desk-mcp/test/grants.test.mjs` verifying `x-agent-name: hold-desk-agent` is allowed for granted tools, denied for ungranted tools (`list_open_holds`), denied when disabled (`agent_disabled`), and denied when the header is omitted (`missing_identity`).
- Caveat: a single static `headersFrom` value identifies one agent per `RemoteMCPServer`. Adding a second kagent agent later requires a per-agent `RemoteMCPServer` or SPIFFE/gateway-derived identity.
- **Status**: MCP-side behavior is tested over HTTP and the `headersFrom` shape matches the pinned kagent 1.1.0 CRD schema; live kagent cluster execution remains **built, not verified** (kagent 1.1.0 requires Agent Substrate / Kubernetes 1.36+ / kernel 6.7+).
