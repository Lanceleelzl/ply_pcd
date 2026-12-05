# 高斯浏览三维场景：模型效果设置与交互操控复用指南

> **文档定位**：总结 `ply_pcd` 项目「高斯浏览」模块中三维场景的 **高斯模型渲染效果设置**、**WASD / QE 键盘漫游**、**鼠标操控交互**、**深度自适应与手动调速系统** 的核心设计逻辑与完整实现代码，供 `E:\Geosv_space\uav-front-end\apps\uav-editor`（航线规划三维引擎模块）开发人员直接参考与复用。
>
> **技术栈对比**：源项目 `ply_pcd` 与目标引擎 `uav-editor` 均基于 **TypeScript 5.9 + Vite + PlayCanvas 2.x**，核心引擎代码几乎可直接无缝迁移（建议将 `uav-editor` 的 `playcanvas` 从 `^2.16.1` 升级至 `^2.24.2` 以对齐全部 `gsplat` 与 `CameraFrame` API）。

---

## 目录

- [一、总览：操作方式与效果设置逻辑](#一总览操作方式与效果设置逻辑)
  - [1.1 核心架构与模块分层](#11-核心架构与模块分层)
  - [1.2 三维场景交互操作速查表](#12-三维场景交互操作速查表)
  - [1.3 高斯模型效果设置总览与调优逻辑](#13-高斯模型效果设置总览与调优逻辑)
- [二、功能详解 1：高斯模型渲染与效果设置](#二功能详解-1高斯模型渲染与效果设置)
  - [2.1 应用初始化与 CameraFrame 后处理管线](#21-应用初始化与-cameraframe-后处理管线)
  - [2.2 画面效果设置（色调映射 / 曝光 / 抗锯齿 / 去噪 / 背景）](#22-画面效果设置色调映射--曝光--抗锯齿--去噪--背景)
  - [2.3 高级调色与微锐化](#23-高级调色与微锐化)
  - [2.4 渲染性能、硬件检测与高斯点预算刻度尺](#24-渲染性能硬件检测与高斯点预算刻度尺)
- [三、功能详解 2：Z-Up 三维相机模型](#三功能详解-2z-up-三维相机模型)
  - [3.1 相机参数模型与极点防万向锁](#31-相机参数模型与极点防万向锁)
  - [3.2 核心运动方法实现](#32-核心运动方法实现)
- [四、功能详解 3：WASD / QE 键盘漫游操控](#四功能详解-3wasd--qe-键盘漫游操控)
  - [4.1 焦点控制、防粘键与 Shift 加速](#41-焦点控制防粘键与-shift-加速)
  - [4.2 归一化移动向量与渲染循环同步](#42-归一化移动向量与渲染循环同步)
- [五、功能详解 4：鼠标交互操控（环视 / 锚定平移 / 惯性滚轮缩放）](#五功能详解-4鼠标交互操控环视--锚定平移--惯性滚轮缩放)
  - [5.1 左键环视与指数平滑去抖](#51-左键环视与指数平滑去抖)
  - [5.2 中键 / 右键深度锚定平移（指哪拖哪）](#52-中键--右键深度锚定平移指哪拖哪)
  - [5.3 滚轮惯性缩放与近距推进 / 脱困机制](#53-滚轮惯性缩放与近距推进--脱困机制)
  - [5.4 飞行模式（Fly）与轨道模式（Orbit）对比](#54-飞行模式fly与轨道模式orbit对比)
- [六、功能详解 5：自适应速度变化与多通道手动调速](#六功能详解-5自适应速度变化与多通道手动调速)
  - [6.1 实时深度探测与对数空间平滑缓动](#61-实时深度探测与对数空间平滑缓动)
  - [6.2 综合速度计算公式拆解](#62-综合速度计算公式拆解)
  - [6.3 四种手动调速交互与全局状态同步](#63-四种手动调速交互与全局状态同步)
- [七、在 `uav-editor` 引擎模块中的精准复用与改造指南](#七在-uav-editor-引擎模块中的精准复用与改造指南)
  - [7.1 `uav-editor` 现状核对与关键差异（必读）](#71-uav-editor-现状核对与关键差异必读)
  - [7.2 分文件改造清单（精准对接 `AppCore` / `SceneBuilder` / `GaussianModule`）](#72-分文件改造清单精准对接-appcore--scenebuilder--gaussianmodule)
  - [7.3 IframeBridge 通信事件建议与避坑清单](#73-iframebridge-通信事件建议与避坑清单)

---

## 一、总览：操作方式与效果设置逻辑

### 1.1 核心架构与模块分层

高斯浏览三维场景采用 **引擎层与 UI 层完全解耦** 的设计，将渲染管线、相机数学、输入调度、深度自适应导航拆分为 5 个独立模块：

```mermaid
flowchart TD
    UI["UI 交互层 (ViewerView / ViewportPerfControls)<br/>调色面板 · 性能刻度尺 · 速度按钮 · +/- 快捷键"]
    App["RegistrationApplication (Application.ts)<br/>PlayCanvas 初始化 · 全局 gsplat 参数 · CameraFrame 后处理 · 全局预算/速度持久化"]
    Cam["ViewportCameraController<br/>Z-Up 球面相机 · 环视/轨道/平移/锚定平移/自适应缩放"]
    Nav["SceneNavigationController<br/>WASD/QE 键盘状态 · 鼠标左中右/滚轮 · 视角平滑去抖"]
    Adapt["AdaptiveNavigation / 深度探针<br/>64×64 轻量 Picker 测距 · 对数缓动 · 惯性滚轮阻尼"]
    Viewer["GaussianViewer (场景协调器)<br/>组装上述模块 · 对外暴露效果设置与速度 API"]

    UI --> Viewer
    UI --> App
    Viewer --> App
    Viewer --> Cam
    Viewer --> Nav
    Viewer --> Adapt
    Nav --> Cam
    Adapt --> Cam
```

**源码映射清单（`E:\Geosv_space\ply_pcd`）**：

| 模块职责 | 源文件路径 | 复用度 |
| --- | --- | --- |
| 应用初始化、全局默认显示参数、全局预算/速度持久化、GPU 检测 | `web/src/engine/core/Application.ts`、`DesktopApplication.ts` | 直接复用 |
| Z-Up 相机控制（环视、轨道、锚定平移、距离自适应缩放） | `web/src/engine/core/ViewportCameraController.ts` | 直接复用 |
| 渲染器无关的键鼠漫游控制器（WASD/QE + 鼠标去抖） | `web/src/engine/core/SceneNavigationController.ts` | 直接复用 |
| 深度探测、对数速度缓动、惯性滚轮阻尼 | `web/src/engine/core/AdaptiveNavigation.ts` | 直接复用 |
| 高斯浏览总控（效果设置 API、锚定平移装配、综合速度公式） | `web/src/engine/modules/GaussianViewer.ts` | 按需裁剪复用 |
| 速度拖拽条 + 性能刻度尺 + 硬件推荐 UI | `web/src/components/ViewportPerfControls.vue`、`web/src/views/viewer/ViewerView.vue` | 参考逻辑改写为 Vue 2 |

---

### 1.2 三维场景交互操作速查表

高斯浏览默认采用 **第一人称自由飞行（Fly）+ 深度锚定平移** 操控逻辑（面向大场景航测高斯模型与无人机视角巡检）：

| 操作类别 | 触发方式 | 实际行为与手感设计 |
| --- | --- | --- |
| **原地环视（Look）** | 鼠标左键按住拖拽 | 相机位置不动，围绕相机自身旋转观察方向（类似 FPS 视角）；内置 28 Hz 指数平滑，消除鼠标轮询离散抖动 |
| **锚定平移（Pan）** | 鼠标中键 / 右键按住拖拽 | 优先射线命中地形/高斯模型表面深度，构建锚定平面，实现「光标按住的物体始终跟手移动」；未命中则退化为屏幕平移 |
| **前后缩放（Dolly）** | 鼠标滚轮 | 惯性指数阻尼缩放；按住 `Shift` 滚轮 **2.5 倍速**，按住 `Alt` 滚轮 **0.25 倍微调**；推进时自动探测前方表面距离，贴近目标后自动切换为平滑前推而非卡死 |
| **水平 / 垂直漫游** | 键盘 `W / S / A / D` + `Q / E` | `W/S` 前后、`A/D` 左右、`E/Q` 垂直升降（沿世界 Z 轴）；多键同时按下时做向量归一化，避免斜向速度变快 $\sqrt{2}$ 倍 |
| **键盘临时加速** | 按住 `Shift` + `WASD/QE` | 移动速度临时乘以 **5 倍** |
| **动态自适应调速** | 飞行 / 推近时自动触发 | 后台低开销 64×64 深度探针实时测量相机到前方模型表面的距离，近处自动降速（精细查看）、远处自动提速（快速跨越），并对数缓动过渡 |
| **手动倍率调速** | 4 种等效入口 | ① 顶栏「速度」按钮左右拖拽（指数调速）<br/>② 鼠标悬停「速度」按钮滚动滚轮<br/>③ 双击「速度」按钮复位为 `1.0x`<br/>④ 键盘 `+ / =` 加速、`-` 减速（支持小键盘 `+/-`），倍率范围 `0.05x ~ 20x`，持久化至 `localStorage` |

---

### 1.3 高斯模型效果设置总览与调优逻辑

高斯模型（3D Gaussian Splatting）在户外航测/电力/植被大场景下常见三大视觉痛点：**① 树冠与远景细碎点发白刺眼；② 半透明浮尘毛边噪点多；③ 千万级高斯点在不同显卡上帧率抖动**。

项目通过 **三层参数管线** 协同解决上述问题：

1. **GSplat 内核渲染层（`app.scene.gsplat`）**：控制抗锯齿低通滤波（抑制远景发白）、前向 Alpha 裁剪（去除浮尘毛边）、点预算与 LOD 策略（控显存与帧率）、最小像素剔除、缓冲精度、球谐刷新角与径向排序。
2. **相机与场景曝光层（`camera` + `app.scene.exposure`）**：控制色调映射曲线（Neutral / AgX / Filmic / ACES / 原始色彩）、曝光度、背景底色与视场角 FOV。
3. **屏幕后处理层（`pc.CameraFrame`）**：在最终成图上做对比度、饱和度、高光抑制、阴影提亮与 CAS 自适应微锐化，补回抗锯齿滤波损失的细腻纹理。

**默认开箱即用参数配置（`GLOBAL_GAUSSIAN_DISPLAY`）**：

| 分类 | 参数名 | 默认值 | 可调范围 / 选项 | 调优意图 |
| --- | --- | --- | --- | --- |
| **画面效果** | 色调映射 `toneMapping` | `'neutral'` | `neutral` / `agx` / `filmic` / `aces` / `none` | Neutral 曲线还原自然，不偏色 |
| | 曝光度 `exposure` | `0.92` | `0.50 ~ 1.50`（底层 `0.2 ~ 2.0`） | 略低于 1.0 避免航测强光区域过曝 |
| | 抗锯齿补偿 `antiAlias` | `'on'` (`true`) | `on` / `auto` / `off` | 开启低通滤波透明度补偿，抑制树冠发白 |
| | 滤波柔和度 `antiAliasFilterSize` | `0.15` | `0.05 ~ 0.40`（底层 `0.05 ~ 0.50`） | 0.15 兼顾清晰度与去闪烁 |
| | 边缘去噪 `alphaClipForward` | `0.08` | `0.004 ~ 0.08`（底层 `1/255 ~ 0.2`） | 裁剪低透明度半透明浮尘与飞点 |
| | 背景底色 `background` | `'black'` | `black` / `navy` / `charcoal` / `light` | 纯黑高反差突出模型边界 |
| **高级调色** | 对比度 `contrast` | `0.95` | `0.60 ~ 1.40`（底层 `0.5 ~ 1.5`） | 微降对比度使明暗过渡更柔和 |
| | 饱和度 `saturation` | `1.46` | `0.50 ~ 1.50`（底层 `0 ~ 2.0`） | 补偿 Neutral 色调映射后的色彩鲜活度 |
| | 高光抑制 `highlights` | `-0.15` | `-1.50 ~ +1.50`（底层 `-2 ~ 2`） | 柔和压制树冠顶部与反光高光溢出 |
| | 阴影提亮 `shadows` | `+0.08` | `-1.50 ~ +1.50`（底层 `-2 ~ 2`） | 轻微拉起暗部细节，防止树荫死黑 |
| | 锐化增强 `sharpness` | `0.08` | `0.00 ~ 0.60`（底层 `0 ~ 1.0`） | CAS 微锐化补回抗锯齿损失的边缘质感 |
| **渲染性能** | 渲染分辨率 `nativeResolution` | `true` | `true`（原生 DPR）/ `false`（1x） | 高分屏保持细腻，弱显卡可降为 1x |
| | 点预算 `splatBudget` | `5,000,000` | `100 万 ~ 硬件上限`（底层 50 万~8000 万） | 通过 20 档刻度尺动态调节流畅与精细 |
| | 细节保留 `minPixelSize` | `2` px | `1` / `2` / `3` px（底层 `0.5 ~ 8`） | 剔除屏幕投影小于阈值的极小点 |
| | 缓冲精度 `highPrecisionBuffer` | `true` | `GSPLATDATA_LARGE` / `COMPACT` | 高精度（32 B）减少色彩断层与几何抖动 |
| | 视角 `fov` | `45°` | `30° ~ 75°`（底层 `25° ~ 85°`） | 45° 透视畸变小，画面更扎实 |
| | SH 刷新角 `shUpdateAngle` | `2°` | `0°` / `2°` / `10°`（底层 `0° ~ 45°`） | 视角转过 2° 重算球谐，兼顾丝滑与性能 |
| | 径向排序 `radialSorting` | `true` | `true` / `false` | 按真实欧氏距离排序，消除大角度旋转闪烁 |

---

## 二、功能详解 1：高斯模型渲染与效果设置

### 2.1 应用初始化与 CameraFrame 后处理管线

在创建 PlayCanvas `Application` 时，先通过轻量子类 `DesktopApplication` 移除不需要的 WebXR 模块，再统一配置 `app.scene.gsplat`、`camera` 与 `pc.CameraFrame`。

> **关键细节**：`pc.CameraFrame` 需要 `try / catch` 包裹做优雅降级（部分受限 WebGL 上下文不支持多重采样或后处理帧缓冲），降级后基础 `gsplat` 参数与 `camera.toneMapping` 仍正常工作。

```ts
// 1. 桌面端轻量 Application（跳过 WebXR 初始化）
import * as pc from 'playcanvas';

export class DesktopApplication extends pc.Application {
  override init(options: pc.AppOptions): void {
    Reflect.deleteProperty(options, 'xr');
    super.init(options);
  }
}
```

```ts
// 2. 全局默认高斯渲染参数
export const GLOBAL_GAUSSIAN_DISPLAY = {
  toneMapping: 'neutral' as const,
  exposure: 0.92,
  antiAlias: 'on' as const,
  antiAliasFilterSize: 0.15,
  alphaClipForward: 0.08,
  background: 'black' as const,
  contrast: 0.95,
  saturation: 1.46,
  highlights: -0.15,
  shadows: 0.08,
  sharpness: 0.08,
  nativeResolution: true,
  renderQuality: 'standard' as const,
  splatBudget: 5_000_000,
  minPixelSize: 2,
  highPrecisionBuffer: true,
  radialSorting: true,
  fov: 45,
  shUpdateAngle: 2,
} as const;
```

```ts
// 3. 场景、GSplat 内核与 CameraFrame 初始化核心代码（摘自 RegistrationApplication）
const app = new DesktopApplication(canvas, {
  mouse: new pc.Mouse(canvas),
  touch: new pc.TouchDevice(canvas),
  keyboard: new pc.Keyboard(window),
});

// 分辨率与画布自适应
app.graphicsDevice.maxPixelRatio = GLOBAL_GAUSSIAN_DISPLAY.nativeResolution ? window.devicePixelRatio : 1;
app.setCanvasFillMode(pc.FILLMODE_NONE, viewport.clientWidth, viewport.clientHeight);
app.setCanvasResolution(pc.RESOLUTION_AUTO);

// GSplat 渲染内核初始化
const gsplat = app.scene.gsplat;
gsplat.enableIds = true; // 如需支持 Picker 拾取高斯点/深度测距，必须开启
gsplat.alphaClip = 0.05; // 深度/拾取通道的 Alpha 裁剪阈值
gsplat.useTonemap = true;
gsplat.antiAlias = true;
gsplat.antiAliasFilterSize = GLOBAL_GAUSSIAN_DISPLAY.antiAliasFilterSize;
gsplat.alphaClipForward = GLOBAL_GAUSSIAN_DISPLAY.alphaClipForward;
gsplat.splatBudgetMode = pc.GSPLAT_BUDGET_LIMIT;
gsplat.splatBudget = GLOBAL_GAUSSIAN_DISPLAY.splatBudget;
gsplat.minPixelSize = GLOBAL_GAUSSIAN_DISPLAY.minPixelSize;
gsplat.dataFormat = GLOBAL_GAUSSIAN_DISPLAY.highPrecisionBuffer ? pc.GSPLATDATA_LARGE : pc.GSPLATDATA_COMPACT;
gsplat.radialSorting = GLOBAL_GAUSSIAN_DISPLAY.radialSorting;
gsplat.colorUpdateAngle = GLOBAL_GAUSSIAN_DISPLAY.shUpdateAngle;
app.scene.exposure = GLOBAL_GAUSSIAN_DISPLAY.exposure;

// 相机实体
const camera = new pc.Entity('Camera');
const cameraComponent = camera.addComponent('camera', {
  clearColor: new pc.Color(0, 0, 0),
  farClip: 100000,
  fov: GLOBAL_GAUSSIAN_DISPLAY.fov,
  toneMapping: pc.TONEMAP_NEUTRAL,
}) as pc.CameraComponent;
app.root.addChild(camera);

// CameraFrame 后处理管线（调色 / 高光阴影 / CAS 锐化）
let cameraFrame: pc.CameraFrame | undefined;
try {
  const frame = new pc.CameraFrame(app, cameraComponent);
  frame.rendering.samples = 1;
  frame.rendering.toneMapping = pc.TONEMAP_NEUTRAL;
  frame.rendering.sharpness = GLOBAL_GAUSSIAN_DISPLAY.sharpness;
  frame.grading.enabled = true;
  frame.grading.contrast = GLOBAL_GAUSSIAN_DISPLAY.contrast;
  frame.grading.saturation = GLOBAL_GAUSSIAN_DISPLAY.saturation;
  frame.colorEnhance.enabled = true;
  frame.colorEnhance.highlights = GLOBAL_GAUSSIAN_DISPLAY.highlights;
  frame.colorEnhance.shadows = GLOBAL_GAUSSIAN_DISPLAY.shadows;
  frame.update();
  cameraFrame = frame;
} catch {
  cameraFrame = undefined;
}

// 容器尺寸变化监听
const resizeObserver = new ResizeObserver(() => {
  app.resizeCanvas(viewport.clientWidth, viewport.clientHeight);
});
resizeObserver.observe(viewport);
app.start();
```

---

### 2.2 画面效果设置（色调映射 / 曝光 / 抗锯齿 / 去噪 / 背景）

以下预设表与 Setter 方法摘自 `GaussianViewer.ts`，可直接作为三维引擎类的实例方法复用：

```ts
export const gaussianToneMappings = {
  neutral: { label: 'Neutral（自然）', mode: pc.TONEMAP_NEUTRAL },
  agx: { label: 'AgX（柔和）', mode: pc.TONEMAP_AGX },
  filmic: { label: 'Filmic（胶片）', mode: pc.TONEMAP_FILMIC },
  aces: { label: 'ACES（高对比）', mode: pc.TONEMAP_ACES },
  none: { label: '原始色彩', mode: null },
} as const;
export type GaussianToneMapping = keyof typeof gaussianToneMappings;

export const gaussianAntiAliases = {
  on: { label: '开启（推荐）', value: true },
  auto: { label: '自动（按模型）', value: undefined },
  off: { label: '关闭', value: false },
} as const;
export type GaussianAntiAlias = keyof typeof gaussianAntiAliases;

export const viewerBackgrounds = {
  black: { label: '纯黑（高反差）', color: [0, 0, 0] as const },
  navy: { label: '深海蓝', color: [0.035, 0.055, 0.085] as const },
  charcoal: { label: '深灰（中性）', color: [0.11, 0.13, 0.16] as const },
  light: { label: '浅灰（白底）', color: [0.85, 0.88, 0.91] as const },
} as const;
export type ViewerBackground = keyof typeof viewerBackgrounds;
```

**核心设置方法**：

```ts
// 色调映射（注意：选择 'none' 时必须同时关闭 gsplat.useTonemap 并将 CameraFrame 切为 LINEAR）
setGaussianToneMapping(mode: GaussianToneMapping) {
  const preset = gaussianToneMappings[mode] ?? gaussianToneMappings.neutral;
  if (preset.mode === null) {
    this.app.scene.gsplat.useTonemap = false;
    if (this.cameraFrame) {
      this.cameraFrame.rendering.toneMapping = pc.TONEMAP_LINEAR;
      this.cameraFrame.update();
    }
    return;
  }
  const cam = this.cameraEntity.camera;
  if (cam) cam.toneMapping = preset.mode;
  this.app.scene.gsplat.useTonemap = true;
  if (this.cameraFrame) {
    this.cameraFrame.rendering.toneMapping = preset.mode;
    this.cameraFrame.update();
  }
}

// 曝光度（仅在 toneMapping !== 'none' 时生效，UI 层应对滑块做禁用提示）
setExposure(exposure: number) {
  if (!Number.isFinite(exposure)) return;
  this.app.scene.exposure = Math.max(0.2, Math.min(2, exposure));
}

// 抗锯齿补偿（true = 强制开启，undefined = 跟随模型元数据，false = 关闭）
setGaussianAntiAlias(mode: GaussianAntiAlias) {
  const preset = gaussianAntiAliases[mode] ?? gaussianAntiAliases.on;
  this.app.scene.gsplat.antiAlias = preset.value;
}

// 滤波柔和度（仅在 antiAlias !== 'off' 时生效；0.10 偏锐利，0.15~0.30 更柔和）
setGaussianAntiAliasFilterSize(size: number) {
  if (!Number.isFinite(size)) return;
  this.app.scene.gsplat.antiAliasFilterSize = Math.max(0.05, Math.min(0.5, size));
}

// 边缘去噪（前向渲染 Alpha 裁剪阈值，越大去除浮尘越激进，但过大可能裁掉细枝）
setAlphaClipForward(threshold: number) {
  if (!Number.isFinite(threshold)) return;
  this.app.scene.gsplat.alphaClipForward = Math.max(1 / 255, Math.min(0.2, threshold));
}

// 背景底色
setViewerBackground(preset: ViewerBackground) {
  const cam = this.cameraEntity.camera;
  const bg = viewerBackgrounds[preset] ?? viewerBackgrounds.navy;
  if (cam) cam.clearColor = new pc.Color(bg.color[0], bg.color[1], bg.color[2]);
}
```

---

### 2.3 高级调色与微锐化

所有高级调色均在 `pc.CameraFrame` 中完成，修改后必须调用 `frame.update()` 生效：

```ts
setColorGrading(params: {
  contrast?: number;
  saturation?: number;
  highlights?: number;
  shadows?: number;
  sharpness?: number;
}) {
  const frame = this.cameraFrame;
  if (!frame) return;
  if (params.contrast !== undefined && Number.isFinite(params.contrast)) {
    frame.grading.contrast = Math.max(0.5, Math.min(1.5, params.contrast));
  }
  if (params.saturation !== undefined && Number.isFinite(params.saturation)) {
    frame.grading.saturation = Math.max(0, Math.min(2, params.saturation));
  }
  if (params.highlights !== undefined && Number.isFinite(params.highlights)) {
    frame.colorEnhance.highlights = Math.max(-2, Math.min(2, params.highlights));
  }
  if (params.shadows !== undefined && Number.isFinite(params.shadows)) {
    frame.colorEnhance.shadows = Math.max(-2, Math.min(2, params.shadows));
  }
  if (params.sharpness !== undefined && Number.isFinite(params.sharpness)) {
    frame.rendering.sharpness = Math.max(0, Math.min(1, params.sharpness));
  }
  frame.update();
}
```

---

### 2.4 渲染性能、硬件检测与高斯点预算刻度尺

#### 1. 基础渲染性能控制

```ts
// 原生高分屏分辨率开关（建议定时或在 resize 时检测 window.devicePixelRatio 变化以兼容多屏拖动）
setNativeResolution(enabled: boolean) {
  this.nativeResolution = enabled;
  this.app.graphicsDevice.maxPixelRatio = enabled ? window.devicePixelRatio : 1;
  this.app.resizeCanvas(this.viewport.clientWidth, this.viewport.clientHeight);
}

// 透视视角 FOV
setCameraFov(fov: number) {
  if (!Number.isFinite(fov)) return;
  const cam = this.cameraEntity.camera;
  if (cam) cam.fov = Math.max(25, Math.min(85, fov));
}

// 球谐颜色更新阈值（角度越小，旋转时视角相关反光越连贯；0° 表示每帧实时更新）
setShUpdateAngle(angle: number) {
  if (!Number.isFinite(angle)) return;
  this.app.scene.gsplat.colorUpdateAngle = Math.max(0, Math.min(45, angle));
}

// 最小渲染像素（像素级剔除极远微点，1px 精细 / 2px 标准 / 3px 精简）
setMinPixelSize(pixels: number) {
  if (!Number.isFinite(pixels)) return;
  this.app.scene.gsplat.minPixelSize = Math.max(0.5, Math.min(8, pixels));
}

// 高斯缓冲区精度（LARGE = 32B 高精度防色带，COMPACT = 紧凑省显存）
setHighPrecisionBuffer(enabled: boolean) {
  this.app.scene.gsplat.dataFormat = enabled ? pc.GSPLATDATA_LARGE : pc.GSPLATDATA_COMPACT;
}

// 径向排序（按相机欧氏距离排序，解决环视大角度旋转时的半透明排序跳变）
setRadialSorting(enabled: boolean) {
  this.app.scene.gsplat.radialSorting = enabled;
}
```

#### 2. 高斯点预算与 LOD 联动（核心策略）

当用户拖动「流畅 ↔ 精细」性能刻度尺时，系统按以下逻辑更新预算：

- **预算模式切换**：非满档使用 `pc.GSPLAT_BUDGET_LIMIT`（硬上限，不超预算）；拉到最高档（`isMaxTier = true`）切换为 `pc.GSPLAT_BUDGET_TARGET`（尽量填满预算，优先保证极致清晰度）。
- **LOD 起始层级联动**：当预算 $\le 300\text{ 万}$ 点时，自动将各 `gsplat` 组件的 `lodRangeMin` 设为 `2`（跳过最精细的 LOD0/LOD1 节省显存和排序开销）；高于 300 万点则设为 `0` 允许加载最高清 LOD。
- **强制标脏**：修改 `splatBudget` 后必须设置 `splats.dirty = true`，触发下一帧重新分配 LOD 预算。

```ts
setSplatBudget(budget: number, isMaxTier = false) {
  if (!Number.isFinite(budget) || budget <= 0) return;
  const clamped = Math.round(Math.max(500_000, Math.min(80_000_000, budget)));
  const startLod = clamped <= 3_000_000 ? 2 : 0;
  const splats = this.app.scene.gsplat;
  splats.splatBudgetMode = isMaxTier ? pc.GSPLAT_BUDGET_TARGET : pc.GSPLAT_BUDGET_LIMIT;
  splats.splatBudget = clamped;
  splats.dirty = true;
  for (const layer of this.layers.values()) {
    if (layer.model?.gsplat) layer.model.gsplat.lodRangeMin = startLod;
    if (layer.environment?.gsplat) layer.environment.gsplat.lodRangeMin = startLod;
  }
}
```

#### 3. 显卡自动探测与推荐上限

通过 WebGL `WEBGL_debug_renderer_info` 扩展读取 GPU 型号与 `MAX_TEXTURE_SIZE`，自动为不同级别显卡填入合理的预算上限（单位：万点）：

```ts
export function detectHardwareFromGl(gl?: WebGL2RenderingContext | WebGLRenderingContext | null) {
  let gpu = '未知 GPU';
  let maxTextureSize = 4096;
  try {
    if (gl) {
      maxTextureSize = Number(gl.getParameter(gl.MAX_TEXTURE_SIZE)) || 4096;
      const ext = gl.getExtension('WEBGL_debug_renderer_info');
      gpu = String((ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER)) || gpu);
    }
  } catch { /* ignore */ }
  const g = gpu.toLowerCase();
  let recommendedMaxMillion = 1200;
  if (/(rtx\s*(4090|4080|5090|5080|3090|a6000)|rx\s*7900)/i.test(g)) recommendedMaxMillion = 3500;
  else if (/(rtx\s*(4070|3080|3070|5070|a4000|a5000)|rx\s*7800|apple\s*m[234]\s*(max|ultra))/i.test(g)) recommendedMaxMillion = 2500;
  else if (/(rtx\s*(4060|3060|2080|2070|4050)|rx\s*(6800|6700|7700)|apple\s*m[1-4]\s*pro)/i.test(g)) recommendedMaxMillion = 2000;
  else if (/(gtx|rtx|radeon\s*rx|quadro|arc\s*a|apple\s*m[1-4])/i.test(g)) recommendedMaxMillion = 1400;
  else if (/(intel|uhd|iris|swiftshader|llvmpipe|mesa)/i.test(g)) recommendedMaxMillion = 800;
  if (maxTextureSize <= 4096) recommendedMaxMillion = Math.min(recommendedMaxMillion, 800);
  else if (maxTextureSize <= 8192) recommendedMaxMillion = Math.min(recommendedMaxMillion, 1500);
  return { gpu, maxTextureSize, recommendedMaxMillion };
}
```

#### 4. 实时帧率与高斯点数监控

在 `app.on('update', dt)` 中每 `0.35s` 节流读取一次 PlayCanvas 内置统计信息：

```ts
// 每 0.35 秒更新一次状态栏，避免每帧触发 Vue 响应式重绘
stats(`${app.stats.frame.fps} FPS · 本帧高斯 ${app.stats.frame.gsplats.toLocaleString()}`);
```

---

## 三、功能详解 2：Z-Up 三维相机模型

测绘、无人机航线规划与 GIS 场景普遍采用 **Z 轴朝上（Z-Up）** 右手坐标系。PlayCanvas 默认以 Y 轴朝上，因此项目封装了独立的 `ViewportCameraController`，统一使用 `(target, direction, distance, up = [0,0,1])` 参数化表达相机。

### 3.1 相机参数模型与极点防万向锁

- `target`：虚拟观察目标点。
- `direction`：从 `target` 指向相机 `eye` 的**单位向量**（因此相机真实位置恒为 `eye = target + direction * distance`，相机视线方向为 `-direction`）。
- `distance`：相机到 `target` 的距离（透视模式）；正交模式使用 `orthoHeight`。
- `zUp = (0, 0, 1)`：世界向上基准轴。

**极点防万向锁设计**：在俯视/仰视接近 $\pm 90^\circ$ 时，`horizontal = hypot(d.x, d.y)` 趋近于 0，此时直接用 `atan2(d.x, d.y)` 会丢失方位角。代码中在极点处改用当前屏幕 `up` 向量推导起始经线，并将 `pitch` 钳制在 `[-89.9°, 89.9°]`：

```ts
private rotateDirection(horizontalDegrees: number, verticalDegrees: number): void {
  const d = this.direction;
  const horizontal = Math.hypot(d.x, d.y);
  // 处于极点（正俯视/正仰视）时，借助屏幕 up 向量确定起始方位角，避免视角跳变
  const yaw = horizontal > 1e-6
    ? Math.atan2(d.x, d.y)
    : Math.atan2(-Math.sign(d.z) * this.up.x, -Math.sign(d.z) * this.up.y);
  const pitch = Math.atan2(d.z, horizontal) * 180 / Math.PI + verticalDegrees;
  this.setDirectionFromAngles(
    yaw * 180 / Math.PI + horizontalDegrees,
    Math.max(-89.9, Math.min(89.9, pitch)),
  );
  this.up.copy(this.zUp);
}

private setDirectionFromAngles(yawDegrees: number, pitchDegrees: number): void {
  const yaw = yawDegrees * Math.PI / 180;
  const pitch = pitchDegrees * Math.PI / 180;
  const horizontal = Math.cos(pitch);
  this.direction.set(horizontal * Math.sin(yaw), horizontal * Math.cos(yaw), Math.sin(pitch)).normalize();
}

private update(): void {
  this.camera.setPosition(this.target.clone().add(this.direction.clone().mulScalar(this.distance)));
  this.camera.lookAt(this.target, this.up);
}
```

---

### 3.2 核心运动方法实现

`ViewportCameraController` 提供了飞行、轨道、平移、重锚、缩放全套原语：

```ts
// 1. 第一人称原地环视（高斯浏览左键）：固定相机 eye 位置，旋转 direction，反推新 target
lookByPixels(dx: number, dy: number): void {
  if (!dx && !dy) return;
  const eye = this.camera.getPosition().clone();
  this.rotateDirection(
    dx * 180 / Math.max(1, this.canvas.clientWidth),
    dy * 180 / Math.max(1, this.canvas.clientHeight),
  );
  this.target.copy(eye).sub(this.direction.clone().mulScalar(this.distance));
  this.update();
}

// 2. 轨道环绕旋转（普通单模型编辑模式左键）：固定 target，旋转 direction
orbitByPixels(dx: number, dy: number): void {
  this.rotateDirection(
    dx * 180 / Math.max(1, this.canvas.clientWidth),
    dy * 180 / Math.max(1, this.canvas.clientHeight),
  );
  this.update();
}

// 3. 局部坐标系移动（WASD / QE）：前向沿视线 -direction，右向为 up × direction，垂直固定沿世界 Z 轴
moveByLocal(forward: number, right: number, vertical: number): void {
  const rightAxis = new pc.Vec3().cross(this.up, this.direction).normalize();
  this.target
    .add(this.direction.clone().mulScalar(-forward))
    .add(rightAxis.mulScalar(right))
    .add(this.zUp.clone().mulScalar(vertical));
  this.update();
}

// 4. 屏幕像素平移（退化平移 / 精细模式平移）：将屏幕像素严格映射为当前焦平面世界尺寸
panByPixels(dx: number, dy: number): void {
  const worldPerPixel = this.camera.camera!.projection === pc.PROJECTION_ORTHOGRAPHIC
    ? this.orthoHeight * 2 / Math.max(this.canvas.clientHeight, 1)
    : 2 * this.distance * Math.tan(this.camera.camera!.fov * Math.PI / 360) / Math.max(this.canvas.clientHeight, 1);
  const right = new pc.Vec3().cross(this.up, this.direction).normalize();
  const screenUp = new pc.Vec3().cross(this.direction, right).normalize();
  this.target.add(right.mulScalar(-dx * worldPerPixel)).add(screenUp.mulScalar(dy * worldPerPixel));
  this.update();
}

// 5. 深度锚定平移（高斯浏览中/右键）：构造过命中点 hit 的参考平面，拖动时始终让 anchor 对齐当前光标射线
anchoredPan(start: pc.Ray, hit: pc.Vec3 | null, ground: boolean) {
  const normal = ground ? this.zUp : this.direction;
  const anchor = new pc.Vec3();
  const plane = new pc.Plane().setFromPointNormal(hit ?? this.target, normal);
  plane.intersectsRay(start, anchor);
  return (x: number, y: number) => {
    const ray = this.pointerRay(x, y);
    const point = new pc.Vec3();
    if (Math.abs(ray.direction.dot(plane.normal)) < 1e-4 || !plane.intersectsRay(ray, point)) return;
    this.target.add(anchor.clone().sub(point));
    this.update();
  };
}

// 6. 无跳变重锚观察距离（供深度探针更新速度基准用）：保持相机 eye 与朝向绝对不变，仅调整 distance 与虚拟 target
reanchorDistance(newDistance: number): void {
  if (!Number.isFinite(newDistance) || newDistance <= 0) return;
  const camera = this.camera.camera!;
  if (camera.projection === pc.PROJECTION_ORTHOGRAPHIC) return;
  const eye = this.camera.getPosition().clone();
  this.distance = Math.max(camera.nearClip * 2, newDistance);
  this.target.copy(eye).sub(this.direction.clone().mulScalar(this.distance));
  this.update();
}
```

---

## 四、功能详解 3：WASD / QE 键盘漫游操控

键盘漫游封装在 `SceneNavigationController.ts` 中，**完全不依赖 PlayCanvas 或任何渲染引擎**，仅通过 `SceneNavigationCamera` 接口回调驱动相机。

### 4.1 焦点控制、防粘键与 Shift 加速

实现稳定好用的 Web 3D 键盘漫游，有 4 个必须处理好的工程细节：

1. **画布可聚焦**：初始化时确保 `canvas.tabIndex = canvas.tabIndex < 0 ? 0 : canvas.tabIndex`，鼠标按下 `pointerdown` 时调用 `canvas.focus()`；仅当 `canvas === document.activeElement` 时才响应 WASD 移动，避免用户在侧边栏输入框打字时误触发场景飞行。
2. **使用 `event.code` 而非 `event.key`**：匹配 `/^Key[WASDQE]$/` 与 `ShiftLeft` / `ShiftRight`，确保中文输入法或大写锁定时按键依然准确。
3. **窗口/画布失焦清空（防粘键）**：同时监听 `canvas` 和 `window` 的 `blur` 事件，触发时立即清空 `keys` 集合，彻底避免切换窗口（Alt+Tab）后相机「卡死一直飞」的经典 Bug。
4. **Shift 5 倍速临时加速**：在每帧 `step(dt)` 中检测 `ShiftLeft` / `ShiftRight`，实时将当前漫游速度乘以 5。

---

### 4.2 归一化移动向量与渲染循环同步

**核心算法**：同时按下 `W + D` 时，如果不做归一化，合速度会变成 $\sqrt{2} \approx 1.414$ 倍。通过 `Math.hypot(forward, right, up)` 归一化，保证任意组合方向速度一致；同时将 `elapsedSeconds` 钳制在 `0.1s` 以内，防止标签页后台休眠切回时瞬间「瞬移」：

```ts
export function navigationVector(
  keys: ReadonlySet<string>,
  speed: number,
  elapsedSeconds: number,
): [number, number, number] {
  const forward = Number(keys.has('KeyW')) - Number(keys.has('KeyS'));
  const right = Number(keys.has('KeyD')) - Number(keys.has('KeyA'));
  const up = Number(keys.has('KeyE')) - Number(keys.has('KeyQ'));
  const magnitude = Math.hypot(forward, right, up);
  if (!magnitude) return [0, 0, 0];
  const distance = speed * Math.min(Math.max(elapsedSeconds, 0), 0.1) / magnitude;
  return [forward * distance, right * distance, up * distance];
}
```

**消除双 rAF 相位抖动（关键优化）**：
如果导航控制器自己跑一套 `window.requestAnimationFrame`，而 PlayCanvas 自己又跑一套主循环，两者会出现微小的相位差导致移动卡顿。因此 `SceneNavigationController` 支持 `manualStep: true` 模式，由 PlayCanvas 主循环统一驱动：

```ts
// 初始化时传入 manualStep: true
this.navigation = new SceneNavigationController({
  canvas: this.canvas,
  rightButtonPan: true,
  manualStep: true,
  // ...
});

// 在 PlayCanvas 渲染循环中每帧同步推进
app.on('update', (dt: number) => {
  this.navigation?.step(dt);
});
```

---

## 五、功能详解 4：鼠标交互操控（环视 / 锚定平移 / 惯性滚轮缩放）

### 5.1 左键环视与指数平滑去抖

普通鼠标轮询率（125 Hz）与高刷屏（60/120/144 Hz）不同步，直接把 `pointermove` 的 `dx, dy` 同步给相机，在慢速原地环视时容易出现肉眼可见的「一顿一顿」量化抖动。

**解决方案**：在 `pointermove` 中只累加待旋转量 `pendingLookX / pendingLookY`，在每帧渲染 `step(dt)` 中用 **28 Hz 指数平滑（响应时间 < 100 ms，跟手且无明显拖尾）** 消费：

```ts
// pointermove 阶段：仅累加像素增量
if (this.dragging === 'look') {
  this.pendingLookX += dx;
  this.pendingLookY += dy;
}

// step(dt) 阶段：每帧指数平滑消费
if (this.pendingLookX || this.pendingLookY) {
  const alpha = dt > 0 ? 1 - Math.exp(-dt * 28) : 1;
  const lx = Math.abs(this.pendingLookX) < 0.05 ? this.pendingLookX : this.pendingLookX * alpha;
  const ly = Math.abs(this.pendingLookY) < 0.05 ? this.pendingLookY : this.pendingLookY * alpha;
  this.pendingLookX -= lx;
  this.pendingLookY -= ly;
  if (lx || ly) this.options.camera.look(lx, ly);
}
```

---

### 5.2 中键 / 右键深度锚定平移（指哪拖哪）

传统 `panByPixels` 依赖虚拟 `distance`，如果 `target` 离实际看到的建筑很远或很近，拖动时画面就会「拖不动」或「飞太快」。

高斯浏览在 `pointerdown` 时通过异步 `beginPan` 钩子，按以下优先级获取真实锚点：

1. **精细对准模式（`navigationScale < 1`）**：直接退化为按比例缩放的 `panByPixels`，避免大幅位移。
2. **地形 / 底图命中**：优先射线求交地形或底图平面，返回水平地面锚定平移 `camera.anchoredPan(ray, ground, true)`。
3. **高斯模型 GPU 深度读回**：使用 `pc.Picker(app, w, h, true)` 渲染世界层深度缓冲，调用 `picker.getWorldPointAsync(px, py)` 获取光标下的真实三维世界坐标 `hit`，返回视平面锚定平移 `camera.anchoredPan(ray, hit, false)`。
4. **手势版本号防竞态**：`SceneNavigationController` 为每次按下分配递增 `gesture` ID；若异步读深返回前用户已松手或滚动滚轮，则丢弃过期回调。

```ts
beginPan: async (x, y, pointer) => {
  // 1. 精细模式直接按像素微调
  if (this.navigationScale < 1) {
    let last = pointer();
    return (nx: number, ny: number) => {
      camera.panByPixels((nx - last.x) * this.pointerScale, (ny - last.y) * this.pointerScale);
      last = { x: nx, y: ny };
    };
  }
  // 2. 尝试通过 GPU Picker 拾取光标处高斯模型真实三维点
  let hit: pc.Vec3 | null = null;
  if (hasVisibleGaussianModels) {
    const rect = this.canvas.getBoundingClientRect();
    const w = Math.max(1, Math.round(rect.width));
    const h = Math.max(1, Math.round(rect.height));
    try {
      const picker = this.panPicker ??= new pc.Picker(app, w, h, true);
      picker.resize(w, h);
      picker.prepare(this.scene.camera.camera!, app.scene, [app.scene.layers.getLayerById(pc.LAYERID_WORLD)!]);
      hit = await picker.getWorldPointAsync(
        (x - rect.left) * w / rect.width,
        (y - rect.top) * h / rect.height,
      );
    } catch { /* 容错：WebGL 上下文丢失或读回失败时自动回退到 target 平面 */ }
  }
  const current = pointer();
  return camera.anchoredPan(camera.pointerRay(current.x, current.y), hit, false);
}
```

---

### 5.3 滚轮惯性缩放与近距推进 / 脱困机制

滚轮缩放包含 **输入归一化 → 惯性蓄水池 → 距离自适应指数缩放 → 近距边界处理** 四步：

#### 1. 跨设备输入归一化与修饰键倍率

```ts
canvas.addEventListener('wheel', event => {
  if (this.blocked()) return;
  event.preventDefault();
  // 兼容行模式（Firefox 滚轮）、页模式、像素模式（触控板/Chrome）
  const raw = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? canvas.clientHeight : 1);
  const clamped = Math.max(-140, Math.min(140, raw));
  const mod = event.shiftKey ? 2.5 : event.altKey ? 0.25 : 1;
  options.camera.dolly(clamped * mod);
}, { passive: false, signal });
```

#### 2. 惯性阻尼消费（`app.on('update', dt)`）

不直接瞬间跳变距离，而是将滚轮增量累加入 `pendingWheelDelta`（上限 `±500`），每帧以 `1 - exp(-dt * 16)` 指数释放：

```ts
// dolly 入口
dolly: (d) => {
  if (d < 0) {
    // 往前放大推进时，触发前方深度探测
    this.probeSurfaceDistance(undefined, undefined, true, 250, true);
  } else {
    // 往后拉远时，清除测距锁定，防止拉远受近处障碍物牵制
    this.targetMeasuredDistance = undefined;
    this.smoothedDistance = undefined;
  }
  this.pendingWheelDelta = Math.max(-500, Math.min(500, this.pendingWheelDelta + d * this.wheelScale));
}

// 每帧 update 中平滑消费
if (Math.abs(this.pendingWheelDelta) > 0.2 && this.camera) {
  const factor = 1 - Math.exp(-Math.min(Math.max(dt, 0.001), 0.1) * 16);
  const step = Math.abs(this.pendingWheelDelta) < 1 ? this.pendingWheelDelta : this.pendingWheelDelta * factor;
  this.pendingWheelDelta -= step;
  this.camera.zoom(step, Infinity, this.scene.camera.camera!.nearClip * 2);
  this.smoothedDistance = this.camera.navigationDistance;
}
```

#### 3. 距离自适应缩放与近距前推 / 脱困（`ViewportCameraController.zoom`）

解决两个常见手感问题：**贴近细看时滚轮太冲**、以及 **到达最小距离后卡死不动 / 倒退太慢**：

```ts
zoom(deltaY: number, maxWidth = Infinity, minDistance = this.baseDiagonal * 0.001): boolean {
  const camera = this.camera.camera!;
  const ortho = camera.projection === pc.PROJECTION_ORTHOGRAPHIC;
  const aspect = this.canvas.clientWidth / Math.max(1, this.canvas.clientHeight);
  const widthFactor = 2 * (ortho ? aspect : Math.tan(camera.fov * Math.PI / 360) * (camera.horizontalFov ? 1 : aspect));
  const limit = maxWidth / Math.max(widthFactor, 1e-6);
  const current = ortho ? this.orthoHeight : this.distance;
  const clampedDelta = Math.max(-180, Math.min(180, deltaY));

  // 1. 距离自适应增益：近处柔和精细（0.00045），远处加快推进（最高 0.00090）
  const distT = Math.max(0, Math.min(1, Math.log10(Math.max(current, 0.5) / 2) / 2.2));
  const baseGain = 0.00045 + 0.00045 * distT;
  const gain = !ortho && clampedDelta > 0 ? Math.max(baseGain, 0.00075) : baseGain;
  const scale = Math.exp(clampedDelta * gain);

  // 2. 近距倒退脱困补偿（current < 8m 时额外增加线性后退抬升，避免贴墙倒不出来）
  const escapeLift = !ortho && clampedDelta > 0 && current < 8
    ? (clampedDelta / 100) * 0.25 * (1 - current / 8)
    : 0;
  const rawRequested = current * scale + escapeLift;

  // 3. 贴近极限后继续向前滚轮：自动向前平滑推进 target，可自然穿越走廊/杆塔缝隙
  if (!ortho && clampedDelta < 0 && rawRequested <= minDistance) {
    const pushBase = Math.max(current, 0.35);
    const pushStep = pushBase * Math.min(0.25, Math.abs(1 - scale));
    this.target.add(this.direction.clone().mulScalar(-pushStep));
    this.distance = Math.max(minDistance, Math.min(current, minDistance));
    this.update();
    return false;
  }

  const requested = Math.max(Math.min(current, minDistance), rawRequested);
  const next = Math.min(requested, limit);
  if (ortho) camera.orthoHeight = this.orthoHeight = next;
  else { this.distance = next; this.update(); }
  return clampedDelta > 0 && requested >= limit;
}
```

---

### 5.4 飞行模式（Fly）与轨道模式（Orbit）对比

项目同时支持两种鼠标交互模式，供 `uav_plan` 按业务场景自由选择：

| 对比项 | 高斯浏览模式（`SceneNavigationController`） | 单模型审视模式（`InputController` + `keyboardOnly`） |
| --- | --- | --- |
| **左键拖拽** | `lookByPixels` 原地环视（类似无人机/第一人称） | `orbitByPixels` 绕目标点旋转（正交模式自动切为平移） |
| **中/右键拖拽** | GPU 深度锚定平移 `anchoredPan` | 屏幕像素平移 `panByPixels` |
| **滚轮缩放** | 惯性阻尼 + 深度探测 + 近距穿越 | 同左（通过 `AdaptiveNavigation` 共享） |
| **WASD / QE** | 始终启用（画布聚焦时） | 可选开启（传入 `keyboardOnly: true` 叠加） |
| **适用场景** | 航线巡检、大范围测绘实景漫游、穿行杆塔/廊道 | 单个设备/变电站局部精细审视、剖切编辑 |

---

## 六、功能详解 5：自适应速度变化与多通道手动调速

大场景三维浏览最大的痛点是 **尺度跨越极大**：高空俯瞰 2 公里线路时需要 `100 m/s` 以上，飞到杆塔绝缘子旁 2 米处时需要 `0.7 m/s` 精细移动。本项目通过 **实时深度测距 + 对数空间缓动 + 手动倍率叠加** 彻底解决该问题。

### 6.1 实时深度探测与对数空间平滑缓动

#### 1. 轻量 64×64 GPU 深度探针

为避免全分辨率深度读回导致卡顿，项目采用极轻量的 `64 × 64` 离屏 `pc.Picker`，只读屏中心 1 个像素，并施加 4 层保护：

- **时间节流**：飞行中默认 `350 ms` 最多探测一次；滚轮放大时 `250 ms`。
- **旋转冷却**：鼠标正在左键环视时暂停 GPU 探测（`now - lastLookAt < 120 ms`），确保旋转绝对顺滑不掉帧。
- **单次并发锁**：`depthProbing` 标志防止上一帧异步回读未完成时堆积新请求。
- **后退不收缩原则**：向后飞（`forward < 0`）传入 `allowShrink = false` -- 仅允许距离变大、不允许变小，防止倒退时擦过旁边树枝导致速度突然暴跌「卡住」。

```ts
export async function pickCenterDistance(
  picker: pc.Picker,
  size: number,
  cx: number,
  cy: number,
  eye: pc.Vec3,
): Promise<number | undefined> {
  const clamp = (v: number) => Math.min(size - 1, Math.max(0, Math.floor(v)));
  const hit = await picker.getWorldPointAsync(clamp(cx), clamp(cy)).catch(() => null);
  if (!hit) return undefined;
  const d = hit.distance(eye);
  return Number.isFinite(d) && d > 0.1 ? d : undefined;
}
```

#### 2. 对数空间非对称缓动（`stepLogDistance`）

如果直接线性插值距离（例如从 2 m 到 200 m），视觉加速度会极不均匀。项目在 **对数空间（$\ln d$）** 做指数缓动，并采用非对称阻尼系数：
- **驶入开阔空间加速（`logDiff > 0`）**：`rate = 1.35`，平滑舒缓提速，不突兀；
- **逼近墙面/物体刹车（`logDiff < 0`）**：`rate = 2.2`，响应更果断，防止撞穿模型。

```ts
export function stepLogDistance(current: number, target: number, dt: number): number {
  const safeCur = Math.max(0.2, current);
  const safeTarget = Math.max(0.2, target);
  const logDiff = Math.log(safeTarget) - Math.log(safeCur);
  if (Math.abs(logDiff) <= 0.005) return safeTarget;
  const rate = logDiff > 0 ? 1.35 : 2.2;
  const alpha = 1 - Math.exp(-Math.min(Math.max(dt, 0.001), 0.1) * rate);
  return Math.exp(Math.log(safeCur) + logDiff * alpha);
}
```

每帧在 `app.on('update', dt)` 中推进 `smoothedDistance`，并调用 `camera.reanchorDistance(next)` 静默更新虚拟观察距离（画面位置与朝向零跳变）。

---

### 6.2 综合速度计算公式拆解

在 `GaussianViewer` 中，漫游速度、鼠标平移/环视灵敏度、滚轮倍率由以下统一公式联动：

```ts
// 成员变量
private navigationScale = 1;                  // 业务模式缩放（正常为 1，精细对准模式为 0.25）
private userSpeedFactor = getGlobalNavSpeed(); // 用户手动速度倍率（0.05 ~ 20，默认 1）

// 派生系数
private get effectiveScale() {
  return this.navigationScale * this.userSpeedFactor;
}
private get pointerScale() {
  // 平移灵敏度：限制在 0.05 ~ 2 倍，避免超高漫游倍率下鼠标拖动失控
  return Math.max(0.05, Math.min(2, this.effectiveScale));
}
private get wheelScale() {
  // 滚轮缩放灵敏度：开平方压缩并限制在 0.15 ~ 1.5 倍，手感更线性
  return Math.max(0.15, Math.min(1.5, Math.sqrt(this.effectiveScale)));
}

// WASD 实时飞行速度（单位：米/秒）
speed: () => {
  // 1. 参考距离 = min(场景尺寸, 当前平滑测距或相机距离)
  const refDist = Math.min(this.size, this.smoothedDistance ?? camera.navigationDistance);
  // 2. 基础速度 = 参考距离的 35%，保底 1.0 m/s
  const base = Math.max(refDist * 0.35, 1.0);
  // 3. 精细基准上限 2.5 m/s：用户调低倍率时向精细基准平滑过渡
  const fine = Math.min(base, 2.5);
  const blend = Math.min(1, (this.userSpeedFactor - 0.04) / 0.96);
  return (this.navigationScale < 1 ? fine : fine + (base - fine) * blend) * this.effectiveScale;
}
```

> **设计亮点**：如果 `uav_plan` 不需要「精细对准模式」，可直接使用 `AdaptiveNavigation.flySpeed()` 的简化版：`Math.max(Math.min(sceneSize, navDist) * 0.35, 1.0) * userSpeedFactor`。

---

### 6.3 四种手动调速交互与全局状态同步

用户可通过 4 种极其顺手的方式调节 `userSpeedFactor`（范围 `0.05x ~ 20x`），并且全部同步至 `localStorage`（key: `geosv.global.nav-speed.v1`）与订阅者，刷新页面或切换模块自动保持：

1. **按钮左右拖拽（指数 Scrubbing）**：鼠标按住顶栏速度按钮左右拖动，每右移 `60px`（`ViewportPerfControls` 中为 `80px`）按指数放大 `1.5x`（或 `2x`），覆盖 0.05x~20x 跨越毫无压力：
   ```ts
   const dx = event.clientX - speedDragStartX;
   const nextFactor = speedDragStartFactor * Math.pow(1.5, dx / 60);
   setGlobalNavSpeed(nextFactor);
   ```
2. **悬停滚轮微调**：鼠标悬停在速度按钮上滚动滚轮，单格 `× 1.25` 或 `÷ 1.25`（组件版为 `1.15`）。
3. **双击复位**：双击速度按钮直接恢复 `1.0x`。
4. **全局键盘快捷键**：未聚焦表单元素时，按 `+` / `=` / 小键盘 `+` 加速，按 `-` / 小键盘 `-` 减速：
   ```ts
   function onWindowKeyDown(e: KeyboardEvent) {
     if (e.ctrlKey || e.metaKey || e.altKey) return;
     const tag = (e.target as HTMLElement | null)?.tagName;
     if (tag && /^(INPUT|TEXTAREA|SELECT)$/.test(tag)) return;
     const plus = e.code === 'Equal' || e.code === 'NumpadAdd' || e.key === '+';
     const minus = e.code === 'Minus' || e.code === 'NumpadSubtract' || e.key === '-';
     if (!plus && !minus) return;
     e.preventDefault();
     setGlobalNavSpeed(getGlobalNavSpeed() * (plus ? 1.5 : 1 / 1.5));
   }
   ```

**数值格式化规范**：
```ts
function formatSpeedFactor(val: number): string {
  if (val >= 10) return `${val.toFixed(0)}x`; // 10x ~ 20x
  if (val >= 1) return `${val.toFixed(1)}x`;  // 1.0x ~ 9.9x
  return `${val.toFixed(2)}x`;                // 0.05x ~ 0.99x
}
```

---

## 七、在 `uav-editor` 引擎模块中的精准复用与改造指南

本节基于对目标工程 `E:\Geosv_space\uav-front-end\apps\uav-editor` 现有源码（`AppCore`、`SceneBuilder`、`LayerManager`、`OrbitCameraComponent`、`GaussianModule`、`IframeBridge`）的核对，给出精准到文件与方法的对接改造方案。

### 7.1 `uav-editor` 现状核对与关键差异（必读）

| 对比维度 | `uav-editor` 现状 | `ply_pcd` 复用目标 | 迁移处理建议 |
| --- | --- | --- | --- |
| **PlayCanvas 版本** | `^2.16.1` | `^2.24.2` | 建议在 `uav-editor/package.json` 升级至 `playcanvas@^2.24.2`，确保 `gsplat.antiAliasFilterSize`、`alphaClipForward`、`splatBudgetMode`、`radialSorting`、`colorUpdateAngle` 与 `CameraFrame.colorEnhance` 全部可用 |
| **高斯所在图层** | 自定义 `gaussian` 图层（`LayerManager.getLayer('gaussian')`） | 默认 `pc.LAYERID_WORLD` | **极关键**：`AdaptiveNavigation` 与 `beginPan` 调用 `picker.prepare(...)` 时，**必须传入 `gaussian` 图层**（而非 `LAYERID_WORLD`），否则 GPU 深度探测与锚定平移全部打空 |
| **坐标系约定** | `SceneBuilder` 网格在 XOZ 平面、`OrbitCameraComponent` 为 **Y-Up** | `ViewportCameraController` 为 **Z-Up** | 若 `uav-editor` 保持 Y-Up，需将相机控制器 `up` 轴改为 `(0, 1, 0)`（见下方 7.2 补丁）；若后续统一测绘 Z-Up，则零改动复用并把网格改到 XOY 平面 |
| **相机与操控** | `OrbitCameraComponent`（仅简单轨道旋转 + 固定线性滚轮 `delta * 0.1`，无 WASD、无深度自适应） | `ViewportCameraController` + `SceneNavigationController` + `AdaptiveNavigation` | 直接替换 `OrbitCameraComponent`，通过 `ModuleManager` 封装为独立 `NavigationModule` 或在 `AppCore` 统一管理 |
| **输入设备** | `AppCore` 仅传入了 `mouse` 与 `touch`，未初始化 `keyboard` | 需要 `canvas.tabIndex = 0` + DOM 键鼠监听 | `SceneNavigationController` 直接监听 `canvas` DOM 键盘事件，但需注意 `uav-editor` 运行在 `iframe` 内，点击画布时须同时 `canvas.focus()` |
| **UI 通信机制** | 通过 `IframeBridge` + `EventBus` 与外层业务页通信 | Vue 面板直接调用 `GaussianViewer` 方法 | 在 `GaussianModule` 中监听 `eventBus` 效果/速度事件，外层 UI 通过 `IframeBridge` 下发参数即可 |

---

### 7.2 分文件改造清单（精准对接 `AppCore` / `SceneBuilder` / `GaussianModule`）

#### 第 1 步：拷贝核心文件到 `uav-editor/src/core/`

从 `ply_pcd/web/src/engine/core/` 直接拷贝以下 3 个纯 TypeScript 文件到 `uav-editor/src/core/`（几乎无需改动）：
- `ViewportCameraController.ts`
- `SceneNavigationController.ts`
- `AdaptiveNavigation.ts`

> **若 `uav-editor` 继续保持 Y-Up 坐标系**，仅需修改 `ViewportCameraController.ts` 中 3 处轴向定义（若改用测绘 Z-Up 则跳过此步）：
> ```ts
> // 原 Z-Up：private readonly zUp = new pc.Vec3(0, 0, 1);
> // 改 Y-Up：
> private readonly up = new pc.Vec3(0, 1, 0);
> private readonly worldUp = new pc.Vec3(0, 1, 0);
>
> // rotateDirection 中改为水平面 XZ、仰角 Y：
> const horizontal = Math.hypot(d.x, d.z);
> const yaw = horizontal > 1e-6
>   ? Math.atan2(d.x, d.z)
>   : Math.atan2(-Math.sign(d.y) * this.up.x, -Math.sign(d.y) * this.up.z);
> const pitch = Math.atan2(d.y, horizontal) * 180 / Math.PI + verticalDegrees;
>
> // setDirectionFromAngles 中改为 Y 轴为仰角：
> this.direction.set(horizontal * Math.sin(yaw), Math.sin(pitch), horizontal * Math.cos(yaw)).normalize();
> ```

#### 第 2 步：在 `uav-editor/src/core/Application.ts`（`AppCore`）初始化渲染管线

在 `AppCore` 构造函数中补齐 `maxPixelRatio`、`app.scene.gsplat` 默认参数，并在 `SceneBuilder.build()` 创建完 `MainCamera` 后挂载 `pc.CameraFrame`：

```ts
// uav-editor/src/core/Application.ts
import * as pc from 'playcanvas';
import { GLOBAL_GAUSSIAN_DISPLAY } from './GaussianDisplayDefaults'; // 拷贝自 ply_pcd Application.ts

// 1. 分辨率与 GSplat 内核默认配置（在 this.app.start() 之前或之后均可）
this.app.graphicsDevice.maxPixelRatio = GLOBAL_GAUSSIAN_DISPLAY.nativeResolution
  ? window.devicePixelRatio
  : 1;

const gsplat = this.app.scene.gsplat;
gsplat.enableIds = true; // 必须开启，供 Picker 深度探测、锚定平移与点击选航点使用
gsplat.alphaClip = 0.05;
gsplat.useTonemap = true;
gsplat.antiAlias = true;
gsplat.antiAliasFilterSize = GLOBAL_GAUSSIAN_DISPLAY.antiAliasFilterSize;
gsplat.alphaClipForward = GLOBAL_GAUSSIAN_DISPLAY.alphaClipForward;
gsplat.splatBudgetMode = pc.GSPLAT_BUDGET_LIMIT;
gsplat.splatBudget = GLOBAL_GAUSSIAN_DISPLAY.splatBudget;
gsplat.minPixelSize = GLOBAL_GAUSSIAN_DISPLAY.minPixelSize;
gsplat.dataFormat = GLOBAL_GAUSSIAN_DISPLAY.highPrecisionBuffer
  ? pc.GSPLATDATA_LARGE
  : pc.GSPLATDATA_COMPACT;
gsplat.radialSorting = GLOBAL_GAUSSIAN_DISPLAY.radialSorting;
gsplat.colorUpdateAngle = GLOBAL_GAUSSIAN_DISPLAY.shUpdateAngle;
this.app.scene.exposure = GLOBAL_GAUSSIAN_DISPLAY.exposure;
```

#### 第 3 步：在 `uav-editor/src/core/SceneBuilder.ts` 升级相机并移除旧 `OrbitCameraComponent`

`SceneBuilder.createCamera()` 当前只把 `gaussianLayer.id` 放进了 `camera.layers`，建议保留 `flightPaths` / `gaussian` / `ui` 对应图层，并设置合理 `nearClip`、`farClip`、`fov`、`toneMapping` 与 `CameraFrame`：

```ts
// uav-editor/src/core/SceneBuilder.ts -> createCamera()
const camera = new pc.Entity('MainCamera');
const gaussianLayer = this.layerManager.getLayer('gaussian');
const flightPathsLayer = this.layerManager.getLayer('flightPaths');
const worldLayer = this.app.scene.layers.getLayerById(pc.LAYERID_WORLD);

const cameraComponent = camera.addComponent('camera', {
  clearColor: new pc.Color(0, 0, 0),
  nearClip: 0.2,      // 原值 1 过大，靠近高斯模型/杆塔时易裁切，建议改为 0.1~0.2
  farClip: 100000,    // 原值 5000 在大范围航线场景下易裁切远景
  fov: 45,
  toneMapping: pc.TONEMAP_NEUTRAL,
  layers: [worldLayer?.id, gaussianLayer?.id, flightPathsLayer?.id].filter((id): id is number => id !== undefined),
}) as pc.CameraComponent;

this.app.root.addChild(camera);

// 挂载 CameraFrame 后处理（对比度 / 饱和度 / 高光阴影 / CAS 微锐化）
try {
  const frame = new pc.CameraFrame(this.app, cameraComponent);
  frame.rendering.samples = 1;
  frame.rendering.toneMapping = pc.TONEMAP_NEUTRAL;
  frame.rendering.sharpness = 0.08;
  frame.grading.enabled = true;
  frame.grading.contrast = 0.95;
  frame.grading.saturation = 1.46;
  frame.colorEnhance.enabled = true;
  frame.colorEnhance.highlights = -0.15;
  frame.colorEnhance.shadows = 0.08;
  frame.update();
  // 建议将 camera 和 cameraFrame 暴露给 AppCore / ModuleManager 供各模块调用
} catch {
  // 受限 WebGL 上下文降级
}
```

#### 第 4 步：对接 `AdaptiveNavigation` 与 `SceneNavigationController`（特别注意 `gaussian` 图层！）

由于 `uav-editor` 把高斯模型放在自定义 `gaussian` 图层，`AdaptiveNavigation.ts` 与 `beginPan` 内的 `picker.prepare` 需读取该图层：

```ts
// 在 AdaptiveNavigation.ts 的 probeSurfaceDistance 中，将写死的 LAYERID_WORLD 改为可配置图层列表：
const pickLayers = [
  this.options.app.scene.layers.getLayerByName('gaussian'),
  this.options.app.scene.layers.getLayerById(pc.LAYERID_WORLD),
].filter((l): l is pc.Layer => Boolean(l));

picker.prepare(camComp, this.options.app.scene, pickLayers);
```

并在 `AppCore` 的 `app.on('update', dt)` 中统一驱动步进（与 `this.moduleManager.update(dt)` 同帧执行，避免双 rAF 抖动）：

```ts
this.app.on('update', (dt) => {
  this.navCtrl.step(dt);
  this.moduleManager.update(dt);
});
```

#### 第 5 步：在 `uav-editor/src/modules/gaussian/GaussianModule.ts` 接入效果设置与模型聚焦

在 `GaussianModule` 中补齐效果设置与原先预留的 `changePrecision()`，并在模型加载完成后自动更新相机包围盒与场景基准尺寸：

```ts
// uav-editor/src/modules/gaussian/GaussianModule.ts
protected async initialize() {
  // 1. 补齐原有 TODO：缓冲精度切换
  this.eventBus.on('gaussian:precision', (highPrecision: boolean) => {
    this.app.scene.gsplat.dataFormat = highPrecision ? pc.GSPLATDATA_LARGE : pc.GSPLATDATA_COMPACT;
  });

  // 2. 画面效果设置（色调映射 / 曝光 / 抗锯齿 / 滤波柔和度 / 边缘去噪 / 背景色）
  this.eventBus.on('gaussian:display', (cfg: {
    toneMapping?: GaussianToneMapping;
    exposure?: number;
    antiAlias?: GaussianAntiAlias;
    antiAliasFilterSize?: number;
    alphaClipForward?: number;
    background?: ViewerBackground;
  }) => {
    // 直接复用本文第二章 2.2 节的 setter 方法
  });

  // 3. 高级调色（对比度 / 饱和度 / 高光 / 阴影 / 锐化）
  this.eventBus.on('gaussian:grading', (params) => {
    // 直接复用本文第二章 2.3 节的 setColorGrading(params)
  });

  // 4. 点预算与性能（budget、isMaxTier、minPixelSize、radialSorting、shUpdateAngle、fov）
  this.eventBus.on('gaussian:performance', (cfg) => {
    // 直接复用本文第二章 2.4 节的 setSplatBudget 等方法
  });

  // 5. 漫游速度倍率设置（0.05 ~ 20）
  this.eventBus.on('camera:speed', (factor: number) => {
    this.navService.setSpeedFactor(factor);
  });
}
```

模型加载完成后（`createGaussianEntity` 末尾），利用 `asset.resource.aabb`（或已有的 `this.gaussianBounds`）自动刷新相机视角与速度基准：

```ts
const aabb = (asset.resource as { aabb?: pc.BoundingBox })?.aabb;
if (aabb) {
  this.eventBus.emit('camera:frameBounds', {
    min: aabb.getMin(),
    max: aabb.getMax(),
    diagonal: Math.max(aabb.halfExtents.length() * 2, 1),
  });
}
```

---

### 7.3 IframeBridge 通信事件建议与避坑清单

1. **Iframe 键盘焦点问题（高频坑）**：`uav-editor` 嵌套在业务系统 `iframe` 内，外层点击工具栏按钮后焦点会离开 `iframe`，导致 WASD 和 `+/-` 调速键无响应。建议：① 在 `canvas` 的 `pointerdown` 中调用 `window.focus(); canvas.focus();`；② 外层点击调速或切完设置面板后，通过 `IframeBridge` 通知子页面重新聚焦画布。
2. **`gaussian` 自定义图层必须加入 Picker**：`uav-editor` 的高斯实体位于 `LayerManager` 创建的 `gaussian` 图层，而非默认 `World` 图层；所有 `pc.Picker.prepare` 调用必须显式包含 `gaussian` 图层，否则深度自适应调速、锚定平移和点击表面落航点都会失效。
3. **必须开启 `gsplat.enableIds = true` 与 `alphaClip = 0.05`**：否则即使图层传对了，`getWorldPointAsync` 也无法从高斯模型读出有效深度。
4. **航点编辑与相机操控互斥**：后续在 `uav-editor` 中新增航线规划模块（如拖拽航点 Gizmo 或点击表面新增航点）时，通过 `SceneNavigationController` 的 `blocked: () => isEditingRoute` 临时屏蔽键鼠漫游，并在拖拽开始时调用 `navCtrl.clear()` 防止松手后视角乱甩或粘键。
5. **禁止与 PlayCanvas 混跑双 rAF**：务必给 `SceneNavigationController` 传入 `manualStep: true`，并在 `AppCore` 的 `app.on('update', dt)` 中统一调用 `navCtrl.step(dt)`。
6. **避免 `nearClip` 过大**：`SceneBuilder.ts` 当前 `nearClip: 1` 在贴近检查杆塔/建筑时容易裁切近景，建议调整为 `0.1 ~ 0.2`，同时将 `farClip` 提升至 `100000`。
