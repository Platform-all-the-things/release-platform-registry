#!/usr/bin/env node
// Runnable zero-dependency local demo for Task D (B5 quote desk agent).
// Spawns plain Node processes for release-erp-mock and release-hold-desk-mcp,
// runs both hold-desk-agent (hold-desk-pricing) and quote-desk-agent (quote-desk-pricing)
// against the single shared policies/pricing-rules.yaml, verifies the no-hold zero-write
// guardrail live against ERP mock, and demonstrates the tightened test fixture flipping
// BOTH agents from a single 1-line policy change (without modifying any repo files).
import assert from "node:assert/strict";
import net from "node:net";
import { spawn } from "node:child_process";
import { readFileSync, existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, "..");

function parseArgs(argv) {
  const opts = {
    erpDir: process.env.ERP_DIR || path.resolve(ROOT, "..", "release-erp-mock"),
    mcpDir: process.env.MCP_DIR || path.resolve(ROOT, "..", "release-hold-desk-mcp"),
  };
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--erp-dir" && argv[i + 1]) opts.erpDir = path.resolve(argv[++i]);
    else if (argv[i] === "--mcp-dir" && argv[i + 1]) opts.mcpDir = path.resolve(argv[++i]);
  }
  return opts;
}

// Minimal dependency-free YAML parser for the exact subset used in pricing-rules.yaml and examples.yaml.
function parseScalar(raw) {
  const s = raw.trim();
  if (s === "true") return true;
  if (s === "false") return false;
  if (s === "null" || s === "~") return null;
  if (/^-?\d+(?:\.\d+)?$/.test(s)) return Number(s);
  if ((s.startsWith('"') && s.endsWith('"')) || (s.startsWith("'") && s.endsWith("'"))) {
    return s.slice(1, -1);
  }
  return s;
}

function parsePolicyYaml(text) {
  const out = {
    discountBands: {},
    customerTierLimits: {},
    defaultDiscountLimitPct: 10,
    writePolicy: {},
    outcomes: {},
  };
  let section = null;
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.replace(/\s+#.*$/, "");
    if (!line.trim() || line.trim().startsWith("#")) continue;
    const indent = line.search(/\S/);
    const trimmed = line.trim();
    if (indent === 2 && trimmed.endsWith(":")) {
      section = trimmed.slice(0, -1);
      continue;
    }
    if (indent === 2 && trimmed.startsWith("defaultDiscountLimitPct:")) {
      out.defaultDiscountLimitPct = parseScalar(trimmed.split(":").slice(1).join(":"));
      section = null;
      continue;
    }
    if (indent === 4 && section && trimmed.includes(":")) {
      const idx = trimmed.indexOf(":");
      const k = trimmed.slice(0, idx).trim();
      const v = parseScalar(trimmed.slice(idx + 1));
      if (out[section]) out[section][k] = v;
    }
  }
  return out;
}

function parseFlowMapping(str) {
  const obj = {};
  const inner = str.trim().replace(/^\{/, "").replace(/\}$/, "");
  for (const part of inner.split(",")) {
    const idx = part.indexOf(":");
    if (idx === -1) continue;
    obj[part.slice(0, idx).trim()] = parseScalar(part.slice(idx + 1));
  }
  return obj;
}

