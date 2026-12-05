import * as pc from 'playcanvas';
import type { TransformParameters } from '../../coordinate-math';

export interface ViewerSection {
  id: number;
  axis: 'x' | 'y' | 'z' | 'box';
  cut: number;
  positive: boolean;
  enabled: boolean;
  boundary: boolean;
  box: TransformParameters;
}

function boxMatrix(box: TransformParameters) {
  return new pc.Mat4().setTRS(new pc.Vec3(...box.translation),
    new pc.Quat().setFromEulerAngles(...box.rotation_degrees), new pc.Vec3(...box.scale));
}

export function boundaryLines(rule: ViewerSection) {
  const matrix = boxMatrix(rule.box);
  if (rule.axis !== 'box') {
    const center = new pc.Vec3(...rule.box.translation);
    center[rule.axis] = rule.cut;
    matrix.setTRS(center, pc.Quat.IDENTITY, new pc.Vec3(...rule.box.scale));
  }
  const corners = Array.from({ length: 8 }, (_, i) => {
    const p = new pc.Vec3((i & 1) - .5, ((i >> 1) & 1) - .5, ((i >> 2) & 1) - .5);
    if (rule.axis !== 'box') p[rule.axis] = 0;
    return matrix.transformPoint(p);
  });
  const lines: pc.Vec3[] = [];
  const skip = { x: 1, y: 2, z: 4, box: 0 }[rule.axis];
  corners.forEach((corner, i) => {
    if (i & skip) return;
    for (const bit of [1,2,4]) if (bit !== skip && !(i & bit)) lines.push(corner, corners[i | bit]);
  });
  return lines;
}

// Each group's enabled rules intersect. Visible coincident copies share one union.
export function clipProgram(groups: ViewerSection[][]) {
  const matrices: Float32Array[] = [];
  const active = groups.map(group => group.filter(rule => rule.enabled));
  const tests = active.some(group => !group.length) ? [] : active.map(group => group.map(rule => {
    const matrix = rule.axis === 'box' ? boxMatrix(rule.box).invert() : new pc.Mat4();
    if (rule.axis !== 'box') matrix.data[12 + 'xyz'.indexOf(rule.axis)] = -rule.cut;
    const index = matrices.push(matrix.data) - 1;
    return { rule, index };
  }));
  function source(wgsl: boolean) {
    const declarations = matrices.map((_,i) => wgsl ? `uniform vClip${i}: mat4x4f;` : `uniform mat4 vClip${i};`).join('\n');
    const expression = tests.map(group => '(' + group.map(({rule,index}) => {
      const point = `(${wgsl?'uniform.':''}vClip${index} * ${wgsl?'vec4f':'vec4'}(p,1.0))`;
      if (rule.axis !== 'box') return point + '.' + rule.axis + (rule.positive ? ' >= 0.0' : ' <= 0.0');
      return wgsl ? `all(abs(${point}.xyz) <= vec3f(0.5))` : `all(lessThanEqual(abs(${point}.xyz),vec3(0.5)))`;
    }).join(' && ') + ')').join(' || ') || 'true';
    return declarations + '\n' + (wgsl ? 'fn viewerInside(p:vec3f) -> bool' : 'bool viewerInside(vec3 p)') + ' { return ' + expression + '; }';
  }
  return { matrices, glsl: source(false), wgsl: source(true) };
}

export interface SemanticHighlightSpec {
  matrices: Float32Array[];
  mode: 'highlight' | 'isolate';
}

