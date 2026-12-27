// Zero-dependency B8 order-to-cash orchestrator (plain Node ESM).
// Plans checks strictly from release-platform-registry files (stages.yaml, skills/*/skill.yaml,
// agents/*/agent.yaml, policies/pricing-rules.yaml). Holds no ERP tools of its own and hands off
// each enabled stage to an allowed stage agent. Returns ONE combined recommendation joined by a
// single correlation id. The order clerk decides; nothing is auto-approved.
import { randomUUID } from "node:crypto";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import path from "node:path";

const REC_PRIORITY = { release: 0, escalate: 1, keep_hold: 2 };

function stripComment(line) {
  let quote = null;
  for (let i = 0; i < line.length; i++) {
    const ch = line[i];
    if (quote) {
      if (ch === "\\" && quote === "\"") {
        i++;
        continue;
      }
      if (ch === quote) quote = null;
    } else if (ch === "\"" || ch === "'") {
      quote = ch;
    } else if (ch === "#") {
      return line.slice(0, i);
    }
  }
  return line;
}

function unquote(val) {
  const s = String(val ?? "").trim();
  if ((s.startsWith("\"") && s.endsWith("\"")) || (s.startsWith("'") && s.endsWith("'"))) {
    return s.slice(1, -1);
  }
  return s;
}

function parseBool(val, fallback = true) {
  const s = unquote(val).toLowerCase();
  if (s === "true") return true;
  if (s === "false") return false;
  return fallback;
}

function parseScalar(val) {
  const s = unquote(val);
  if (s === "true") return true;
  if (s === "false") return false;
  if (s === "null" || s === "~") return null;
  if (/^-?\d+(?:\.\d+)?$/.test(s)) return Number(s);
  return s;
}

function lineIndent(line) {
  let n = 0;
  while (n < line.length && line[n] === " ") n++;
  return n;
}

function splitTopLevel(str, sep = ",") {
  const parts = [];
  let cur = "";
  let quote = null;
  let depth = 0;
  for (let i = 0; i < str.length; i++) {
    const ch = str[i];
    if (quote) {
      cur += ch;
      if (ch === "\\" && quote === "\"") {
        if (i + 1 < str.length) cur += str[++i];
      } else if (ch === quote) {
        quote = null;
      }
      continue;
    }
    if (ch === "\"" || ch === "'") {
      quote = ch;
      cur += ch;
      continue;
    }
    if (ch === "{" || ch === "[") {
      depth++;
      cur += ch;
      continue;
    }
    if (ch === "}" || ch === "]") {
      depth = Math.max(0, depth - 1);
      cur += ch;
      continue;
    }
    if (ch === sep && depth === 0) {
      if (cur.trim()) parts.push(cur.trim());
      cur = "";
      continue;
    }
    cur += ch;
  }
  if (cur.trim()) parts.push(cur.trim());
  return parts;
}

function parseKeyVal(text) {
  const idx = text.indexOf(":");
  if (idx === -1) return null;
  return [unquote(text.slice(0, idx)), text.slice(idx + 1).trim()];
}

function parseFlowMap(raw) {
  const inner = raw.trim().replace(/^\{/, "").replace(/\}$/, "");
  const out = {};
  for (const part of splitTopLevel(inner, ",")) {
    const kv = parseKeyVal(part);
    if (!kv) continue;
    out[kv[0]] = parseScalar(kv[1]);
  }
  return out;
}

function parseFlowList(raw) {
  const s = raw.trim();
  if (!s.startsWith("[") || !s.endsWith("]")) return null;
  const inner = s.slice(1, -1).trim();
  if (!inner) return [];
  return splitTopLevel(inner, ",").map((item) => unquote(item));
}

