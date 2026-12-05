# 航线规划三维场景：高斯浏览交互操控与模型效果控制需求及改造规格书

| 文档属性     | 内容                                                                                                                                                                                                                                                                                                           |
| -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| **目标工程** | `E:\Geosv_space\uav-front-end\apps\uav-ui`（Vue 3.5 + TypeScript 5.6 + Vite 8 + Element Plus + PlayCanvas `2.17.1`）<br/>*注：`apps/uav-editor` 为早期 iframe 壳子，实际航线规划三维编辑器与业务 UI 均运行在 `apps/uav-ui/src/playcanvas/` 与 `apps/uav-ui/src/views/editor/`*                                                            |
| **参考基线** | `E:\Geosv_space\ply_pcd` 项目「高斯浏览」模块（PlayCanvas `2.24.2`）                                                                                                                                                                                                                                                     |
| **核心约束** | 1. **保持 `uav-ui` 现有 Y-Up 坐标系不变**；<br/>2. **保留 `OrbitCameraComponent` / `InputController` 公共契约与既有业务能力**（`orbit`/`first-person` 双模式、正交/透视、六向视图锁定、`AxisGizmo`、`RouteModule`/`LedgerModule`/`BaseDrawTool` 聚焦动画、`ObjectEditorModule` 与 `ToolManager` 互斥、`PictureInPicture` 焦点切换、右键航点/台账上下文菜单），采取**精准增量升级**而非推倒重来 |
| **文档性质** | **唯一交付文档**（融合产品需求 + `uav-ui` 现状盘点 + 引擎升级与补丁迁移 + 已验算核心代码 + 分场景验收标准）                                                                                                                                                                                                                                           |

> **说明口径**：本文档已对照 `uav-ui`、`ply_pcd` 及本机 `playcanvas@2.17.1 / 2.24.2` 源码完成双轮交叉核验，明确区分 **「uav-ui 现状」**、**「ply_pcd 源实现」**、**「目标增量改进」** 与 **「真机实测验收项」**。

---

## 一、现状盘点与本期目标

### 1.1 `apps/uav-ui` 已有三维能力（必须保留并兼容）

1. **键鼠与双模式导航（`OrbitCameraComponent.ts` + `InputController.ts`）**：
   - 支持 `orbit`（默认：左键拖旋转、中键平移、右键弹出航点/台账上下文菜单）与 `first-person`（右键拖环视、左键留给工具/选点、中键平移）双模式；
   - 支持 `WASD / QE` 移动、`Shift`（当前 4x）、`+/-` 键调节 28 档离散速度（`0.025 ~ 5.0`）并由 `CameraMoveSpeedHud.vue` 弹出 2 秒 HUD；
   - 已具备输入框保护（`isEditableKeyboardTarget`）、UI 遮罩保护（`editorUiSelectors`）、工具/手柄互斥（`toolManager` / `ObjectEditorModule`）、画中画键盘焦点切换（`cameraKeyboardTarget`）与切窗防粘键（`blur` / `visibilitychange`）。
2. **高斯流式加载、多子场景与深度拾取**：
   - `GaussianModule.ts` 支持 `.ply`/`.spz` 与 `lod-meta.json` 流式 LOD 多模型加载、`GaussianHighlightLayer` 高亮层、`GaussianReferenceLayer` 校准参考层（私有层 + 独立相机合成）以及可中止加载；
   - `RouteCopyPreviewScene.ts` 创建独立 `pc.Application`（预算 400 万、DPR 上限 2）；
   - `PointPickerModule.ts` 已开启 `app.scene.gsplat.enableIds = true`，封装基于 `gaussian` 图层的队列化异步 GPU 深度拾取。
3. **场景通用设置面板（`GeneralSettingsPanel.vue` + `useEditorSceneSettings.ts`）**：
   - 已有天空盒/背景色、相机 FOV（`1~179°`）、室内/室外辅助图形尺寸，以及通过 `gsplat.setWorkBufferModifier` GLSL 实现的「高斯颜色设置」（色相、色调、色温、饱和度、亮度、黑点、白点、透明度）与本地持久化。
4. **定制正交 LOD 补丁（`patches/playcanvas@2.17.1.patch`）**：
   - 注册于根目录 `pnpm-workspace.yaml:11-12`，覆盖普通/调试/性能三个构建变体，修复轴测（正交）模式下流式高斯八叉树 LOD 距离计算与刷新判定。

### 1.2 与 `ply_pcd`「高斯浏览」的核心差距（本期改造范围）

