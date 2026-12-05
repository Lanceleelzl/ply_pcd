import * as pc from 'playcanvas';
import type { ClickMoveEffectSnapshot } from './ClickMoveNavigation';

const MAX_POOL_SIZE = 3;
const FLOW_ARROW_POOL_PER_SLOT = 6;

/** Creates a unit XY quad centered at origin with standard [0, 1] UVs. */
function createUnitQuadMesh(device: pc.GraphicsDevice): pc.Mesh {
  const positions = [
    -1, -1, 0,
     1, -1, 0,
     1,  1, 0,
    -1,  1, 0,
  ];
  const uvs = [
    0, 0,
    1, 0,
    1, 1,
    0, 1,
  ];
  const indices = [0, 1, 2, 0, 2, 3];
  const mesh = new pc.Mesh(device);
  mesh.setPositions(positions);
  mesh.setUvs(0, uvs);
  mesh.setIndices(indices);
  mesh.update(pc.PRIMITIVE_TRIANGLES);
  return mesh;
}

function createProceduralTexture(
  device: pc.GraphicsDevice,
  size: number,
  draw: (ctx: CanvasRenderingContext2D, size: number) => void,
): pc.Texture | null {
  if (typeof document === 'undefined') return null;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;
  draw(ctx, size);
  const texture = new pc.Texture(device, {
    width: size,
    height: size,
    format: pc.PIXELFORMAT_RGBA8,
    mipmaps: true,
    minFilter: pc.FILTER_LINEAR_MIPMAP_LINEAR,
    magFilter: pc.FILTER_LINEAR,
    addressU: pc.ADDRESS_CLAMP_TO_EDGE,
    addressV: pc.ADDRESS_CLAMP_TO_EDGE,
  });
  texture.setSource(canvas);
  return texture;
}

function createSoftRingTexture(device: pc.GraphicsDevice): pc.Texture | null {
  return createProceduralTexture(device, 128, (ctx, size) => {
    const half = size / 2;
    const grad = ctx.createRadialGradient(half, half, 0, half, half, half);
    grad.addColorStop(0.0, 'rgba(255,255,255,0)');
    grad.addColorStop(0.72, 'rgba(255,255,255,0)');
    grad.addColorStop(0.8, 'rgba(255,255,255,0.2)');
    grad.addColorStop(0.86, 'rgba(255,255,255,0.92)');
    grad.addColorStop(0.92, 'rgba(255,255,255,0.22)');
    grad.addColorStop(1.0, 'rgba(255,255,255,0)');
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, size, size);
  });
}

/**
 * Draws a smooth curved crescent/swallowtail gradient arrow pointing toward -X (center),
 * with gently arched wings and a soft linear alpha fade from tip to tail.
 */
function createFlowArrowTexture(device: pc.GraphicsDevice): pc.Texture | null {
  return createProceduralTexture(device, 128, (ctx, size) => {
    const cy = size * 0.5;
    const grad = ctx.createLinearGradient(size * 0.16, cy, size * 0.88, cy);
    grad.addColorStop(0.0, 'rgba(255,255,255,0.96)');
    grad.addColorStop(0.32, 'rgba(255,255,255,0.78)');
    grad.addColorStop(0.72, 'rgba(255,255,255,0.22)');
    grad.addColorStop(1.0, 'rgba(255,255,255,0)');

    ctx.save();
    ctx.fillStyle = grad;
    ctx.shadowColor = 'rgba(255,255,255,0.42)';
    ctx.shadowBlur = size * 0.06;

    // Curved aerodynamic arrow silhouette: arched outer wings + concave curved inner notch
    ctx.beginPath();
    ctx.moveTo(size * 0.16, cy);
    ctx.quadraticCurveTo(size * 0.44, size * 0.28, size * 0.84, size * 0.14);
    ctx.quadraticCurveTo(size * 0.62, size * 0.36, size * 0.54, cy);
    ctx.quadraticCurveTo(size * 0.62, size * 0.64, size * 0.84, size * 0.86);
    ctx.quadraticCurveTo(size * 0.44, size * 0.72, size * 0.16, cy);
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  });
}

function createSoftGlowMaterial(color: pc.Color, texture: pc.Texture | null): pc.StandardMaterial {
  const mat = new pc.StandardMaterial();
  mat.useLighting = false;
  mat.diffuse = new pc.Color(0, 0, 0);
  mat.emissive = color.clone();
  if (texture) {
    mat.emissiveMap = texture;
    mat.opacityMap = texture;
    mat.opacityMapChannel = 'a';
  }
  mat.opacity = 0;
  mat.blendType = pc.BLEND_NORMAL;
  mat.cull = pc.CULLFACE_NONE;
  mat.depthWrite = false;
  mat.depthTest = false;
  mat.update();
  return mat;
}

interface ArrowNode {
  entity: pc.Entity;
  mat: pc.StandardMaterial;
}

interface EffectSlot {
  root: pc.Entity;
  convergeRing: pc.Entity;
  convergeRingMat: pc.StandardMaterial;
  echoRing: pc.Entity;
  echoRingMat: pc.StandardMaterial;
  flowArrows: ArrowNode[];
}

