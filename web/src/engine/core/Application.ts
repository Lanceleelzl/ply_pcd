import * as pc from 'playcanvas';
import { ResourceScope } from '../../shared/resource-scope';
import { DesktopApplication } from './DesktopApplication';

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

const GLOBAL_BUDGET_STORAGE_KEY = 'geosv.global.splat-budget.v1';
const GLOBAL_NAV_SPEED_STORAGE_KEY = 'geosv.global.nav-speed.v1';

export interface GlobalSplatBudgetState {
  budgetMillion: number;
  maxMillion: number;
  hasCustomMax: boolean;
}

export interface GlobalHardwareBudgetInfo {
  gpu: string;
  maxTextureSize: number;
  recommendedMaxMillion: number;
}

const activeApps = new Set<pc.Application>();
const budgetListeners = new Set<(state: GlobalSplatBudgetState) => void>();
const speedListeners = new Set<(factor: number) => void>();
let cachedHardwareInfo: GlobalHardwareBudgetInfo | undefined;

function readStoredGlobalBudget(): GlobalSplatBudgetState {
  try {
    const raw = typeof localStorage !== 'undefined' ? localStorage.getItem(GLOBAL_BUDGET_STORAGE_KEY) : null;
    if (raw) {
      const parsed = JSON.parse(raw) as Partial<GlobalSplatBudgetState>;
      const maxMillion = Math.round(Math.max(300, Math.min(6000, Number(parsed.maxMillion) || 2000)));
      const budgetMillion = Math.round(Math.max(100, Math.min(maxMillion, Number(parsed.budgetMillion) || 500)));
      return { budgetMillion, maxMillion, hasCustomMax: Boolean(parsed.hasCustomMax) };
    }
  } catch {
    // ignore storage errors
  }
  return { budgetMillion: 500, maxMillion: 2000, hasCustomMax: false };
}

function readStoredGlobalNavSpeed(): number {
  try {
    const raw = typeof localStorage !== 'undefined' ? localStorage.getItem(GLOBAL_NAV_SPEED_STORAGE_KEY) : null;
    if (raw) {
      const n = Number(raw);
      if (Number.isFinite(n)) return Math.max(0.05, Math.min(20, n));
    }
  } catch {
    // ignore storage errors
  }
  return 1;
}

let globalBudgetState: GlobalSplatBudgetState = readStoredGlobalBudget();
let globalNavSpeedFactor: number = readStoredGlobalNavSpeed();

function applyBudgetToApp(app: pc.Application, state: GlobalSplatBudgetState) {
  const gsplat = app.scene?.gsplat;
  if (!gsplat) return;
  const budget = Math.round(Math.max(500_000, Math.min(80_000_000, state.budgetMillion * 10_000)));
  const isMaxTier = state.budgetMillion >= state.maxMillion;
  gsplat.splatBudgetMode = isMaxTier ? pc.GSPLAT_BUDGET_TARGET : pc.GSPLAT_BUDGET_LIMIT;
  gsplat.splatBudget = budget;
  gsplat.dirty = true;
}

export function getGlobalSplatBudget(): GlobalSplatBudgetState {
  return { ...globalBudgetState };
}

export function subscribeGlobalSplatBudget(listener: (state: GlobalSplatBudgetState) => void): () => void {
  budgetListeners.add(listener);
  return () => { budgetListeners.delete(listener); };
}

export function setGlobalSplatBudget(
  budgetMillion: number,
  maxMillion?: number,
  markCustomMax = false,
): GlobalSplatBudgetState {
  const nextMax = maxMillion !== undefined
    ? Math.round(Math.max(300, Math.min(6000, Number(maxMillion) || globalBudgetState.maxMillion)))
    : globalBudgetState.maxMillion;
  const nextBudget = Math.round(Math.max(100, Math.min(nextMax, Number(budgetMillion) || globalBudgetState.budgetMillion)));
  globalBudgetState = {
    budgetMillion: nextBudget,
    maxMillion: nextMax,
    hasCustomMax: markCustomMax ? true : globalBudgetState.hasCustomMax,
  };
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(GLOBAL_BUDGET_STORAGE_KEY, JSON.stringify(globalBudgetState));
    }
  } catch {
    // ignore storage errors
  }
  for (const app of activeApps) {
    applyBudgetToApp(app, globalBudgetState);
  }
  const snapshot = { ...globalBudgetState };
  for (const listener of budgetListeners) listener(snapshot);
  return snapshot;
}

export function getGlobalNavSpeed(): number {
  return globalNavSpeedFactor;
}

export function subscribeGlobalNavSpeed(listener: (factor: number) => void): () => void {
  speedListeners.add(listener);
  return () => { speedListeners.delete(listener); };
}

export function setGlobalNavSpeed(factor: number): number {
  if (!Number.isFinite(factor)) return globalNavSpeedFactor;
  const clamped = Math.max(0.05, Math.min(20, factor));
  if (Math.abs(clamped - globalNavSpeedFactor) < 1e-6) return globalNavSpeedFactor;
  globalNavSpeedFactor = clamped;
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(GLOBAL_NAV_SPEED_STORAGE_KEY, String(clamped));
    }
  } catch {
    // ignore storage errors
  }
  for (const listener of speedListeners) listener(clamped);
  return clamped;
}