| 能力域                  | `uav-ui` 现状不足                                                                                                                   | 本期升级目标                                                                                                                      |
| -------------------- | ------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| **PlayCanvas 版本与补丁** | 根目录安装 `2.17.1`，缺少 `antiAliasFilterSize`、`alphaClipForward`、`splatBudgetMode`、`minPixelSize`；且 3 处代码传入已废弃的 `highQualitySH: true` | 根目录精确锁定 **`playcanvas@2.24.2`**，**完整迁移两项正交 LOD 补丁**（含新版 `gsplat-world.js`），并清理 3 处 `highQualitySH`                          |
| **中键平移**             | `panByScreenDelta` 用物理像素 `graphicsDevice.height` 与 `targetDistance`（高分屏 DPR>1 偏慢、第一人称与阻尼期深度失配、不贴合模型表面）                          | 升级为 **CSS 像素 + 当前可见深度 + 高斯表面深度锚定平移（`createAnchoredPan`）**，单帧统一姿态消费防重复叠加                                                     |
| **滚轮缩放**             | 透视固定增益 `0.0012`、硬钳制 `minDistance=0.1` 贴近即卡死、无修饰键；`first-person` 滚轮用于调速                                                          | 升级为 **距离自适应增益 + 指数阻尼（速率常数 16）+ 透视近距剩余位移前推 + 近距（`<8`）后退距离补偿 + `Shift` 2.5x / `Alt` 0.25x**                                   |
| **WASD 与调速**         | `moveKeyboard` 仅水平 XOZ 移动；无真实深度测距自适应；`+/-` 为 28 档离散上限 `5.0x` 且不持久化；无顶栏拖拽调速 UI                                                   | 新增 **64×64 轻量深度探针 + 对数空间缓动** 自适应调速；第一人称沿视线 3D 飞行且世界方向归一化恒速；升级为 **`0.05x ~ 20x` 连续倍率持久化 + `Shift` 5x + 四通道调速 UI**            |
| **高斯画质与后处理**         | 未配置 `maxPixelRatio`、抗锯齿低通滤波、前向去噪、ToneMapping、曝光与 `CameraFrame` 完整生命周期；`nearClip: 1 / farClip: 5000` 易裁切                         | 补齐 **`app.scene.gsplat` 渲染参数 + `pc.CameraFrame` 高级调色**，按字段组拆分 `watch` 整合进 `GeneralSettingsPanel.vue`，与现有 GLSL 颜色修改器共存；优化裁剪面 |
| **点预算与性能监控**         | `GaussianModule` 每次加载流式模型强制覆写 `radialSorting=true` 与 `1200 万` 预算；`changePrecision()` 为空；无 GPU 推荐上限与统计显示                         | 拆分用户场景设置与流式加载策略；新增 **顶栏 20 区间刻度尺 + 硬件推荐上限 + `splatBudgetMode`/`lodRangeMin` 联动 + 缓冲精度实现 + 绘制统计**                            |

---

## 二、产品功能需求与参数规范

### 2.1 三维场景交互操控需求（兼容现有双模式与业务菜单）

#### 1. 鼠标交互与键位分工（严禁破坏航线选点与右键菜单）

| 模式                         | 左键拖拽                                        | 中键拖拽                                                                   | 右键                                                                   | 鼠标滚轮                                                                                            |
| -------------------------- | ------------------------------------------- | ---------------------------------------------------------------------- | -------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------- |
| **`orbit`（轨道模式，默认）**       | 保留现有：绕 `target` 轨道旋转（视图锁定时切为平移；工具/手柄激活时不触发） | **升级为深度锚定平移**：按下时异步拾取 `gaussian` 图层表面世界坐标，交接后按锚定平面跟手平移；等待期间先走 CSS 像素平移 | **保留现有**：触发航点 / 台账上下文菜单（绝不抢占）                                        | **升级为距离自适应惯性缩放**：近柔远快、贴近 `nearClip * 2` 自动平滑前推穿越、`<8` 后滚附带后退距离补偿；`Shift` 2.5x（优先） / `Alt` 0.25x |
| **`first-person`（第一人称漫游）** | **保留现有**：留给选点与绘图工具                          | 同上（深度锚定平移）                                                             | **保留现有分工**：按住拖拽原地环视（固定 `eye`、向右拖向右看、向下拖向下看、指数去抖且不叠双层阻尼）；单击不拖拽仍保留右键菜单 | **统一改为前后推进/拉远**（同上惯性缩放 + 自由前推；调速统一由顶栏速度按钮与 `+/-` 负责）*注：若业务确需保留第一人称滚轮调速，可作为独立开关项*                |

#### 2. 键盘漫游（增量升级 `InputController` + `OrbitCameraComponent.moveKeyboard`）

- **保留既有保护**：继续沿用 `isEditableKeyboardTarget`、`editorUiPointerActive`、`cameraKeyboardTarget === 'main-canvas'`、`toolManager` 与 `blur`/`visibilitychange` 防粘键逻辑。
- **飞行方向**：`orbit` 模式保持水平 XOZ 前后左右 + 世界 Y 轴 `E/Q` 升降；`first-person` 模式升级为 **`W/S` 沿相机真实视线 `getViewForward()` 飞行**、`A/D` 沿相机右轴平移、`E/Q` 沿世界 `+Y/-Y` 升降，**先合成世界位移方向向量再归一化**（确保带俯仰同按 `W+E` 与单键等速，接近抵消时做零向量保护）。
- **Shift 加速**：将当前 `Shift` 倍率由 `4x` 调整为 **`5x`** 与 `ply_pcd` 对齐。

---

### 2.2 自适应速度变化与多通道手动调速

#### 1. 真实深度自适应测距（独立 64×64 轻量探针，不与 `PointPickerModule` 抢队列）

