import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const entry = process.env.BENCHCRAFT_ENTRYPOINT || "index.html";
const htmlPath = path.resolve(process.cwd(), entry);
const html = fs.existsSync(htmlPath) ? fs.readFileSync(htmlPath, "utf8") : "";
const lower = html.toLowerCase();

const scriptMatch = html.match(/<script\b[^>]*>([\s\S]*?)<\/script>/i);
const scriptCode = scriptMatch ? scriptMatch[1] : "";

function runHeadlessSim() {
  if (!scriptCode.trim()) return { ok: false, drawCalls: 0, framesRun: 0, err: "No inline <script>" };
  let drawCalls = 0;
  let rafQueue = [];
  const makeCtx = () => ({
    setTransform() {},
    clearRect() { drawCalls++; },
    fillRect() { drawCalls++; },
    strokeRect() { drawCalls++; },
    beginPath() {},
    moveTo() {},
    lineTo() {},
    arc() {},
    fill() { drawCalls++; },
    stroke() { drawCalls++; },
    save() {},
    restore() {},
    translate() {},
    rotate() {},
    fillStyle: "#000",
    strokeStyle: "#000",
    lineWidth: 1,
  });

  const elements = new Map();
  const makeEl = (id = "") => {
    if (id && elements.has(id)) return elements.get(id);
    const el = {
      id,
      value: id.includes("rest") ? "42" : id.includes("grav") ? "600" : "0",
      textContent: "",
      width: 800,
      height: 500,
      listeners: {},
      onclick: null,
      getContext: () => makeCtx(),
      getBoundingClientRect: () => ({ left: 0, top: 0, width: 800, height: 500 }),
      addEventListener(evt, fn) { this.listeners[evt] = fn; },
    };
    if (id) elements.set(id, el);
    return el;
  };

  // Pre-seed known IDs referenced in common scripts
  for (const k of ["gravity", "restitution", "pause", "pauseBtn", "reset", "resetBtn", "canvas", "c", "stats", "hud", "info", "gVal", "rVal"]) {
    makeEl(k);
  }

  const sandbox = {
    Math, Number, String, Boolean, Array, Object, Date, JSON, parseInt, parseFloat, isNaN, isFinite,
    console,
    performance: { now: (() => { let t = 1000; return () => (t += 16.6); })() },
    requestAnimationFrame: (fn) => { rafQueue.push(fn); return rafQueue.length; },
    cancelAnimationFrame: () => {},
    document: {
      getElementById: (id) => makeEl(id),
      querySelector: () => makeEl(),
      querySelectorAll: () => [],
    },
    window: null,
  };
  sandbox.window = {
    devicePixelRatio: 2,
    innerWidth: 800,
    innerHeight: 500,
    addEventListener: () => {},
    requestAnimationFrame: sandbox.requestAnimationFrame,
  };

  try {
    vm.runInNewContext(scriptCode, sandbox, { timeout: 1000 });
    let framesRun = 0;
    let t = 1016.6;
    for (let i = 0; i < 60 && rafQueue.length > 0; i++) {
      const batch = rafQueue.splice(0, rafQueue.length);
      for (const fn of batch) {
        fn(t);
        framesRun++;
      }
      t += 16.6;
    }
    return { ok: true, drawCalls, framesRun, err: "" };
  } catch (err) {
    return { ok: false, drawCalls, framesRun: 0, err: String(err) };
  }
}

const sim = runHeadlessSim();