function parseCasesYaml(text) {
  const cases = [];
  let current = null;
  for (const rawLine of text.split(/\r?\n/)) {
    const line = rawLine.replace(/\s+#.*$/, "");
    if (!line.trim() || line.trim().startsWith("#")) continue;
    const trimmed = line.trim();
    if (trimmed.startsWith("- {") && trimmed.endsWith("}")) {
      cases.push(parseFlowMapping(trimmed.slice(2)));
      current = null;
      continue;
    }
    if (trimmed.startsWith("- ")) {
      current = {};
      cases.push(current);
      const rest = trimmed.slice(2);
      const idx = rest.indexOf(":");
      if (idx !== -1) current[rest.slice(0, idx).trim()] = parseScalar(rest.slice(idx + 1));
      continue;
    }
    if (current && rawLine.startsWith("    ") && trimmed.includes(":")) {
      const idx = trimmed.indexOf(":");
      current[trimmed.slice(0, idx).trim()] = parseScalar(trimmed.slice(idx + 1));
    }
  }
  return cases;
}

function evaluateDiscount(policy, discountPct, limitPct) {
  const { maxWithinLimitExcessPct, managerSignoffBandPct } = policy.discountBands;
  const { withinLimit, withinSignoffBand, aboveSignoffBand, missingData } = policy.outcomes;
  if (typeof discountPct !== "number" || typeof limitPct !== "number") {
    return { recommendation: missingData, excessPct: null, reason: "missing discount or limit data" };
  }
  const excess = Math.round((discountPct - limitPct) * 10000) / 10000;
  if (excess <= maxWithinLimitExcessPct) {
    return { recommendation: withinLimit, excessPct: excess, reason: `within limit (${discountPct}% <= ${limitPct}%)` };
  }
  if (excess <= managerSignoffBandPct) {
    return { recommendation: withinSignoffBand, excessPct: excess, reason: `+${excess} pts (<= ${managerSignoffBandPct}% band)` };
  }
  return { recommendation: aboveSignoffBand, excessPct: excess, reason: `+${excess} pts (> ${managerSignoffBandPct}% band)` };
}

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.once("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

async function startNodeServer(entryPath, env) {
  const chosen = await freePort();
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [entryPath], {
      env: { ...process.env, ...env, PORT: String(chosen) },
      stdio: ["ignore", "pipe", "pipe"],
    });
    let stderr = "";
    let settled = false;
    const timer = setTimeout(() => {
      if (!settled) {
        settled = true;
        child.kill("SIGTERM");
        reject(new Error(`Timed out waiting for ${entryPath}: ${stderr}`));
      }
    }, 10000);
    child.stdout.on("data", (buf) => {
      const text = buf.toString("utf8");
      for (const line of text.split(/\r?\n/)) {
        if (!line.trim()) continue;
        try {
          const j = JSON.parse(line);
          if (j.port === chosen && !settled) {
            settled = true;
            clearTimeout(timer);
            resolve({ child, port: j.port });
          }
        } catch {
          // ignore non-JSON log lines
        }
      }
    });
    child.stderr.on("data", (buf) => { stderr += buf.toString("utf8"); });
    child.on("exit", (code) => {
      if (!settled) {
        settled = true;
        clearTimeout(timer);
        reject(new Error(`${entryPath} exited early with code ${code}: ${stderr}`));
      }
    });
  });
}

async function waitHealth(url) {
  for (let i = 0; i < 40; i++) {
    try {
      const r = await fetch(`${url}/healthz`);
      if (r.ok) return;
    } catch {
      // retry
    }
    await new Promise((r) => setTimeout(r, 100));
  }
  throw new Error(`Health check failed for ${url}`);
}

let rpcSeq = 0;
async function mcpCall(mcpUrl, name, args) {
  const res = await fetch(`${mcpUrl}/mcp`, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "x-user-role": "approver",
      "x-agent-name": "hold-desk-pricing",
    },
    body: JSON.stringify({
      jsonrpc: "2.0",
      id: ++rpcSeq,
      method: "tools/call",
      params: { name, arguments: args },
    }),
  });
  const body = await res.json();
  if (!res.ok || body.error || body.result?.isError) {
    throw new Error(`MCP ${name} failed: ${body.error?.message || body.result?.content?.[0]?.text || res.status}`);
  }
  return body.result.structuredContent;
}

