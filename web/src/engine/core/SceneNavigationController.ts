/** Camera navigation independent of the scene renderer and model format. */
export interface SceneNavigationCamera {
  move(forward: number, right: number, up: number): void;
  look(dx: number, dy: number): void;
  pan(dx: number, dy: number): void;
  dolly(delta: number): void;
}

export interface SceneNavigationOptions {
  camera: SceneNavigationCamera;
  canvas: HTMLCanvasElement;
  speed: () => number;
  blocked?: () => boolean;
  keyboardOnly?: boolean;
  rightButtonPan?: boolean;
  beginPan?: (x: number, y: number, pointer: () => { x: number; y: number }) => Promise<(x: number, y: number) => void>;
  frame?: (callback: FrameRequestCallback) => number;
  cancelFrame?: (handle: number) => void;
  /** When true, caller drives step(dt) inside its own render loop (e.g. PlayCanvas app.on('update')) to avoid dual-rAF phase jitter. */
  manualStep?: boolean;
}

export function navigationVector(keys: ReadonlySet<string>, speed: number, elapsedSeconds: number): [number, number, number] {
  const forward = Number(keys.has('KeyW')) - Number(keys.has('KeyS'));
  const right = Number(keys.has('KeyD')) - Number(keys.has('KeyA'));
  const up = Number(keys.has('KeyE')) - Number(keys.has('KeyQ'));
  const magnitude = Math.hypot(forward, right, up);
  if (!magnitude) return [0, 0, 0];
  const distance = speed * Math.min(Math.max(elapsedSeconds, 0), 0.1) / magnitude;
  return [forward * distance, right * distance, up * distance];
}

export class SceneNavigationController {
  private readonly events = new AbortController();
  private readonly keys = new Set<string>();
  private readonly frame: (callback: FrameRequestCallback) => number;
  private readonly cancelFrame: (handle: number) => void;
  private frameHandle = 0;
  private lastFrame = 0;
  private dragging: 'look' | 'pan' | null = null;
  private pointer = { x: 0, y: 0 };
  private pendingLookX = 0;
  private pendingLookY = 0;
  private panTo?: (x: number, y: number) => void;
  private gesture = 0;

  constructor(private readonly options: SceneNavigationOptions) {
    const { canvas } = options;
    const { signal } = this.events;
    this.frame = options.frame ?? (callback => window.requestAnimationFrame(callback));
    this.cancelFrame = options.cancelFrame ?? (handle => window.cancelAnimationFrame(handle));
    canvas.tabIndex = canvas.tabIndex < 0 ? 0 : canvas.tabIndex;
    canvas.addEventListener('keydown', event => {
      if (!/^Key[WASDQE]$/.test(event.code) && event.code !== 'ShiftLeft' && event.code !== 'ShiftRight') return;
      if (this.blocked()) return;
      this.keys.add(event.code);
      event.preventDefault();
    }, { signal });
    canvas.addEventListener('keyup', event => { this.keys.delete(event.code); }, { signal });
    canvas.addEventListener('blur', () => this.clear(), { signal });
    window.addEventListener('blur', () => this.clear(), { signal });
    if (!options.keyboardOnly) canvas.addEventListener('pointerdown', event => {
      if (this.blocked() || (event.button !== 0 && event.button !== 1 && !(options.rightButtonPan && event.button === 2))) return;
      canvas.focus();
      this.dragging = event.button === 0 ? 'look' : 'pan';
      this.pointer = { x: event.clientX, y: event.clientY };
      const gesture = ++this.gesture;
      this.panTo = undefined;
      if (this.dragging === 'pan' && options.beginPan) {
        const start = this.pointer;
        void options.beginPan(start.x, start.y, () => this.pointer).then(panTo => {
          if (gesture !== this.gesture) return;
          this.panTo = panTo;
        });
      }
      if (event.button === 1) event.preventDefault();
    }, { signal });
    if (!options.keyboardOnly) window.addEventListener('pointermove', event => {
      if (!this.dragging) return;
      if (this.blocked()) { this.clear(); return; }
      const dx = event.clientX - this.pointer.x;
      const dy = event.clientY - this.pointer.y;
      this.pointer = { x: event.clientX, y: event.clientY };
      if (this.dragging === 'look') {
        this.pendingLookX += dx;
        this.pendingLookY += dy;
      } else if (this.panTo) this.panTo(event.clientX, event.clientY);
      else options.camera.pan(dx, dy);
    }, { signal });
    if (!options.keyboardOnly) window.addEventListener('pointerup', () => { this.dragging = null; }, { signal });
    if (!options.keyboardOnly) canvas.addEventListener('wheel', event => {
      if (this.blocked()) return;
      event.preventDefault();
      if (options.beginPan) { this.gesture++; this.panTo = undefined; this.dragging = null; }
      const raw = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? canvas.clientHeight : 1);
      const clamped = Math.max(-140, Math.min(140, raw));
      const mod = event.shiftKey ? 2.5 : event.altKey ? 0.25 : 1;
      options.camera.dolly(clamped * mod);
    }, { passive: false, signal });
    canvas.addEventListener('contextmenu', event => event.preventDefault(), { signal });
    if (!options.manualStep) this.frameHandle = this.frame(this.tick);
  }

  clear(): void {
    this.gesture++;
    this.panTo = undefined;
    this.keys.clear();
    this.dragging = null;
    this.pendingLookX = 0;
    this.pendingLookY = 0;
  }

  destroy(): void {
    this.events.abort();
    if (this.frameHandle) this.cancelFrame(this.frameHandle);
    this.clear();
  }

  private blocked(): boolean {
    return this.options.blocked?.() ?? false;
  }

  step(elapsedSeconds: number): void {
    if (this.blocked()) {
      this.clear();
      return;
    }
    const dt = Math.min(Math.max(elapsedSeconds, 0), 0.1);
    if (this.pendingLookX || this.pendingLookY) {
      // Crisp sub-100ms exponential smoothing eliminates discrete mouse-polling quantization jitter during stationary rotation
      const alpha = dt > 0 ? 1 - Math.exp(-dt * 28) : 1;
      const lx = Math.abs(this.pendingLookX) < 0.05 ? this.pendingLookX : this.pendingLookX * alpha;
      const ly = Math.abs(this.pendingLookY) < 0.05 ? this.pendingLookY : this.pendingLookY * alpha;
      this.pendingLookX -= lx;
      this.pendingLookY -= ly;
      if (lx || ly) this.options.camera.look(lx, ly);
    }
    if (this.options.canvas === document.activeElement) {
      const multiplier = this.keys.has('ShiftLeft') || this.keys.has('ShiftRight') ? 5 : 1;
      const [forward, right, up] = navigationVector(this.keys, this.options.speed() * multiplier, dt);
      if (forward || right || up) this.options.camera.move(forward, right, up);
    }
  }

  private readonly tick = (time: number): void => {
    const elapsed = this.lastFrame ? (time - this.lastFrame) / 1000 : 0;
    this.lastFrame = time;
    this.step(elapsed);
    this.frameHandle = this.frame(this.tick);
  };
}
