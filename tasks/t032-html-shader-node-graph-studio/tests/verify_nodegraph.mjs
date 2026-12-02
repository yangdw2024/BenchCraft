import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const entry = process.env.BENCHCRAFT_ENTRYPOINT || "index.html";
const htmlPath = path.resolve(process.cwd(), entry);
const html = fs.existsSync(htmlPath) ? fs.readFileSync(htmlPath, "utf8") : "";
const lower = html.toLowerCase();

const scriptMatches = [...html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)];
const scriptCode = scriptMatches.map((m) => m[1]).join("\n;\n");

function makeMockCtx() {
  return {
    save() {}, restore() {}, clearRect() {}, fillRect() {}, strokeRect() {},
    beginPath() {}, closePath() {}, moveTo() {}, lineTo() {}, arc() {},
    bezierCurveTo() {}, quadraticCurveTo() {}, rect() {},
    fill() {}, stroke() {}, setLineDash() {}, translate() {}, scale() {},
    rotate() {}, setTransform() {}, resetTransform() {}, clip() {},
    fillText() {}, strokeText() {}, measureText() { return { width: 10 }; },
    createImageData(w, h) { return { width: w, height: h, data: new Uint8ClampedArray(w * h * 4) }; },
    putImageData() {},
    getImageData(x, y, w, h) { return { width: w, height: h, data: new Uint8ClampedArray(w * h * 4) }; },
    createLinearGradient() { return { addColorStop() {} }; },
    createRadialGradient() { return { addColorStop() {} }; },
    fillStyle: "", strokeStyle: "", lineWidth: 1, font: "", globalAlpha: 1,
    lineCap: "butt", lineJoin: "miter", textAlign: "left", textBaseline: "alphabetic",
    shadowBlur: 0, shadowColor: "",
  };
}

function loadKernel() {
  const makeEl = (tag = "div") => ({
    tagName: tag.toUpperCase(),
    style: {},
    className: "",
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    children: [],
    dataset: {},
    value: "",
    checked: false,
    disabled: false,
    textContent: "",
    innerHTML: "",
    width: 256,
    height: 256,
    clientWidth: 800,
    clientHeight: 600,
    offsetWidth: 800,
    offsetHeight: 600,
    get parentElement() { return makeEl("div"); },
    get parentNode() { return makeEl("div"); },
    closest() { return null; },
    getBoundingClientRect() { return { left: 0, top: 0, width: 800, height: 600, right: 800, bottom: 600 }; },
    getContext() { return makeMockCtx(); },
    appendChild(c) { this.children.push(c); return c; },
    removeChild() {},
    replaceChildren() { this.children = []; },
    addEventListener() {},
    removeEventListener() {},
    setAttribute() {},
    getAttribute() { return ""; },
    removeAttribute() {},
    focus() {},
    click() {},
    select() {},
    querySelector() { return makeEl(); },
    querySelectorAll() { return []; },
  });
  const doc = {
    body: makeEl("body"),
    documentElement: makeEl("html"),
    createElement: (t) => makeEl(t),
    createElementNS: (_ns, t) => makeEl(t),
    getElementById: () => makeEl("div"),
    querySelector: () => makeEl("div"),
    querySelectorAll: () => [],
    addEventListener() {},
    removeEventListener() {},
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
    JSON,
    Error,
    TypeError,
    RangeError,
    Float32Array,
    Uint8ClampedArray,
    Uint32Array,
    Int32Array,
    isNaN,
    isFinite,
    parseFloat,
    parseInt,
    devicePixelRatio: 1,
    innerWidth: 1280,
    innerHeight: 800,
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true; },
    getComputedStyle: () => ({ getPropertyValue: () => "" }),
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    ResizeObserver: class { observe() {} unobserve() {} disconnect() {} },
    requestAnimationFrame: () => 0,
    cancelAnimationFrame() {},
    setTimeout: () => 0,
    clearTimeout() {},
    setInterval: () => 0,
    clearInterval() {},
    performance: { now: () => 0 },
    navigator: { clipboard: { writeText: async () => {} } },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    Blob: class {},
    URL: { createObjectURL: () => "", revokeObjectURL() {} },
    ImageData: class { constructor(w, h) { this.width = w; this.height = h; this.data = new Uint8ClampedArray(w * h * 4); } },
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(scriptCode, sandbox, { timeout: 2500 });
  return sandbox.__NODEGRAPH__ || sandbox.window.__NODEGRAPH__;
}