export function parseStagesYaml(text) {
  const stages = new Map();
  let inStages = false;
  let stagesIndent = -1;
  let current = null;
  const commit = () => {
    if (current?.name) {
      stages.set(String(current.name), {
        name: String(current.name),
        enabled: current.enabled !== false,
        skill: current.skill ? String(current.skill) : null,
      });
    }
    current = null;
  };
  for (const rawLine of text.split(/\r?\n/)) {
    const cleaned = stripComment(rawLine).replace(/\s+$/, "");
    if (!cleaned.trim()) continue;
    const indent = lineIndent(cleaned);
    const trimmed = cleaned.trim();
    if (!inStages) {
      if (/^stages\s*:/.test(trimmed)) {
        inStages = true;
        stagesIndent = indent;
      }
      continue;
    }
    if (indent <= stagesIndent && !trimmed.startsWith("-")) {
      commit();
      inStages = false;
      continue;
    }
    if (trimmed.startsWith("-")) {
      commit();
      const rest = trimmed.slice(1).trim();
      if (rest.startsWith("{") && rest.endsWith("}")) {
        const obj = parseFlowMap(rest);
        if (obj.name) {
          stages.set(String(obj.name), {
            name: String(obj.name),
            enabled: obj.enabled !== false,
            skill: obj.skill ? String(obj.skill) : null,
          });
        }
      } else {
        current = {};
        const kv = parseKeyVal(rest);
        if (kv) current[kv[0]] = kv[0] === "enabled" ? parseBool(kv[1], true) : unquote(kv[1]);
      }
      continue;
    }
    if (current) {
      const kv = parseKeyVal(trimmed);
      if (kv) current[kv[0]] = kv[0] === "enabled" ? parseBool(kv[1], true) : unquote(kv[1]);
    }
  }
  commit();
  return stages;
}

export function parseSkillYaml(text) {
  let section = null;
  let sectionIndent = -1;
  let name = null;
  let stage = null;
  let enabled = true;
  let policy = null;
  let tools = [];
  let inTools = false;
  let toolsIndent = -1;
  for (const rawLine of text.split(/\r?\n/)) {
    const cleaned = stripComment(rawLine).replace(/\s+$/, "");
    if (!cleaned.trim()) continue;
    const indent = lineIndent(cleaned);
    const trimmed = cleaned.trim();
    if (indent === 0) {
      inTools = false;
      if (trimmed.startsWith("metadata:")) {
        section = "metadata";
        sectionIndent = 0;
        continue;
      }
      if (trimmed.startsWith("spec:")) {
        section = "spec";
        sectionIndent = 0;
        continue;
      }
      section = null;
      continue;
    }
    if (section === "metadata" && indent > sectionIndent) {
      const kv = parseKeyVal(trimmed);
      if (kv && kv[0] === "name") name = unquote(kv[1]);
      continue;
    }
    if (section === "spec" && indent > sectionIndent) {
      if (inTools) {
        if (indent > toolsIndent && trimmed.startsWith("-")) {
          const item = unquote(trimmed.slice(1));
          if (item) tools.push(item);
          continue;
        }
        if (indent <= toolsIndent && !trimmed.startsWith("-")) {
          inTools = false;
        } else {
          continue;
        }
      }
      const kv = parseKeyVal(trimmed);
      if (!kv) continue;
      if (kv[0] === "stage") {
        stage = unquote(kv[1]) || null;
      } else if (kv[0] === "enabled") {
        enabled = parseBool(kv[1], true);
      } else if (kv[0] === "policy") {
        policy = unquote(kv[1]) || null;
      } else if (kv[0] === "tools") {
        const flow = parseFlowList(kv[1]);
        if (flow !== null) {
          tools = flow.filter(Boolean);
          inTools = false;
        } else {
          tools = [];
          inTools = true;
          toolsIndent = indent;
        }
      }
    }
  }
  if (!name) throw new Error("skill.yaml missing metadata.name");
  return { name, stage, enabled, policy, tools };
}