async function runEvaluationPass(policy, mcpUrl, pricingCases, quoteCases, { writeNotes = false } = {}) {
  const holdResults = {};
  for (const c of pricingCases) {
    const hold = await mcpCall(mcpUrl, "get_hold", { holdId: c.hold });
    const order = await mcpCall(mcpUrl, "get_order", { orderId: hold.orderId });
    const decision = evaluateDiscount(policy, order.discountPct, order.discountLimitPct);
    holdResults[c.hold] = { ...decision, expected: c.expect };
  }

  const quoteResults = {};
  for (const q of quoteCases) {
    const cust = await mcpCall(mcpUrl, "get_customer_credit", { customerId: q.customerId });
    const order = q.orderId ? await mcpCall(mcpUrl, "get_order", { orderId: q.orderId }) : null;
    if (q.holdId) await mcpCall(mcpUrl, "get_hold", { holdId: q.holdId });
    const limit = order && typeof order.discountLimitPct === "number"
      ? order.discountLimitPct
      : (policy.customerTierLimits[cust.riskTier] ?? policy.defaultDiscountLimitPct);
    const decision = evaluateDiscount(policy, q.requestedDiscountPct, limit);
    const managerSignoff = decision.recommendation !== policy.outcomes.withinLimit;
    const netPrice = typeof q.listPrice === "number" && typeof q.requestedDiscountPct === "number"
      ? Math.round(q.listPrice * (1 - q.requestedDiscountPct / 100) * 100) / 100
      : null;

    let wroteNote = false;
    if (writeNotes && q.holdId && policy.writePolicy.requireHoldForWrite === true) {
      await mcpCall(mcpUrl, "add_hold_note", {
        holdId: q.holdId,
        text: `quote-desk-agent ${q.id}: ${decision.recommendation} (list ${q.listPrice}, discount ${q.requestedDiscountPct}%, limit ${limit}%, net ${netPrice}) - ${decision.reason}`,
      });
      wroteNote = true;
    }

    quoteResults[q.id] = {
      ...decision,
      expected: q.expect,
      riskTier: cust.riskTier,
      limit,
      netPrice,
      managerSignoff,
      holdId: q.holdId || null,
      wroteNote,
    };
  }
  return { holdResults, quoteResults };
}

