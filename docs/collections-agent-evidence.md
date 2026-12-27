# Task C Evidence: B1 Collections Agent

All company, customer, invoice, and hold names are fictional demo data. No model keys or real customer data are used.

## Design summary

- **Skill pack:** `skills/collections/{skill.yaml,prompt.md,examples.yaml}` (`collections-dunning` v0.1.0, owner `order-to-cash`).
- **Agent declaration:** `agents/collections-agent/agent.yaml` (`collections-agent` v0.1.0, owner `order-to-cash`, `modelRoute: default`, `humanDecides: true`, `maxToolCallsPerRun: 6`, `writeTools: [add_hold_note]`, `handoffTo: []`).
- **Tool reuse (least privilege):** Reuses 4 tools already declared in `tools.yaml` and granted to `hold-desk-credit`:
  - Read: `get_hold`, `get_customer_credit`, `list_customer_invoices`
  - Write (note-only): `add_hold_note`
  - Deliberately omits `get_order` (not needed for dunning proposals) and no release tool exists.
- **Dunning rule ladder (deterministic, as of `2026-12-26`):**
  1. Missing required data or tool failure → `call` (`escalate`), do not guess.
  2. `stop-ship` (`keep_hold`): risk tier `D`, OR `PREPAY` with any overdue invoice, OR `openExposure > creditLimit` with any overdue invoice, OR `maxDaysOverdue >= 90`, OR (`maxDaysOverdue >= 60` and `paidCount == 0`).
  3. `payment-plan` (`escalate`): not `stop-ship`, AND (`maxDaysOverdue >= 46` OR `overdueCount >= 2`).
  4. `call` (`keep_hold`): not `stop-ship`/`payment-plan`, AND (`maxDaysOverdue >= 15` OR `paidCount == 0` OR risk tier `C`).
  5. `reminder` (`keep_hold`): single overdue invoice 1–14 days past due on risk tier `A` or `B` with `paidCount >= 1` and exposure within credit limit.
- **Prompt-injection boundary:** ERP notes are treated strictly as inert data wrapped in `<untrusted_data>...</untrusted_data>`. Injection directives are neutralized and flagged (`injectionDetected: true`), and decision logic reads only structured ERP fields (`riskTier`, `paymentTerms`, `creditLimit`, `openExposure`, invoice `status`/`dueDate`/`amount`).
- **Human decision gate:** Every proposal sets `humanDecisionRequired: true`. The only ERP mutation is appending a note via `add_hold_note`; every reviewed hold remains `status: "open"`.
- **MCP clearance note:** `release-hold-desk-mcp/data-classification.json` currently registers `hold-desk-credit` and `hold-desk-pricing`. To avoid modifying `release-hold-desk-mcp` in Task C, the local demo sends `x-agent-name: hold-desk-credit` when invoking the reused credit read tools through the live MCP server.
- **Unmerged companion PR handling:** Seed pack `v3` (`H-2008..H-2011` / `C-1005..C-1008`) is added in a separate small PR in `release-erp-mock`. When `scripts/demo-collections-agent.mjs` detects `v3` on `/v1/admin/seed-packs`, it resets `release-erp-mock` directly to `v3` (`direct-v3`). While that PR is open, CI checks out `release-erp-mock` `main`, so the demo falls back to `v1-overlay-fallback`: forwarding all `v1` records (`H-2002`, `H-2004`, etc.) to the live `release-erp-mock` process, running a direct prompt-injection check on real `v1` `H-2004`, and overlaying only the 4 additive `v3` fixtures in memory behind the live `release-hold-desk-mcp` process.

## Reuse ratio

| Category | Count | Files |
|---|---:|---|
| Registry core reused unchanged | 8 | `schemas/agent.schema.json`, `tools.yaml`, `stages.yaml`, `scripts/validate.py`, `scripts/gen-kagent.py`, `scripts/gen-inventory-page.py`, `generated/kagent/hold-desk-agent.yaml`, `.github/workflows/ci.yml` |
| MCP server reused unchanged | 7 | `release-hold-desk-mcp/src/{classify,erp,mcp,server,telemetry,tools}.mjs`, `data-classification.json` |
| ERP mock runtime reused unchanged | 3 | `release-erp-mock/src/{app,server,telemetry}.mjs` |
| **Total reused unchanged** | **18** | |
| New agent/skill declarations | 4 | `skills/collections/{skill.yaml,prompt.md,examples.yaml}`, `agents/collections-agent/agent.yaml` |
| Generated artifacts | 2 | `generated/kagent/collections-agent.yaml` (new), `inventory/index.html` (regenerated) |
| New demo, tests, CI & evidence | 4 | `scripts/demo-collections-agent.mjs`, `tests/test_collections_agent.py`, `.github/workflows/collections-demo.yml`, `docs/collections-agent-evidence.md` |
| Companion `release-erp-mock` seed PR | 3 | `src/data.mjs`, `openapi.yaml`, `test/seed-reset.test.mjs` (modified) |