export function detectHardwareFromGl(gl?: WebGL2RenderingContext | WebGLRenderingContext | null): GlobalHardwareBudgetInfo {
  let gpu = '未知 GPU';
  let maxTextureSize = 4096;
  try {
    if (gl) {
      maxTextureSize = Number(gl.getParameter(gl.MAX_TEXTURE_SIZE)) || 4096;
      const ext = gl.getExtension('WEBGL_debug_renderer_info');
      gpu = String((ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER)) || gpu);
    }
  } catch {
    // ignore WebGL query errors
  }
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

export function detectGlobalHardwareBudgetLimit(): GlobalHardwareBudgetInfo {
  if (cachedHardwareInfo) return cachedHardwareInfo;
  for (const app of activeApps) {
    const dev = app.graphicsDevice as unknown as { gl?: WebGL2RenderingContext | WebGLRenderingContext };
    if (dev?.gl) {
      cachedHardwareInfo = detectHardwareFromGl(dev.gl);
      return cachedHardwareInfo;
    }
  }
  try {
    if (typeof document !== 'undefined') {
      const c = document.createElement('canvas');
      const gl = c.getContext('webgl2') || c.getContext('webgl');
      if (gl) {
        cachedHardwareInfo = detectHardwareFromGl(gl);
        return cachedHardwareInfo;
      }
    }
  } catch {
    // ignore
  }
  return { gpu: '未知 GPU', maxTextureSize: 4096, recommendedMaxMillion: 1200 };
}

interface RegistrationApplicationOptions {
  canvas: HTMLCanvasElement;
  viewport: HTMLElement;
  clearColor?: pc.Color;
}

export class RegistrationApplication {
  readonly app: pc.Application;
  readonly camera: pc.Entity;
  readonly cameraFrame?: pc.CameraFrame;

  private readonly resources = new ResourceScope();

  constructor(options: RegistrationApplicationOptions) {
    try {
      const keyboard = new pc.Keyboard(window);
      this.resources.add(() => keyboard.detach());
      const mouse = new pc.Mouse(options.canvas);
      this.resources.add(() => mouse.detach());
      const touch = new pc.TouchDevice(options.canvas);
      this.resources.add(() => touch.detach());
      this.app = new DesktopApplication(options.canvas, { mouse, touch, keyboard });
      this.resources.add(() => this.app.destroy());
      this.app.graphicsDevice.maxPixelRatio = GLOBAL_GAUSSIAN_DISPLAY.nativeResolution ? window.devicePixelRatio : 1;
      this.app.setCanvasFillMode(pc.FILLMODE_NONE, options.viewport.clientWidth, options.viewport.clientHeight);
      this.app.setCanvasResolution(pc.RESOLUTION_AUTO);

      const gsplat = this.app.scene.gsplat;
      gsplat.alphaClip = 0.1;
      gsplat.useTonemap = true;
      gsplat.antiAlias = true;
      gsplat.antiAliasFilterSize = GLOBAL_GAUSSIAN_DISPLAY.antiAliasFilterSize;
      gsplat.alphaClipForward = GLOBAL_GAUSSIAN_DISPLAY.alphaClipForward;
      activeApps.add(this.app);
      this.resources.add(() => activeApps.delete(this.app));
      applyBudgetToApp(this.app, globalBudgetState);
      gsplat.minPixelSize = GLOBAL_GAUSSIAN_DISPLAY.minPixelSize;
      gsplat.dataFormat = GLOBAL_GAUSSIAN_DISPLAY.highPrecisionBuffer ? pc.GSPLATDATA_LARGE : pc.GSPLATDATA_COMPACT;
      gsplat.radialSorting = GLOBAL_GAUSSIAN_DISPLAY.radialSorting;
      gsplat.colorUpdateAngle = GLOBAL_GAUSSIAN_DISPLAY.shUpdateAngle;
      this.app.scene.exposure = GLOBAL_GAUSSIAN_DISPLAY.exposure;

      this.camera = new pc.Entity('Camera');
      const cameraComponent = this.camera.addComponent('camera', {
        clearColor: options.clearColor ?? new pc.Color(0, 0, 0),
        farClip: 100000,
        fov: GLOBAL_GAUSSIAN_DISPLAY.fov,
        toneMapping: pc.TONEMAP_NEUTRAL,
      }) as pc.CameraComponent;
      this.app.root.addChild(this.camera);

      try {
        const frame = new pc.CameraFrame(this.app, cameraComponent);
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
        this.cameraFrame = frame;
        this.resources.add(() => frame.destroy());
      } catch {
        this.cameraFrame = undefined;
      }

      const resizeObserver = new ResizeObserver(() => {
        this.app.resizeCanvas(options.viewport.clientWidth, options.viewport.clientHeight);
      });
      this.resources.add(() => resizeObserver.disconnect());
      resizeObserver.observe(options.viewport);
      this.app.start();
    } catch (error) {
      this.destroy();
      throw error;
    }
  }

  destroy(): void {
    this.resources.dispose();
  }
}