- **探针规格**：使用 `new pc.Picker(app, 64, 64, true)`（**第 4 参 `depth = true` 必传**），**仅对 `gaussian` 图层执行 `prepare`**（避免命中 `environment` 层网格；校准模式下仅由活动模型驱动测距，不拾取 `GaussianReferenceLayer` 私有参考层），仅读屏中心 `(32, 32)` 单像素。
- **节流与冷却**：飞行节流 `350 ms`，滚轮前推 `250 ms`（绕过旋转冷却），主动旋转期间 `120 ms` 冷却暂停探测，单次并发锁防堆积。
- **对数空间非对称缓动**：`stepLogDistance(current, target, dt)` -- 下限 `0.2`，变远加速柔和（`rate = 1.35`）、逼近刹车果断（`rate = 2.2`），`dt` 限 `0.001 ~ 0.1 s`，吸附阈值 `0.005`，外层结束阈值 `0.006`。
- **后退与竞态保护**：倒飞或后滚时不仅 `allowShrink = false`，还须**取消已有收缩目标并递增请求代号 `probeGen`**；`await` 返回写状态前必须再次核对 `probeGen`、导航模式、阻塞状态与销毁状态。探针指向空白天空未命中时保持当前距离不变。

#### 2. 综合速度公式（复刻 `ply_pcd` `GaussianViewer` 手感）

统一定义 `navigationDistance`：透视轨道为 `distance`，正交模式为 `orthoHeight`，第一人称为 `firstPersonOrbitDistance`。
令 $b = \max(0.35 \cdot \min(\text{sceneSize},\ \text{smoothedDistance} ?? \text{navigationDistance}),\ 1.0)$，$f = \min(b,\ 2.5)$，$u = \text{userSpeedFactor} \in [0.05,\ 20]$，$n = \text{navigationScale}$（常规 `1`，精细模式状态入口如后续对准/微调模式 `< 1`）：

$$\text{flySpeed} = \begin{cases} f \cdot n \cdot u & (n < 1) \\ \left[f + (b - f) \cdot \min\left(1,\ \frac{u - 0.04}{0.96}\right)\right] \cdot n \cdot u & (n \ge 1) \end{cases}$$

- **按键加速**：按住 `Shift` 时再乘 `5`。
- **派生系数**：非锚定像素平移倍率 `pointerScale = clamp(n * u, 0.05, 2)`（**深度锚定平移按真实世界平面跟手，不乘 `pointerScale`**）；滚轮倍率 `wheelScale = clamp(sqrt(n * u), 0.15, 1.5)`（先乘 `wheelScale` 再将滚轮队列限幅至 `±500`）。

#### 3. 四通道手动调速（统一入口、统一手感、持久化）

统一采用连续倍率 **`0.05x ~ 20x`**（默认 `1.0x`，持久化至 `localStorage`），**四种入口全部调用同一个 `setSpeedFactor` setter 并触发 `CAMERA_MOVE_SPEED_CHANGED_EVENT` 刷新 `CameraMoveSpeedHud.vue`**（避免外层组件再绑一套全局 `keydown` 导致一次按键触发两次）：

1. **顶栏「速度」按钮左右拖拽**：`pointermove` 实时生效，统一选用 `ViewerView` 指数曲线 `startFactor * 1.5^(dx / 60)`（*注：`ply_pcd` 公共组件 `ViewportPerfControls` 为 `2^(dx/80)` / 滚轮 `1.15` / 快捷键 `1.25`，本期统一采用 `ViewerView` 手感避免混用*）；格式化为 `<1` 两位小数（`0.25x`）、`1~9.9` 一位小数（`1.5x`）、`>=10` 取整（`12x`）。
2. **悬停滚轮微调**：悬停速度按钮滚动滚轮，单次 `× 1.25` 或 `÷ 1.25`。
3. **双击复位**：双击速度按钮恢复 `1.0x`。
4. **键盘 `+/-` 快捷键**：复用 `InputController` 现有 `+/-` 监听，单次 `× 1.5` 或 `÷ 1.5`。

---

### 2.3 高斯模型效果与性能控制（整合进 `GeneralSettingsPanel.vue` 与 `BasicToolbar.vue`）

> **与现有「高斯颜色设置」的关系**：`useEditorSceneSettings.ts` 现有的 GLSL `setWorkBufferModifier`（色相/色调/色温/饱和度/亮度/黑白点/透明度）作用于单个高斯实体数据缓冲；本期新增的 `app.scene.gsplat` 参数与 `pc.CameraFrame` 后处理作用于全局抗锯齿、去噪、色调映射、高光/阴影与 CAS 锐化（**注意：`CameraFrame` 影响主相机最终成图，包含航线、手柄与覆盖层；不会自动挂载到画中画或参考层独立相机**）。两套能力保留并存，统一收口到 `useEditorSceneSettings.ts` 与 `GeneralSettingsPanel.vue`。

#### 唯一权威参数规格表

