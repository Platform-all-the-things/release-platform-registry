#!/usr/bin/env node
// Runnable zero-dependency local demo and self-test for Task E (B8 order-to-cash orchestrator).
// Uses plain Node on release-erp-mock and release-hold-desk-mcp with deterministic rule-based
// stand-ins so CI needs no model and no secrets.
//
// Usage:
//   node scripts/demo-o2c-orchestrator.mjs --self-test
//   node scripts/demo-o2c-orchestrator.mjs --erp-dir <path> --mcp-dir <path> [--order SO-5007] [--force-skill-fallback]

import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { cpSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  buildPlan,
  combineRecommendations,
  evaluateCreditRule,
  evaluatePricingRule,
  loadRegistry,
  orchestrateOrder,
} from "./o2c-orchestrator.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "..");

function copyRegistryForTest(srcRoot) {
  const dir = mkdtempSync(path.join(os.tmpdir(), "o2c-reg-"));
  for (const name of ["agents", "skills", "policies", "stages.yaml", "tools.yaml"]) {
    const src = path.join(srcRoot, name);
    if (existsSync(src)) {
      cpSync(src, path.join(dir, name), { recursive: true });
    }
  }
  return dir;
}

function replaceOnce(filePath, oldText, newText) {
  const text = readFileSync(filePath, "utf8");
  assert.ok(text.includes(oldText), `expected snippet in ${filePath}: ${oldText}`);
  writeFileSync(filePath, text.replace(oldText, newText), "utf8");
}

function setSkillEnabled(regDir, skillDirName, enabled) {
  const p = path.join(regDir, "skills", skillDirName, "skill.yaml");
  const text = readFileSync(p, "utf8");
  if (/^\s*enabled:\s*(?:true|false)/m.test(text)) {
    writeFileSync(p, text.replace(/^(\s*enabled:\s*)(?:true|false)/m, `$1${enabled}`), "utf8");
  } else {
    writeFileSync(p, text.replace(/^(  stage:\s*.+)$/m, `$1\n  enabled: ${enabled}`), "utf8");
  }
}

