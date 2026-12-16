// Contract test for the ReqogniLoom dashboard plugin (dashboard/dist/index.js).
//
// 1. endpoint contract: every API path the tab calls exists in
//    dashboard/plugin_api.py with the same HTTP method. The two backend
//    routes the tab deliberately does not use are documented below.
// 2. version contract: PLUGIN_VERSION in the tab matches manifest.json.
// 3. tool/type contract: every MCP tool name the tab references exists in
//    docs/agent-templates/tool-manifest.json. UI-only lists (VIEWS, interview
//    artifact-type list) are snapshotted on their own.
// 4. characterization: current seeding/refresh behaviour of the five
//    seeding/panel paths (ToolConsole, CreateFlow, LinkFlow, MemoryPanel,
//    BaselinePanel) is executed in a VM/React-style harness. This is
//    characterization only; no production behaviour is changed.
//
// Run: node tests/plugin_ui_contract.mjs (no npm packages required).

import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const pluginRoot = path.resolve(here, "..");
const sourcePath = path.join(pluginRoot, "dashboard", "dist", "index.js");
const apiPath = path.join(pluginRoot, "dashboard", "plugin_api.py");
const manifestPath = path.join(pluginRoot, "dashboard", "manifest.json");
const toolManifestPath = path.resolve(here, "..", "..", "..", "docs", "agent-templates", "tool-manifest.json");

const failures = [];
function check(condition, message) {
  if (!condition) failures.push(message);
}

const source = fs.readFileSync(sourcePath, "utf8");
const apiSource = fs.readFileSync(apiPath, "utf8");
const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
const toolManifest = JSON.parse(fs.readFileSync(toolManifestPath, "utf8"));
const manifestToolNames = new Set((toolManifest.tools || []).map((tool) => tool.name));

function stripJsComments(input) {
  let out = "";
  let i = 0;
  let quote = null;
  while (i < input.length) {
    const ch = input[i];
    if (quote) {
      out += ch;
      if (ch === "\\") {
        if (i + 1 < input.length) {
          out += input[i + 1];
          i += 1;
        }
        i += 1;
        continue;
      }
      if (ch === quote) quote = null;
      i += 1;
      continue;
    }
    if (ch === '"' || ch === "'" || ch === "`") {
      quote = ch;
      out += ch;
      i += 1;
      continue;
    }
    if (ch === "/" && input[i + 1] === "/") {
      while (i < input.length && input[i] !== "\n") i += 1;
      continue;
    }
    if (ch === "/" && input[i + 1] === "*") {
      i += 2;
      while (i < input.length && !(input[i] === "*" && input[i + 1] === "/")) i += 1;
      i += 2;
      continue;
    }
    out += ch;
    i += 1;
  }
  return out;
}

function readBalanced(input, openIndex) {
  const open = input[openIndex];
  const close = open === "{" ? "}" : open === "[" ? "]" : open === "(" ? ")" : null;
  if (!close) throw new Error("not an opening delimiter: " + open);
  let depth = 0;
  let quote = null;
  for (let i = openIndex; i < input.length; i += 1) {
    const ch = input[i];
    if (quote) {
      if (ch === "\\") {
        i += 1;
        continue;
      }
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'" || ch === "`") {
      quote = ch;
      continue;
    }
    if (ch === open) depth += 1;
    else if (ch === close) {
      depth -= 1;
      if (depth === 0) {
        return { content: input.slice(openIndex + 1, i), start: openIndex + 1, end: i };
      }
    }
  }
  throw new Error("unbalanced delimiter at " + openIndex);
}

function readCallArgs(input, openIndex) {
  if (input[openIndex] !== "(") throw new Error("readCallArgs expects open paren");
  let depth = 0;
  let quote = null;
  let current = "";
  const args = [];
  for (let i = openIndex; i < input.length; i += 1) {
    const ch = input[i];
    if (quote) {
      current += ch;
      if (ch === "\\") {
        if (i + 1 < input.length) {
          current += input[i + 1];
          i += 1;
        }
        continue;
      }
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'" || ch === "`") {
      quote = ch;
      current += ch;
      continue;
    }
    if (ch === "(" || ch === "[" || ch === "{") {
      depth += 1;
      if (depth > 1) current += ch;
      continue;
    }
    if (ch === ")" || ch === "]" || ch === "}") {
      depth -= 1;
      if (depth === 0) {
        args.push(current.trim());
        return args;
      }
      current += ch;
      continue;
    }
    if (ch === "," && depth === 1) {
      args.push(current.trim());
      current = "";
      continue;
    }
    current += ch;
  }
  throw new Error("unterminated call arguments");
}

function splitTopLevelPlus(expr) {
  const parts = [];
  let current = "";
  let depth = 0;
  let quote = null;
  for (let i = 0; i < expr.length; i += 1) {
    const ch = expr[i];
    if (quote) {
      current += ch;
      if (ch === "\\") {
        if (i + 1 < expr.length) {
          current += expr[i + 1];
          i += 1;
        }
        continue;
      }
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'" || ch === "`") {
      quote = ch;
      current += ch;
      continue;
    }
    if (ch === "(" || ch === "[" || ch === "{") depth += 1;
    else if (ch === ")" || ch === "]" || ch === "}") depth -= 1;
    if (ch === "+" && depth === 0) {
      parts.push(current.trim());
      current = "";
      continue;
    }
    current += ch;
  }
  if (current.trim()) parts.push(current.trim());
  return parts;
}