| 分组                                | 参数项                         | 默认值                             | UI 范围 / 步进                                     | Setter 限幅                | 联动与说明                                                                                            |
| --------------------------------- | --------------------------- | ------------------------------- | ---------------------------------------------- | ------------------------ | ------------------------------------------------------------------------------------------------ |
| **画面效果**（6 项可重置）                  | 色调映射 `toneMapping`          | `'neutral'`                     | `neutral` / `agx` / `filmic` / `aces` / `none` | 枚举回退 `neutral`           | `none` 时关闭 `gsplat.useTonemap` 并将 `CameraFrame` 切为 `TONEMAP_LINEAR`                              |
|                                   | 曝光度 `exposure`              | `0.92`                          | `0.50 ~ 1.50` / `0.02`                         | `0.2 ~ 2.0`              | `toneMapping === 'none'` 时对高斯不生效，UI 置灰并提示                                                        |
|                                   | 抗锯齿补偿 `antiAlias`           | `'on'`                          | `on`(true) / `auto`(undefined) / `off`(false)  | 枚举回退 `on`                | 抑制树冠与远景细碎点发白                                                                                     |
|                                   | 滤波柔和度 `antiAliasFilterSize` | `0.15`                          | `0.05 ~ 0.40` / `0.05`                         | `0.05 ~ 0.50`            | `antiAlias === 'off'` 时置灰                                                                        |
|                                   | 边缘去噪 `alphaClipForward`     | `0.08`                          | `0.004 ~ 0.080` / `0.004`                      | `1/255 ~ 0.2`            | 正常绘制前向裁剪（独立于拾取 `alphaClip`；源通用 `Application` 初值 `0.1`，高斯浏览入口覆盖为 `0.05`）                          |
|                                   | 背景底色 / 天空盒                  | 沿用 `#000000` + 天空盒              | 保留取色器与天空盒，可附 4 个快捷色块（纯黑/深海蓝/深灰/浅灰）             | --                       | 与现有 `skyPreset` 联动不变                                                                             |
| **高级调色**（5 项可重置，依赖 `CameraFrame`） | 对比度 `contrast`              | `0.95`                          | `0.60 ~ 1.40` / **`0.01`**（目标改进，源为 `0.02`）     | `0.5 ~ 1.5`              | `0.01` 步进确保拖动后可准确选回 `0.95`；无 `CameraFrame` 时整组禁用                                                 |
|                                   | 饱和度 `saturation`            | `1.46`                          | `0.50 ~ 1.50` / `0.02`                         | `0 ~ 2.0`                | 依赖 `CameraFrame.grading`                                                                         |
|                                   | 高光抑制 `highlights`           | `-0.15`                         | `-1.50 ~ +1.50` / `0.05`                       | `-2.0 ~ 2.0`             | 依赖 `CameraFrame.colorEnhance`                                                                    |
|                                   | 阴影提亮 `shadows`              | `+0.08`                         | `-1.50 ~ +1.50` / **`0.01`**（目标改进，源为 `0.05`）   | `-2.0 ~ 2.0`             | `0.01` 步进确保拖动后可准确选回 `+0.08`                                                                      |
|                                   | 锐化增强 `sharpness`            | `0.08`                          | `0.00 ~ 0.60` / `0.02`                         | `0 ~ 1.0`                | 依赖 `CameraFrame.rendering.sharpness`                                                             |
| **渲染与性能**（顶栏刻度尺 + 面板）             | 渲染分辨率 `nativeResolution`    | `true`                          | `true`(原生 DPR) / `false`(1x)                   | 布尔                       | 切换及跨屏 DPR 变化时须调用 `app.resizeCanvas`                                                              |
|                                   | 点预算 `budgetPoints`          | `5,000,000`                     | 顶栏 20 区间（21 刻度）刻度尺，在 `[100万, 上限]` 插值后按 50 万取整  | `500,000 ~ 80,000,000`   | 顶档用 `GSPLAT_BUDGET_TARGET`，其余用 `LIMIT`；`≤300万` 设 `lodRangeMin=2` 否则 `0`；须设 `splats.dirty = true` |
|                                   | 性能上限 `maxPoints`            | `20,000,000`（未自定义时首次按 GPU 推荐更新） | 数字输入 `300 ~ 6000` 万（步进 100 万）+「推荐」按钮           | `3,000,000 ~ 60,000,000` | GPU 启发式推荐（先按型号分档，再施加纹理上限：`≤4096` 限 800 万、`≤8192` 限 1500 万；无 GL 上下文回退 1200 万），仅自动模式覆盖             |
|                                   | 细节保留 `minPixelSize`         | `2` px                          | `1` / `2` / `3` px                             | `0.5 ~ 8`                | 剔除屏幕投影小于阈值的微点                                                                                    |
|                                   | 缓冲精度 `highPrecisionBuffer`  | `true`                          | `false`(COMPACT) / `true`(LARGE)               | 布尔                       | 补齐 `GaussianModule.changePrecision()`                                                            |
|                                   | 视角 `fov`                    | `45°`                           | **沿用目标工程既有 `1 ~ 179°` / `1°`**（避免旧本地设置被静默截断）   | `1 ~ 179°`               | 复用现有 `settings.cameraFov`                                                                        |
|                                   | SH 刷新角 `shUpdateAngle`      | `2°`                            | `0°` / `2°` / `10°`                            | `0° ~ 45°`               | 球谐颜色随视角重算阈值                                                                                      |
|                                   | 径向排序 `radialSorting`        | `true`                          | 开关 `true` / `false`                            | 布尔                       | 按相机真实欧氏距离排序                                                                                      |
| **状态监控**                          | FPS 与绘制统计                   | `dt` 累加达 `0.35s` 采样并清零          | 视口角落轻量展示                                       | --                       | 读取 `app.stats.frame.fps` 与 `app.stats.frame.gsplats`（标为「本帧高斯绘制统计」，多相机/参考层/高亮均计入）                 |

---

## 三、引擎升级、补丁迁移与废弃 API 清理（前置必做）

### 3.1 PlayCanvas 锁定升级至 `2.24.2`

- **版本依据**：本机 `uav-front-end` 已装 `2.17.1` 的 `playcanvas.d.ts` 已含 `GSPLATDATA_LARGE` 与 `CameraFrame.colorEnhance`，但**确实缺少** `antiAliasFilterSize`、`alphaClipForward`、`splatBudgetMode`、`minPixelSize`。
- **升级动作**：
  1. 在 `uav-front-end/package.json` 中将 `playcanvas` 精确锁定为 **`2.24.2`**（因存在按精确版本匹配的 pnpm 补丁）；
  2. 同步更新 `uav-front-end/pnpm-workspace.yaml`（第 11~12 行 `patchedDependencies` 键名与路径）及 `pnpm-lock.yaml`；
  3. 升级后运行 `pnpm --filter uav-ui exec vue-tsc --noEmit` 与 `pnpm run build:ui` 验证。