function runSelfTest() {
  // 1. Real registry plan: credit + pricing via hold-desk-agent; inventory disabled and reported as not checked.
  const baseReg = loadRegistry(ROOT);
  const basePlan = buildPlan(baseReg);
  assert.equal(basePlan.steps.length, 2);
  assert.equal(basePlan.steps[0].stage, "credit");
  assert.equal(basePlan.steps[0].agent, "hold-desk-agent");
  assert.equal(basePlan.steps[0].skill, "hold-desk-credit");
  assert.equal(basePlan.steps[1].stage, "pricing");
  assert.equal(basePlan.steps[1].agent, "hold-desk-agent");
  assert.equal(basePlan.steps[1].skill, "hold-desk-pricing");
  assert.equal(basePlan.notChecked.length, 1);
  assert.equal(basePlan.notChecked[0].stage, "inventory");
  assert.equal(basePlan.notChecked[0].status, "not_checked");
  assert.equal(basePlan.notChecked[0].stageEnabled, false);
  assert.equal(basePlan.notChecked[0].reason, "stage disabled in stages.yaml (no skill or agent configured)");
  console.log("ok   self-test baseline plan: credit+pricing enabled, inventory not checked");

  const creditRelease = evaluateCreditRule({
    customer: { creditLimit: 250000, openExposure: 184000, riskTier: "B" },
    order: { total: 22000 },
    invoices: { items: [] },
  });
  const creditKeepHold = evaluateCreditRule({
    customer: { creditLimit: 60000, openExposure: 59500, riskTier: "D" },
    order: { total: 12000 },
    invoices: { items: [{ id: "INV-1", status: "overdue", amount: 59500 }] },
  });

  // 2. Disabling skills/pricing/skill.yaml removes pricing from the plan and escalates (never release).
  const tmpSkill = copyRegistryForTest(ROOT);
  try {
    setSkillEnabled(tmpSkill, "pricing", false);
    const plan = buildPlan(loadRegistry(tmpSkill));
    assert.deepEqual(plan.steps.map((s) => s.stage), ["credit"]);
    const pricingSkipped = plan.notChecked.find((n) => n.stage === "pricing");
    assert.ok(pricingSkipped, "expected pricing in notChecked");
    assert.equal(pricingSkipped.stageEnabled, true);
    assert.equal(pricingSkipped.reason, "skill disabled in skill.yaml");
    assert.ok(plan.notChecked.some((n) => n.stage === "inventory" && n.stageEnabled === false));

    const comboEsc = combineRecommendations(
      [{ stage: "credit", agent: "hold-desk-agent", skill: "hold-desk-credit", ...creditRelease, toolCalls: 2 }],
      plan.notChecked,
    );
    assert.equal(comboEsc.recommendation, "escalate");
    assert.equal(comboEsc.humanDecisionRequired, true);
    assert.equal(comboEsc.autoApproved, false);
    assert.ok(comboEsc.summary.includes("enabled stage(s) not checked: pricing"));

    const comboHold = combineRecommendations(
      [{ stage: "credit", agent: "hold-desk-agent", skill: "hold-desk-credit", ...creditKeepHold, toolCalls: 2 }],
      plan.notChecked,
    );
    assert.equal(comboHold.recommendation, "keep_hold");
    console.log("ok   self-test disabling pricing skill drops pricing and escalates (never release)");
  } finally {
    rmSync(tmpSkill, { recursive: true, force: true });
  }

  // 3. Intentionally disabling pricing stage in stages.yaml drops pricing without forcing escalation.
  const tmpStage = copyRegistryForTest(ROOT);
  try {
    replaceOnce(
      path.join(tmpStage, "stages.yaml"),
      "{ name: pricing, enabled: true, skill: hold-desk-pricing }",
      "{ name: pricing, enabled: false, skill: hold-desk-pricing }",
    );
    const plan = buildPlan(loadRegistry(tmpStage));
    assert.deepEqual(plan.steps.map((s) => s.stage), ["credit"]);
    const pricingSkipped = plan.notChecked.find((n) => n.stage === "pricing");
    assert.equal(pricingSkipped.stageEnabled, false);
    assert.equal(pricingSkipped.reason, "stage disabled in stages.yaml");

    const combo = combineRecommendations(
      [{ stage: "credit", agent: "hold-desk-agent", skill: "hold-desk-credit", ...creditRelease, toolCalls: 2 }],
      plan.notChecked,
    );
    assert.equal(combo.recommendation, "release");
    assert.ok(combo.summary.includes("pricing: not checked"));
    assert.ok(combo.summary.includes("inventory: not checked"));
    console.log("ok   self-test disabling pricing stage drops pricing and allows release");
  } finally {
    rmSync(tmpStage, { recursive: true, force: true });
  }

  // 4. Disabling hold-desk-agent removes both credit and pricing; combined recommendation fails closed to escalate.
  const tmpAgent = copyRegistryForTest(ROOT);
  try {
    replaceOnce(path.join(tmpAgent, "agents", "hold-desk-agent", "agent.yaml"), "enabled: true", "enabled: false");
    const plan = buildPlan(loadRegistry(tmpAgent));
    assert.equal(plan.steps.length, 0);
    assert.deepEqual(plan.notChecked.map((n) => n.stage), ["credit", "pricing", "inventory"]);
    assert.equal(plan.notChecked[0].stageEnabled, true);
    assert.equal(plan.notChecked[0].reason, "agent disabled in agent.yaml");
    assert.equal(plan.notChecked[1].stageEnabled, true);
    assert.equal(plan.notChecked[1].reason, "agent disabled in agent.yaml");
    assert.equal(plan.notChecked[2].stageEnabled, false);
    const emptyCombined = combineRecommendations([], plan.notChecked);
    assert.equal(emptyCombined.recommendation, "escalate");
    assert.equal(emptyCombined.humanDecisionRequired, true);
    assert.equal(emptyCombined.autoApproved, false);
    console.log("ok   self-test disabling hold-desk-agent drops both stages and fails closed to escalate");
  } finally {
    rmSync(tmpAgent, { recursive: true, force: true });
  }

  // 5. Disabling one of two stage agents removes only that stage and escalates (never release).
  const tmpSplit = copyRegistryForTest(ROOT);
  try {
    replaceOnce(
      path.join(tmpSplit, "agents", "hold-desk-agent", "agent.yaml"),
      '  - { name: hold-desk-pricing, version: "0.x" }\n',
      "",
    );
    const pricingAgentDir = path.join(tmpSplit, "agents", "pricing-stage-agent");
    cpSync(path.join(tmpSplit, "agents", "hold-desk-agent"), pricingAgentDir, { recursive: true });
    writeFileSync(
      path.join(pricingAgentDir, "agent.yaml"),
      [
        "kind: Agent",
        "name: pricing-stage-agent",
        "version: 0.1.0",
        "owner:",
        "  team: order-to-cash",
        '  contact: "@Platform-all-the-things/platform-foundation"',
        "description: Handles pricing stage checks only.",
        "enabled: false",
        "modelRoute: default",
        "skills:",
        '  - { name: hold-desk-pricing, version: "0.x" }',
        "toolGrants:",
        "  - get_hold",
        "  - get_order",
        "  - add_hold_note",
        "guardrails:",
        "  humanDecides: true",
        "  maxToolCallsPerRun: 5",
        "  writeTools:",
        "    - add_hold_note",
        "handoffTo: []",
        "",
      ].join("\n"),
      "utf8",
    );
    replaceOnce(
      path.join(tmpSplit, "agents", "o2c-orchestrator", "agent.yaml"),
      "  - hold-desk-agent\n",
      "  - hold-desk-agent\n  - pricing-stage-agent\n",
    );
    const plan = buildPlan(loadRegistry(tmpSplit));
    assert.deepEqual(plan.steps.map((s) => `${s.stage}:${s.agent}`), ["credit:hold-desk-agent"]);
    const pricingSkipped = plan.notChecked.find((n) => n.stage === "pricing");
    assert.equal(pricingSkipped.agent, "pricing-stage-agent");
    assert.equal(pricingSkipped.stageEnabled, true);
    assert.equal(pricingSkipped.reason, "agent disabled in agent.yaml");

    const comboEsc = combineRecommendations(
      [{ stage: "credit", agent: "hold-desk-agent", skill: "hold-desk-credit", ...creditRelease, toolCalls: 2 }],
      plan.notChecked,
    );
    assert.equal(comboEsc.recommendation, "escalate");
    assert.ok(comboEsc.summary.includes("enabled stage(s) not checked: pricing"));
    console.log("ok   self-test disabling one of two stage agents drops only that stage and escalates");
  } finally {
    rmSync(tmpSplit, { recursive: true, force: true });
  }

  // 6. Missing skill or missing allowed handoff agent for an enabled stage also escalates (never release).
  const tmpMissingSkill = copyRegistryForTest(ROOT);
  try {
    rmSync(path.join(tmpMissingSkill, "skills", "pricing"), { recursive: true, force: true });
    const plan = buildPlan(loadRegistry(tmpMissingSkill));
    const pricingSkipped = plan.notChecked.find((n) => n.stage === "pricing");
    assert.equal(pricingSkipped.stageEnabled, true);
    assert.equal(pricingSkipped.reason, "no skill registered for stage");
    const combo = combineRecommendations(
      [{ stage: "credit", agent: "hold-desk-agent", skill: "hold-desk-credit", ...creditRelease, toolCalls: 2 }],
      plan.notChecked,
    );
    assert.equal(combo.recommendation, "escalate");
    console.log("ok   self-test missing skill for enabled stage escalates (never release)");
  } finally {
    rmSync(tmpMissingSkill, { recursive: true, force: true });
  }

  const tmpNoOwner = copyRegistryForTest(ROOT);
  try {
    replaceOnce(
      path.join(tmpNoOwner, "agents", "hold-desk-agent", "agent.yaml"),
      '  - { name: hold-desk-pricing, version: "0.x" }\n',
      "",
    );
    const plan = buildPlan(loadRegistry(tmpNoOwner));
    const pricingSkipped = plan.notChecked.find((n) => n.stage === "pricing");
    assert.equal(pricingSkipped.stageEnabled, true);
    assert.equal(pricingSkipped.reason, "no allowed handoff agent owns skill");
    const combo = combineRecommendations(
      [{ stage: "credit", agent: "hold-desk-agent", skill: "hold-desk-credit", ...creditRelease, toolCalls: 2 }],
      plan.notChecked,
    );
    assert.equal(combo.recommendation, "escalate");
    console.log("ok   self-test missing handoff agent for enabled stage escalates (never release)");
  } finally {
    rmSync(tmpNoOwner, { recursive: true, force: true });
  }

  // 7. Combined recommendation precedence rules (keep_hold > escalate > release) and human gate with intentionally disabled inventory.
  const pricingOk = evaluatePricingRule({ order: { discountPct: 8, discountLimitPct: 10 }, policy: baseReg.pricingPolicy });
  const pricingEsc = evaluatePricingRule({ order: { discountPct: 13, discountLimitPct: 10 }, policy: baseReg.pricingPolicy });
  const pricingHold = evaluatePricingRule({ order: { discountPct: 25, discountLimitPct: 10 }, policy: baseReg.pricingPolicy });

  const comboRelease = combineRecommendations(
    [
      { stage: "credit", agent: "hold-desk-agent", skill: "hold-desk-credit", ...creditRelease, toolCalls: 2 },
      { stage: "pricing", agent: "hold-desk-agent", skill: "hold-desk-pricing", ...pricingOk, toolCalls: 1 },
    ],
    basePlan.notChecked,
  );
  assert.equal(comboRelease.recommendation, "release");
  assert.equal(comboRelease.humanDecisionRequired, true);
  assert.equal(comboRelease.autoApproved, false);
  assert.ok(comboRelease.summary.includes("inventory: not checked"));

  const comboEsc = combineRecommendations(
    [
      { stage: "credit", agent: "hold-desk-agent", skill: "hold-desk-credit", ...creditRelease, toolCalls: 2 },
      { stage: "pricing", agent: "hold-desk-agent", skill: "hold-desk-pricing", ...pricingEsc, toolCalls: 1 },
    ],
    basePlan.notChecked,
  );
  assert.equal(comboEsc.recommendation, "escalate");

  const comboHold = combineRecommendations(
    [
      { stage: "credit", agent: "hold-desk-agent", skill: "hold-desk-credit", ...creditRelease, toolCalls: 2 },
      { stage: "pricing", agent: "hold-desk-agent", skill: "hold-desk-pricing", ...pricingHold, toolCalls: 1 },
    ],
    basePlan.notChecked,
  );
  assert.equal(comboHold.recommendation, "keep_hold");
  console.log("ok   self-test combined recommendation rules and human decision gate verified");

  console.log("o2c-orchestrator-self-test: ok");
}

function getFreePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.listen(0, "127.0.0.1", () => {
      const addr = srv.address();
      srv.close(() => resolve(addr.port));
    });
    srv.on("error", reject);
  });
}

async function waitForHealth(url, timeoutMs = 15_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const res = await fetch(`${url}/healthz`);
      if (res.ok) return;
    } catch {
      // retry until ready
    }
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error(`Timed out waiting for ${url}/healthz`);
}

function spawnNodeService(cwd, scriptRel, env) {
  const child = spawn(process.execPath, [scriptRel], {
    cwd,
    env: { ...process.env, ...env },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let logs = "";
  child.stdout.on("data", (d) => { logs += d.toString("utf8"); });
  child.stderr.on("data", (d) => { logs += d.toString("utf8"); });
  return { child, getLogs: () => logs };
}

async function stopChild(child) {
  if (!child || child.exitCode !== null) return;
  child.kill("SIGTERM");
  await new Promise((resolve) => {
    const timer = setTimeout(() => {
      if (child.exitCode === null) child.kill("SIGKILL");
      resolve();
    }, 3000);
    child.once("exit", () => {
      clearTimeout(timer);
      resolve();
    });
  });
}

function parseArgs(argv) {
  const out = {
    selfTest: argv.includes("--self-test"),
    forceSkillFallback: argv.includes("--force-skill-fallback"),
    orderId: "SO-5007",
    erpDir: null,
    mcpDir: null,
  };
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--erp-dir" && argv[i + 1]) out.erpDir = path.resolve(argv[++i]);
    else if (argv[i] === "--mcp-dir" && argv[i + 1]) out.mcpDir = path.resolve(argv[++i]);
    else if (argv[i] === "--order" && argv[i + 1]) out.orderId = argv[++i];
  }
  return out;
}

async function runLiveDemo({ erpDir, mcpDir, orderId, forceSkillFallback }) {
  const tempRegDir = copyRegistryForTest(ROOT);
  const erpPort = await getFreePort();
  const mcpPort = await getFreePort();
  const erpUrl = `http://127.0.0.1:${erpPort}`;
  const mcpUrl = `http://127.0.0.1:${mcpPort}`;

  const erpProc = spawnNodeService(erpDir, "src/server.mjs", { PORT: String(erpPort), ENABLE_ADMIN: "false" });
  let mcpProc = null;

  try {
    await waitForHealth(erpUrl);
    mcpProc = spawnNodeService(mcpDir, "src/server.mjs", {
      PORT: String(mcpPort),
      ERP_URL: erpUrl,
      GRANT_REGISTRY_DIR: tempRegDir,
    });
    await waitForHealth(mcpUrl);

    // Baseline release case: SO-5006 passes credit and pricing; intentionally disabled inventory is only reported as not checked.
    const cleanRun = await orchestrateOrder({
      registryDir: tempRegDir,
      orderId: "SO-5006",
      holdIdsByStage: {},
      mcpUrl,
      mcpDir,
      forceSkillFallback,
      correlationId: "o2c-demo-SO-5006-01",
    });
    const mode = cleanRun.checkedStages[0].callerIdentityMode;
    if (!forceSkillFallback) {
      assert.equal(mode, "agent", "expected native agent caller identity mode against merged MCP main");
    }
    assert.deepEqual(cleanRun.checkedStages.map((s) => `${s.stage}:${s.recommendation}`), ["credit:release", "pricing:release"]);
    assert.equal(cleanRun.notChecked.length, 1);
    assert.equal(cleanRun.notChecked[0].stage, "inventory");
    assert.equal(cleanRun.notChecked[0].stageEnabled, false);
    assert.equal(cleanRun.recommendation, "release");
    assert.equal(cleanRun.humanDecisionRequired, true);
    assert.equal(cleanRun.autoApproved, false);
    console.log(
      `ok   live baseline SO-5006 [${mode}] corr=${cleanRun.correlationId} ` +
      `recommendation=${cleanRun.recommendation} notChecked=inventory (stageEnabled=false)`,
    );

    const holdIdsByStage = orderId === "SO-5007" ? { pricing: "H-3002" } : {};

    // Run 1: baseline order through credit + pricing; inventory disabled and reported as not checked.
    const run1 = await orchestrateOrder({
      registryDir: tempRegDir,
      orderId,
      holdIdsByStage,
      mcpUrl,
      mcpDir,
      forceSkillFallback,
      correlationId: `o2c-demo-${orderId}-01`,
    });
    assert.equal(run1.checkedStages.length, 2);
    assert.equal(run1.notChecked.length, 1);
    assert.equal(run1.notChecked[0].stage, "inventory");
    assert.equal(run1.notChecked[0].stageEnabled, false);
    assert.equal(run1.humanDecisionRequired, true);
    assert.equal(run1.autoApproved, false);
    assert.ok(run1.auditTrail.every((e) => e.correlationId === run1.correlationId));
    assert.ok(run1.auditTrail.filter((e) => e.event === "mcp.tool_call").every((e) => e.actor !== "o2c-orchestrator"));
    if (orderId === "SO-5007") {
      assert.equal(run1.checkedStages[0].recommendation, "release");
      assert.equal(run1.checkedStages[1].recommendation, "escalate");
      assert.equal(run1.recommendation, "escalate");
      const holdAfter = await (await fetch(`${erpUrl}/v1/holds/H-3002`)).json();
      assert.equal(holdAfter.status, "open", "hold must remain open (order clerk decides)");
      assert.ok(holdAfter.notes.some((n) => n.text.includes(run1.correlationId)), "audit correlation id missing from note");
    }
    console.log(
      `ok   live baseline ${orderId} [${mode}] corr=${run1.correlationId} ` +
      `recommendation=${run1.recommendation} checked=${run1.checkedStages.map((s) => `${s.stage}:${s.recommendation}`).join(",")} ` +
      `notChecked=${run1.notChecked.map((n) => n.stage).join(",")} auditEvents=${run1.auditTrail.length}`,
    );

    // Run 2: disable pricing skill while pricing remains enabled in stages.yaml -> pricing drops out and combined result escalates (never release).
    setSkillEnabled(tempRegDir, "pricing", false);
    const run2 = await orchestrateOrder({
      registryDir: tempRegDir,
      orderId,
      holdIdsByStage,
      mcpUrl,
      mcpDir,
      forceSkillFallback,
      correlationId: `o2c-demo-${orderId}-02`,
    });
    assert.deepEqual(run2.checkedStages.map((s) => s.stage), ["credit"]);
    assert.deepEqual(run2.notChecked.map((n) => n.stage), ["pricing", "inventory"]);
    assert.equal(run2.notChecked[0].stageEnabled, true);
    assert.equal(run2.notChecked[0].reason, "skill disabled in skill.yaml");
    assert.equal(run2.notChecked[1].stageEnabled, false);
    assert.ok(run2.auditTrail.every((e) => e.correlationId === run2.correlationId));
    if (orderId === "SO-5007") {
      assert.equal(run2.checkedStages[0].recommendation, "release");
      assert.equal(run2.recommendation, "escalate");
    }
    console.log(
      `ok   live skill-disabled ${orderId} corr=${run2.correlationId} ` +
      `recommendation=${run2.recommendation} notChecked=${run2.notChecked.map((n) => n.stage).join(",")}`,
    );

    // Run 3: re-enable pricing skill, disable hold-desk-agent -> both stages drop out, 0 MCP calls, fail closed to escalate.
    setSkillEnabled(tempRegDir, "pricing", true);
    replaceOnce(path.join(tempRegDir, "agents", "hold-desk-agent", "agent.yaml"), "enabled: true", "enabled: false");
    const run3 = await orchestrateOrder({
      registryDir: tempRegDir,
      orderId,
      holdIdsByStage,
      mcpUrl,
      mcpDir,
      forceSkillFallback,
      correlationId: `o2c-demo-${orderId}-03`,
    });
    assert.equal(run3.checkedStages.length, 0);
    assert.deepEqual(run3.notChecked.map((n) => n.stage), ["credit", "pricing", "inventory"]);
    assert.equal(run3.notChecked[0].stageEnabled, true);
    assert.equal(run3.notChecked[1].stageEnabled, true);
    assert.equal(run3.notChecked[2].stageEnabled, false);
    assert.equal(run3.auditTrail.filter((e) => e.event === "mcp.tool_call").length, 0);
    assert.equal(run3.recommendation, "escalate");
    assert.equal(run3.humanDecisionRequired, true);
    assert.equal(run3.autoApproved, false);
    console.log(
      `ok   live agent-disabled ${orderId} corr=${run3.correlationId} ` +
      `recommendation=${run3.recommendation} mcpCalls=0 notChecked=${run3.notChecked.map((n) => n.stage).join(",")}`,
    );

    // Negative: orchestrator attempting a direct MCP tool call is denied by the live kill switch.
    const denyRes = await fetch(`${mcpUrl}/mcp`, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-user-role": "approver",
        "x-agent-name": "o2c-orchestrator",
        "x-correlation-id": "o2c-deny-direct-1",
      },
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: 1,
        method: "tools/call",
        params: { name: "get_order", arguments: { orderId } },
      }),
    });
    const denyBody = await denyRes.json();
    assert.equal(denyBody.error?.code, -32003);
    assert.equal(denyBody.error?.data?.code, "GRANT_DENIED");
    assert.equal(denyBody.error?.data?.reason, "tool_not_granted_to_agent");
    console.log("ok   live direct MCP call by o2c-orchestrator refused (tool_not_granted_to_agent)");

    console.log(`o2c-orchestrator-live-demo: ok (${mode})`);
  } finally {
    await stopChild(mcpProc?.child);
    await stopChild(erpProc?.child);
    rmSync(tempRegDir, { recursive: true, force: true });
  }
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  if (opts.selfTest) {
    runSelfTest();
    return;
  }
  if (!opts.erpDir || !opts.mcpDir) {
    console.error("Usage: demo-o2c-orchestrator.mjs --self-test | --erp-dir <path> --mcp-dir <path> [--order SO-5007] [--force-skill-fallback]");
    process.exit(2);
  }
  await runLiveDemo(opts);
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch((err) => {
    console.error(`FAIL ${err.stack || err.message}`);
    process.exit(1);
  });
}
