#!/usr/bin/env node
// Local end-to-end demonstration of the grant kill switch using plain Node processes (no cluster).
// Runs release-erp-mock, release-hold-desk-mcp (with GRANT_REGISTRY_DIR pointing at a temporary git
// checkout of the registry), and an in-process OTLP JSON trace collector.
//
// Proves four kill-switch levers take effect on the very next request against real backend
// (hold-desk-credit, hold-desk-pricing) and kagent (hold-desk-agent) headers:
//   1. Removing get_customer_credit from skills/credit/skill.yaml
//   2. Setting enabled: false on stage credit in stages.yaml
//   3. Removing get_customer_credit from agents/hold-desk-agent/agent.yaml toolGrants
//   4. Setting enabled: false on agent hold-desk-agent in agents/hold-desk-agent/agent.yaml
import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import { cpSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";

function parseArgs(argv) {
  const out = {
    registryDir: process.cwd(),
    erpDir: path.resolve(process.cwd(), "..", "release-erp-mock"),
    mcpDir: path.resolve(process.cwd(), "..", "release-hold-desk-mcp"),
  };
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--registry-dir" && argv[i + 1]) out.registryDir = path.resolve(argv[++i]);
    else if (argv[i] === "--erp-dir" && argv[i + 1]) out.erpDir = path.resolve(argv[++i]);
    else if (argv[i] === "--mcp-dir" && argv[i + 1]) out.mcpDir = path.resolve(argv[++i]);
  }
  return out;
}

function getFreePort() {
  return new Promise((resolve, reject) => {
    const s = http.createServer();
    s.listen(0, "127.0.0.1", () => {
      const { port } = s.address();
      s.close(() => resolve(port));
    });
    s.on("error", reject);
  });
}

async function waitHealth(url) {
  for (let i = 0; i < 40; i++) {
    try {
      const r = await fetch(`${url}/healthz`);
      if (r.ok) return;
    } catch { /* retrying */ }
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error(`timed out waiting for ${url}/healthz`);
}

function git(cwd, args) {
  return execFileSync("git", ["-C", cwd, ...args], { encoding: "utf8" }).trim();
}

function commitChange(repoDir, message) {
  git(repoDir, ["add", "."]);
  git(repoDir, ["commit", "-m", message]);
  const sha = git(repoDir, ["rev-parse", "--short", "HEAD"]);
  const appliedAt = new Date().toISOString();
  const appliedMs = Date.now();
  return { sha, appliedAt, appliedMs };
}

async function mcpCall(mcpUrl, { tool, args, agent, role = "approver", correlationId }) {
  const res = await fetch(`${mcpUrl}/mcp`, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "x-user-role": role,
      "x-agent-name": agent,
      "x-correlation-id": correlationId,
    },
    body: JSON.stringify({
      jsonrpc: "2.0",
      id: Date.now(),
      method: "tools/call",
      params: { name: tool, arguments: args },
    }),
  });
  const body = await res.json();
  return { status: res.status, body, at: new Date().toISOString(), atMs: Date.now() };
}

function startOtlpCollector() {
  const spans = [];
  const server = http.createServer(async (req, res) => {
    if (req.method === "POST" && req.url === "/v1/traces") {
      let raw = "";
      for await (const chunk of req) raw += chunk;
      try {
        const parsed = JSON.parse(raw);
        for (const rs of parsed.resourceSpans || []) {
          for (const ss of rs.scopeSpans || []) {
            for (const sp of ss.spans || []) spans.push(sp);
          }
        }
      } catch { /* ignore malformed */ }
      res.writeHead(200, { "content-type": "application/json" });
      res.end("{}");
      return;
    }
    res.writeHead(404);
    res.end();
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      resolve({
        url: `http://127.0.0.1:${server.address().port}`,
        spans,
        close: () => new Promise((r) => server.close(r)),
      });
    });
  });
}