### 3.2 完整迁移正交 LOD 补丁（两项行为缺一不可！）

经核查本机 `playcanvas@2.24.2` 源码，`patches/playcanvas@2.17.1.patch` 的**两项核心修复均未完全被上游吸收，且刷新判定文件已迁移**：

1. **修复 1 -- 八叉树正交距离评估（`gsplat-octree-instance.js:214, 223, 467`）**：
   - `2.24.2` 第 467 行在正交模式仅跳过了透视 FOV 换算，214/223 行仍按眼点到节点包围盒的距离平方计算，未读取 `orthoHeight`；而 `OrbitCameraComponent.ts:115` 在正交模式下采用固定眼距 `fixedDist`，导致只改 `orthoHeight` 不会改变距离指标。
   - **改法**：在正交分支中由 `orthoHeight * min(1, aspectRatio) / REF_TAN_HALF_FOV` 推导等效世界距离，按新版 `worldDistanceSq` 的世界空间、平方单位写入，保留背面惩罚与父子节点单调约束，避免重复乘模型缩放。
2. **修复 2 -- 正交相机变化失效判定（已迁移至 `gsplat-world.js:250, 266, 549`）**：
   - 在 `gsplat-world.js` 的 LOD 移动判定中加入 `camera.projection`、`camera.orthoHeight`（2% 容差，仅在真正重算后更新快照以支持连续小步缩放累计）与 `camera.aspectRatio` 变化检测。
3. **覆盖变体**：核对 `playcanvas` 实际解析入口，同步覆盖 `build/playcanvas`、`build/playcanvas.dbg`、`build/playcanvas.prf` 三个变体，生成新的 `patches/playcanvas@2.24.2.patch`。

### 3.3 清理 3 处已移除的 `highQualitySH: true`

`playcanvas@2.24.2` 的类型与 `GSplatComponent` 实现中**已移除 `highQualitySH` 属性**。升级时必须同步检查并清理以下 3 处传入，按新版 SH 机制（配合 `colorUpdateAngle`）核对带球谐模型的主体、高亮副本与复制预览画质：

- `apps/uav-ui/src/playcanvas/modules/gaussian/GaussianModule.ts:481`
- `apps/uav-ui/src/playcanvas/modules/gaussian/GaussianHighlightLayer.ts:75`
- `apps/uav-ui/src/playcanvas/modules/route/RouteCopyPreviewScene.ts:123`

---

## 四、核心改造设计与已验算代码参考

### 4.1 阻尼相机单帧状态一致化（`OrbitCameraComponent.ts`）

> **核心架构约束（解决阻尼相机重锚与锚定平移竞态）**：PlayCanvas `app-base.js:500, 508` **先执行所有 Script 的 `update(dt)`，再派发 `app.on('update', dt)`**（`InputController` 运行在后者）。因此绝不能把源项目“每次输入直接读实体矩阵并即时 `setPosition`”的写法照搬进阻尼相机，否则会出现同帧多事件重复叠加平移、或从旧实体眼点重锚覆盖刚输入的位移并吞掉平移阻尼余量！

**必须遵守的单帧提交规则**：

1. 指针移动事件仅记录最新画布局部 CSS 坐标（`event.x, event.y`，不混用 `clientX/Y`）；
2. 在每帧逻辑阶段按固定顺序基于**同一份逻辑姿态**执行：① 消费环视增量 → ② 消费滚轮惯性 → ③ 消费测距缓动（用逻辑增量 `Δpivot` 重锚，不读旧实体位置） → ④ 消费锚定平移（每帧最多求交消费一次） → ⑤ 消费键盘移动；最后统一由相机提交变换。

#### 1. `moveKeyboard`（明确参数语义，防与旧 `speedMultiplier` 混淆）

```ts
// OrbitCameraComponent.ts -> moveKeyboard
public moveKeyboard(
  rightAmount: number,
  forwardAmount: number,
  verticalAmount: number,
  dt: number,
  worldUnitsPerSecond: number, // 明确由调用方传入最终绝对速度（flySpeed * shiftMul）
) {
  if (this.isAnimating || !Number.isFinite(dt) || dt <= 0 || !Number.isFinite(worldUnitsPerSecond) || worldUnitsPerSecond <= 0) return
  const safeDt = Math.min(dt, 0.1)

  const right = new pc.Vec3(Math.cos(this.yaw * pc.math.DEG_TO_RAD), 0, -Math.sin(this.yaw * pc.math.DEG_TO_RAD))
  const forward = this._navigationMode === 'first-person'
    ? this.getViewForward()
    : new pc.Vec3(-Math.sin(this.yaw * pc.math.DEG_TO_RAD), 0, -Math.cos(this.yaw * pc.math.DEG_TO_RAD))

  const moveDir = new pc.Vec3()
    .add(right.mulScalar(rightAmount))
    .add(forward.mulScalar(forwardAmount))
    .add(pc.Vec3.UP.clone().mulScalar(verticalAmount))

  const len = moveDir.length()
  if (len <= 1e-6) return
  moveDir.mulScalar((worldUnitsPerSecond * safeDt) / len)

  if (this._navigationMode === 'first-person') {
    this.firstPersonPosition.add(moveDir)
  } else {
    this.target.add(moveDir)
    this.targetPosition.add(moveDir)
  }
}
```

