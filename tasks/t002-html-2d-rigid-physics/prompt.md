# BenchCraft Official Task T-002: 单文件 HTML 2D 刚体碰撞物理沙盒

## 1. 任务目标与硬性约束
- 仅输出**单个独立的 `index.html`** 文件（内联 `<style>` 与 `<script>`）。
- **严禁**引入任何外部物理库或 CDN（如 Matter.js、Box2D、Planck.js、Rapier、unpkg、jsdelivr）。

## 2. 物理引擎与功能要求
1. **刚体类型与动力学**：
   - 同时支持**圆形**与**凸多边形/矩形**刚体；
   - 包含重力加速度、质心速度、转动惯量（`inertia`）、角速度（`angularVel`）与朝向角（`angle`）。
2. **碰撞检测与冲量响应**：
   - 实现法向冲量解算（含弹性恢复系数 `restitution`）、切向库仑摩擦与 **位置穿透修正（Positional Correction）**；
   - 包含静态斜坡（ramp/slope）与四周边界墙/地面碰撞，12 个以上刚体稳定堆叠不穿模、不飞出画布。
3. **高清渲染与交互**：
   - 必须适配 `window.devicePixelRatio` 高分屏渲染；
   - 支持点击画布生成新刚体、按住拖拽并抛掷刚体；
   - 界面提供**重力滑块**（`type="range"`）、**弹性滑块**、**Pause/Resume** 按钮、**Reset** 按钮及实时刚体数/FPS HUD；
   - 内联 `<script>` 必须在无浏览器 DOM 报错下正常初始化并进入 `requestAnimationFrame` 主循环。