function parseStringLiteral(token) {
  const trimmed = token.trim();
  if (trimmed.length < 2) return null;
  const quote = trimmed[0];
  if ((quote !== '"' && quote !== "'") || trimmed[trimmed.length - 1] !== quote) return null;
  if (quote === '"') {
    try {
      return JSON.parse(trimmed);
    } catch (err) {
      return trimmed.slice(1, -1);
    }
  }
  return trimmed.slice(1, -1).replace(/\\'/g, "'").replace(/\\\\/g, "\\");
}

function findDeclaration(code, name, open) {
  const re = new RegExp("\\b(?:var|let|const)\\s+" + name + "\\s*=\\s*");
  const match = re.exec(code);
  if (!match) return null;
  const openIndex = code.indexOf(open, match.index + match[0].length);
  if (openIndex === -1) return null;
  return readBalanced(code, openIndex);
}

// --------------------------------------------------------------------------
// 1. endpoint contract
// --------------------------------------------------------------------------

const code = stripJsComments(source);

function normalizeRoutePath(routePath) {
  const noQuery = routePath.split("?")[0];
  const replaced = noQuery.replace(/\{[^}]+\}/g, "{}");
  if (replaced.length > 1 && replaced.endsWith("/")) return replaced.slice(0, -1);
  return replaced || "/";
}