const signatures = new WeakMap<pc.GSplatComponent | pc.ShaderMaterial | pc.StandardMaterial,string>();
const pointShaders = new WeakMap<pc.ShaderMaterial,NonNullable<pc.ShaderMaterial['shaderDesc']>>();
export function applySections(
  target: pc.GSplatComponent | pc.ShaderMaterial | pc.StandardMaterial,
  groups: ViewerSection[][],
  semanticHighlight?: SemanticHighlightSpec,
) {
  const program = clipProgram(groups);
  const semMats = semanticHighlight?.matrices.slice(0, 16) ?? [];
  const semMode = semMats.length ? semanticHighlight!.mode : 'none';
  const semSig = semMode === 'none' ? '' : `|sem:${semMode}:${semMats.length}`;
  const fullSig = program.glsl + semSig;

  if (signatures.get(target) !== fullSig) {
    if (target instanceof pc.StandardMaterial) {
      const chunks = target.getShaderChunks(pc.SHADERLANGUAGE_GLSL);
      if (program.matrices.length) {
        chunks.set('litUserDeclarationPS', program.glsl);
        chunks.set('litUserMainStartPS', 'if (!viewerInside(vPositionW)) discard;');
      } else {
        chunks.delete('litUserDeclarationPS');
        chunks.delete('litUserMainStartPS');
      }
      target.update();
    } else if (target instanceof pc.ShaderMaterial) {
      const base = pointShaders.get(target) ?? target.shaderDesc!;
      pointShaders.set(target,base);
      target.shaderDesc = {...base,
        fragmentGLSL: base.fragmentGLSL!.replace('void main(void) {', program.glsl + '\nvoid main(void) { if (!viewerInside(vWorldPosition)) discard;')};
    } else {
      const buildSemFunc = (wgsl: boolean) => {
        if (!semMats.length) return '';
        const decls = semMats.map((_, i) => wgsl ? `uniform vSem${i}: mat4x4f;` : `uniform mat4 vSem${i};`).join('\n');
        const tests = semMats.map((_, i) => {
          const pt = `(${wgsl ? 'uniform.' : ''}vSem${i} * ${wgsl ? 'vec4f' : 'vec4'}(p,1.0))`;
          return wgsl ? `all(abs(${pt}.xyz) <= vec3f(0.5))` : `all(lessThanEqual(abs(${pt}.xyz),vec3(0.5)))`;
        }).join(' || ');
        return decls + '\n' + (wgsl ? `fn viewerSemantic(p:vec3f) -> bool { return ${tests}; }` : `bool viewerSemantic(vec3 p) { return ${tests}; }`);
      };
      const glslSem = buildSemFunc(false);
      const wgslSem = buildSemFunc(true);
      const glslColor = semMode === 'highlight'
        ? 'if (!viewerInside(p)) { c.a=0.0; } else if (viewerSemantic(p)) { c.rgb = mix(c.rgb, vec3(0.08, 0.95, 1.0), 0.55); }'
        : semMode === 'isolate'
          ? 'if (!viewerInside(p) || !viewerSemantic(p)) c.a=0.0;'
          : 'if (!viewerInside(p)) c.a=0.0;';
      const glslScale = semMode === 'isolate'
        ? 'if (!viewerInside(p) || !viewerSemantic(p)) s=vec3(0.0);'
        : 'if (!viewerInside(p)) s=vec3(0.0);';
      const wgslColor = semMode === 'highlight'
        ? 'if (!viewerInside(p)) { (*c).a=0.0; } else if (viewerSemantic(p)) { (*c) = vec4f(mix((*c).rgb, vec3f(0.08, 0.95, 1.0), 0.55), (*c).a); }'
        : semMode === 'isolate'
          ? 'if (!viewerInside(p) || !viewerSemantic(p)) { (*c).a=0.0; }'
          : 'if (!viewerInside(p)) { (*c).a=0.0; }';
      const wgslScale = semMode === 'isolate'
        ? 'if (!viewerInside(p) || !viewerSemantic(p)) { *s=vec3f(0.0); }'
        : 'if (!viewerInside(p)) { *s=vec3f(0.0); }';

      target.setWorkBufferModifier({
        glsl: program.glsl + '\n' + glslSem + `\nvoid modifySplatCenter(inout vec3 p) {}\nvoid modifySplatColor(vec3 p,inout vec4 c) { ${glslColor} }\nvoid modifySplatRotationScale(vec3 a,vec3 p,inout vec4 r,inout vec3 s) { ${glslScale} }`,
        wgsl: program.wgsl + '\n' + wgslSem + `\nfn modifySplatCenter(p:ptr<function,vec3f>) {}\nfn modifySplatColor(p:vec3f,c:ptr<function,vec4f>) { ${wgslColor} }\nfn modifySplatRotationScale(a:vec3f,p:vec3f,r:ptr<function,vec4f>,s:ptr<function,vec3f>) { ${wgslScale} }`,
      });
    }
    signatures.set(target, fullSig);
  }
  program.matrices.forEach((data,i) => target.setParameter('vClip'+i,data));
  if (target instanceof pc.GSplatComponent) {
    semMats.forEach((data, i) => target.setParameter('vSem' + i, data));
  }
}
