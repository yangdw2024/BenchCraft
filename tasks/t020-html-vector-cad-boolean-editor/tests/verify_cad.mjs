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
    fill() {}, stroke() {}, setLineDash() {}, translate() {}, scale() {},
    rotate() {}, setTransform() {}, resetTransform() {}, clip() {},
    fillText() {}, strokeText() {}, measureText() { return { width: 10 }; },
    fillStyle: "", strokeStyle: "", lineWidth: 1, font: "", globalAlpha: 1,
    lineCap: "butt", lineJoin: "miter", textAlign: "left", textBaseline: "alphabetic",
  };
}

function loadKernel() {
  const makeEl = (tag = "div") => ({
    tagName: tag.toUpperCase(),
    style: {},
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    children: [],
    dataset: {},
    value: "",
    checked: false,
    textContent: "",
    innerHTML: "",
    width: 800,
    height: 600,
    clientWidth: 800,
    clientHeight: 600,
    get parentElement() { return makeEl("div"); },
    get parentNode() { return makeEl("div"); },
    closest() { return makeEl("div"); },
    getBoundingClientRect() { return { left: 0, top: 0, width: 800, height: 600, right: 800, bottom: 600 }; },
    getContext() { return makeMockCtx(); },
    appendChild(c) { this.children.push(c); return c; },
    removeChild() {},
    addEventListener() {},
    removeEventListener() {},
    setAttribute() {},
    getAttribute() { return ""; },
    focus() {},
    click() {},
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
    isNaN,
    isFinite,
    parseFloat,
    parseInt,
    devicePixelRatio: 1,
    innerWidth: 1200,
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
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(scriptCode, sandbox, { timeout: 2500 });
  return sandbox.__CAD__ || sandbox.window.__CAD__;
}

let cad = null;
let loadErr = null;
try {
  cad = loadKernel();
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
function approx(a, b, eps = 1e-4) {
  return Math.abs(a - b) <= eps;
}
function rect(x, y, w, h) {
  return [
    { x, y },
    { x: x + w, y },
    { x: x + w, y: y + h },
    { x, y: y + h },
  ];
}

runCase("01_valid_html_structure_and_size_limit", () => {
  assert(lower.includes("<!doctype html"), "Missing <!DOCTYPE html>");
  assert(lower.includes("<canvas") || lower.includes("<svg"), "Missing <canvas> or <svg> viewport");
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

runCase("04_cad_kernel_api_exported", () => {
  assert(!loadErr, `Script execution error: ${loadErr}`);
  const fns = [
    "polygonArea", "normalizeCCW", "centroid", "pointInPolygon",
    "convexHull", "clipConvex", "transform",
    "addShape", "getShape", "listShapes", "applyBoolean",
    "undo", "redo", "exportSVG", "serialize", "deserialize",
  ];
  for (const fn of fns) {
    assert(cad && typeof cad[fn] === "function", `window.__CAD__.${fn} missing`);
  }
});

runCase("05_shoelace_signed_area_ccw_and_cw", () => {
  const ccw = rect(0, 0, 4, 3);
  const cw = [...ccw].reverse();
  assert(approx(cad.polygonArea(ccw), 12), `Expected +12, got ${cad.polygonArea(ccw)}`);
  assert(approx(cad.polygonArea(cw), -12), `Expected -12, got ${cad.polygonArea(cw)}`);
  assert(approx(cad.polygonArea([{ x: 0, y: 0 }, { x: 4, y: 0 }, { x: 0, y: 3 }]), 6), "Triangle area mismatch");
  assert(cad.polygonArea([{ x: 0, y: 0 }, { x: 1, y: 1 }]) === 0, "Degenerate polygon area must be 0");
});

runCase("06_normalize_ccw_and_immutability", () => {
  const cw = [{ x: 0, y: 0 }, { x: 0, y: 5 }, { x: 5, y: 5 }, { x: 5, y: 0 }];
  const norm = cad.normalizeCCW(cw);
  assert(cad.polygonArea(norm) > 0, `Expected positive area after normalizeCCW, got ${cad.polygonArea(norm)}`);
  assert(cad.polygonArea(cw) < 0, "normalizeCCW must not mutate input array");
});

runCase("07_polygon_centroid_rect_and_triangle", () => {
  const c1 = cad.centroid(rect(2, 4, 6, 8));
  assert(approx(c1.x, 5) && approx(c1.y, 8), `Rect centroid mismatch: ${JSON.stringify(c1)}`);
  const c2 = cad.centroid([{ x: 0, y: 0 }, { x: 6, y: 0 }, { x: 0, y: 3 }]);
  assert(approx(c2.x, 2) && approx(c2.y, 1), `Triangle centroid mismatch: ${JSON.stringify(c2)}`);
});

runCase("08_point_in_polygon_interior_exterior_and_boundary", () => {
  const lShape = [
    { x: 0, y: 0 }, { x: 4, y: 0 }, { x: 4, y: 2 },
    { x: 2, y: 2 }, { x: 2, y: 4 }, { x: 0, y: 4 },
  ];
  assert(cad.pointInPolygon({ x: 1, y: 1 }, lShape) === true, "Interior point should be true");
  assert(cad.pointInPolygon({ x: 3, y: 3 }, lShape) === false, "Concave notch exterior point should be false");
  assert(cad.pointInPolygon({ x: 2, y: 0 }, lShape) === true, "Edge boundary point should be true");
  assert(cad.pointInPolygon({ x: 2, y: 2 }, lShape) === true, "Reflex vertex should be true");
  assert(cad.pointInPolygon({ x: -1, y: 2 }, lShape) === false, "Outside point should be false");
});

runCase("09_convex_hull_collinear_and_duplicates", () => {
  const pts = [
    { x: 0, y: 0 }, { x: 1, y: 0 }, { x: 2, y: 0 }, { x: 2, y: 0 },
    { x: 2, y: 1 }, { x: 2, y: 2 }, { x: 1, y: 1 }, { x: 1, y: 2 },
    { x: 0, y: 2 }, { x: 0, y: 1 }, { x: 0, y: 0 },
  ];
  const hull = cad.convexHull(pts);
  assert(hull.length === 4, `Expected 4 hull corners without collinear/dup points, got ${hull.length}`);
  assert(approx(cad.polygonArea(hull), 4), `Expected CCW hull area 4, got ${cad.polygonArea(hull)}`);
});

runCase("10_clip_convex_partial_overlap", () => {
  const a = rect(0, 0, 4, 4);
  const b = rect(2, 1, 4, 4);
  const clipped = cad.clipConvex(a, b);
  assert(clipped.length === 4, `Expected 4 vertices, got ${clipped.length}`);
  assert(approx(cad.polygonArea(clipped), 6), `Expected area 6, got ${cad.polygonArea(clipped)}`);
});

runCase("11_clip_convex_disjoint_and_containment", () => {
  const a = rect(0, 0, 2, 2);
  const far = rect(10, 10, 2, 2);
  const big = rect(-5, -5, 20, 20);
  assert(cad.clipConvex(a, far).length === 0, "Disjoint clip must return []");
  const inside = cad.clipConvex(a, big);
  assert(approx(cad.polygonArea(inside), 4), `Contained clip area mismatch: ${cad.polygonArea(inside)}`);
});

runCase("12_clip_convex_rotated_square", () => {
  const sq = rect(-1, -1, 2, 2); // area 4, centered at origin
  const rot = cad.transform(sq, { angleDeg: 45 });
  const oct = cad.clipConvex(sq, rot);
  const expected = 8 * (Math.SQRT2 - 1); // 4 * (2*sqrt(2) - 2) ~= 3.3137085
  assert(oct.length === 8, `Expected 8-vertex octagon, got ${oct.length}`);
  assert(approx(cad.polygonArea(oct), expected, 1e-3), `Expected octagon area ${expected}, got ${cad.polygonArea(oct)}`);
});

runCase("13_affine_transform_pivot_scale_rotate_translate", () => {
  const p = [{ x: 2, y: 1 }];
  // pivot (1,1): local=(1,0) -> scale(2,1)=(2,0) -> rot 90 CCW=(0,2) -> +pivot=(1,3) -> +translate(5,-2)=(6,1)
  const out = cad.transform(p, { px: 1, py: 1, sx: 2, sy: 1, angleDeg: 90, tx: 5, ty: -2 });
  assert(approx(out[0].x, 6) && approx(out[0].y, 1), `Unexpected transform output: ${JSON.stringify(out[0])}`);
});

runCase("14_boolean_intersect_area_and_vertices", () => {
  cad.deserialize(JSON.stringify({ shapes: [] }));
  cad.addShape("r1", rect(0, 0, 10, 10));
  cad.addShape("r2", rect(5, 5, 10, 10));
  const res = cad.applyBoolean("r1", "r2", "intersect", "r_int");
  assert(approx(res.area, 25, 1e-2), `Expected intersect area 25, got ${res.area}`);
  const stored = cad.getShape("r_int");
  assert(stored && approx(cad.polygonArea(stored.pts), 25, 1e-2), "Stored intersect shape area mismatch");
});

runCase("15_boolean_union_area_conservation", () => {
  cad.deserialize(JSON.stringify({ shapes: [] }));
  cad.addShape("u1", rect(0, 0, 10, 10));
  cad.addShape("u2", rect(5, 5, 10, 10));
  const res = cad.applyBoolean("u1", "u2", "union", "u_out");
  assert(approx(res.area, 175, 1e-2), `Expected union area 175, got ${res.area}`);
  const stored = cad.getShape("u_out");
  assert(stored && stored.pts.length >= 6, `Expected concave union polygon (>=6 verts), got ${stored?.pts?.length}`);
});

runCase("16_boolean_diff_l_shape_and_disjoint", () => {
  cad.deserialize(JSON.stringify({ shapes: [] }));
  cad.addShape("d1", rect(0, 0, 10, 10));
  cad.addShape("d2", rect(5, 5, 10, 10));
  cad.addShape("d3", rect(50, 50, 5, 5));
  const diff1 = cad.applyBoolean("d1", "d2", "diff", "d_l");
  assert(approx(diff1.area, 75, 1e-2), `Expected L-shape diff area 75, got ${diff1.area}`);
  const diff2 = cad.applyBoolean("d1", "d3", "diff", "d_same");
  assert(approx(diff2.area, 100, 1e-2), `Expected disjoint diff area 100, got ${diff2.area}`);
});

runCase("17_boolean_rotated_convex_polygons", () => {
  cad.deserialize(JSON.stringify({ shapes: [] }));
  const sq = rect(-2, -2, 4, 4); // area 16
  const dia = cad.transform(sq, { angleDeg: 45 }); // area 16
  cad.addShape("sq", sq);
  cad.addShape("dia", dia);
  const rInt = cad.applyBoolean("sq", "dia", "intersect", "b_int");
  const rUni = cad.applyBoolean("sq", "dia", "union", "b_uni");
  const rDif = cad.applyBoolean("sq", "dia", "diff", "b_dif");
  const expectedInt = 32 * (Math.SQRT2 - 1);
  assert(approx(rInt.area, expectedInt, 1e-2), `Rotated intersect area mismatch: ${rInt.area}`);
  assert(approx(rUni.area, 32 - expectedInt, 1e-2), `Rotated union area mismatch: ${rUni.area}`);
  assert(approx(rDif.area, 16 - expectedInt, 1e-2), `Rotated diff area mismatch: ${rDif.area}`);
});

runCase("18_undo_redo_stack_and_invalidation", () => {
  cad.deserialize(JSON.stringify({ shapes: [] }));
  cad.addShape("s1", rect(0, 0, 2, 2));
  cad.addShape("s2", rect(3, 3, 2, 2));
  assert(cad.listShapes().length === 2, "Expected 2 shapes");
  assert(cad.undo() === true && cad.getShape("s2") === null && cad.getShape("s1") !== null, "Undo failed");
  assert(cad.redo() === true && cad.getShape("s2") !== null, "Redo failed");
  assert(cad.undo() === true, "Second undo failed");
  cad.addShape("s3", rect(6, 6, 2, 2));
  assert(cad.redo() === false, "Redo stack must clear after new mutation");
  assert(cad.getShape("s3") !== null && cad.getShape("s2") === null, "Expected s1+s3 after branch mutation");
});

runCase("19_svg_export_validity", () => {
  cad.deserialize(JSON.stringify({ shapes: [] }));
  cad.addShape("svg_box", rect(10, 20, 30, 40), { fill: "#38bdf8", stroke: "#0284c7" });
  const svg = cad.exportSVG();
  assert(typeof svg === "string", "exportSVG must return string");
  assert(svg.includes("<svg") && svg.includes("http://www.w3.org/2000/svg") && svg.includes("</svg>"), "Invalid SVG wrapper");
  assert(/<polygon\b[^>]*points="[^"]*\d/.test(svg), "Missing <polygon points=...> in exported SVG");
});

runCase("20_serialize_deserialize_roundtrip", () => {
  cad.deserialize(JSON.stringify({ shapes: [] }));
  cad.addShape("p1", rect(1, 2, 5, 6), { fill: "#10b981", stroke: "#047857" });
  cad.addShape("p2", [{ x: 0, y: 0 }, { x: 4, y: 0 }, { x: 2, y: 3 }], { fill: "#f59e0b" });
  const snap = cad.serialize();
  assert(typeof snap === "string" && snap.length > 10, "serialize must return JSON string");
  cad.deserialize(JSON.stringify({ shapes: [] }));
  assert(cad.listShapes().length === 0, "Scene should be empty before restore");
  cad.deserialize(snap);
  assert(cad.listShapes().length === 2, "Expected 2 shapes after deserialize");
  assert(approx(cad.polygonArea(cad.getShape("p1").pts), 30), "Restored p1 area mismatch");
  assert(approx(cad.polygonArea(cad.getShape("p2").pts), 6), "Restored p2 area mismatch");
});

const passed = results.filter((r) => r.passed).length;
const payload = { passed, total: results.length, test_cases: results };
if (process.env.BENCHCRAFT_RESULT_FILE) {
  fs.writeFileSync(process.env.BENCHCRAFT_RESULT_FILE, JSON.stringify(payload, null, 2), "utf8");
}
console.log("BENCHCRAFT_RESULT_JSON:" + JSON.stringify(payload));
process.exit(passed === results.length ? 0 : 1);