const backendRoutes = new Map();
for (const match of apiSource.matchAll(/@router\.(get|post|patch|delete)\(\s*["']([^"']+)["']/g)) {
  const method = match[1].toUpperCase();
  const route = normalizeRoutePath(match[2]);
  backendRoutes.set(method + " " + route, { method, route, raw: match[2] });
}

const queryVars = new Set();
for (const match of code.matchAll(/\b(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=\s*queryString\s*\(/g)) {
  queryVars.add(match[1]);
}

function jsPathTemplate(expr) {
  const parts = splitTopLevelPlus(expr);
  let route = "";
  for (const rawPart of parts) {
    const part = rawPart.trim();
    const literal = parseStringLiteral(part);
    if (literal !== null) {
      const queryIndex = literal.indexOf("?");
      if (queryIndex !== -1) {
        route += literal.slice(0, queryIndex);
        break;
      }
      route += literal;
      continue;
    }
    if (/^queryString\s*\(/.test(part) || queryVars.has(part)) break;
    if (part.startsWith("`") && part.endsWith("`")) {
      route += part.slice(1, -1).replace(/\$\{[^}]*\}/g, "{}");
      continue;
    }
    route += "{}";
  }
  if (!route.startsWith("/")) {
    throw new Error("API path expression does not start with slash: " + expr);
  }
  return normalizeRoutePath(route);
}

const usedRoutes = new Map();
const helperMethods = { apiGet: "GET", apiPost: "POST", apiPatch: "PATCH", apiDelete: "DELETE" };
const callRegex = /\b(apiGet|apiPost|apiPatch|apiDelete|request)\s*\(/g;
for (const match of code.matchAll(callRegex)) {
  const helper = match[1];
  const openIndex = code.indexOf("(", match.index + match[0].length - 1);
  const args = readCallArgs(code, openIndex);
  let method = null;
  let pathExpr = null;
  if (helper === "request") {
    const maybeMethod = parseStringLiteral(args[0] || "");
    if (!maybeMethod || !/^(GET|POST|PATCH|DELETE)$/.test(maybeMethod)) continue;
    method = maybeMethod;
    pathExpr = args[1];
  } else {
    method = helperMethods[helper];
    pathExpr = args[0];
  }
  if (!pathExpr) continue;
  const trimmed = pathExpr.trim();
  if (!/^["'`]/.test(trimmed)) {
    const isDefinition = helper !== "request" && code.slice(Math.max(0, match.index - 9), match.index) === "function ";
    if (!isDefinition && trimmed !== "path") {
      failures.push("cannot statically resolve API path in " + helper + "(" + trimmed + ")");
    }
    continue;
  }
  const route = jsPathTemplate(trimmed);
  usedRoutes.set(method + " " + route, { method, route, expr: trimmed });
}

check(backendRoutes.size > 0, "no @router routes were parsed from plugin_api.py");
check(usedRoutes.size > 0, "no API paths were extracted from index.js");

// Backend routes intentionally not called by the tab today. If the backend
// drops one of these, this list must be updated consciously.
//   GET /tool/{tool_name:path}: single-tool lookup; the tab renders every form
//       from the /tools catalogue payload instead.
//   GET /write-gate: the tab reads write_gate from /servers and toggles it via
//       POST /write-gate.
const ALLOWED_UNUSED_BACKEND_ROUTES = new Map([
  ["GET /tool/{}", "GET /tool/{tool_name:path} - single-tool lookup; tab uses /tools"],
  ["GET /write-gate", "GET /write-gate - tab reads write_gate from /servers and toggles via POST"],
]);

for (const [key, entry] of usedRoutes) {
  if (!backendRoutes.has(key)) {
    failures.push("JS calls API route with no backend handler: " + entry.method + " " + entry.route + " (" + entry.expr + ")");
  }
}

const unusedBackendRoutes = new Set([...backendRoutes.keys()].filter((key) => !usedRoutes.has(key)));
for (const key of unusedBackendRoutes) {
  if (!ALLOWED_UNUSED_BACKEND_ROUTES.has(key)) {
    const entry = backendRoutes.get(key);
    failures.push("plugin_api.py exposes unused route not in ALLOWED_UNUSED_BACKEND_ROUTES: " + entry.method + " " + entry.raw);
  }
}
for (const key of ALLOWED_UNUSED_BACKEND_ROUTES.keys()) {
  if (!backendRoutes.has(key)) {
    failures.push("documented unused backend route disappeared from plugin_api.py: " + key);
  }
}

// --------------------------------------------------------------------------
// 2. version contract
// --------------------------------------------------------------------------

const versionMatch = /\b(?:var|let|const)\s+PLUGIN_VERSION\s*=\s*["']([^"']+)["']/.exec(code);
check(Boolean(versionMatch), "PLUGIN_VERSION declaration not found in index.js");
if (versionMatch) {
  check(
    versionMatch[1] === manifest.version,
    "PLUGIN_VERSION (" + versionMatch[1] + ") does not match manifest.json version (" + manifest.version + ")"
  );
}

// --------------------------------------------------------------------------
// 3. tool / type contract
// --------------------------------------------------------------------------

const toolObjectBlock = findDeclaration(code, "TOOL", "{");
const toolMap = new Map();
if (!toolObjectBlock) {
  failures.push("TOOL object not found in index.js");
} else {
  for (const match of toolObjectBlock.content.matchAll(
    /([A-Za-z_$][\w$]*)\s*:\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')/g
  )) {
    toolMap.set(match[1], parseStringLiteral(match[2]));
  }
  check(toolMap.size > 0, "TOOL object has no parseable entries");
  for (const [key, toolName] of toolMap) {
    check(manifestToolNames.has(toolName), "TOOL." + key + " references unknown MCP tool " + toolName);
  }
}

for (const match of code.matchAll(/\bTOOL\.([A-Za-z_$][\w$]*)/g)) {
  check(toolMap.has(match[1]), "index.js reads TOOL." + match[1] + " which is not defined in TOOL");
}

function arrayObjectItems(content) {
  const items = [];
  let i = 0;
  while (i < content.length) {
    const open = content.indexOf("{", i);
    if (open === -1) break;
    const block = readBalanced(content, open);
    items.push(block.content);
    i = block.end + 1;
  }
  return items;
}

const createFlowsBlock = findDeclaration(code, "CREATE_FLOWS", "[");
let createFlowCount = 0;
if (!createFlowsBlock) {
  failures.push("CREATE_FLOWS array not found in index.js");
} else {
  const items = arrayObjectItems(createFlowsBlock.content);
  createFlowCount = items.length;
  check(items.length > 0, "CREATE_FLOWS has no entries");
  for (const item of items) {
    const labelMatch = /label\s*:\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')/.exec(item);
    const toolMatch = /tool\s*:\s*(?:TOOL\.([A-Za-z_$][\w$]*)|("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'))/.exec(item);
    check(Boolean(labelMatch), "CREATE_FLOWS entry missing string label");
    check(Boolean(toolMatch), "CREATE_FLOWS entry missing tool reference");
    if (!toolMatch) continue;
    let toolName = null;
    if (toolMatch[1]) {
      check(toolMap.has(toolMatch[1]), "CREATE_FLOWS references unknown TOOL key " + toolMatch[1]);
      toolName = toolMap.get(toolMatch[1]) || null;
    } else {
      toolName = parseStringLiteral(toolMatch[2]);
    }
    if (toolName) {
      check(manifestToolNames.has(toolName), "CREATE_FLOWS references unknown MCP tool " + toolName);
    }
  }
}

const viewsBlock = findDeclaration(code, "VIEWS", "[");
const parsedViews = [];
if (!viewsBlock) {
  failures.push("VIEWS array not found in index.js");
} else {
  for (const item of arrayObjectItems(viewsBlock.content)) {
    const idMatch = /id\s*:\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')/.exec(item);
    const labelMatch = /label\s*:\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')/.exec(item);
    check(Boolean(idMatch && labelMatch), "VIEWS entry missing id or label");
    if (idMatch && labelMatch) {
      parsedViews.push({ id: parseStringLiteral(idMatch[1]), label: parseStringLiteral(labelMatch[1]) });
    }
  }
  // VIEWS are UI view descriptors, not MCP tool names: snapshot only, never
  // checked against the tool manifest.
  const expectedViews = [
    { id: "overview", label: "Overview" },
    { id: "write", label: "Write" },
    { id: "tools", label: "Tools" },
    { id: "servers", label: "Servers" },
    { id: "admin", label: "Admin" },
  ];
  check(JSON.stringify(parsedViews) === JSON.stringify(expectedViews), "VIEWS snapshot changed: " + JSON.stringify(parsedViews));
}

const artifactReadBlock = findDeclaration(code, "ARTIFACT_READ_TOOLS", "{");
const artifactReadTools = [];
if (!artifactReadBlock) {
  failures.push("ARTIFACT_READ_TOOLS object not found in index.js");
} else {
  for (const match of artifactReadBlock.content.matchAll(
    /([A-Za-z_$][\w$]*)\s*:\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')/g
  )) {
    const artifactType = match[1];
    const toolName = parseStringLiteral(match[2]);
    artifactReadTools.push({ artifactType, toolName });
    check(manifestToolNames.has(toolName), "ARTIFACT_READ_TOOLS." + artifactType + " references unknown MCP tool " + toolName);
  }
  check(artifactReadTools.length > 0, "ARTIFACT_READ_TOOLS has no entries");
}

const interviewMarker = code.indexOf("Start a new interview");
const interviewMapIndex = code.indexOf(".map(function (type)", interviewMarker);
let interviewTypes = [];
if (interviewMarker === -1 || interviewMapIndex === -1) {
  failures.push("could not locate the interview type list in index.js");
} else {
  const openBracket = code.lastIndexOf("[", interviewMapIndex);
  const block = readBalanced(code, openBracket);
  interviewTypes = [...block.content.matchAll(/"([^"]+)"/g)].map((m) => m[1]);
  const expectedInterviewTypes = [
    "Requirement", "ArchitectureElement", "StakeholderNeed", "Risk",
    "TestCase", "Adr", "Issue", "Goal", "ChangeRequest", "TestPlan",
    "Icd", "Document", "MainGoal", "WorkItem",
  ];
  // Artifact type names, not MCP tool names: snapshot only, no manifest check.
  check(
    JSON.stringify(interviewTypes) === JSON.stringify(expectedInterviewTypes),
    "interview type list snapshot changed: " + JSON.stringify(interviewTypes)
  );
  interviewTypes.forEach((name) => {
    check(!name.includes("."), "interview type list contains dotted value: " + name);
  });
}

const directToolNames = new Set();
for (const match of code.matchAll(/"(?:[a-z_]+\.)+[a-z_]+"/g)) {
  const name = match[0].slice(1, -1);
  if (name.startsWith("reqlo") || name.startsWith("api")) continue;
  directToolNames.add(name);
}
for (const name of directToolNames) {
  check(manifestToolNames.has(name), "index.js references MCP tool not in tool-manifest.json: " + name);
}

// --------------------------------------------------------------------------
// 4. dynamic characterization of the five seeding / panel paths
// --------------------------------------------------------------------------

const hookState = new Map();
let hookCursor = 0;
let pendingEffects = [];
let rerenderRequested = false;
let pathStack = [""];
let ordinalCounters = new Map();
let currentRenderKeys = new Set();
let cleanups = [];

function hookKey() {
  const key = pathStack[pathStack.length - 1] + "#" + hookCursor;
  hookCursor += 1;
  currentRenderKeys.add(key);
  return key;
}

function useState(initial) {
  const key = hookKey();
  if (!hookState.has(key)) {
    hookState.set(key, typeof initial === "function" ? initial() : initial);
  }
  const setter = (value) => {
    if (!hookState.has(key)) return;
    const previous = hookState.get(key);
    const next = typeof value === "function" ? value(previous) : value;
    if (next !== previous) {
      hookState.set(key, next);
      rerenderRequested = true;
    }
  };
  return [hookState.get(key), setter];
}

function depsChanged(deps, previous) {
  if (previous === undefined) return true;
  if (!Array.isArray(deps)) return true;
  if (!Array.isArray(previous.deps)) return true;
  if (deps.length !== previous.deps.length) return true;
  return deps.some((value, position) => value !== previous.deps[position]);
}

const hooks = {
  useState,
  useRef: (initial) => {
    const key = hookKey();
    if (!hookState.has(key)) hookState.set(key, { current: initial });
    return hookState.get(key);
  },
  useEffect: (fn, deps) => {
    const key = hookKey();
    const depsKey = key + ":deps";
    currentRenderKeys.add(depsKey);
    const previous = hookState.get(depsKey);
    const changed =
      previous === undefined ||
      !Array.isArray(deps) ||
      deps.length !== previous.length ||
      deps.some((value, position) => value !== previous[position]);
    hookState.set(depsKey, Array.isArray(deps) ? deps.slice() : []);
    if (changed) pendingEffects.push(fn);
  },
  useMemo: (fn, deps) => {
    const key = hookKey();
    const memoKey = key + ":memo";
    const previous = hookState.get(memoKey);
    if (!previous || depsChanged(deps, previous)) {
      const wrote = fn();
      hookState.set(memoKey, { value: wrote, deps: Array.isArray(deps) ? deps.slice() : undefined });
      return wrote;
    }
    return previous.value;
  },
  useCallback: (fn, deps) => {
    const key = hookKey();
    const cbKey = key + ":cb";
    const previous = hookState.get(cbKey);
    if (!previous || depsChanged(deps, previous)) {
      hookState.set(cbKey, { fn, deps: Array.isArray(deps) ? deps.slice() : undefined });
      return fn;
    }
    return previous.fn;
  },
};

function createElement(type, props, ...children) {
  const merged = Object.assign({}, props || {});
  if (children.length) merged.children = children.length === 1 ? children[0] : children;
  if (typeof type !== "function") return { type, props: merged };
  const parent = pathStack[pathStack.length - 1];
  const ordinal = ordinalCounters.get(parent) || 0;
  ordinalCounters.set(parent, ordinal + 1);
  const instancePath = parent + "/" + (type.name || "anon") + ordinal;
  const outerCursor = hookCursor;
  pathStack.push(instancePath);
  hookCursor = 0;
  try {
    return type(merged);
  } finally {
    pathStack.pop();
    hookCursor = outerCursor;
  }
}

const components = {
  Card: (props) => ({ type: "section", props: props || {} }),
  CardContent: (props) => ({ type: "div", props: props || {} }),
  ConfirmDialog: () => null,
};

function registryPayload() {
  return {
    registry_version: 1,
    active: "qs",
    write_gate: true,
    path: "/tmp/servers.json",
    servers: [
      {
        id: "qs",
        name: "QS",
        base_url: "http://qs.test:8001",
        active: true,
        has_api_key: true,
        api_key_source: "file",
        has_user_api_key: true,
        user_api_key_source: "file",
        last_workspace_id: "ws-1",
      },
    ],
  };
}

function toolEntry(name, group, toolClass, description, inputSchema, destructive) {
  return {
    name,
    group,
    class: toolClass,
    risk: destructive ? "destructive" : toolClass === "mutate" ? "normal" : "none",
    requires_human: false,
    destructive: Boolean(destructive),
    description,
    input_schema: inputSchema,
  };
}

function makeCatalogue(variant) {
  const refresh = variant === "refresh";
  const reqLevel = refresh ? 9 : 1;
  const linkSource = refresh ? "refresh-source" : "default-source";
  const baselineName = refresh ? "refresh-baseline" : "baseline-default";
  const tools = [
    toolEntry("requirement.create", "requirement", "mutate", "Create one requirement.", {
      type: "object",
      properties: { title: { type: "string" }, level: { type: "integer", default: reqLevel } },
      required: ["title"],
    }, true),
    toolEntry("test.create", "test", "mutate", "Create one test case.", {
      type: "object",
      properties: { title: { type: "string" }, test_type: { type: "string", default: "unit" } },
      required: ["title"],
    }, true),
    toolEntry("traceability.create_link", "traceability", "mutate", "Link two artifacts.", {
      type: "object",
      properties: { source_id: { type: "string", default: linkSource }, target_id: { type: "string" } },
      required: ["source_id", "target_id"],
    }),
    toolEntry("memory.write", "memory", "mutate", "Stage a memory fact.", {
      type: "object",
      properties: { content: { type: "string" }, scope: { type: "string" } },
    }),
    toolEntry("memory.overview", "memory", "read", "Memory counters.", {
      type: "object",
      properties: {},
    }),
    toolEntry("baseline.create", "baseline", "mutate", "Create a baseline.", {
      type: "object",
      properties: { name: { type: "string", default: baselineName }, description: { type: "string" } },
      required: ["name"],
    }),
    toolEntry("review.list_pending", "review", "read", "Pending proposals.", {
      type: "object",
      properties: { workspace_id: { type: "string" } },
    }),
    toolEntry("link_type.list", "link_type", "read", "List link types.", {
      type: "object",
      properties: { workspace_id: { type: "string" } },
    }),
  ];
  const groupNames = [...new Set(tools.map((item) => item.group))];
  return {
    server: "qs",
    cached: false,
    tool_count: tools.length,
    groups: groupNames.map((name) => ({ name, tool_count: 1 })),
    tools,
  };
}

const calls = [];
let fixtureVariant = "initial";
let deferTools = false;
let pendingToolRequests = [];

function okResponse(payload) {
  return Promise.resolve({
    ok: true,
    status: 200,
    text: () => Promise.resolve(JSON.stringify(payload)),
  });
}

function cannedPayload(pathname, body) {
  if (pathname === "/servers") return registryPayload();
  if (pathname === "/version") return { app_version: "1.9.0-beta.14", commit_short: "deadbeef" };
  if (pathname === "/workspaces") return { workspaces: [{ id: "ws-1", name: "First" }] };
  if (pathname === "/stats") return { workspace_id: "ws-1", requirements: 1, testcases: 2, open_interviews: 0 };
  if (pathname === "/interviews") return { workspace_id: "ws-1", interviews: [] };
  if (pathname === "/listen") {
    return {
      local_switch: false,
      scope: "global",
      state_dir: "/tmp/listen",
      workspace_id: "",
      server_switch: "UNKNOWN",
      queue: 0,
      captured: 0,
      failed: 0,
      last_success: null,
      last_error: null,
    };
  }
  if (pathname === "/write/preview") {
    const catalogue = makeCatalogue(fixtureVariant);
    const entry = catalogue.tools.find((item) => item.name === (body && body.tool));
    return {
      tool: body && body.tool,
      server: "qs",
      risk: entry ? entry.risk : "normal",
      class: entry ? entry.class : "read",
      destructive: Boolean(entry && entry.destructive),
      requires_human: false,
      human_key_available: true,
      blocked: false,
      write_gate: true,
      problems: [],
      summary: "",
      arguments: (body && body.arguments) || {},
      confirm_token: "token-" + calls.length,
    };
  }
  if (pathname === "/write") {
    const calledTool = body && body.tool;
    if (calledTool === "link_type.list") {
      return { ok: true, tool: calledTool, result: { link_types: [{ key: "derives-from" }, { key: "verifies" }] } };
    }
    if (calledTool === "memory.overview") {
      return { ok: true, tool: calledTool, result: { count: 1 } };
    }
    return { ok: true, tool: calledTool, result: { created: "req-1" } };
  }
  if (pathname === "/workspace-selected") return { server: "qs", workspace_id: body && body.workspace_id };
  if (pathname === "/active") return { registry: registryPayload() };
  if (pathname === "/write-gate") return { write_gate: true };
  return { ok: true };
}

function fetchStub(input, options) {
  const url = String(input);
  const method = (options && options.method) || "GET";
  let body = null;
  if (options && options.body) {
    try {
      body = JSON.parse(options.body);
    } catch (err) {
      body = options.body;
    }
  }
  const fullPath = url.replace(/^.*\/api\/plugins\/reqogniloom/, "");
  const pathname = fullPath.split("?")[0];
  calls.push({ url, path: fullPath, pathname, method, body });
  if (pathname === "/tools") {
    if (deferTools) {
      return new Promise((resolve) => {
        pendingToolRequests.push({ resolve });
      });
    }
    return okResponse(makeCatalogue(fixtureVariant));
  }
  return okResponse(cannedPayload(pathname, body));
}

const registered = {};
const sandbox = {
  window: {
    __HERMES_PLUGIN_SDK__: { React: { createElement }, hooks, components },
    __HERMES_PLUGINS__: { register: (name, component) => { registered[name] = component; } },
    fetch: fetchStub,
  },
  console,
  Promise,
  JSON,
  Object,
  Array,
  String,
  Number,
  Boolean,
  isNaN,
  encodeURIComponent,
  setTimeout,
};
sandbox.window.window = sandbox.window;
vm.createContext(sandbox);
vm.runInContext(source, sandbox, { filename: "index.js" });

const Page = registered["reqogniloom"];

function flatten(node, out = []) {
  if (node === null || node === undefined || node === false || node === true) return out;
  if (Array.isArray(node)) {
    node.forEach((child) => flatten(child, out));
    return out;
  }
  if (typeof node !== "object") return out;
  out.push(node);
  if (node.props && node.props.children !== undefined) flatten(node.props.children, out);
  return out;
}

function renderOnce() {
  rerenderRequested = false;
  pendingEffects = [];
  hookCursor = 0;
  pathStack = [""];
  ordinalCounters = new Map();
  currentRenderKeys = new Set();
  const tree = Page();
  const effects = pendingEffects.slice();
  pendingEffects = [];
  for (const key of [...hookState.keys()]) {
    if (!currentRenderKeys.has(key)) hookState.delete(key);
  }
  effects.forEach((effect) => {
    const cleanup = effect();
    if (typeof cleanup === "function") cleanups.push(cleanup);
  });
  return tree;
}

function render() {
  let tree = renderOnce();
  for (let round = 0; round < 30 && rerenderRequested; round += 1) {
    tree = renderOnce();
  }
  return flatten(tree);
}

function tick() {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

async function flush(rounds = 10) {
  let tree = render();
  for (let i = 0; i < rounds; i += 1) {
    await tick();
    tree = render();
  }
  return tree;
}

async function drive(handler) {
  handler();
  return flush();
}

async function freshMount() {
  hookState.clear();
  cleanups.forEach((cleanup) => cleanup());
  cleanups = [];
  calls.length = 0;
  pendingToolRequests = [];
  fixtureVariant = "initial";
  deferTools = false;
  render();
  return flush(12);
}

function findByTestId(tree, testId) {
  return tree.filter((node) => node.props && node.props["data-testid"] === testId);
}

function textOf(nodes) {
  const parts = [];
  const walk = (node) => {
    if (node === null || node === undefined || node === false || node === true) return;
    if (Array.isArray(node)) {
      node.forEach(walk);
      return;
    }
    if (typeof node !== "object") {
      parts.push(String(node));
      return;
    }
    if (node.props && node.props.children !== undefined) walk(node.props.children);
  };
  walk(nodes);
  return parts.join(" ");
}

function valueOf(tree, testId) {
  const nodes = findByTestId(tree, testId);
  if (!nodes.length) return undefined;
  return nodes[0].props.value;
}

async function typeInto(tree, testId, value) {
  const nodes = findByTestId(tree, testId);
  check(nodes.length >= 1, "expected control " + testId + " in rendered tree");
  if (!nodes.length) return tree;
  return drive(() => nodes[0].props.onChange({ target: { value } }));
}

async function clickToolbarRefresh(tree) {
  const buttons = findByTestId(tree, "reqlo-refresh-button");
  check(buttons.length === 1, "expected one refresh button, found " + buttons.length);
  if (!buttons.length) return tree;
  return drive(() => buttons[0].props.onClick());
}

function countToolWrites(toolName) {
  return calls.filter(
    (call) => call.method === "POST" && call.pathname === "/write" && call.body && call.body.tool === toolName
  ).length;
}

async function runSeedingCharacterization() {
  // Scenario A: first catalogue arrives after the Write panels rendered.
  hookState.clear();
  cleanups.forEach((cleanup) => cleanup());
  cleanups = [];
  calls.length = 0;
  pendingToolRequests = [];
  fixtureVariant = "initial";
  deferTools = true;
  render();
  let tree = await flush(12);
  check(pendingToolRequests.length === 1, "expected pending /tools request, saw " + pendingToolRequests.length);
  if (pendingToolRequests.length !== 1) return;

  const navWrite = findByTestId(tree, "reqlo-nav-write");
  check(navWrite.length === 1, "Write tab must be reachable before catalogue arrives");
  if (!navWrite.length) return;
  tree = await drive(navWrite[0].props.onClick);
  check(findByTestId(tree, "reqlo-field-create-title").length === 0, "create form fields must not render before catalogue");
  check(findByTestId(tree, "reqlo-link-flow").length === 1, "LinkFlow should render before catalogue");
  check(findByTestId(tree, "reqlo-memory-content").length === 0, "memory fields must not render before catalogue");
  check(findByTestId(tree, "reqlo-baseline-create").length === 1, "BaselinePanel should render before catalogue");

  deferTools = false;
  const released = pendingToolRequests.splice(0);
  released.forEach((pending) => pending.resolve(okResponse(makeCatalogue("initial"))));
  tree = await flush(14);

  check(valueOf(tree, "reqlo-field-create-level") === "1", "CreateFlow first-catalogue seed level=1, got " + JSON.stringify(valueOf(tree, "reqlo-field-create-level")));
  check(valueOf(tree, "reqlo-field-create-title") === "", "CreateFlow title should start empty");
  check(
    valueOf(tree, "reqlo-field-link-source_id") === "default-source",
    "LinkFlow first-catalogue seed source_id=default-source, got " + JSON.stringify(valueOf(tree, "reqlo-field-link-source_id"))
  );
  check(valueOf(tree, "reqlo-memory-content") === "", "MemoryPanel content should start empty");
  check(
    valueOf(tree, "reqlo-memory-scope") === "workspace",
    "MemoryPanel scope seed workspace, got " + JSON.stringify(valueOf(tree, "reqlo-memory-scope"))
  );
  check(
    valueOf(tree, "reqlo-field-baseline-name") === "baseline-default",
    "BaselinePanel first-catalogue seed name=baseline-default, got " + JSON.stringify(valueOf(tree, "reqlo-field-baseline-name"))
  );
  const initialText = textOf(tree);
  check(initialText.includes("Known link types: derives-from, verifies"), "LinkFlow should load link types on catalogue arrival");
  const linkReadsAfterArrival = countToolWrites("link_type.list");

  // Scenario B: catalogue refresh - guarded vs reset behaviour.
  tree = await typeInto(tree, "reqlo-field-create-title", "typed-title");
  tree = await typeInto(tree, "reqlo-field-link-source_id", "typed-source");
  tree = await typeInto(tree, "reqlo-memory-content", "typed-fact");
  tree = await typeInto(tree, "reqlo-memory-scope", "user");
  tree = await typeInto(tree, "reqlo-field-baseline-name", "typed-baseline");

  check(valueOf(tree, "reqlo-field-create-title") === "typed-title", "CreateFlow typed title before refresh");
  check(valueOf(tree, "reqlo-field-link-source_id") === "typed-source", "LinkFlow typed source before refresh");
  check(valueOf(tree, "reqlo-memory-content") === "typed-fact", "MemoryPanel typed content before refresh");
  check(valueOf(tree, "reqlo-memory-scope") === "user", "MemoryPanel typed scope before refresh");
  check(valueOf(tree, "reqlo-field-baseline-name") === "typed-baseline", "BaselinePanel typed name before refresh");

  fixtureVariant = "refresh";
  tree = await clickToolbarRefresh(tree);
  tree = await flush(12);

  // CreateFlow guards same-tool refresh: typed value and seeded level survive.
  check(
    valueOf(tree, "reqlo-field-create-title") === "typed-title",
    "CreateFlow guard must keep typed title; got " + JSON.stringify(valueOf(tree, "reqlo-field-create-title"))
  );
  check(
    valueOf(tree, "reqlo-field-create-level") === "1",
    "CreateFlow guard must keep seeded level=1; got " + JSON.stringify(valueOf(tree, "reqlo-field-create-level"))
  );

  // LinkFlow / MemoryPanel / BaselinePanel reset on new catalogue object.
  check(
    valueOf(tree, "reqlo-field-link-source_id") === "refresh-source",
    "LinkFlow resets to refreshed initialValues refresh-source; got " + JSON.stringify(valueOf(tree, "reqlo-field-link-source_id"))
  );
  check(
    valueOf(tree, "reqlo-memory-content") === "",
    "MemoryPanel resets content to empty; got " + JSON.stringify(valueOf(tree, "reqlo-memory-content"))
  );
  check(
    valueOf(tree, "reqlo-memory-scope") === "workspace",
    "MemoryPanel resets scope to workspace; got " + JSON.stringify(valueOf(tree, "reqlo-memory-scope"))
  );
  check(
    valueOf(tree, "reqlo-field-baseline-name") === "refresh-baseline",
    "BaselinePanel resets to refreshed initialValues refresh-baseline; got " + JSON.stringify(valueOf(tree, "reqlo-field-baseline-name"))
  );
  check(
    countToolWrites("link_type.list") > linkReadsAfterArrival,
    "LinkFlow should reload link types on refresh: before=" + linkReadsAfterArrival + " after=" + countToolWrites("link_type.list")
  );

  // CreateFlow reseeds when the tool changes (tool-key change).
  const typeSelect = findByTestId(tree, "reqlo-create-type");
  check(typeSelect.length === 1, "create type selector must exist");
  if (typeSelect.length) {
    tree = await drive(() => typeSelect[0].props.onChange({ target: { value: "test.create" } }));
  }
  check(
    valueOf(tree, "reqlo-field-create-test_type") === "unit",
    "CreateFlow reseed after tool change test_type=unit; got " + JSON.stringify(valueOf(tree, "reqlo-field-create-test_type"))
  );
  check(
    valueOf(tree, "reqlo-field-create-title") === "",
    "CreateFlow clears old tool values after tool change; got " + JSON.stringify(valueOf(tree, "reqlo-field-create-title"))
  );
  check(findByTestId(tree, "reqlo-field-create-level").length === 0, "old requirement schema field should be gone after switching to test.create");
}

async function runToolConsoleCharacterization() {
  // Scenario C: ToolConsole seeding, same-initialTool refresh guard, tool change.
  let tree = await freshMount();
  let adminNav = findByTestId(tree, "reqlo-nav-admin");
  check(adminNav.length === 1, "Admin tab must be reachable");
  if (!adminNav.length) return;
  tree = await drive(adminNav[0].props.onClick);

  let adminButtons = findByTestId(tree, "reqlo-admin-open");
  check(adminButtons.length === 2, "expected 2 destructive tools in admin, found " + adminButtons.length);
  if (adminButtons.length !== 2) return;
  tree = await drive(adminButtons[0].props.onClick);

  check(findByTestId(tree, "reqlo-tool-run").length === 1, "opening an admin tool should land in the Tools console");
  check(
    valueOf(tree, "reqlo-field-console-level") === "1",
    "ToolConsole seed initialTool schema default level=1; got " + JSON.stringify(valueOf(tree, "reqlo-field-console-level"))
  );
  check(valueOf(tree, "reqlo-field-console-title") === "", "ToolConsole title should start empty");

  tree = await typeInto(tree, "reqlo-field-console-title", "typed-console");
  check(valueOf(tree, "reqlo-field-console-title") === "typed-console", "ToolConsole typed title before refresh");

  fixtureVariant = "refresh"; // requirement.create level default becomes 9
  tree = await clickToolbarRefresh(tree);
  tree = await flush(12);
  check(
    valueOf(tree, "reqlo-field-console-title") === "typed-console",
    "ToolConsole guard must keep typed title; got " + JSON.stringify(valueOf(tree, "reqlo-field-console-title"))
  );
  check(
    valueOf(tree, "reqlo-field-console-level") === "1",
    "ToolConsole guard must keep seeded level=1; got " + JSON.stringify(valueOf(tree, "reqlo-field-console-level"))
  );

  adminNav = findByTestId(tree, "reqlo-nav-admin");
  check(adminNav.length === 1, "Admin tab must still be reachable");
  if (!adminNav.length) return;
  tree = await drive(adminNav[0].props.onClick);
  adminButtons = findByTestId(tree, "reqlo-admin-open");
  if (adminButtons.length !== 2) return;
  tree = await drive(adminButtons[1].props.onClick);

  check(
    valueOf(tree, "reqlo-field-console-test_type") === "unit",
    "ToolConsole reseed new initialTool test.create test_type=unit; got " + JSON.stringify(valueOf(tree, "reqlo-field-console-test_type"))
  );
  check(
    valueOf(tree, "reqlo-field-console-title") === "",
    "ToolConsole clears old tool values after initialTool change; got " + JSON.stringify(valueOf(tree, "reqlo-field-console-title"))
  );
  check(findByTestId(tree, "reqlo-field-console-level").length === 0, "old requirement schema field should be gone after initialTool change");
}

await runSeedingCharacterization();
await runToolConsoleCharacterization();

if (failures.length) {
  console.error("ui contract: FAILED");
  failures.forEach((message) => console.error("  - " + message));
  process.exit(1);
}

const unused = [...ALLOWED_UNUSED_BACKEND_ROUTES.keys()].filter((key) => unusedBackendRoutes.has(key));
console.log(
  "ui contract: OK - " +
    usedRoutes.size + " JS API routes / " + backendRoutes.size + " backend routes (" + unused.length + " documented unused), " +
    "PLUGIN_VERSION=" + (versionMatch ? versionMatch[1] : "missing") + ", " +
    toolMap.size + " TOOL entries, " + createFlowCount + " create flows, " +
    artifactReadTools.length + " artifact read tools, " + directToolNames.size + " direct tool names checked"
);