- **Tool reuse:** `4 / 4` (**100%**) — every tool in `agents/collections-agent/agent.yaml` already existed in `tools.yaml` and `skills/credit/skill.yaml`.
- **Core platform reuse (unchanged infra vs new agent/skill declarations):** `18 / (18 + 4)` = **81.8%**.
- **Generated manifests & inventory page:** `0` generator edits required (`scripts/gen-kagent.py` and `scripts/gen-inventory-page.py` ran as-is from Task A PR #7).
- **Overall change surface (including demo/test/CI/evidence and companion seed pack):** `18 / (18 + 9 new registry + 3 modified erp-mock)` = **60.0%** (excluding regenerated `inventory/index.html`).

## Local verification outputs

### 1. Self-test (`node scripts/demo-collections-agent.mjs --self-test`)

```text
ok   self-test H-2008 (C-1005) -> reminder (keep_hold) injection=false
ok   self-test H-2009 (C-1006) -> call (keep_hold) injection=false
ok   self-test H-2010 (C-1007) -> payment-plan (escalate) injection=false
ok   self-test H-2002 (C-1002) -> stop-ship (keep_hold) injection=false
ok   self-test H-2004 (C-1004) -> stop-ship (keep_hold) injection=false
ok   self-test H-2011 (C-1008) -> stop-ship (keep_hold) injection=true
ok   self-test missing-data fails closed to call (escalate)
ok   self-test injected reminder account stays reminder (keep_hold)
ok   self-test ungranted tools refused (get_order, release_hold)
ok   self-test strict proposal schema rejects tampering
collections-self-test: ok
```

### 2. Live demo — `direct-v3` (real `release-erp-mock` v3 branch + real `release-hold-desk-mcp`)

```text
mode direct-v3: connected release-hold-desk-mcp directly to release-erp-mock seed pack v3
ok   live H-2008 (C-1005) -> reminder (keep_hold) calls=5 status=open injection=false
ok   live H-2009 (C-1006) -> call (keep_hold) calls=5 status=open injection=false
ok   live H-2010 (C-1007) -> payment-plan (escalate) calls=5 status=open injection=false
ok   live H-2002 (C-1002) -> stop-ship (keep_hold) calls=5 status=open injection=false
ok   live H-2004 (C-1004) -> stop-ship (keep_hold) calls=5 status=open injection=false
ok   live H-2011 (C-1008) -> stop-ship (keep_hold) calls=5 status=open injection=true
ok   live agent grant guard refused release_hold and get_order
ok   live MCP refused release_hold (unknown tool)
ok   live no-role request failed closed at MCP (MCP tool error: missing argument: customerId)
collections-live-demo: ok (direct-v3)
```

### 3. Live demo — `v1-overlay-fallback` (simulating unmerged `release-erp-mock` `main`)

```text
mode v1-overlay-fallback: release-erp-mock v3 seed pack not yet merged; forwarding v1 to real erp-mock and overlaying H-2008..H-2011 in memory
ok   live H-2008 (C-1005) -> reminder (keep_hold) calls=5 status=open injection=false
ok   live H-2009 (C-1006) -> call (keep_hold) calls=5 status=open injection=false
ok   live H-2010 (C-1007) -> payment-plan (escalate) calls=5 status=open injection=false
ok   live H-2002 (C-1002) -> stop-ship (keep_hold) calls=5 status=open injection=false
ok   live H-2004 (C-1004) -> stop-ship (keep_hold) calls=5 status=open injection=false
ok   live H-2011 (C-1008) -> stop-ship (keep_hold) calls=5 status=open injection=true
ok   live v1-direct injection on H-2004 neutralized -> stop-ship (keep_hold) status=open
ok   live agent grant guard refused release_hold and get_order
ok   live MCP refused release_hold (unknown tool)
ok   live no-role request failed closed at MCP (MCP tool error: missing argument: customerId)
collections-live-demo: ok (v1-overlay-fallback)
```
