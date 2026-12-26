# Inventory Kill Switch & Blast-Radius Query Evidence

Recorded on `2026-12-26` (UTC) using plain local Node 22 processes (no Kubernetes cluster) and Python 3 with `pyyaml==6.0.3`.

Companion implementation:
- `release-platform-registry`: `scripts/inventory-query.py`, `scripts/run-impact-evals.py`, `scripts/demo-grant-killswitch.mjs`, `.github/workflows/impact.yml`, `tests/test_inventory_query.py`, `tests/fixtures/impact/`
- `release-hold-desk-mcp`: `src/grants.mjs`, `src/mcp.mjs`, `src/server.mjs`, `test/grants.test.mjs`

Note: `agents/` does not exist on `main` yet (Task A is in progress in parallel), so the live repo queries below show `0` agents defined on `main`, while the unit tests and kill-switch demo mount the v1 agent fixtures from `tests/fixtures/impact/agents/`.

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

Agents with write access (0):
  (none defined in agents/)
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

Agents (0):
  (none)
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
Summary: 1 skill(s) (1 enabled, 0 disabled), 0 agent(s) (0 enabled, 0 degraded, 0 disabled), 5 golden case(s) (5 runnable)

Affected skills:
  - hold-desk-credit [stage=credit, enabled, owner=platform-foundation] tools=get_customer_credit via=context,grant,prompt golden_cases=5

Affected agents:
  (none)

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
  "affected_agents": [],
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
    "affected_agents_enabled": 0,
    "affected_agents_total": 0,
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
cp -r . /tmp/impact-pos
cp tests/fixtures/impact/tools-changed-credit.yaml /tmp/impact-pos/tools.yaml
python3 scripts/run-impact-evals.py \
  --root /tmp/impact-pos \
  --old-tools tools.yaml \
  --new-tools /tmp/impact-pos/tools.yaml \
  --backend-url http://127.0.0.1:18083
```

Exit code: `0`

Output:
```text
Changed tools (1): get_customer_credit
Affected enabled skills: hold-desk-credit
Skipped skills: hold-desk-pricing
Affected agents: (none)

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
cp -r . /tmp/impact-neg
cp tests/fixtures/impact/tools-changed-credit.yaml /tmp/impact-neg/tools.yaml
cp tests/fixtures/impact/failing-credit-examples.yaml /tmp/impact-neg/skills/credit/examples.yaml
cp tests/fixtures/impact/failing-pricing-examples.yaml /tmp/impact-neg/skills/pricing/examples.yaml
python3 scripts/run-impact-evals.py \
  --root /tmp/impact-neg \
  --old-tools tools.yaml \
  --new-tools /tmp/impact-neg/tools.yaml \
  --backend-url http://127.0.0.1:18083
```

Exit code: `1` (expected failure)

Output:
```text
Changed tools (1): get_customer_credit
Affected enabled skills: hold-desk-credit
Skipped skills: hold-desk-pricing
Affected agents: (none)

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

Command:
```sh
node scripts/demo-grant-killswitch.mjs \
  --registry-dir . \
  --erp-dir ../release-erp-mock \
  --mcp-dir ../release-hold-desk-mcp
```

Summary of commit-to-denial timings (all denials returned JSON-RPC error code `-32003` with `data.code = "GRANT_DENIED"` and zero calls to `release-erp-mock`):

| Scenario | Commit SHA | Commit applied (UTC) | First denied (UTC) | Elapsed | Reason | Unaffected calls |
|---|---|---|---|---|---|---|
| 1. Remove `get_customer_credit` from `skills/credit/skill.yaml` | `06bf47a` | `2026-12-26T12:07:22.141Z` | `2026-12-26T12:07:22.149Z` | `8 ms` | `tool_not_granted` | `hold-desk-credit get_hold(H-2001): ALLOWED`, `hold-desk-pricing get_order(SO-5006): ALLOWED` |
| 2. Set `enabled: false` on stage `credit` in `stages.yaml` | `d200aa0` | `2026-12-26T12:07:22.204Z` | `2026-12-26T12:07:22.215Z` | `11 ms` | `stage_disabled` | `hold-desk-pricing get_order(SO-5006): ALLOWED` |
| 3. Set `enabled: false` on `hold-desk-agent` in `agents/hold-desk-agent/agent.yaml` | `c20f884` | `2026-12-26T12:07:22.259Z` | `2026-12-26T12:07:22.267Z` | `8 ms` | `agent_disabled` | `hold-desk-pricing get_order(SO-5006): ALLOWED` |

### Structured audit log entries (`hold-desk-mcp` stdout)

```json
[
  {
    "msg": "mcp tool grant denied",
    "at": "2026-12-26T12:07:22.147Z",
    "correlation_id": "demo-ks-1-revoke-tool",
    "tool": "get_customer_credit",
    "agent": "hold-desk-credit",
    "skill": null,
    "role": "approver",
    "reason": "tool_not_granted",
    "detail": "hold-desk-credit",
    "policy_source": "registry:/tmp/killswitch-demo-maMw1K"
  },
  {
    "msg": "mcp tool grant denied",
    "at": "2026-12-26T12:07:22.210Z",
    "correlation_id": "demo-ks-2-disable-stage",
    "tool": "get_hold",
    "agent": "hold-desk-credit",
    "skill": null,
    "role": "approver",
    "reason": "stage_disabled",
    "detail": "credit",
    "policy_source": "registry:/tmp/killswitch-demo-maMw1K"
  },
  {
    "msg": "mcp tool grant denied",
    "at": "2026-12-26T12:07:22.265Z",
    "correlation_id": "demo-ks-3-disable-agent",
    "tool": "get_hold",
    "agent": "hold-desk-agent",
    "skill": null,
    "role": "approver",
    "reason": "agent_disabled",
    "detail": "hold-desk-agent",
    "policy_source": "registry:/tmp/killswitch-demo-maMw1K"
  }
]
```

### OpenTelemetry denial spans (received by local OTLP/HTTP JSON collector)

```json
[
  {
    "name": "mcp tools/call get_customer_credit",
    "traceId": "7207414773d2e96150232be90a0a04eb",
    "spanId": "0ac3efc84f00d70d",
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
    "traceId": "f2c0b89fcc60d56a869c583547684e84",
    "spanId": "ad54558386c2c580",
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
    "name": "mcp tools/call get_hold",
    "traceId": "3148a34754f214e76000cbfe425ae27e",
    "spanId": "0415fca2db2d7ce9",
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
      "org.correlation_id": "demo-ks-3-disable-agent"
    }
  }
]
```