export function parseAgentYaml(text) {
  let name = null;
  let stage = null;
  let enabled = true;
  let skills = [];
  let toolGrants = [];
  let handoffTo = [];
  let humanDecides = true;
  let writeTools = [];
  let mode = null;
  let modeIndent = -1;
  let listItemIndent = -1;
  let inWriteTools = false;
  let writeToolsIndent = -1;

  for (const rawLine of text.split(/\r?\n/)) {
    const cleaned = stripComment(rawLine).replace(/\s+$/, "");
    if (!cleaned.trim()) continue;
    const indent = lineIndent(cleaned);
    const trimmed = cleaned.trim();
    if (indent === 0) {
      mode = null;
      listItemIndent = -1;
      inWriteTools = false;
      const kv = parseKeyVal(trimmed);
      if (!kv) continue;
      const [k, v] = kv;
      if (k === "name") name = unquote(v);
      else if (k === "stage") stage = v ? unquote(v) : null;
      else if (k === "enabled") enabled = parseBool(v, true);
      else if (k === "skills") {
        const flow = parseFlowList(v);
        if (flow !== null) {
          skills = flow.filter(Boolean);
        } else {
          skills = [];
          mode = "skills";
          modeIndent = indent;
        }
      } else if (k === "toolGrants") {
        const flow = parseFlowList(v);
        if (flow !== null) {
          toolGrants = flow.filter(Boolean);
        } else {
          toolGrants = [];
          mode = "toolGrants";
          modeIndent = indent;
        }
      } else if (k === "handoffTo") {
        const flow = parseFlowList(v);
        if (flow !== null) {
          handoffTo = flow.filter(Boolean);
        } else {
          handoffTo = [];
          mode = "handoffTo";
          modeIndent = indent;
        }
      } else if (k === "guardrails") {
        mode = "guardrails";
        modeIndent = indent;
      }
      continue;
    }

    if (mode === "toolGrants" && indent > modeIndent && trimmed.startsWith("-")) {
      const item = unquote(trimmed.slice(1));
      if (item) toolGrants.push(item);
      continue;
    }
    if (mode === "handoffTo" && indent > modeIndent && trimmed.startsWith("-")) {
      const item = unquote(trimmed.slice(1));
      if (item) handoffTo.push(item);
      continue;
    }
    if (mode === "skills" && indent > modeIndent) {
      if (trimmed.startsWith("-")) {
        listItemIndent = indent;
        const rest = trimmed.slice(1).trim();
        if (rest.startsWith("{") && rest.endsWith("}")) {
          const obj = parseFlowMap(rest);
          if (obj.name) skills.push(String(obj.name));
        } else if (rest.includes(":")) {
          const kv = parseKeyVal(rest);
          if (kv && kv[0] === "name" && kv[1]) skills.push(unquote(kv[1]));
        } else if (rest) {
          skills.push(unquote(rest));
        }
      } else if (listItemIndent >= 0 && indent > listItemIndent) {
        const kv = parseKeyVal(trimmed);
        if (kv && kv[0] === "name" && kv[1]) skills.push(unquote(kv[1]));
      }
      continue;
    }
    if (mode === "guardrails" && indent > modeIndent) {
      if (inWriteTools) {
        if (indent > writeToolsIndent && trimmed.startsWith("-")) {
          const item = unquote(trimmed.slice(1));
          if (item) writeTools.push(item);
          continue;
        }
        if (indent <= writeToolsIndent && !trimmed.startsWith("-")) {
          inWriteTools = false;
        } else {
          continue;
        }
      }
      const kv = parseKeyVal(trimmed);
      if (!kv) continue;
      if (kv[0] === "humanDecides") {
        humanDecides = parseBool(kv[1], true);
      } else if (kv[0] === "writeTools") {
        const flow = parseFlowList(kv[1]);
        if (flow !== null) {
          writeTools = flow.filter(Boolean);
        } else {
          writeTools = [];
          inWriteTools = true;
          writeToolsIndent = indent;
        }
      }
    }
  }
  if (!name) throw new Error("agent.yaml missing name");
  return { name, stage, enabled, skills, toolGrants, handoffTo, humanDecides, writeTools };
}

