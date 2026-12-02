# Task: Single-File 2D Vector CAD & Polygon Geometry Studio (`index.html`)

## Background
Build a self-contained, single-file interactive **2D Vector CAD & Polygon Geometry Studio** in `index.html` (zero external CDN links, `< 200 KB`, no `eval` or `new Function`). The application must pair a clean interactive CAD canvas/SVG workspace with a deterministic computational geometry kernel exposed on `window.__CAD__`.

## UI Requirements
- Clean CAD viewport with coordinate grid, snap-to-grid toggle, and live cursor `(x, y)` readout.
- Toolbar supporting:
  - Add Rectangle / Regular Polygon / Freehand Polygon
  - Boolean Operations: **Union**, **Intersect**, **Diff**
  - **Convex Hull**
  - **Rotate / Scale** transform controls
  - **Undo / Redo**
  - **Export SVG**
  - Dark / Light theme toggle and shape inspector list showing ID, vertex count, and area.

## Deterministic Geometry Kernel API (`window.__CAD__`)
All points use `{ x: number, y: number }` in standard right-handed Cartesian coordinates (CCW = positive signed area).

1. **`polygonArea(pts)`**: Signed shoelace area (`> 0` for CCW, `< 0` for CW, `0` for `< 3` points).
2. **`normalizeCCW(pts)`**: Returns a new array of `{x, y}` points oriented CCW (`polygonArea >= 0`).
3. **`centroid(pts)`**: Area-weighted polygon centroid `{ x, y }` (falls back to vertex average if degenerate).
4. **`pointInPolygon(pt, pts)`**: Returns `boolean` — `true` if `pt` is strictly inside OR on the boundary (edges/vertices) of `pts`, `false` otherwise.
5. **`convexHull(pts)`**: Andrew's monotone chain returning CCW hull vertices with collinear interior points and duplicate points removed.
6. **`clipConvex(subjectPts, clipPts)`**: Sutherland-Hodgman clipping of `subjectPts` against a convex clip polygon `clipPts`, returning CCW polygon vertices or `[]` if empty/disjoint.
7. **`transform(pts, { tx = 0, ty = 0, angleDeg = 0, sx = 1, sy = 1, px = 0, py = 0 })`**: Applies scale `(sx, sy)` around pivot `(px, py)`, then CCW rotation by `angleDeg` around `(px, py)`, then translation `(tx, ty)`.
8. **Scene & State Management**:
   - `addShape(id, pts, style?)`: Adds or replaces shape `id` (normalizing `pts` to CCW), pushes undo state, clears redo stack, returns stored shape.
   - `getShape(id)`: Returns shape `{ id, pts, style, ... }` or `null`.
   - `listShapes()`: Returns array of all shapes currently in the scene.
   - `applyBoolean(idA, idB, op, outId)` where `op` is `'intersect' | 'union' | 'diff'`: Computes exact 2D boolean result for convex polygons and axis-aligned rectangles, stores non-empty result under `outId` (pushing undo state and clearing redo stack), and returns `{ id: outId, op, area, polygons, shape }`.
   - `undo()` / `redo()`: Restores previous/next scene snapshot; returns `true` if applied, `false` if stack empty. Any new mutation clears the redo stack.
   - `exportSVG()`: Returns a valid standalone `<svg xmlns="http://www.w3.org/2000/svg" ...>` string with `<polygon>` elements for all shapes.
   - `serialize()` / `deserialize(jsonStr)`: Round-trips the scene state to/from JSON.

## Verification
Run `node tests/verify_cad.mjs` — all 20 automated checks must pass.
