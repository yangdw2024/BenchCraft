# Task: Single-File HTML Procedural Node-Based Image & Shader Graph Studio

## Objective

Build a self-contained, single-file HTML5 **Procedural Node-Based Image & Shader Graph Studio** (`index.html`, **zero external CDN links**, **< 200 KB**, **no `eval` or `new Function`**) combining:
1. A genuinely interactive visual node-graph editor (draggable nodes, cubic Bezier connection wires, port-to-port wiring, live 2D procedural preview `<canvas>`, node parameter inspector, built-in presets, Undo/Redo, and JSON export/import).
2. A deterministic headless-testable DAG evaluation & pixel-kernel engine exposed on `window.__NODEGRAPH__`.

Your artifact will be verified by `node tests/verify_nodegraph.mjs` across 22 automated tests in a sandboxed Node `vm` environment.

---

## Deterministic Pixel Buffer & Coordinate Contract

- Every evaluated image buffer has the shape:
  ```js
  { width: number, height: number, data: Float32Array } // data.length === width * height * 4
  ```
- Channels are RGBA floating-point values clamped to `[0, 1]`. Pixel `(x, y)` starts at index `(y * width + x) * 4`.
- Normalized UV coordinates for pixel `(x, y)` (`0 <= x < width`, `0 <= y < height`):
  - `u = width > 1 ? x / (width - 1) : 0`
  - `v = height > 1 ? y / (height - 1) : 0`
- Unconnected input ports default to opaque black `(0, 0, 0, 1)`.

---

## Required Node Types, Ports & Exact Formulas

| Node Type | Input Ports | Parameters & Defaults | Pixel Semantics |
|-----------|-------------|-----------------------|-----------------|
| `ConstantColor` | *(none)* | `{ r: 0.5, g: 0.5, b: 0.5, a: 1.0 }` | Every pixel = `(clamp01(r), clamp01(g), clamp01(b), clamp01(a))` |
| `Checkerboard` | *(none)* | `{ scale: 8 }` (`>= 1`) | `cx = Math.floor(x / scale)`, `cy = Math.floor(y / scale)`; `val = ((cx + cy) & 1) === 0 ? 1 : 0`; output `(val, val, val, 1)` |
| `Gradient` | *(none)* | `{ direction: "x" }` (`"x" \| "y" \| "radial"`) | `"x"`: `t = u`; `"y"`: `t = v`; `"radial"`: `t = clamp01(1 - Math.hypot(u - 0.5, v - 0.5) * 2)`; output `(t, t, t, 1)` |
| `ValueNoise` | *(none)* | `{ seed: 1337, scale: 8 }` | Deterministic 2D integer-hashed value noise at `(x / scale, y / scale)` with smoothstep bilinear interpolation; output `(val, val, val, 1)` in `[0, 1]` |
| `MathOp` | `in` | `{ op: "invert", param: 0.5 }` (`"add" \| "mul" \| "invert" \| "threshold"`) | Per RGB channel (preserving input alpha): `"add"`: `clamp01(c + param)`, `"mul"`: `clamp01(c * param)`, `"invert"`: `clamp01(1 - c)`, `"threshold"`: `c >= param ? 1 : 0` |
| `Blend` | `a`, `b` | `{ mode: "mix", factor: 0.5 }` (`"multiply" \| "screen" \| "overlay" \| "mix"`) | Let `f = clamp01(factor)`. RGB: `"mix"`: `lerp(a, b, f)`; `"multiply"`: `lerp(a, a * b, f)`; `"screen"`: `lerp(a, 1 - (1 - a) * (1 - b), f)`; `"overlay"`: `m = a < 0.5 ? 2*a*b : 1 - 2*(1-a)*(1-b)`, then `lerp(a, m, f)`. Alpha: `clamp01(lerp(aa, ab, f))` |
| `Blur3x3` | `in` | `{ kernel: "gaussian" }` (`"gaussian" \| "box"`) | 3x3 convolution with clamped borders (`clamp(x+dx, 0, w-1)`): `"gaussian"` weights `[[1,2,1],[2,4,2],[1,2,1]] / 16`, `"box"` weights all `1/9`, convolving RGBA independently |
| `SobelEdge` | `in` | `{ strength: 1.0 }` | Convert input to luminance `L = 0.299*r + 0.587*g + 0.114*b` with clamped borders; apply Sobel `Gx = [[-1,0,1],[-2,0,2],[-1,0,1]]`, `Gy = [[-1,-2,-1],[0,0,0],[1,2,1]]`; `mag = clamp01(Math.hypot(gx, gy) * strength)`; output `(mag, mag, mag, 1)` |
| `Output` | `in` | `{}` | Pass-through buffer of `in` (or opaque black if unconnected) |