export function parsePricingPolicyYaml(text) {
  const out = {
    discountBands: { maxWithinLimitExcessPct: 0, managerSignoffBandPct: 5 },
    customerTierLimits: {},
    defaultDiscountLimitPct: 10,
    outcomes: {
      withinLimit: "release",
      withinSignoffBand: "escalate",
      aboveSignoffBand: "keep_hold",
      missingData: "escalate",
    },
  };
  let section = null;
  for (const rawLine of text.split(/\r?\n/)) {
    const cleaned = stripComment(rawLine).replace(/\s+$/, "");
    if (!cleaned.trim()) continue;
    const indent = lineIndent(cleaned);
    const trimmed = cleaned.trim();
    if (indent === 2 && trimmed.endsWith(":")) {
      section = trimmed.slice(0, -1);
      continue;
    }
    if (indent === 2 && trimmed.startsWith("defaultDiscountLimitPct:")) {
      const kv = parseKeyVal(trimmed);
      if (kv) out.defaultDiscountLimitPct = parseScalar(kv[1]);
      section = null;
      continue;
    }
    if (indent === 4 && section && trimmed.includes(":")) {
      const kv = parseKeyVal(trimmed);
      if (kv && out[section]) {
        out[section][kv[0]] = parseScalar(kv[1]);
      }
    }
  }
  return out;
}