#### 2. 增量静默重锚（不覆盖同帧位移、不吞平移阻尼余量）

```ts
// OrbitCameraComponent.ts -> reanchorDistance
public reanchorDistance(newDistance: number): void {
  if (!Number.isFinite(newDistance) || newDistance <= 0) return
  if (this._projectionMode === 'orthographic' || this.isAnimating) return
  const near = this.entity.camera?.nearClip ?? 0.2
  const clamped = pc.math.clamp(newDistance, near * 2, this.maxDistance)

  if (this._navigationMode === 'first-person') {
    this.firstPersonOrbitDistance = clamped
    return
  }
  // 基于当前逻辑姿态计算增量 Δpivot，同时加到 target 与 targetPosition，保留既有平移阻尼余量
  const deltaDist = clamped - this.distance
  if (Math.abs(deltaDist) <= 1e-6) return
  const deltaPivot = this.getViewForward().mulScalar(deltaDist)
  this.target.add(deltaPivot)
  this.targetPosition.add(deltaPivot)
  this.distance = clamped
  this.targetDistance = clamped
}
```

#### 3. 统一局部 CSS 坐标的像素平移与单帧锚定平移

```ts
// 1. 修复 panByScreenDelta：使用 CSS 像素高度 + 当前模式可见深度 + 兼容 horizontalFov
private panByScreenDelta(dx: number, dy: number, pointerScale = 1) {
  const camera = this.entity.camera
  if (!camera) return
  const canvas = this.app.graphicsDevice.canvas as HTMLCanvasElement
  const cssHeight = Math.max(canvas.clientHeight, 1)
  const aspect = Math.max(canvas.clientWidth / cssHeight, 1e-6)
  const tanHalfV = camera.horizontalFov
    ? Math.tan(camera.fov * pc.math.DEG_TO_RAD * 0.5) / aspect
    : Math.tan(camera.fov * pc.math.DEG_TO_RAD * 0.5)

  const currentDepth = this._navigationMode === 'first-person'
    ? this.firstPersonOrbitDistance
    : this.distance
  const viewHeight = this._projectionMode === 'perspective'
    ? 2 * currentDepth * tanHalfV
    : this.orthoHeight * 2
  const worldPerPixel = (viewHeight / cssHeight) * this.panSpeed * pointerScale

  const right = this.entity.right.clone().mulScalar(-dx * worldPerPixel)
  const up = this.entity.up.clone().mulScalar(dy * worldPerPixel)
  if (this._navigationMode === 'first-person') this.firstPersonPosition.add(right).add(up)
  else this.targetPosition.add(right).add(up)
}

// 2. 锚定平移：统一接收画布局部 CSS 坐标 (localX, localY)，且每帧只消费最新坐标一次
public pointerRayLocal(localX: number, localY: number): pc.Ray {
  const cam = this.entity.camera!
  const depth = Math.max(this.navigationDistance, 1)
  const start = cam.screenToWorld(localX, localY, 0, new pc.Vec3())
  const end = cam.screenToWorld(localX, localY, depth, new pc.Vec3())
  return new pc.Ray(start, end.sub(start).normalize())
}

public createAnchoredPan(localX: number, localY: number, hit: pc.Vec3 | null, ground = false) {
  // 异步回读交接时先同步逻辑位移到实体，消除过渡像素平移未消费的阻尼余量
  this.target.copy(this.targetPosition)
  this.updateCurrentCameraTransform()

  const startRay = this.pointerRayLocal(localX, localY)
  const camForward = this.getViewForward()
  const normal = ground ? pc.Vec3.UP : camForward.clone().mulScalar(-1)
  const fallbackPoint = this._navigationMode === 'first-person'
    ? this.firstPersonPosition.clone().add(camForward.clone().mulScalar(this.firstPersonOrbitDistance))
    : this.target
  const plane = new pc.Plane().setFromPointNormal(hit ?? fallbackPoint, normal)
  const anchor = new pc.Vec3()
  if (Math.abs(startRay.direction.dot(plane.normal)) < 1e-4 || !plane.intersectsRay(startRay, anchor)) {
    return undefined
  }
  return (curLocalX: number, curLocalY: number) => {
    const ray = this.pointerRayLocal(curLocalX, curLocalY)
    const point = new pc.Vec3()
    if (Math.abs(ray.direction.dot(plane.normal)) < 1e-4 || !plane.intersectsRay(ray, point)) return
    const delta = anchor.clone().sub(point)
    if (this._navigationMode === 'first-person') {
      this.firstPersonPosition.add(delta)
    } else {
      this.target.add(delta)
      this.targetPosition.copy(this.target)
    }
    this.updateCurrentCameraTransform() // 立即同步，保证同帧后续计算姿态一致
  }
}
```

#### 4. 分模式滚轮边界处理（修复正交下限、跨近限重复消费与第一人称上限分离）