const COLOR_CONVERGE_RING = new pc.Color(0.32, 0.92, 0.8);
const COLOR_ECHO_RING = new pc.Color(0.42, 0.88, 0.98);
const COLOR_FLOW_ARROW = new pc.Color(0.42, 0.96, 0.85);

export class ClickMoveEffectRenderer {
  private readonly root: pc.Entity;
  private readonly quadMesh: pc.Mesh;
  private readonly ringTexture: pc.Texture | null;
  private readonly arrowTexture: pc.Texture | null;
  private readonly slots: EffectSlot[] = [];

  constructor(app: pc.AppBase, layer: pc.Layer) {
    this.root = new pc.Entity('ClickMoveEffects', app);
    app.root.addChild(this.root);

    const device = app.graphicsDevice;
    this.quadMesh = createUnitQuadMesh(device);
    this.ringTexture = createSoftRingTexture(device);
    this.arrowTexture = createFlowArrowTexture(device);

    const addQuad = (name: string, mat: pc.StandardMaterial, parent: pc.Entity): pc.Entity => {
      const entity = new pc.Entity(name, app);
      entity.addComponent('render', {
        meshInstances: [new pc.MeshInstance(this.quadMesh, mat)],
        layers: [layer.id],
        castShadows: false,
        receiveShadows: false,
      });
      parent.addChild(entity);
      return entity;
    };

    for (let i = 0; i < MAX_POOL_SIZE; i++) {
      const slotRoot = new pc.Entity(`ClickMoveSlot_${i}`, app);
      slotRoot.enabled = false;
      this.root.addChild(slotRoot);

      const convergeRingMat = createSoftGlowMaterial(COLOR_CONVERGE_RING, this.ringTexture);
      const echoRingMat = createSoftGlowMaterial(COLOR_ECHO_RING, this.ringTexture);

      const convergeRing = addQuad('ConvergeRing', convergeRingMat, slotRoot);
      const echoRing = addQuad('EchoRing', echoRingMat, slotRoot);

      const flowArrows: ArrowNode[] = [];
      for (let a = 0; a < FLOW_ARROW_POOL_PER_SLOT; a++) {
        const mat = createSoftGlowMaterial(COLOR_FLOW_ARROW, this.arrowTexture);
        const entity = addQuad(`FlowArrow_${a}`, mat, slotRoot);
        flowArrows.push({ entity, mat });
      }

      this.slots.push({
        root: slotRoot,
        convergeRing,
        convergeRingMat,
        echoRing,
        echoRingMat,
        flowArrows,
      });
    }
  }

  sync(snapshots: ClickMoveEffectSnapshot[]): void {
    for (let i = 0; i < this.slots.length; i++) {
      const slot = this.slots[i];
      const snap = snapshots[i];
      if (!snap) {
        if (slot.root.enabled) slot.root.enabled = false;
        continue;
      }

      if (!slot.root.enabled) slot.root.enabled = true;
      slot.root.setPosition(snap.center.x, snap.center.y, snap.center.z + snap.lift);

      const showConverge = snap.convergeRing.opacity > 0.005 && snap.convergeRing.radius > 1e-4;
      slot.convergeRing.enabled = showConverge;
      if (showConverge) {
        const s = snap.convergeRing.radius;
        slot.convergeRing.setLocalScale(s, s, 1);
        slot.convergeRingMat.opacity = snap.convergeRing.opacity;
        slot.convergeRingMat.update();
      }

      const showEcho = snap.echoRing.opacity > 0.005 && snap.echoRing.radius > 1e-4;
      slot.echoRing.enabled = showEcho;
      if (showEcho) {
        const s = snap.echoRing.radius;
        slot.echoRing.setLocalScale(s, s, 1);
        slot.echoRingMat.opacity = snap.echoRing.opacity;
        slot.echoRingMat.update();
      }

      for (let a = 0; a < slot.flowArrows.length; a++) {
        const node = slot.flowArrows[a];
        const data = snap.flowArrows[a];
        const visible = Boolean(data && data.opacity > 0.005 && data.scale > 1e-4);
        node.entity.enabled = visible;
        if (visible && data) {
          const rad = (data.angleDeg * Math.PI) / 180;
          node.entity.setLocalPosition(Math.cos(rad) * data.distance, Math.sin(rad) * data.distance, 0);
          node.entity.setLocalEulerAngles(0, 0, data.angleDeg);
          node.entity.setLocalScale(data.scale, data.scale, 1);
          node.mat.opacity = data.opacity;
          node.mat.update();
        }
      }
    }
  }

  destroy(): void {
    for (const slot of this.slots) {
      slot.convergeRingMat.destroy();
      slot.echoRingMat.destroy();
      for (const a of slot.flowArrows) a.mat.destroy();
    }
    this.slots.length = 0;
    this.root.destroy();
    this.quadMesh.destroy();
    this.ringTexture?.destroy();
    this.arrowTexture?.destroy();
  }
}