async function main() {
  const { erpDir, mcpDir } = parseArgs(process.argv.slice(2));
  const erpEntry = path.join(erpDir, "src", "server.mjs");
  const mcpEntry = path.join(mcpDir, "src", "server.mjs");
  if (!existsSync(erpEntry)) throw new Error(`ERP mock entry not found: ${erpEntry}`);
  if (!existsSync(mcpEntry)) throw new Error(`MCP entry not found: ${mcpEntry}`);

  const livePolicy = parsePolicyYaml(readFileSync(path.join(ROOT, "policies", "pricing-rules.yaml"), "utf8"));
  const tightenedPolicy = parsePolicyYaml(readFileSync(path.join(ROOT, "tests", "fixtures", "shared-pricing", "tightened-pricing-rules.yaml"), "utf8"));
  const pricingCases = parseCasesYaml(readFileSync(path.join(ROOT, "skills", "pricing", "examples.yaml"), "utf8"));
  const goldenQuoteCases = parseCasesYaml(readFileSync(path.join(ROOT, "skills", "quote", "examples.yaml"), "utf8"));

  let erpProc;
  let mcpProc;
  try {
    erpProc = await startNodeServer(erpEntry, { ENABLE_ADMIN: "false" });
    const erpUrl = `http://127.0.0.1:${erpProc.port}`;
    await waitHealth(erpUrl);

    mcpProc = await startNodeServer(mcpEntry, { ERP_URL: erpUrl });
    const mcpUrl = `http://127.0.0.1:${mcpProc.port}`;
    await waitHealth(mcpUrl);

    // Load quotes from ERP /v1/quotes when available, otherwise fall back to skills/quote/examples.yaml.
    let quoteSource = "skills/quote/examples.yaml (fallback; ERP has no /v1/quotes yet)";
    let quoteCases = goldenQuoteCases;
    const qResp = await fetch(`${erpUrl}/v1/quotes`);
    if (qResp.ok) {
      const qJson = await qResp.json();
      const byId = new Map((qJson.items || []).map((q) => [q.id, q]));
      quoteCases = goldenQuoteCases.map((c) => ({ ...c, ...(byId.get(c.id) || {}) }));
      quoteSource = "erp:/v1/quotes";
    }

    const beforeHolds = await (await fetch(`${erpUrl}/v1/holds`)).json();
    const initialNoteCounts = Object.fromEntries(beforeHolds.items.map((h) => [h.id, h.notes.length]));

    console.log(`=== Task D Demo: Quote Desk + Hold Desk Sharing One Policy ===`);
    console.log(`ERP source: ${quoteSource}`);
    console.log(`Phase 1: live policies/pricing-rules.yaml (managerSignoffBandPct=${livePolicy.discountBands.managerSignoffBandPct})`);
    const pass1 = await runEvaluationPass(livePolicy, mcpUrl, pricingCases, quoteCases, { writeNotes: true });

    for (const c of pricingCases) {
      const r = pass1.holdResults[c.hold];
      assert.equal(r.recommendation, c.expect, `hold-desk-pricing ${c.hold} expected ${c.expect} got ${r.recommendation}`);
    }
    for (const q of quoteCases) {
      const r = pass1.quoteResults[q.id];
      assert.equal(r.recommendation, q.expect, `quote-desk-pricing ${q.id} expected ${q.expect} got ${r.recommendation}`);
      assert.equal(r.wroteNote, q.expectWrite, `quote-desk-pricing ${q.id} write mismatch`);
    }

    // Verify ERP side effects: zero notes on unrelated holds, exactly 1 note on H-3002 (Q-4005), all holds still open.
    const afterHolds = await (await fetch(`${erpUrl}/v1/holds`)).json();
    let totalNewNotes = 0;
    for (const h of afterHolds.items) {
      assert.equal(h.status, "open", `hold ${h.id} must remain open (human decides)`);
      const added = h.notes.length - (initialNoteCounts[h.id] || 0);
      totalNewNotes += added;
      if (h.id === "H-3002") {
        assert.equal(added, 1, "expected exactly 1 note added on linked hold H-3002");
      } else {
        assert.equal(added, 0, `expected 0 notes added on hold ${h.id}`);
      }
    }
    assert.equal(totalNewNotes, 1, "expected exactly 1 ERP write total across all 6 quotes");
    console.log("Verified ERP writes: 1 note added on H-3002 (Q-4005); 0 writes on hold-less quotes; all holds remain open.");

    console.log(`\nPhase 2: fixture tightened-pricing-rules.yaml (managerSignoffBandPct=${tightenedPolicy.discountBands.managerSignoffBandPct}) [read-only]`);
    const pass2 = await runEvaluationPass(tightenedPolicy, mcpUrl, pricingCases, quoteCases, { writeNotes: false });

    console.log("\nAgent               | Item   | Live (band=5) | Fixture (band=2) | Changed");
    console.log("--------------------+--------+---------------+------------------+--------");
    for (const c of pricingCases) {
      const a = pass1.holdResults[c.hold].recommendation;
      const b = pass2.holdResults[c.hold].recommendation;
      console.log(`hold-desk-agent     | ${c.hold} | ${a.padEnd(13)} | ${b.padEnd(16)} | ${a !== b ? "FLIPPED" : "same"}`);
    }
    for (const q of quoteCases) {
      const a = pass1.quoteResults[q.id].recommendation;
      const b = pass2.quoteResults[q.id].recommendation;
      console.log(`quote-desk-agent    | ${q.id} | ${a.padEnd(13)} | ${b.padEnd(16)} | ${a !== b ? "FLIPPED" : "same"}`);
    }

    assert.equal(pass2.holdResults["H-3002"].recommendation, "keep_hold");
    assert.equal(pass2.quoteResults["Q-4002"].recommendation, "keep_hold");
    assert.equal(pass2.quoteResults["Q-4004"].recommendation, "keep_hold");
    assert.equal(pass2.quoteResults["Q-4005"].recommendation, "keep_hold");
    console.log("\ndemo-quote-desk: ok (change once, apply everywhere verified)");
  } finally {
    if (mcpProc) mcpProc.child.kill("SIGTERM");
    if (erpProc) erpProc.child.kill("SIGTERM");
  }
}

main().catch((err) => {
  console.error("demo-quote-desk: FAIL", err.message);
  process.exit(1);
});