```ts
// OrbitCameraComponent.ts -> applyAdaptiveZoomStep
public applyAdaptiveZoomStep(deltaY: number): void {
  const cam = this.entity.camera!
  const clampedDelta = Math.max(-180, Math.min(180, deltaY))

  // 1. 正交模式：严格保留 minOrthoHeight (=1) 与 maxOrthoHeight
  if (this._projectionMode === 'orthographic') {
    const distT = Math.max(0, Math.min(1, Math.log10(Math.max(this.orthoHeight, 0.5) / 2) / 2.2))
    const gain = 0.00045 + 0.00045 * distT
    const next = pc.math.clamp(this.orthoHeight * Math.exp(clampedDelta * gain), this.minOrthoHeight, this.maxOrthoHeight)
    this.orthoHeight = this.targetOrthoHeight = next
    return
  }

  // 2. 透视模式通用自适应增益与近距（<8）后退距离补偿
  const near = cam.nearClip ?? 0.2
  const minDist = near * 2
  const current = this._navigationMode === 'first-person' ? this.firstPersonOrbitDistance : this.distance
  const distT = Math.max(0, Math.min(1, Math.log10(Math.max(current, 0.5) / 2) / 2.2))
  const baseGain = 0.00045 + 0.00045 * distT
  const gain = clampedDelta > 0 ? Math.max(baseGain, 0.00075) : baseGain
  const scale = Math.exp(clampedDelta * gain)
  const escapeLift = clampedDelta > 0 && current < 8
    ? (clampedDelta / 100) * 0.25 * (1 - current / 8)
    : 0
  const rawRequested = current * scale + escapeLift

  // 2a. 第一人称：允许无界自由飞行，虚拟距离仅用于控制增益与切回 orbit 时的参考落点
  if (this._navigationMode === 'first-person') {
    const stepMove = clampedDelta < 0 && rawRequested <= minDist
      ? Math.max(current, 0.35) * Math.min(0.25, Math.abs(1 - scale))
      : current - rawRequested
    this.firstPersonPosition.add(this.getViewForward().mulScalar(stepMove))
    this.firstPersonOrbitDistance = pc.math.clamp(rawRequested, minDist, this.maxDistance)
    return
  }

  // 2b. 透视轨道：首次跨过 minDist 时，仅把超出 minDist 的剩余位移交给前推，避免重复消费
  if (clampedDelta < 0 && rawRequested <= minDist) {
    const excessRatio = current > minDist
      ? Math.max(0, (minDist - rawRequested) / Math.max(current - rawRequested, 1e-6))
      : 1
    const pushBase = Math.max(Math.min(current, minDist), 0.35)
    const pushStep = pushBase * Math.min(0.25, Math.abs(1 - scale)) * excessRatio
    if (pushStep > 0) {
      const shift = this.getViewForward().mulScalar(pushStep)
      this.target.add(shift)
      this.targetPosition.add(shift)
    }
    this.distance = this.targetDistance = minDist
    return
  }

  const next = pc.math.clamp(rawRequested, minDist, this.maxDistance)
  this.distance = this.targetDistance = next
}
```

---

### 4.2 `InputController.ts` 接入顺序、独立 Picker 与全链路互斥

1. **修正 `onUpdate(dt)` 提前返回陷阱（关键！）**：`InputController.ts:424` 目前在 `right/forward/vertical === 0` 时直接 `return`。改造时**必须先检查输入所有权，再独立消费环视、滚轮惯性、测距缓动与每帧锚定平移，最后才按移动向量决定是否执行 `moveKeyboard`**，确保不按键盘时单独滚轮和缓动也能正常工作。
2. **明确开启 Picker 深度缓冲**：深度探针与中键表面拾取均须显式传入 `depth = true`（`new pc.Picker(app, 64, 64, true)`，PlayCanvas 默认 `false` 读深永远 `null`）；`prepare` 前保存 `eye`，`await` 返回写状态前再次核对 `probeGen` / `panGesture`、模式、阻塞与销毁状态；组件销毁时解绑监听并调用 `picker.destroy()`。
3. **四阶段输入所有权检查**：在**按下、入队、每帧消费、异步写回**四处均校验 `editorUiPointerActive`、`objectEditorHandled`、`activeTool?.isHandlingInput()`（保留第一人称右键环视例外及右键单击菜单）、`orbitCamera.isAnimating`、`cameraKeyboardTarget === 'main-canvas'`。
4. **全场景瞬态重置入口**：`resetNavigationTransientState()` 一次性清空 `activeMovementKeys`、`pendingLookX/Y`、`pendingWheelDelta`、`targetMeasuredDistance`、`smoothedDistance`、`panTo`、拖动状态与光标，并递增 `panGesture` 与 `probeGen`；在工具接管、投影切换、导航模式切换、画中画焦点切换、失焦、松键与销毁时均显式调用。

---

### 4.3 高斯渲染、后处理生命周期、多子场景与设置改造

1. **`CameraFrame` 完整生命周期与 `useEditorSceneSettings.ts` 分组监听**：
   - `SceneBuilder.createCamera()` 将 `nearClip` 调为 `0.2`、`farClip` 调为 `100000`、`fov: 45`、`toneMapping: pc.TONEMAP_NEUTRAL`，挂载 `pc.CameraFrame` 并显式启用 `grading.enabled = true`、`colorEnhance.enabled = true`、`frame.update()`，在 `AppCore` 销毁时调用 `frame.destroy()`；相机图层变化后同步调用 `frame.update()`；构造失败时标记 `cameraFrameAvailable = false` 供面板禁用高级调色组；
   - **`useEditorSceneSettings.ts` 必须改掉全对象 `deep watch`**：当前第 131 行监听整个 `settings` 对象，任意修改都会重跑 `applyGaussianSettings()` 重建 GLSL 工作缓冲。升级后须按字段组拆分 `watch`（背景/天空盒、FOV、画面效果、高级调色、渲染预算、原有 GLSL 颜色各自独立响应），避免拖曝光时重复触发工作缓冲重建或预算 `dirty`。