const checks = [
  { name: "01_single_file_html_non_empty", fn: () => html.length > 800 && lower.includes("<!doctype html"), msg: "Missing single-file HTML doctype/content" },
  { name: "02_has_canvas_and_inline_style_script", fn: () => lower.includes("<canvas") && lower.includes("<style") && scriptCode.length > 300, msg: "Missing <canvas>, <style>, or inline <script>" },
  { name: "03_zero_external_physics_or_cdn", fn: () => !/(matter\.min|matter-js|box2d|planck|rapier|cdn\.jsdelivr|unpkg\.com|<script[^>]+src=)/i.test(html), msg: "External script or physics library detected" },
  { name: "04_valid_js_syntax", fn: () => { new vm.Script(scriptCode); return true; }, msg: "Inline script syntax error" },
  { name: "05_hidpi_device_pixel_ratio", fn: () => /devicePixelRatio/i.test(html), msg: "Missing devicePixelRatio HiDPI scaling" },
  { name: "06_gravity_range_slider", fn: () => /type=["']range["']/i.test(html) && /gravity/i.test(html), msg: "Missing gravity range slider" },
  { name: "07_restitution_range_slider", fn: () => /type=["']range["']/i.test(html) && /restitution|bounce/i.test(html), msg: "Missing restitution range slider" },
  { name: "08_pause_resume_control", fn: () => /pause/i.test(html) && /(button|onclick|addEventListener)/i.test(html), msg: "Missing Pause/Resume control" },
  { name: "09_reset_clear_control", fn: () => /reset|clear/i.test(html) && /(button|onclick|addEventListener)/i.test(html), msg: "Missing Reset control" },
  { name: "10_supports_circles", fn: () => /circle/i.test(html) && /\.arc\s*\(/i.test(html), msg: "Missing circle rigid body rendering" },
  { name: "11_supports_polygons_or_boxes", fn: () => /(poly|rect|box|vertices)/i.test(html) && /(fillRect|lineTo)/i.test(html), msg: "Missing polygon/box rigid body rendering" },
  { name: "12_rotational_inertia_dynamics", fn: () => /(inertia|invInertia)/i.test(html) && /(angularVel|omega|angle)/i.test(html), msg: "Missing rotational inertia or angular dynamics" },
  { name: "13_collision_impulse_solver", fn: () => /(impulse|resolveCollision)/i.test(html) && /(velAlongNormal|vn|dot)/i.test(html), msg: "Missing normal impulse solver" },
  { name: "14_positional_penetration_correction", fn: () => /(penetration|overlap)/i.test(html) && /(corr|percent|slop|correction)/i.test(html), msg: "Missing Baumgarte/positional penetration correction" },
  { name: "15_pointer_spawn_and_drag", fn: () => /(pointerdown|mousedown)/i.test(html) && /(pointermove|mousemove)/i.test(html) && /(pointerup|mouseup)/i.test(html), msg: "Missing complete pointer down/move/up drag interaction" },
  { name: "16_static_slope_and_floor_colliders", fn: () => /(slope|ramp)/i.test(html) && /(floor|ground|H\s*-)/i.test(html), msg: "Missing static slope/ramp and floor colliders" },
  { name: "17_headless_vm_runs_60_frames_cleanly", fn: () => sim.ok && sim.framesRun >= 30 && sim.drawCalls > 100, msg: `Headless simulation failed: ${sim.err} (frames=${sim.framesRun}, draws=${sim.drawCalls})` },
  { name: "18_live_stats_or_fps_hud", fn: () => /(fps|bodies)/i.test(html), msg: "Missing live body count or FPS HUD" },
];

const test_cases = checks.map((c) => {
  const t0 = performance.now();
  let passed = false;
  let message = "";
  try {
    passed = Boolean(c.fn());
    if (!passed) message = c.msg;
  } catch (err) {
    passed = false;
    message = String(err);
  }
  return {
    name: c.name,
    passed,
    duration_ms: Number((performance.now() - t0).toFixed(2)),
    message,
  };
});

const passed = test_cases.filter((c) => c.passed).length;
const total = test_cases.length;
const report = { passed, total, test_cases };

if (process.env.BENCHCRAFT_RESULT_FILE) {
  fs.writeFileSync(process.env.BENCHCRAFT_RESULT_FILE, JSON.stringify(report), "utf8");
}
console.log(`BENCHCRAFT_RESULT_JSON:${JSON.stringify(report)}`);
process.exit(passed === total ? 0 : 1);