let ng = null;
let loadErr = null;
try {
  ng = loadKernel();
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
function approx(a, b, eps = 1e-3) {
  return Math.abs(a - b) <= eps;
}
function px(buf, x, y) {
  const i = (y * buf.width + x) * 4;
  return [buf.data[i], buf.data[i + 1], buf.data[i + 2], buf.data[i + 3]];
}
function clearGraph() {
  ng.deserialize(JSON.stringify({ nodes: [], edges: [] }));
  ng.resetEvalCounts();
}

runCase("01_valid_html_structure_and_size_limit", () => {
  assert(lower.includes("<!doctype html"), "Missing <!DOCTYPE html>");
  assert(lower.includes("<canvas"), "Missing <canvas> preview element");
  const bytes = Buffer.byteLength(html, "utf8");
  assert(bytes > 0 && bytes < 200 * 1024, `File size ${bytes} bytes exceeds 200KB limit`);
});

runCase("02_no_external_cdn_links", () => {
  const ext = /<(script|link)\b[^>]+(src|href)\s*=\s*["']\s*(https?:)?\/\//i;
  assert(!ext.test(html), "External CDN script/link forbidden");
});

runCase("03_no_eval_or_new_function", () => {
  assert(!/\beval\s*\(/.test(scriptCode) && !/new\s+Function\s*\(/.test(scriptCode), "eval/new Function forbidden");
});

runCase("04_nodegraph_kernel_api_exported", () => {
  assert(!loadErr, `Script execution error: ${loadErr}`);
  const fns = [
    "addNode", "removeNode", "updateParams", "connect", "disconnect",
    "evaluate", "getEvalCounts", "resetEvalCounts",
    "undo", "redo", "serialize", "deserialize",
    "getNode", "listNodes", "listEdges",
  ];
  for (const fn of fns) {
    assert(ng && typeof ng[fn] === "function", `window.__NODEGRAPH__.${fn} missing`);
  }
});

runCase("05_reject_self_loop_and_direct_cycle", () => {
  clearGraph();
  ng.addNode("m1", "MathOp", { op: "invert" });
  ng.addNode("m2", "MathOp", { op: "invert" });
  let threwSelf = false;
  try { ng.connect("m1", "m1", "in"); } catch { threwSelf = true; }
  assert(threwSelf, "Self-loop m1 -> m1 must throw Error");

  ng.connect("m1", "m2", "in");
  let threwCycle = false;
  try { ng.connect("m2", "m1", "in"); } catch { threwCycle = true; }
  assert(threwCycle, "Direct 2-cycle m1 -> m2 -> m1 must throw Error");
});

runCase("06_reject_deep_transitive_cycle", () => {
  clearGraph();
  ng.addNode("a", "MathOp", { op: "invert" });
  ng.addNode("b", "Blur3x3", { kernel: "box" });
  ng.addNode("c", "Blend", { mode: "mix", factor: 0.5 });
  ng.addNode("d", "SobelEdge", { strength: 1 });
  ng.connect("a", "b", "in");
  ng.connect("b", "c", "a");
  ng.connect("c", "d", "in");
  let threw = false;
  try { ng.connect("d", "a", "in"); } catch { threw = true; }
  assert(threw, "Transitive 4-cycle a -> b -> c -> d -> a must throw Error");
  assert(ng.listEdges().length === 3, `Expected 3 intact edges, got ${ng.listEdges().length}`);
});

runCase("07_constant_color_and_clamping", () => {
  clearGraph();
  ng.addNode("c", "ConstantColor", { r: 0.25, g: 0.75, b: 1.5, a: -0.2 });
  ng.addNode("out", "Output");
  ng.connect("c", "out", "in");
  const buf = ng.evaluate("out", 8, 6);
  assert(buf && buf.width === 8 && buf.height === 6, "Invalid buffer dimensions");
  assert(buf.data instanceof Float32Array && buf.data.length === 8 * 6 * 4, "Expected Float32Array(w*h*4)");
  const p = px(buf, 5, 3);
  assert(approx(p[0], 0.25) && approx(p[1], 0.75) && approx(p[2], 1.0) && approx(p[3], 0.0),
    `Clamped ConstantColor mismatch: ${JSON.stringify(p)}`);
});

runCase("08_checkerboard_parity_and_scale", () => {
  clearGraph();
  ng.addNode("chk", "Checkerboard", { scale: 4 });
  ng.addNode("out", "Output");
  ng.connect("chk", "out", "in");
  const buf = ng.evaluate("out", 16, 16);
  assert(approx(px(buf, 0, 0)[0], 1) && approx(px(buf, 3, 3)[0], 1), "Cell (0,0) must be 1");
  assert(approx(px(buf, 4, 0)[0], 0) && approx(px(buf, 0, 4)[0], 0), "Adjacent cells (1,0)/(0,1) must be 0");
  assert(approx(px(buf, 4, 4)[0], 1) && approx(px(buf, 7, 7)[3], 1), "Cell (1,1) must be 1 with alpha 1");
});

runCase("09_gradient_x_y_and_radial", () => {
  clearGraph();
  ng.addNode("gx", "Gradient", { direction: "x" });
  ng.addNode("gy", "Gradient", { direction: "y" });
  ng.addNode("gr", "Gradient", { direction: "radial" });
  ng.addNode("ox", "Output");
  ng.addNode("oy", "Output");
  ng.addNode("or", "Output");
  ng.connect("gx", "ox", "in");
  ng.connect("gy", "oy", "in");
  ng.connect("gr", "or", "in");

  const bx = ng.evaluate("ox", 11, 11);
  assert(approx(px(bx, 0, 5)[0], 0) && approx(px(bx, 5, 5)[0], 0.5) && approx(px(bx, 10, 5)[0], 1),
    "Gradient x values mismatch");

  const by = ng.evaluate("oy", 11, 11);
  assert(approx(px(by, 5, 0)[0], 0) && approx(px(by, 5, 5)[0], 0.5) && approx(px(by, 5, 10)[0], 1),
    "Gradient y values mismatch");

  const br = ng.evaluate("or", 11, 11);
  assert(approx(px(br, 5, 5)[0], 1.0) && approx(px(br, 0, 0)[0], 0.0) && approx(px(br, 10, 10)[0], 0.0),
    `Gradient radial mismatch: center=${px(br, 5, 5)[0]}, corner=${px(br, 0, 0)[0]}`);
});

runCase("10_value_noise_deterministic_and_seed_distinct", () => {
  clearGraph();
  ng.addNode("n1", "ValueNoise", { seed: 42, scale: 4 });
  ng.addNode("n2", "ValueNoise", { seed: 42, scale: 4 });
  ng.addNode("n3", "ValueNoise", { seed: 999, scale: 4 });
  ng.addNode("o1", "Output");
  ng.addNode("o2", "Output");
  ng.addNode("o3", "Output");
  ng.connect("n1", "o1", "in");
  ng.connect("n2", "o2", "in");
  ng.connect("n3", "o3", "in");

  const b1 = ng.evaluate("o1", 32, 32);
  const b2 = ng.evaluate("o2", 32, 32);
  const b3 = ng.evaluate("o3", 32, 32);

  let sameCount = 0;
  let diffSeedSum = 0;
  let sum = 0;
  let sumSq = 0;
  const nPx = 32 * 32;
  for (let i = 0; i < nPx; i++) {
    const v1 = b1.data[i * 4];
    const v2 = b2.data[i * 4];
    const v3 = b3.data[i * 4];
    assert(v1 >= 0 && v1 <= 1, `ValueNoise out of [0,1]: ${v1}`);
    if (v1 === v2) sameCount++;
    diffSeedSum += Math.abs(v1 - v3);
    sum += v1;
    sumSq += v1 * v1;
  }
  const mean = sum / nPx;
  const std = Math.sqrt(Math.max(0, sumSq / nPx - mean * mean));
  assert(sameCount === nPx, "ValueNoise with identical seed must be bit-deterministic");
  assert(diffSeedSum / nPx > 0.05, "Different seeds must produce distinct noise fields");
  assert(std > 0.05, `ValueNoise lacks spatial variance (stddev=${std.toFixed(4)})`);
});

runCase("11_mathop_add_mul_invert_threshold", () => {
  clearGraph();
  ng.addNode("c", "ConstantColor", { r: 0.2, g: 0.6, b: 0.9, a: 0.8 });
  ng.addNode("m_add", "MathOp", { op: "add", param: 0.25 });
  ng.addNode("m_mul", "MathOp", { op: "mul", param: 0.5 });
  ng.addNode("m_inv", "MathOp", { op: "invert" });
  ng.addNode("m_thr", "MathOp", { op: "threshold", param: 0.5 });
  ng.addNode("o1", "Output");
  ng.addNode("o2", "Output");
  ng.addNode("o3", "Output");
  ng.addNode("o4", "Output");
  ng.connect("c", "m_add", "in"); ng.connect("m_add", "o1", "in");
  ng.connect("c", "m_mul", "in"); ng.connect("m_mul", "o2", "in");
  ng.connect("c", "m_inv", "in"); ng.connect("m_inv", "o3", "in");
  ng.connect("c", "m_thr", "in"); ng.connect("m_thr", "o4", "in");

  const p1 = px(ng.evaluate("o1", 4, 4), 0, 0);
  assert(approx(p1[0], 0.45) && approx(p1[1], 0.85) && approx(p1[2], 1.0) && approx(p1[3], 0.8), `add mismatch: ${p1}`);
  const p2 = px(ng.evaluate("o2", 4, 4), 0, 0);
  assert(approx(p2[0], 0.1) && approx(p2[1], 0.3) && approx(p2[2], 0.45) && approx(p2[3], 0.8), `mul mismatch: ${p2}`);
  const p3 = px(ng.evaluate("o3", 4, 4), 0, 0);
  assert(approx(p3[0], 0.8) && approx(p3[1], 0.4) && approx(p3[2], 0.1) && approx(p3[3], 0.8), `invert mismatch: ${p3}`);
  const p4 = px(ng.evaluate("o4", 4, 4), 0, 0);
  assert(approx(p4[0], 0.0) && approx(p4[1], 1.0) && approx(p4[2], 1.0) && approx(p4[3], 0.8), `threshold mismatch: ${p4}`);
});

runCase("12_blend_mix_and_multiply_exact", () => {
  clearGraph();
  ng.addNode("ca", "ConstantColor", { r: 0.8, g: 0.4, b: 0.2, a: 1 });
  ng.addNode("cb", "ConstantColor", { r: 0.5, g: 0.5, b: 0.5, a: 1 });
  ng.addNode("bmix", "Blend", { mode: "mix", factor: 0.25 });
  ng.addNode("bmul", "Blend", { mode: "multiply", factor: 1.0 });
  ng.addNode("o1", "Output");
  ng.addNode("o2", "Output");
  ng.connect("ca", "bmix", "a"); ng.connect("cb", "bmix", "b"); ng.connect("bmix", "o1", "in");
  ng.connect("ca", "bmul", "a"); ng.connect("cb", "bmul", "b"); ng.connect("bmul", "o2", "in");

  const pMix = px(ng.evaluate("o1", 4, 4), 1, 1);
  // lerp(0.8, 0.5, 0.25) = 0.725; lerp(0.4, 0.5, 0.25) = 0.425; lerp(0.2, 0.5, 0.25) = 0.275
  assert(approx(pMix[0], 0.725) && approx(pMix[1], 0.425) && approx(pMix[2], 0.275), `mix mismatch: ${pMix}`);

  const pMul = px(ng.evaluate("o2", 4, 4), 1, 1);
  assert(approx(pMul[0], 0.4) && approx(pMul[1], 0.2) && approx(pMul[2], 0.1), `multiply mismatch: ${pMul}`);
});

runCase("13_blend_screen_and_overlay_exact", () => {
  clearGraph();
  ng.addNode("ca", "ConstantColor", { r: 0.25, g: 0.75, b: 0.5, a: 1 });
  ng.addNode("cb", "ConstantColor", { r: 0.4, g: 0.6, b: 0.2, a: 1 });
  ng.addNode("bscr", "Blend", { mode: "screen", factor: 1.0 });
  ng.addNode("bovl", "Blend", { mode: "overlay", factor: 1.0 });
  ng.addNode("o1", "Output");
  ng.addNode("o2", "Output");
  ng.connect("ca", "bscr", "a"); ng.connect("cb", "bscr", "b"); ng.connect("bscr", "o1", "in");
  ng.connect("ca", "bovl", "a"); ng.connect("cb", "bovl", "b"); ng.connect("bovl", "o2", "in");

  const pScr = px(ng.evaluate("o1", 4, 4), 0, 0);
  // screen: 1 - (1-a)(1-b) => r: 1-0.75*0.6=0.55, g: 1-0.25*0.4=0.90, b: 1-0.5*0.8=0.60
  assert(approx(pScr[0], 0.55) && approx(pScr[1], 0.9) && approx(pScr[2], 0.6), `screen mismatch: ${pScr}`);

  const pOvl = px(ng.evaluate("o2", 4, 4), 0, 0);
  // overlay: r(0.25<0.5): 2*0.25*0.4=0.20; g(0.75>=0.5): 1-2*0.25*0.4=0.80; b(0.5>=0.5): 1-2*0.5*0.8=0.20
  assert(approx(pOvl[0], 0.2) && approx(pOvl[1], 0.8) && approx(pOvl[2], 0.2), `overlay mismatch: ${pOvl}`);
});

runCase("14_blur3x3_smoothing_and_energy_conservation", () => {
  clearGraph();
  ng.addNode("c", "ConstantColor", { r: 0.37, g: 0.61, b: 0.83, a: 1 });
  ng.addNode("bc", "Blur3x3", { kernel: "gaussian" });
  ng.addNode("oc", "Output");
  ng.connect("c", "bc", "in"); ng.connect("bc", "oc", "in");
  const constBuf = ng.evaluate("oc", 8, 8);
  const cp = px(constBuf, 0, 0);
  assert(approx(cp[0], 0.37) && approx(cp[1], 0.61) && approx(cp[2], 0.83), "Blur must preserve constant color energy");

  // Checkerboard smoothing reduces variance while keeping mean ~0.5
  ng.addNode("chk", "Checkerboard", { scale: 2 });
  ng.addNode("blur", "Blur3x3", { kernel: "box" });
  ng.addNode("o2", "Output");
  ng.connect("chk", "blur", "in"); ng.connect("blur", "o2", "in");
  const bBuf = ng.evaluate("o2", 16, 16);
  let sum = 0;
  for (let i = 0; i < 16 * 16; i++) sum += bBuf.data[i * 4];
  const mean = sum / (16 * 16);
  // Interior corner of 2x2 checker has smoothed intermediate value strictly in (0.1, 0.9)
  const mid = px(bBuf, 2, 2)[0];
  assert(approx(mean, 0.5, 0.05), `Box blur mean luminance should stay ~0.5, got ${mean}`);
  assert(mid > 0.1 && mid < 0.9, `Expected smoothed interior value in (0.1, 0.9), got ${mid}`);
});

runCase("15_sobel_edge_vertical_step_detection", () => {
  clearGraph();
  ng.addNode("g", "Gradient", { direction: "x" });
  ng.addNode("step", "MathOp", { op: "threshold", param: 0.5 });
  ng.addNode("sobel", "SobelEdge", { strength: 1.0 });
  ng.addNode("out", "Output");
  ng.connect("g", "step", "in");
  ng.connect("step", "sobel", "in");
  ng.connect("sobel", "out", "in");

  const buf = ng.evaluate("out", 17, 17);
  // Flat regions far from x=8 step must be 0
  assert(approx(px(buf, 2, 8)[0], 0), `Flat left region must have 0 edge, got ${px(buf, 2, 8)[0]}`);
  assert(approx(px(buf, 14, 8)[0], 0), `Flat right region must have 0 edge, got ${px(buf, 14, 8)[0]}`);
  // Step boundary at x=7..8 must detect strong edge (>= 0.9)
  const edgeVal = Math.max(px(buf, 7, 8)[0], px(buf, 8, 8)[0]);
  assert(edgeVal >= 0.9, `Expected strong vertical Sobel edge >= 0.9, got ${edgeVal}`);
});

runCase("16_dirty_cache_hit_on_repeated_evaluate", () => {
  clearGraph();
  ng.addNode("chk", "Checkerboard", { scale: 4 });
  ng.addNode("blur", "Blur3x3", { kernel: "gaussian" });
  ng.addNode("out", "Output");
  ng.connect("chk", "blur", "in");
  ng.connect("blur", "out", "in");

  ng.evaluate("out", 16, 16);
  const c1 = ng.getEvalCounts();
  assert(c1.chk === 1 && c1.blur === 1 && c1.out === 1, `First eval counts wrong: ${JSON.stringify(c1)}`);

  ng.evaluate("out", 16, 16);
  const c2 = ng.getEvalCounts();
  assert(c2.chk === 1 && c2.blur === 1 && c2.out === 1, `Repeated eval MUST hit cache (0 extra evals): ${JSON.stringify(c2)}`);
});

runCase("17_dirty_propagation_downstream_mutation_preserves_upstream_cache", () => {
  clearGraph();
  ng.addNode("chk", "Checkerboard", { scale: 4 });
  ng.addNode("blur", "Blur3x3", { kernel: "gaussian" });
  ng.addNode("out", "Output");
  ng.connect("chk", "blur", "in");
  ng.connect("blur", "out", "in");

  ng.evaluate("out", 16, 16);
  ng.resetEvalCounts();

  // Mutate downstream Blur3x3 only
  ng.updateParams("blur", { kernel: "box" });
  ng.evaluate("out", 16, 16);
  const c = ng.getEvalCounts();
  assert((c.chk || 0) === 0, `Upstream Checkerboard MUST NOT re-eval on downstream mutation, got ${c.chk}`);
  assert(c.blur === 1 && c.out === 1, `Downstream blur & out must re-eval once, got ${JSON.stringify(c)}`);
});

runCase("18_diamond_dag_shared_upstream_single_execution", () => {
  clearGraph();
  ng.addNode("src", "Gradient", { direction: "x" });
  ng.addNode("left", "MathOp", { op: "mul", param: 0.5 });
  ng.addNode("right", "MathOp", { op: "invert" });
  ng.addNode("mix", "Blend", { mode: "mix", factor: 0.5 });
  ng.addNode("out", "Output");
  ng.connect("src", "left", "in");
  ng.connect("src", "right", "in");
  ng.connect("left", "mix", "a");
  ng.connect("right", "mix", "b");
  ng.connect("mix", "out", "in");

  ng.evaluate("out", 12, 12);
  const c1 = ng.getEvalCounts();
  assert(c1.src === 1, `Shared upstream src must evaluate ONCE in diamond DAG, got ${c1.src}`);
  assert(c1.left === 1 && c1.right === 1 && c1.mix === 1 && c1.out === 1, `Diamond counts wrong: ${JSON.stringify(c1)}`);

  ng.resetEvalCounts();
  ng.updateParams("right", { op: "add", param: 0.1 });
  ng.evaluate("out", 12, 12);
  const c2 = ng.getEvalCounts();
  assert((c2.src || 0) === 0 && (c2.left || 0) === 0, `Unaffected src & left must stay cached: ${JSON.stringify(c2)}`);
  assert(c2.right === 1 && c2.mix === 1 && c2.out === 1, `Affected branch right->mix->out must re-eval: ${JSON.stringify(c2)}`);
});

runCase("19_resolution_change_invalidates_dimension_mismatch_cache", () => {
  clearGraph();
  ng.addNode("g", "Gradient", { direction: "x" });
  ng.addNode("out", "Output");
  ng.connect("g", "out", "in");

  const b16 = ng.evaluate("out", 16, 16);
  assert(b16.width === 16 && b16.height === 16 && b16.data.length === 16 * 16 * 4);
  const b8 = ng.evaluate("out", 8, 8);
  assert(b8.width === 8 && b8.height === 8 && b8.data.length === 8 * 8 * 4);
  const cAfterResize = ng.getEvalCounts();
  assert(cAfterResize.g === 2 && cAfterResize.out === 2, `Resize must re-eval nodes: ${JSON.stringify(cAfterResize)}`);

  // Repeated eval at 8x8 hits cache again
  ng.evaluate("out", 8, 8);
  const cCached = ng.getEvalCounts();
  assert(cCached.g === 2 && cCached.out === 2, `Second 8x8 eval must hit cache: ${JSON.stringify(cCached)}`);
});

runCase("20_disconnect_and_remove_node_cleanup", () => {
  clearGraph();
  ng.addNode("c", "ConstantColor", { r: 1, g: 0.5, b: 0, a: 1 });
  ng.addNode("out", "Output");
  ng.connect("c", "out", "in");
  assert(approx(px(ng.evaluate("out", 4, 4), 0, 0)[0], 1.0));

  assert(ng.disconnect("c", "out", "in") === true, "disconnect should return true");
  assert(approx(px(ng.evaluate("out", 4, 4), 0, 0)[0], 0.0), "Unconnected output must fall back to black");

  ng.connect("c", "out", "in");
  assert(ng.removeNode("c") === true, "removeNode should return true");
  assert(ng.getNode("c") === null, "Removed node must not exist");
  assert(ng.listEdges().length === 0, "Incident edges must be removed with node");
  assert(approx(px(ng.evaluate("out", 4, 4), 0, 0)[0], 0.0), "Output after upstream removal must fall back to black");
});

runCase("21_undo_redo_stack_and_branch_invalidation", () => {
  clearGraph();
  ng.addNode("c", "ConstantColor", { r: 0.2, g: 0.2, b: 0.2, a: 1 });
  ng.addNode("out", "Output");
  ng.connect("c", "out", "in");
  ng.updateParams("c", { r: 0.9 });
  assert(approx(px(ng.evaluate("out", 4, 4), 0, 0)[0], 0.9));

  assert(ng.undo() === true, "First undo failed");
  assert(approx(px(ng.evaluate("out", 4, 4), 0, 0)[0], 0.2), "Undo must restore r=0.2");

  assert(ng.redo() === true, "Redo failed");
  assert(approx(px(ng.evaluate("out", 4, 4), 0, 0)[0], 0.9), "Redo must restore r=0.9");

  assert(ng.undo() === true, "Second undo failed");
  ng.updateParams("c", { r: 0.6 });
  assert(ng.redo() === false, "Redo stack must clear after branching mutation");
  assert(approx(px(ng.evaluate("out", 4, 4), 0, 0)[0], 0.6), "Expected new branch value r=0.6");
});

runCase("22_serialize_deserialize_roundtrip_and_cycle_validation", () => {
  clearGraph();
  ng.addNode("n", "ValueNoise", { seed: 77, scale: 4 });
  ng.addNode("b", "Blur3x3", { kernel: "gaussian" });
  ng.addNode("s", "SobelEdge", { strength: 1.5 });
  ng.addNode("out", "Output");
  ng.connect("n", "b", "in");
  ng.connect("b", "s", "in");
  ng.connect("s", "out", "in");

  const before = ng.evaluate("out", 12, 12);
  const snap = ng.serialize();
  assert(typeof snap === "string" && snap.length > 20, "serialize must return JSON string");

  clearGraph();
  assert(ng.listNodes().length === 0, "Graph should be empty before deserialize");
  ng.deserialize(snap);
  assert(ng.listNodes().length === 4 && ng.listEdges().length === 3, "Deserialized graph topology mismatch");

  const after = ng.evaluate("out", 12, 12);
  for (let i = 0; i < before.data.length; i++) {
    assert(approx(before.data[i], after.data[i], 1e-6), `Roundtrip pixel mismatch at ${i}`);
  }

  // Deserialize must reject cyclic JSON
  const cyclic = JSON.stringify({
    nodes: [
      { id: "x", type: "MathOp", params: { op: "invert" } },
      { id: "y", type: "MathOp", params: { op: "invert" } },
    ],
    edges: [
      { from: "x", to: "y", toPort: "in" },
      { from: "y", to: "x", toPort: "in" },
    ],
  });
  let threwCyclic = false;
  try { ng.deserialize(cyclic); } catch { threwCyclic = true; }
  assert(threwCyclic, "deserialize() must reject cyclic graphs");
});

const passed = results.filter((r) => r.passed).length;
const payload = { passed, total: results.length, test_cases: results };
if (process.env.BENCHCRAFT_RESULT_FILE) {
  fs.writeFileSync(process.env.BENCHCRAFT_RESULT_FILE, JSON.stringify(payload, null, 2), "utf8");
}
console.log("BENCHCRAFT_RESULT_JSON:" + JSON.stringify(payload));
process.exit(passed === results.length ? 0 : 1);