---

## `window.__NODEGRAPH__` Kernel API

All methods MUST exist on `window.__NODEGRAPH__`:

- `addNode(id, type, params = {}, pos = { x: 0, y: 0 })`: Adds node; throws `Error` on duplicate `id` or unknown `type`.
- `removeNode(id)`: Removes node and all incident edges, marks downstream dependents dirty; returns `true` if removed else `false`.
- `updateParams(id, patch)`: Shallow-merges `patch` into node params; marks **only `id` and its transitive downstream dependents** dirty (upstream & unrelated sibling nodes remain clean!); throws `Error` if `id` does not exist.
- `connect(fromId, toId, toPort = "in")`: Validates both nodes exist and `toPort` is valid for `toId`'s type. **MUST throw `Error` on self-loops (`fromId === toId`) and any direct or transitive cycle.** Replaces any prior edge to `(toId, toPort)`, marks `toId` and its transitive downstream dependents dirty (leaving `fromId` clean!).
- `disconnect(fromId, toId, toPort = "in")`: Removes matching edge and marks `toId` + transitive downstream dirty; returns `true` if removed else `false`.
- `evaluate(outputId, width, height)`:
  - Evaluates the subgraph feeding `outputId` at resolution `width x height` and returns `{ width, height, data: Float32Array }`.
  - **Lazy Dirty-Propagation Cache**:
    - If a node is NOT dirty AND its cached buffer matches `(width, height)`, return its cached buffer immediately **without** executing the node kernel or re-evaluating its upstream inputs.
    - Calling `evaluate()` twice with no mutations MUST execute **0** additional node evaluations.
    - Mutating a downstream node (e.g. `Blur3x3`) MUST NOT re-execute cached upstream nodes (e.g. `Checkerboard`).
    - In a diamond DAG (`A -> B`, `A -> C`, `B,C -> D`), `A` MUST execute at most once per dirty invalidation.
    - Changing `(width, height)` re-evaluates nodes whose cached dimensions differ.
- `getEvalCounts()`: Returns a plain object `{ [nodeId]: count }` of cumulative kernel executions per node.
- `resetEvalCounts()`: Resets all counters to `0` (does **not** invalidate cached buffers).
- `getNode(id)`, `listNodes()`, `listEdges()`: Inspection helpers returning current graph state.
- `undo()` / `redo()`: Restores previous/next graph snapshot (nodes, params, edges, positions) and returns `true` if applied else `false`. Any new mutation clears the redo stack.
- `serialize()`: Returns a JSON string encoding the graph (`nodes`, `edges`).
- `deserialize(jsonStr)`: Validates JSON and acyclicity (throws `Error` on invalid JSON, unknown node type, or cycle), replaces graph, clears undo/redo history and caches.

---

## Constraints

- **Single file**: Everything in `index.html` (inline CSS + JS), **< 200 KB**.
- **Zero external links**: No external `<script src="http...">` or `<link href="http...">`.
- **Safe JS**: No `eval(...)` or `new Function(...)`.
- **Interactive UI**: Must include a live `<canvas>` preview, interactive draggable node graph with cubic Bezier edges, inspector panel for editing node params, preset loader, Undo/Redo buttons, and JSON export/import modal or panel.
