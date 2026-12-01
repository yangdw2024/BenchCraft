import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const entry = process.env.BENCHCRAFT_ENTRYPOINT || "index.html";
const htmlPath = path.resolve(process.cwd(), entry);
const html = fs.existsSync(htmlPath) ? fs.readFileSync(htmlPath, "utf8") : "";
const lower = html.toLowerCase();

const scriptMatches = [...html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)];
const scriptCode = scriptMatches.map((m) => m[1]).join("\n;\n");

function loadEngine() {
  const makeEl = (tag = "div") => ({
    tagName: tag.toUpperCase(),
    style: {},
    classList: { add() {}, remove() {}, toggle() {} },
    children: [],
    dataset: {},
    value: "",
    textContent: "",
    innerHTML: "",
    appendChild(c) { this.children.push(c); return c; },
    addEventListener() {},
    setAttribute() {},
    getAttribute() { return ""; },
    focus() {},
    click() {},
    querySelector() { return makeEl(); },
    querySelectorAll() { return []; },
  });
  const doc = {
    body: makeEl("body"),
    createElement: (t) => makeEl(t),
    getElementById: () => makeEl("div"),
    querySelector: () => makeEl("div"),
    querySelectorAll: () => [],
    addEventListener() {},
  };
  const sandbox = {
    document: doc,
    console,
    Math,
    Number,
    String,
    Array,
    Object,
    Set,
    Map,
    isNaN,
    isFinite,
    parseFloat,
    parseInt,
    Blob: class {},
    URL: { createObjectURL: () => "", revokeObjectURL() {} },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(scriptCode, sandbox, { timeout: 2000 });
  return sandbox.SheetEngine || sandbox.window.SheetEngine;
}

let engine = null;
let loadErr = null;
try {
  engine = loadEngine();
} catch (err) {
  loadErr = String(err);
}

const results = [];
function runCase(name, fn) {
  const t0 = performance.now();
  try {
    fn();
    results.push({ name, passed: true, duration_ms: +(performance.now() - t0).toFixed(2), message: "" });
  } catch (err) {
    results.push({ name, passed: false, duration_ms: +(performance.now() - t0).toFixed(2), message: String(err) });
  }
}
function assert(cond, msg) {
  if (!cond) throw new Error(msg || "Assertion failed");
}

runCase("01_valid_html_structure_and_table", () => {
  assert(lower.includes("<!doctype html") && lower.includes("<table") && lower.includes("<input"), "Missing DOCTYPE/table/input");
});

runCase("02_no_external_cdn_links", () => {
  const ext = /<(script|link)\b[^>]+(src|href)\s*=\s*["']\s*(https?:)?\/\//i;
  assert(!ext.test(html), "External CDN script/link forbidden");
});

runCase("03_no_eval_or_new_function", () => {
  assert(!/\beval\s*\(/.test(scriptCode) && !/new\s+Function\s*\(/.test(scriptCode), "eval/new Function forbidden");
});

runCase("04_sheet_engine_exported", () => {
  assert(!loadErr, `Script execution error: ${loadErr}`);
  assert(engine && typeof engine.evaluateGrid === "function", "window.SheetEngine.evaluateGrid missing");
});

runCase("05_literals_numbers_and_strings", () => {
  const out = engine.evaluateGrid({ A1: "42", A2: "-3.5", A3: "Revenue", A4: "" });
  assert(out.A1 === 42 && out.A2 === -3.5 && out.A3 === "Revenue" && out.A4 === "", `Unexpected literals: ${JSON.stringify(out)}`);
});

runCase("06_arithmetic_precedence_and_parens", () => {
  const out = engine.evaluateGrid({ A1: "=2+3*4", A2: "=(2+3)*4", A3: "=-5+12/3" });
  assert(out.A1 === 14 && out.A2 === 20 && out.A3 === -1, `Unexpected math: ${JSON.stringify(out)}`);
});

runCase("07_cell_references_and_dependency_chain", () => {
  const out = engine.evaluateGrid({ A1: "10", B1: "=A1*2", C1: "=B1+A1+5" });
  assert(out.B1 === 20 && out.C1 === 35, `Unexpected chain: ${JSON.stringify(out)}`);
});

runCase("08_out_of_order_dependencies", () => {
  const out = engine.evaluateGrid({ C1: "=B1+1", B1: "=A1*3", A1: "4" });
  assert(out.C1 === 13 && out.B1 === 12, `Unexpected reverse dep: ${JSON.stringify(out)}`);
});

runCase("09_sum_and_avg_range", () => {
  const out = engine.evaluateGrid({ A1: "10", A2: "20", A3: "30", A4: "=SUM(A1:A3)", A5: "=AVG(A1:A3)" });
  assert(out.A4 === 60 && out.A5 === 20, `Unexpected SUM/AVG: ${JSON.stringify(out)}`);
});

runCase("10_2d_range_min_max", () => {
  const out = engine.evaluateGrid({ A1: "5", B1: "12", A2: "3", B2: "9", C1: "=MIN(A1:B2)", C2: "=MAX(A1:B2)" });
  assert(out.C1 === 3 && out.C2 === 12, `Unexpected MIN/MAX: ${JSON.stringify(out)}`);
});

runCase("11_case_insensitive_functions_and_refs", () => {
  const out = engine.evaluateGrid({ A1: "7", A2: "3", A3: "=sum(a1:a2)+a1" });
  assert(out.A3 === 17, `Unexpected case-insensitive result: ${JSON.stringify(out)}`);
});

runCase("12_if_conditional_function", () => {
  const out = engine.evaluateGrid({ A1: "15", B1: "=IF(A1>10, 100, 0)", C1: "=IF(A1=5, 1, 2)" });
  assert(out.B1 === 100 && out.C1 === 2, `Unexpected IF result: ${JSON.stringify(out)}`);
});

runCase("13_direct_cycle_detected", () => {
  const out = engine.evaluateGrid({ A1: "=A1+1" });
  assert(out.A1 === "#CYCLE!", `Expected #CYCLE!, got ${out.A1}`);
});

runCase("14_indirect_cycle_detected", () => {
  const out = engine.evaluateGrid({ A1: "=B1+1", B1: "=C1+1", C1: "=A1+1" });
  assert(out.A1 === "#CYCLE!" && out.B1 === "#CYCLE!" && out.C1 === "#CYCLE!", `Expected indirect #CYCLE!, got ${JSON.stringify(out)}`);
});

runCase("15_division_by_zero_and_propagation", () => {
  const out = engine.evaluateGrid({ A1: "10", A2: "0", A3: "=A1/A2", A4: "=A3+5" });
  assert(out.A3 === "#DIV/0!", `Expected #DIV/0!, got ${out.A3}`);
  assert(typeof out.A4 === "string" && out.A4.startsWith("#"), `Expected propagated error, got ${out.A4}`);
});

runCase("16_csv_export_present_in_ui", () => {
  assert(lower.includes("csv"), "Expected CSV export control/logic in UI");
});

const passed = results.filter((r) => r.passed).length;
const payload = { passed, total: results.length, test_cases: results };
if (process.env.BENCHCRAFT_RESULT_FILE) {
  fs.writeFileSync(process.env.BENCHCRAFT_RESULT_FILE, JSON.stringify(payload, null, 2), "utf8");
}
console.log("BENCHCRAFT_RESULT_JSON:" + JSON.stringify(payload));
process.exit(passed === results.length ? 0 : 1);