function spanAttrs(span) {
  const out = {};
  for (const a of span.attributes || []) {
    out[a.key] = a.value?.stringValue ?? a.value?.intValue ?? a.value?.boolValue ?? a.value?.doubleValue;
  }
  return out;
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  const tmpRepo = mkdtempSync(path.join(os.tmpdir(), "killswitch-demo-"));
  let erpProc;
  let mcpProc;
  let collector;
  const mcpLogs = [];

  try {
    // Copy the real registry (including Task A's agents/) into a temporary git repo so the working tree stays clean.
    cpSync(path.join(opts.registryDir, "tools.yaml"), path.join(tmpRepo, "tools.yaml"));
    cpSync(path.join(opts.registryDir, "stages.yaml"), path.join(tmpRepo, "stages.yaml"));
    cpSync(path.join(opts.registryDir, "skills"), path.join(tmpRepo, "skills"), { recursive: true });
    cpSync(path.join(opts.registryDir, "agents"), path.join(tmpRepo, "agents"), { recursive: true });

    git(tmpRepo, ["init", "-q"]);
    git(tmpRepo, ["config", "user.name", "demo-operator"]);
    git(tmpRepo, ["config", "user.email", "demo@example.invalid"]);
    const baseCommit = commitChange(tmpRepo, "baseline: initial registry grants");

    collector = await startOtlpCollector();
    const erpPort = await getFreePort();
    const mcpPort = await getFreePort();
    const erpUrl = `http://127.0.0.1:${erpPort}`;
    const mcpUrl = `http://127.0.0.1:${mcpPort}`;

    erpProc = spawn(process.execPath, ["src/server.mjs"], {
      cwd: opts.erpDir,
      env: { ...process.env, PORT: String(erpPort) },
      stdio: ["ignore", "pipe", "pipe"],
    });
    mcpProc = spawn(process.execPath, ["src/server.mjs"], {
      cwd: opts.mcpDir,
      env: {
        ...process.env,
        PORT: String(mcpPort),
        ERP_URL: erpUrl,
        GRANT_REGISTRY_DIR: tmpRepo,
        OTEL_EXPORTER_OTLP_ENDPOINT: collector.url,
        OTEL_SERVICE_NAME: "hold-desk-mcp",
        OTEL_RESOURCE_ATTRIBUTES: "deployment.environment.name=local,org.repo=release-hold-desk-mcp",
      },
      stdio: ["ignore", "pipe", "pipe"],
    });
    mcpProc.stdout.on("data", (buf) => {
      for (const line of buf.toString("utf8").split(/\r?\n/)) {
        if (line.trim()) mcpLogs.push(line.trim());
      }
    });

    await waitHealth(erpUrl);
    await waitHealth(mcpUrl);

    // Baseline checks (real backend headers + kagent header)
    const baseCredit = await mcpCall(mcpUrl, {
      tool: "get_customer_credit",
      args: { customerId: "C-1001" },
      agent: "hold-desk-credit",
      correlationId: "demo-baseline-credit",
    });
    assert.equal(baseCredit.body.error, undefined, "baseline credit call must succeed");

    const basePricing = await mcpCall(mcpUrl, {
      tool: "get_order",
      args: { orderId: "SO-5006" },
      agent: "hold-desk-pricing",
      correlationId: "demo-baseline-pricing",
    });
    assert.equal(basePricing.body.error, undefined, "baseline pricing call must succeed");

    const baseKagent = await mcpCall(mcpUrl, {
      tool: "get_customer_credit",
      args: { customerId: "C-1001" },
      agent: "hold-desk-agent",
      correlationId: "demo-baseline-kagent",
    });
    assert.equal(baseKagent.body.error, undefined, "baseline kagent call must succeed");

    const baseKagentNarrowed = await mcpCall(mcpUrl, {
      tool: "list_open_holds",
      args: { stage: "credit" },
      agent: "hold-desk-agent",
      correlationId: "demo-baseline-kagent-list-open-holds",
    });
    assert.equal(baseKagentNarrowed.body.error?.code, -32003);
    assert.equal(baseKagentNarrowed.body.error?.data?.reason, "tool_not_granted_to_agent");

    const scenarios = [];

    // Scenario 1: Remove get_customer_credit from skills/credit/skill.yaml
    const creditSkillPath = path.join(tmpRepo, "skills", "credit", "skill.yaml");
    const origCreditSkill = readFileSync(creditSkillPath, "utf8");
    writeFileSync(creditSkillPath, origCreditSkill.replace("    - get_customer_credit\n", ""));
    const c1 = commitChange(tmpRepo, "killswitch: revoke get_customer_credit from hold-desk-credit");
    const s1Deny = await mcpCall(mcpUrl, {
      tool: "get_customer_credit",
      args: { customerId: "C-1001" },
      agent: "hold-desk-credit",
      correlationId: "demo-ks-1-revoke-tool",
    });
    assert.equal(s1Deny.body.error?.code, -32003);
    assert.equal(s1Deny.body.error?.data?.reason, "tool_not_granted");
    const s1OtherCredit = await mcpCall(mcpUrl, {
      tool: "get_hold",
      args: { holdId: "H-2001" },
      agent: "hold-desk-credit",
      correlationId: "demo-ks-1-other-credit-ok",
    });
    assert.equal(s1OtherCredit.body.error, undefined);
    const s1Pricing = await mcpCall(mcpUrl, {
      tool: "get_order",
      args: { orderId: "SO-5006" },
      agent: "hold-desk-pricing",
      correlationId: "demo-ks-1-pricing-ok",
    });
    assert.equal(s1Pricing.body.error, undefined);
    scenarios.push({
      scenario: "1. Remove get_customer_credit from skills/credit/skill.yaml",
      commit_sha: c1.sha,
      commit_applied_at: c1.appliedAt,
      first_denied_at: s1Deny.at,
      latency_ms: s1Deny.atMs - c1.appliedMs,
      denied_correlation_id: "demo-ks-1-revoke-tool",
      denial_reason: s1Deny.body.error.data.reason,
      denial_message: s1Deny.body.error.message,
      unaffected_checks: [
        "hold-desk-credit get_hold(H-2001): ALLOWED",
        "hold-desk-pricing get_order(SO-5006): ALLOWED",
      ],
    });

    // Scenario 2: Disable credit stage in stages.yaml
    const stagesPath = path.join(tmpRepo, "stages.yaml");
    const origStages = readFileSync(stagesPath, "utf8");
    writeFileSync(stagesPath, origStages.replace("name: credit, enabled: true", "name: credit, enabled: false"));
    const c2 = commitChange(tmpRepo, "killswitch: disable credit stage");
    const s2Deny = await mcpCall(mcpUrl, {
      tool: "get_hold",
      args: { holdId: "H-2001" },
      agent: "hold-desk-credit",
      correlationId: "demo-ks-2-disable-stage",
    });
    assert.equal(s2Deny.body.error?.code, -32003);
    assert.equal(s2Deny.body.error?.data?.reason, "stage_disabled");
    const s2Pricing = await mcpCall(mcpUrl, {
      tool: "get_order",
      args: { orderId: "SO-5006" },
      agent: "hold-desk-pricing",
      correlationId: "demo-ks-2-pricing-ok",
    });
    assert.equal(s2Pricing.body.error, undefined);
    scenarios.push({
      scenario: "2. Set enabled: false on stage credit in stages.yaml",
      commit_sha: c2.sha,
      commit_applied_at: c2.appliedAt,
      first_denied_at: s2Deny.at,
      latency_ms: s2Deny.atMs - c2.appliedMs,
      denied_correlation_id: "demo-ks-2-disable-stage",
      denial_reason: s2Deny.body.error.data.reason,
      denial_message: s2Deny.body.error.message,
      unaffected_checks: ["hold-desk-pricing get_order(SO-5006): ALLOWED"],
    });

    // Scenario 3: Restore skill + stage; narrow hold-desk-agent toolGrants (remove get_customer_credit).
    writeFileSync(creditSkillPath, origCreditSkill);
    writeFileSync(stagesPath, origStages);
    const agentPath = path.join(tmpRepo, "agents", "hold-desk-agent", "agent.yaml");
    const origAgent = readFileSync(agentPath, "utf8");
    writeFileSync(agentPath, origAgent.replace("  - get_customer_credit\n", ""));
    const c3 = commitChange(tmpRepo, "killswitch: remove get_customer_credit from hold-desk-agent toolGrants");
    const s3BackendDeny = await mcpCall(mcpUrl, {
      tool: "get_customer_credit",
      args: { customerId: "C-1001" },
      agent: "hold-desk-credit",
      correlationId: "demo-ks-3-narrow-agent-backend",
    });
    assert.equal(s3BackendDeny.body.error?.code, -32003);
    assert.equal(s3BackendDeny.body.error?.data?.reason, "tool_not_granted_to_agent");
    const s3KagentDeny = await mcpCall(mcpUrl, {
      tool: "get_customer_credit",
      args: { customerId: "C-1001" },
      agent: "hold-desk-agent",
      correlationId: "demo-ks-3-narrow-agent-kagent",
    });
    assert.equal(s3KagentDeny.body.error?.code, -32003);
    assert.equal(s3KagentDeny.body.error?.data?.reason, "tool_not_granted_to_agent");
    const s3CreditHold = await mcpCall(mcpUrl, {
      tool: "get_hold",
      args: { holdId: "H-2001" },
      agent: "hold-desk-credit",
      correlationId: "demo-ks-3-credit-hold-ok",
    });
    assert.equal(s3CreditHold.body.error, undefined);
    const s3Pricing = await mcpCall(mcpUrl, {
      tool: "get_order",
      args: { orderId: "SO-5006" },
      agent: "hold-desk-pricing",
      correlationId: "demo-ks-3-pricing-ok",
    });
    assert.equal(s3Pricing.body.error, undefined);
    scenarios.push({
      scenario: "3. Remove get_customer_credit from hold-desk-agent toolGrants in agents/hold-desk-agent/agent.yaml",
      commit_sha: c3.sha,
      commit_applied_at: c3.appliedAt,
      first_denied_at: s3BackendDeny.at,
      latency_ms: s3BackendDeny.atMs - c3.appliedMs,
      denied_correlation_ids: [
        "demo-ks-3-narrow-agent-backend",
        "demo-ks-3-narrow-agent-kagent",
      ],
      denial_reason: s3BackendDeny.body.error.data.reason,
      denial_message: s3BackendDeny.body.error.message,
      unaffected_checks: [
        "hold-desk-credit get_hold(H-2001): ALLOWED",
        "hold-desk-pricing get_order(SO-5006): ALLOWED",
      ],
    });

    // Scenario 4: Restore toolGrants, disable hold-desk-agent -> backend credit/pricing AND kagent headers denied.
    writeFileSync(agentPath, origAgent.replace("enabled: true", "enabled: false"));
    const c4 = commitChange(tmpRepo, "killswitch: disable hold-desk-agent");
    const s4CreditDeny = await mcpCall(mcpUrl, {
      tool: "get_hold",
      args: { holdId: "H-2001" },
      agent: "hold-desk-credit",
      correlationId: "demo-ks-4-disable-agent-backend-credit",
    });
    assert.equal(s4CreditDeny.body.error?.code, -32003);
    assert.equal(s4CreditDeny.body.error?.data?.reason, "agent_disabled");
    const s4PricingDeny = await mcpCall(mcpUrl, {
      tool: "get_order",
      args: { orderId: "SO-5006" },
      agent: "hold-desk-pricing",
      correlationId: "demo-ks-4-disable-agent-backend-pricing",
    });
    assert.equal(s4PricingDeny.body.error?.code, -32003);
    assert.equal(s4PricingDeny.body.error?.data?.reason, "agent_disabled");
    const s4KagentDeny = await mcpCall(mcpUrl, {
      tool: "get_hold",
      args: { holdId: "H-2001" },
      agent: "hold-desk-agent",
      correlationId: "demo-ks-4-disable-agent-kagent",
    });
    assert.equal(s4KagentDeny.body.error?.code, -32003);
    assert.equal(s4KagentDeny.body.error?.data?.reason, "agent_disabled");
    scenarios.push({
      scenario: "4. Set enabled: false on hold-desk-agent in agents/hold-desk-agent/agent.yaml",
      commit_sha: c4.sha,
      commit_applied_at: c4.appliedAt,
      first_denied_at: s4CreditDeny.at,
      latency_ms: s4CreditDeny.atMs - c4.appliedMs,
      denied_correlation_ids: [
        "demo-ks-4-disable-agent-backend-credit",
        "demo-ks-4-disable-agent-backend-pricing",
        "demo-ks-4-disable-agent-kagent",
      ],
      denial_reason: s4CreditDeny.body.error.data.reason,
      denial_message: s4CreditDeny.body.error.message,
      unaffected_checks: [],
    });

    // Gracefully stop MCP server so it flushes all OTel spans to the collector.
    const exitPromise = new Promise((r) => mcpProc.once("exit", r));
    mcpProc.kill("SIGTERM");
    await exitPromise;
    mcpProc = null;

    const auditLogs = mcpLogs
      .map((line) => { try { return JSON.parse(line); } catch { return null; } })
      .filter((entry) => entry?.msg === "mcp tool grant denied");

    const deniedSpans = collector.spans
      .map((sp) => ({
        name: sp.name,
        traceId: sp.traceId,
        spanId: sp.spanId,
        status: sp.status,
        attributes: spanAttrs(sp),
      }))
      .filter((sp) => sp.attributes["policy.decision"] === "deny");

    console.log(JSON.stringify({
      baseline_commit: baseCommit.sha,
      baseline_checks: [
        "hold-desk-credit get_customer_credit(C-1001): ALLOWED",
        "hold-desk-pricing get_order(SO-5006): ALLOWED",
        "hold-desk-agent get_customer_credit(C-1001): ALLOWED",
        "hold-desk-agent list_open_holds(credit): DENIED (tool_not_granted_to_agent)",
      ],
      scenarios,
      audit_logs: auditLogs,
      denied_trace_spans: deniedSpans,
    }, null, 2));
  } finally {
    if (mcpProc) mcpProc.kill("SIGTERM");
    if (erpProc) erpProc.kill("SIGTERM");
    if (collector) await collector.close();
    rmSync(tmpRepo, { recursive: true, force: true });
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