export function loadRegistry(registryDir) {
  const stages = parseStagesYaml(readFileSync(path.join(registryDir, "stages.yaml"), "utf8"));
  const skills = new Map();
  const skillsDir = path.join(registryDir, "skills");
  if (existsSync(skillsDir)) {
    for (const entry of readdirSync(skillsDir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
      if (!entry.isDirectory()) continue;
      const p = path.join(skillsDir, entry.name, "skill.yaml");
      if (!existsSync(p)) continue;
      const sk = parseSkillYaml(readFileSync(p, "utf8"));
      skills.set(sk.name, sk);
    }
  }
  const agents = new Map();
  const agentsDir = path.join(registryDir, "agents");
  if (existsSync(agentsDir)) {
    for (const entry of readdirSync(agentsDir, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
      if (!entry.isDirectory()) continue;
      const p = path.join(agentsDir, entry.name, "agent.yaml");
      if (!existsSync(p)) continue;
      const ag = parseAgentYaml(readFileSync(p, "utf8"));
      agents.set(ag.name, ag);
    }
  }
  const pricingPath = path.join(registryDir, "policies", "pricing-rules.yaml");
  const pricingPolicy = existsSync(pricingPath)
    ? parsePricingPolicyYaml(readFileSync(pricingPath, "utf8"))
    : parsePricingPolicyYaml("");
  return { stages, skills, agents, pricingPolicy };
}

export function buildPlan(
  registry,
  { orchestratorName = "o2c-orchestrator", requestedStages = ["credit", "pricing", "inventory"] } = {},
) {
  const orchestrator = registry.agents.get(orchestratorName);
  if (!orchestrator) {
    throw new Error(`orchestrator agent '${orchestratorName}' not found in registry`);
  }
  if (orchestrator.toolGrants.length > 0) {
    throw new Error(`orchestrator '${orchestratorName}' must not hold toolGrants`);
  }

  const steps = [];
  const notChecked = [];

  if (!orchestrator.enabled) {
    for (const stageName of requestedStages) {
      notChecked.push({
        stage: stageName,
        status: "not_checked",
        stageEnabled: registry.stages.get(stageName)?.enabled === true,
        agent: null,
        skill: null,
        reason: `orchestrator agent ${orchestratorName} is disabled`,
      });
    }
    return { orchestrator: orchestratorName, requestedStages: [...requestedStages], steps, notChecked };
  }

  for (const stageName of requestedStages) {
    const stage = registry.stages.get(stageName);
    if (!stage) {
      notChecked.push({
        stage: stageName,
        status: "not_checked",
        stageEnabled: false,
        agent: null,
        skill: null,
        reason: "stage not declared in stages.yaml",
      });
      continue;
    }

    if (!stage.enabled) {
      notChecked.push({
        stage: stageName,
        status: "not_checked",
        stageEnabled: false,
        agent: null,
        skill: stage.skill || null,
        reason: stage.skill
          ? "stage disabled in stages.yaml"
          : "stage disabled in stages.yaml (no skill or agent configured)",
      });
      continue;
    }

    let skill = stage.skill ? registry.skills.get(stage.skill) || null : null;
    if (!skill) {
      for (const candidate of registry.skills.values()) {
        if (candidate.stage === stageName) {
          skill = candidate;
          break;
        }
      }
    }
    if (!skill) {
      notChecked.push({
        stage: stageName,
        status: "not_checked",
        stageEnabled: true,
        agent: null,
        skill: stage.skill || null,
        reason: "no skill registered for stage",
      });
      continue;
    }

    if (!skill.enabled) {
      notChecked.push({
        stage: stageName,
        status: "not_checked",
        stageEnabled: true,
        agent: null,
        skill: skill.name,
        reason: "skill disabled in skill.yaml",
      });
      continue;
    }

    const candidates = [];
    for (const targetName of orchestrator.handoffTo) {
      const candidate = registry.agents.get(targetName);
      if (candidate && candidate.skills.includes(skill.name)) {
        candidates.push(candidate);
      }
    }
    if (candidates.length === 0) {
      notChecked.push({
        stage: stageName,
        status: "not_checked",
        stageEnabled: true,
        agent: null,
        skill: skill.name,
        reason: "no allowed handoff agent owns skill",
      });
      continue;
    }

    const enabledCandidates = candidates.filter((ag) => {
      if (!ag.enabled) return false;
      if (ag.stage && registry.stages.has(ag.stage) && registry.stages.get(ag.stage).enabled === false) {
        return false;
      }
      return true;
    });
    if (enabledCandidates.length === 0) {
      notChecked.push({
        stage: stageName,
        status: "not_checked",
        stageEnabled: true,
        agent: candidates[0].name,
        skill: skill.name,
        reason: "agent disabled in agent.yaml",
      });
      continue;
    }

    const chosen = enabledCandidates[0];
    const allowedTools = chosen.toolGrants.filter((t) => skill.tools.includes(t));
    steps.push({
      stage: stageName,
      agent: chosen.name,
      skill: skill.name,
      allowedTools,
    });
  }

  return { orchestrator: orchestratorName, requestedStages: [...requestedStages], steps, notChecked };
}

export function evaluateCreditRule({ customer, order, invoices }) {
  const missing = [];
  if (!customer || typeof customer !== "object") missing.push("customer");
  else {
    if (typeof customer.creditLimit !== "number") missing.push("creditLimit");
    if (typeof customer.openExposure !== "number") missing.push("openExposure");
    if (typeof customer.riskTier !== "string" || !customer.riskTier) missing.push("riskTier");
  }
  if (!order || typeof order.total !== "number") missing.push("order.total");
  if (missing.length > 0) {
    return {
      recommendation: "escalate",
      rationale: `Missing required credit data (${missing.join(", ")}). Manual review required.`,
      evidence: [{ tool: "get_customer_credit", summary: `missing: ${missing.join(", ")}` }],
    };
  }

  const items = Array.isArray(invoices?.items) ? invoices.items : Array.isArray(invoices) ? invoices : [];
  const overdue = items.filter((inv) => inv.status === "overdue");
  const overdueAmount = overdue.reduce((sum, inv) => sum + (typeof inv.amount === "number" ? inv.amount : 0), 0);
  const projectedExposure = customer.openExposure + order.total;
  const riskTier = customer.riskTier.toUpperCase();

  if (riskTier === "D" || overdue.length > 0) {
    return {
      recommendation: "keep_hold",
      rationale: `Risk tier ${riskTier} with ${overdue.length} overdue invoice(s) totaling ${overdueAmount}.`,
      evidence: [
        { tool: "get_customer_credit", summary: `limit ${customer.creditLimit}, exposure ${customer.openExposure}, riskTier ${riskTier}` },
        { tool: "list_customer_invoices", summary: `${overdue.length} overdue (total ${overdueAmount})` },
      ],
    };
  }
  if (projectedExposure > customer.creditLimit) {
    return {
      recommendation: "escalate",
      rationale: `No overdue invoices, but projected exposure ${projectedExposure} exceeds limit ${customer.creditLimit}.`,
      evidence: [
        { tool: "get_customer_credit", summary: `limit ${customer.creditLimit}, exposure ${customer.openExposure}` },
        { tool: "get_order", summary: `total ${order.total}` },
      ],
    };
  }
  return {
    recommendation: "release",
    rationale: `No overdue invoices; projected exposure ${projectedExposure} is within limit ${customer.creditLimit} (risk tier ${riskTier}).`,
    evidence: [
      { tool: "get_customer_credit", summary: `limit ${customer.creditLimit}, exposure ${customer.openExposure}, riskTier ${riskTier}` },
      { tool: "get_order", summary: `total ${order.total}` },
    ],
  };
}

export function evaluatePricingRule({ order, policy }) {
  const bands = policy?.discountBands || { maxWithinLimitExcessPct: 0, managerSignoffBandPct: 5 };
  const outcomes = policy?.outcomes || {
    withinLimit: "release",
    withinSignoffBand: "escalate",
    aboveSignoffBand: "keep_hold",
    missingData: "escalate",
  };
  if (!order || typeof order.discountPct !== "number" || typeof order.discountLimitPct !== "number") {
    return {
      recommendation: outcomes.missingData,
      rationale: "Order is missing discountPct or discountLimitPct. Manual pricing review required.",
      evidence: [{ tool: "get_order", summary: "missing discount or limit data" }],
    };
  }
  const excess = Math.round((order.discountPct - order.discountLimitPct) * 10000) / 10000;
  if (excess <= bands.maxWithinLimitExcessPct) {
    return {
      recommendation: outcomes.withinLimit,
      rationale: `Discount ${order.discountPct}% is within approved limit ${order.discountLimitPct}%.`,
      evidence: [{ tool: "get_order", summary: `discount ${order.discountPct}, limit ${order.discountLimitPct}` }],
    };
  }
  if (excess <= bands.managerSignoffBandPct) {
    return {
      recommendation: outcomes.withinSignoffBand,
      rationale: `Discount ${order.discountPct}% exceeds limit ${order.discountLimitPct}% by +${excess} pts (within ${bands.managerSignoffBandPct}% sign-off band).`,
      evidence: [{ tool: "get_order", summary: `discount ${order.discountPct}, limit ${order.discountLimitPct}` }],
    };
  }
  return {
    recommendation: outcomes.aboveSignoffBand,
    rationale: `Discount ${order.discountPct}% exceeds limit ${order.discountLimitPct}% by +${excess} pts (above ${bands.managerSignoffBandPct}% sign-off band).`,
    evidence: [{ tool: "get_order", summary: `discount ${order.discountPct}, limit ${order.discountLimitPct}` }],
  };
}

export function combineRecommendations(checkedStages, notChecked) {
  const uncheckedEnabled = notChecked.filter((n) => n.stageEnabled === true);
  let recommendation = "escalate";
  if (checkedStages.length > 0) {
    recommendation = "release";
    for (const s of checkedStages) {
      if ((REC_PRIORITY[s.recommendation] ?? 1) > (REC_PRIORITY[recommendation] ?? 0)) {
        recommendation = s.recommendation;
      }
    }
    if (uncheckedEnabled.length > 0 && recommendation === "release") {
      recommendation = "escalate";
    }
  }

  const parts = [];
  for (const s of checkedStages) {
    parts.push(`${s.stage}: ${s.recommendation} (via ${s.agent}/${s.skill})`);
  }
  for (const n of notChecked) {
    parts.push(`${n.stage}: not checked (${n.reason})`);
  }
  let summary;
  if (checkedStages.length === 0) {
    summary = `No stages could be checked; failing closed to escalate. ${parts.join("; ")}. Order clerk decides.`;
  } else if (uncheckedEnabled.length > 0) {
    summary = `Combined recommendation: ${recommendation} (enabled stage(s) not checked: ${uncheckedEnabled.map((n) => n.stage).join(", ")}). ${parts.join("; ")}. Order clerk decides.`;
  } else {
    summary = `Combined recommendation: ${recommendation}. ${parts.join("; ")}. Order clerk decides.`;
  }

  return {
    recommendation,
    humanDecisionRequired: true,
    autoApproved: false,
    decider: "order-clerk",
    checkedStages: checkedStages.map((s) => ({
      stage: s.stage,
      agent: s.agent,
      skill: s.skill,
      recommendation: s.recommendation,
      rationale: s.rationale,
      evidence: s.evidence,
      toolCalls: s.toolCalls,
      callerIdentityMode: s.callerIdentityMode,
      noteAdded: Boolean(s.noteAdded),
    })),
    notChecked: notChecked.map((n) => ({ ...n })),
    summary,
  };
}

export function resolveMcpCallerIdentity(step, { mcpDir, forceSkillFallback = false } = {}) {
  if (!forceSkillFallback && mcpDir) {
    const classPath = path.join(mcpDir, "data-classification.json");
    if (existsSync(classPath)) {
      const policy = JSON.parse(readFileSync(classPath, "utf8"));
      if (policy?.agents && Object.hasOwn(policy.agents, step.agent)) {
        return { agent: step.agent, skill: step.skill, mode: "agent" };
      }
    }
  }
  return { agent: step.skill, skill: null, mode: "skill-fallback" };
}

async function callMcpTool({ mcpUrl, tool, args, allowedTools, identity, role, correlationId, auditTrail, step }) {
  if (!allowedTools.includes(tool)) {
    throw new Error(`DENIED_UNGRANTED_TOOL: ${step.agent}/${step.skill} cannot call ${tool}`);
  }
  const started = Date.now();
  const headers = {
    "content-type": "application/json",
    "x-user-role": role,
    "x-agent-name": identity.agent,
    "x-correlation-id": correlationId,
  };
  if (identity.skill) headers["x-skill-name"] = identity.skill;

  const res = await fetch(`${mcpUrl}/mcp`, {
    method: "POST",
    headers,
    body: JSON.stringify({
      jsonrpc: "2.0",
      id: auditTrail.length + 1,
      method: "tools/call",
      params: { name: tool, arguments: args },
    }),
  });
  const body = await res.json();
  const durationMs = Date.now() - started;
  const failed = !res.ok || Boolean(body.error) || Boolean(body.result?.isError);
  auditTrail.push({
    correlationId,
    at: new Date().toISOString(),
    event: "mcp.tool_call",
    actor: step.agent,
    skill: step.skill,
    stage: step.stage,
    mcpAgentHeader: identity.agent,
    mcpSkillHeader: identity.skill,
    tool,
    status: failed ? "error" : "ok",
    durationMs,
  });
  if (failed) {
    throw new Error(`MCP ${tool} failed: ${body.error?.message || body.result?.content?.[0]?.text || res.status}`);
  }
  return body.result.structuredContent;
}

export async function orchestrateOrder({
  registryDir,
  orderId,
  holdIdsByStage = {},
  mcpUrl,
  mcpDir,
  forceSkillFallback = false,
  role = "approver",
  correlationId = `o2c-${orderId}-${randomUUID().slice(0, 8)}`,
  requestedStages = ["credit", "pricing", "inventory"],
  orchestratorName = "o2c-orchestrator",
}) {
  const registry = loadRegistry(registryDir);
  const plan = buildPlan(registry, { orchestratorName, requestedStages });
  const auditTrail = [
    {
      correlationId,
      at: new Date().toISOString(),
      event: "orchestrator.plan_created",
      actor: orchestratorName,
      orderId,
      plannedStages: plan.steps.map((s) => `${s.stage}:${s.agent}/${s.skill}`),
      notCheckedStages: plan.notChecked.map((n) => n.stage),
    },
  ];

  for (const skipped of plan.notChecked) {
    auditTrail.push({
      correlationId,
      at: new Date().toISOString(),
      event: "stage.not_checked",
      actor: orchestratorName,
      stage: skipped.stage,
      agent: skipped.agent,
      skill: skipped.skill,
      reason: skipped.reason,
    });
  }

  const checkedStages = [];
  for (const step of plan.steps) {
    const identity = resolveMcpCallerIdentity(step, { mcpDir, forceSkillFallback });
    auditTrail.push({
      correlationId,
      at: new Date().toISOString(),
      event: "handoff.started",
      from: orchestratorName,
      to: step.agent,
      stage: step.stage,
      skill: step.skill,
      callerIdentityMode: identity.mode,
    });

    const call = (tool, args) =>
      callMcpTool({ mcpUrl, tool, args, allowedTools: step.allowedTools, identity, role, correlationId, auditTrail, step });

    let toolCalls = 0;
    let noteAdded = false;
    let decision;
    const holdId = holdIdsByStage[step.stage] || null;

    if (step.stage === "credit") {
      const order = await call("get_order", { orderId });
      toolCalls++;
      const customer = await call("get_customer_credit", { customerId: order.customerId });
      toolCalls++;
      let invoices = { items: [] };
      if ((customer.overdueCount || 0) > 0 && step.allowedTools.includes("list_customer_invoices")) {
        invoices = await call("list_customer_invoices", { customerId: order.customerId });
        toolCalls++;
      }
      decision = evaluateCreditRule({ customer, order, invoices });
    } else if (step.stage === "pricing") {
      const order = await call("get_order", { orderId });
      toolCalls++;
      decision = evaluatePricingRule({ order, policy: registry.pricingPolicy });
      if (holdId && step.allowedTools.includes("add_hold_note")) {
        const noteText = `[${orchestratorName} corr=${correlationId}] pricing=${decision.recommendation}: ${decision.rationale}`;
        await call("add_hold_note", { holdId, text: noteText.slice(0, 2000) });
        toolCalls++;
        noteAdded = true;
      }
    } else {
      decision = {
        recommendation: "escalate",
        rationale: `No rule-based stand-in registered for stage '${step.stage}'. Manual review required.`,
        evidence: [],
      };
    }

    auditTrail.push({
      correlationId,
      at: new Date().toISOString(),
      event: "handoff.completed",
      actor: step.agent,
      stage: step.stage,
      skill: step.skill,
      recommendation: decision.recommendation,
      toolCalls,
      noteAdded,
    });

    checkedStages.push({
      stage: step.stage,
      agent: step.agent,
      skill: step.skill,
      recommendation: decision.recommendation,
      rationale: decision.rationale,
      evidence: decision.evidence,
      toolCalls,
      callerIdentityMode: identity.mode,
      noteAdded,
    });
  }

  const combined = combineRecommendations(checkedStages, plan.notChecked);
  auditTrail.push({
    correlationId,
    at: new Date().toISOString(),
    event: "orchestrator.recommendation_ready",
    actor: orchestratorName,
    orderId,
    recommendation: combined.recommendation,
    humanDecisionRequired: combined.humanDecisionRequired,
    autoApproved: combined.autoApproved,
    checkedCount: checkedStages.length,
    notCheckedCount: plan.notChecked.length,
  });

  return {
    correlationId,
    orderId,
    orchestrator: orchestratorName,
    plan,
    ...combined,
    auditTrail,
  };
}