2. **`GaussianModule.ts` 拆分用户设置与流式加载策略**：
   - 现状 `setupStreamedGaussianSettings()`（第 358~369、473~474 行）每次加载流式模型都会强制覆写 `radialSorting = true` 与 `1200 万` 预算。改造后须拆分为：**App 级用户设置**（场景预算、模式、`radialSorting`、抗锯齿等，不被后续加载覆写）与 **组件级 LOD 同步**（修改预算时遍历所有已加载实体及 `highlightLayer` 更新 `lodRangeMin`，新加载实体与高亮副本创建时自动继承当前档位）；
   - 实现 `changePrecision(highPrecision: boolean)` 切换 `GSPLATDATA_LARGE / COMPACT`；
   - **世界 AABB 与动态 `farClip`**：`GaussianModule.ts:950-957` 存在两条路径 -- `meshInstance.aabb` **已是世界空间**（不可再 `setFromTransformedAabb`），仅 `resource.aabb` 是局部空间需经 `getWorldTransform()` 变换。在加载、移除、显隐、校准变换后重算可见主模型（排除高亮副本）的导航尺度 `sceneSize` 与覆盖范围，并同步确保 `farClip` 覆盖相机到可见模型的实际距离。
3. **关联子场景边界明确（举一反三）**：
   - **画中画（`PictureInPictureCameraModule`）**：保留画中画自身 FOV、动作速度与离屏截图路径；主相机 `CameraFrame` 不挂载到画中画相机，但场景级 `app.scene.gsplat` 设置会共享生效；切回主画布时须清空残留按键与探针；
   - **校准参考层（`GaussianReferenceLayer`）**：参考模型位于私有层并由独立相机合成，导航深度探针仅拾取 `gaussian` 活动模型层，不拾取参考层；
   - **航线复制预览（`RouteCopyPreviewScene`）**：使用独立 `pc.Application`（预算 400 万、DPR 上限 2），保持独立配置不与主编辑器共享，但升级 `2.24.2` 后须作为回归验证入口并移除其 `highQualitySH: true`。

---

## 五、分场景验收标准（Acceptance Criteria）

1. **引擎升级与正交 LOD 补丁验收**：
   - `playcanvas@2.24.2` + `patches/playcanvas@2.24.2.patch` 下，`vue-tsc --noEmit` 与 `build:ui` 零报错；
   - **固定正交相机眼位与朝向**，分别改变 `orthoHeight`（含连续 `<2%` 小步缩放）、窗口 `aspectRatio`、透视↔正交切换，核验流式八叉树实际选中节点/LOD 层级按预期更新。
2. **既有业务与关联子场景回归验收**：
   - `AxisGizmo`、六向视图锁定、右键航点/台账上下文菜单、绘图与测量工具、对象编辑手柄、原有 GLSL「高斯颜色设置」全部正常；
   - 画中画实时预览与截图正常、切回主画布无残留输入；校准参考层（`GaussianReferenceLayer`）透明合成与 DPR 切换正常；航线复制预览（`RouteCopyPreviewScene`）与移除 `highQualitySH` 后的 SH 模型画质正常。
3. **阻尼相机与交互时序验收**：
   - **全程不按键盘，仅滚动滚轮**：滚轮正常缩放且惯性完整消费，`Shift` 2.5x / `Alt` 0.25x 生效；正交下限停在 `minOrthoHeight = 1`，透视跨 `nearClip * 2` 无重复位移跳变；
   - **非全屏画布 + 同帧多 `pointermove` + 高分屏（DPR 1.5/2）**：中键锚定平移无双倍过冲、高分屏速度正常、等待拾取期间拖动与提前松键无跳变；
   - **持续按 `W` 或平移阻尼未结束时深度探针返回**：相机眼点连续无回撤跳变；
   - **滚动后立刻拖航点/切画中画** & **前进探针未返回时立刻后退**：相机立刻静止无漂移，倒飞不会被迟到探针拉低速度；
   - `first-person` 模式下带 30° 俯仰同按 `W+E` 与单键等速，`Shift` 5x 生效，四种调速入口均触发 HUD 且键盘 `+/-` 单次按键只生效一次。
4. **效果、后处理与预算持久化验收**：
   - 对比度（`0.01`）与阴影（`0.01`）拖动后可准确选回 `0.95` / `+0.08`，重置后滑块、数值与 `CameraFrame` 一致；拖曝光时不触发 GLSL 工作缓冲重建；
   - 先改低预算并关闭径向排序，再导入第二个流式模型并切换高亮，用户设置不被覆盖且新模型与高亮层继承当前 `lodRangeMin`；
   - `toneMapping = none` 时高斯曝光置灰，`antiAlias = off` 时滤波柔和度置灰，无 `CameraFrame` 时高级调色组禁用且基础渲染正常；单层模型验配置与显示，多级 LOD 模型验 `TARGET`/`LIMIT` 与 `lodRangeMin` 切换。
5. **真机实测验收（实施阶段实测）**：在目标测试机（记录 GPU、DPR、测试模型、巡检轨迹）上验证帧时间稳定性、扩大 `farClip` 后远端航线与近距离手柄的深度表现、以及多相机最终画面观感。
