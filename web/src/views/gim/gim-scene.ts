import * as pc from 'playcanvas';
import {geometry,meshSnapData} from './gim-geometry';
import type {GimData,Part} from './gim-data';
import {applySections,type ViewerSection} from '../viewer/viewer-sections';

export class GimScene {
  readonly skipped=new Set<string>();
  readonly hidden=new Set<number>();
  private selected=new pc.StandardMaterial();
  private normal=new pc.StandardMaterial();
  private meshes=new Map<string,{mesh?:pc.Mesh;skipped:string[]}>();
  private instances=new Map<pc.MeshInstance,Part>();
  private content=new pc.Entity();
  private clipRules:ViewerSection[]=[];
  private clipBoxInv:pc.Mat4[]=[];
  bounds?:pc.BoundingBox;
  constructor(private app:pc.AppBase, private root:pc.Entity, readonly data:GimData){
    this.normal.useLighting=false;this.normal.emissiveVertexColor=true;this.normal.emissive.set(1,1,1);this.normal.cull=pc.CULLFACE_NONE;this.normal.update();
    this.selected.useLighting=false;this.selected.emissive.set(0.05,0.65,0.95);this.selected.cull=pc.CULLFACE_NONE;this.selected.update();
  }
  private isPartVisible(leaf:Part){
    for(let part:Part|undefined=leaf; part; part=part.parent){
      if(this.hidden.has(part.id)) return false;
    }
    return true;
  }
  private attachPart(parent:pc.Entity, part:Part, mesh:pc.Mesh, target:Map<pc.MeshInstance,Part>){
    const node=new pc.Entity(part.label), m=part.matrix;
    node.setLocalPosition(m.getTranslation());
    const scale=m.getScale();
    const rotation=m.clone();
    if(m.scaleSign<0){
      scale.x*=-1;
      for(let i=0;i<3;i++) rotation.data[i]*=-1;
    }
    node.setLocalRotation(new pc.Quat().setFromMat4(rotation));
    node.setLocalScale(scale);
    parent.addChild(node);
    const instance=new pc.MeshInstance(mesh,this.normal,node);
    instance.visible=this.isPartVisible(part);
    node.addComponent('render',{meshInstances:[instance],castShadows:false});
    target.set(instance,part);
    return instance;
  }
  async display(scope:Part,signal:AbortSignal,progress:(count:number,total:number)=>void,onReady?:()=>void) {
    const next=new pc.Entity(), entries=new Map<pc.MeshInstance,Part>(), scopeSkipped=new Set<string>();
    next.setLocalScale(0.001,0.001,0.001);
    const queue=[scope], tasks:Part[]=[];
    let minX=Infinity,minY=Infinity,minZ=Infinity,maxX=-Infinity,maxY=-Infinity,maxZ=-Infinity;
    while(queue.length){
      const part=queue.pop()!;
      if(part.kind==='ifc-group' || part.kind==='ifc') continue;
      queue.push(...part.children);
      if(part.geometry){
        tasks.push(part);
        const t=part.matrix.getTranslation();
        const x=t.x*0.001,y=t.y*0.001,z=t.z*0.001;
        if(Number.isFinite(x)&&Number.isFinite(y)&&Number.isFinite(z)){
          if(x<minX)minX=x;if(y<minY)minY=y;if(z<minZ)minZ=z;
          if(x>maxX)maxX=x;if(y>maxY)maxY=y;if(z>maxZ)maxZ=z;
        }
      }
    }
    const total=tasks.length;
    this.content.destroy();
    this.content=next;
    this.root.addChild(next);
    this.instances=entries;
    this.skipped.clear();
    if(Number.isFinite(minX)){
      const est=new pc.BoundingBox();
      est.setMinMax(new pc.Vec3(minX-5,minY-5,minZ-2),new pc.Vec3(maxX+5,maxY+5,maxZ+10));
      this.bounds=est;
      onReady?.();
    }
    progress(0,total);
    const yieldFrame=()=>new Promise<void>(resolve=>{
      let done=false;
      const finish=()=>{if(!done){done=true;resolve();}};
      requestAnimationFrame(finish);
      setTimeout(finish,32);
    });
    let lastYield=performance.now();
    try{
      for(let i=0;i<total;i++){
        signal.throwIfAborted();
        const part=tasks[i];
        const geomKey=part.geometry!;
        if(!this.meshes.has(geomKey)){
          const raw=await this.data.bytes(geomKey);
          signal.throwIfAborted();
          const localSkipped=new Set<string>();
          const mesh=geometry(raw,geomKey.endsWith('.stl'),this.app.graphicsDevice,localSkipped);
          mesh?.incRefCount();
          this.meshes.set(geomKey,{mesh,skipped:[...localSkipped]});
        }
        const cached=this.meshes.get(geomKey);
        for(const kind of cached?.skipped ?? []) scopeSkipped.add(kind);
        const mesh=cached?.mesh;
        if(mesh) this.attachPart(next,part,mesh,entries);
        if(i+1===total || performance.now()-lastYield>=350){
          progress(i+1,total);
          await yieldFrame();
          lastYield=performance.now();
        }
      }
      this.skipped.clear();for(const kind of scopeSkipped)this.skipped.add(kind);
      let actualBounds:pc.BoundingBox|undefined;
      for(const instance of entries.keys()){
        if(actualBounds) actualBounds.add(instance.aabb); else actualBounds=instance.aabb.clone();
      }
      if(actualBounds){
        const local=new pc.BoundingBox();
        local.setFromTransformedAabb(actualBounds,this.root.getWorldTransform().clone().invert());
        const hadBounds=!!this.bounds;
        this.bounds=local;
        if(!hadBounds) onReady?.();
      }
      this.applyVisibility();
      return entries.size;
    }catch(e){
      if(this.content===next){ next.destroy(); this.content=new pc.Entity(); this.instances=new Map(); }
      throw e;
    }
  }
  async loadIfc(scope:Part,signal:AbortSignal){
    if(scope.kind!=='ifc' || scope.children.length) return 0;
    const {openIfc}=await import('./gim-ifc');
    const meshes=await openIfc(this.data,scope,this.app.graphicsDevice,signal);
    for(const [source,mesh] of meshes){mesh.incRefCount();this.meshes.set(source,{mesh,skipped:[]});}
    let added=0;
    let ifcWorldBounds:pc.BoundingBox|undefined;
    for(const child of scope.children){
      const mesh=child.geometry ? this.meshes.get(child.geometry)?.mesh : undefined;
      if(!mesh) continue;
      const instance=this.attachPart(this.content,child,mesh,this.instances);
      if(ifcWorldBounds) ifcWorldBounds.add(instance.aabb); else ifcWorldBounds=instance.aabb.clone();
      added++;
    }
    if(ifcWorldBounds){
      const localIfc=new pc.BoundingBox();
      localIfc.setFromTransformedAabb(ifcWorldBounds,this.root.getWorldTransform().clone().invert());
      if(this.bounds) this.bounds.add(localIfc); else this.bounds=localIfc;
    }
    this.applyVisibility();
    return added;
  }
  part(instance:pc.MeshInstance){return this.instances.get(instance);}
  hoverSnap(
    ray:pc.Ray,
    camera:pc.CameraComponent,
    rect:DOMRect,
    clientX:number,
    clientY:number,
  ):{point:[number,number,number];kind:string;screen:{x:number;y:number}}|undefined{
    const dir=ray.direction.clone().normalize();
    const unitRay=new pc.Ray(ray.origin.clone(),dir);
    const mx=clientX-rect.left, my=clientY-rect.top;
    const hitCandidates:{instance:pc.MeshInstance;dist:number}[]=[];
    const nearCandidates:{instance:pc.MeshInstance;dist:number}[]=[];
    const hitPt=new pc.Vec3();
    const expanded=new pc.BoundingBox();
    const fovRad=(camera.fov*Math.PI)/180;
    const pxScale=rect.height>0 ? (2*Math.tan(fovRad*0.5))/rect.height : 0.002;
    for(const instance of this.instances.keys()){
      if(!instance.visible) continue;
      if(instance.aabb.intersectsRay(unitRay,hitPt)){
        const dist=hitPt.distance(unitRay.origin);
        hitCandidates.push({instance,dist});
        nearCandidates.push({instance,dist});
      }else{
        const centerDist=instance.aabb.center.distance(unitRay.origin);
        const pad=Math.max(0.05,Math.min(2.5,centerDist*pxScale*20));
        expanded.center.copy(instance.aabb.center);
        expanded.halfExtents.set(
          instance.aabb.halfExtents.x+pad,
          instance.aabb.halfExtents.y+pad,
          instance.aabb.halfExtents.z+pad,
        );
        if(expanded.intersectsRay(unitRay,hitPt)){
          nearCandidates.push({instance,dist:hitPt.distance(unitRay.origin)});
        }
      }
    }
    if(!nearCandidates.length) return;
    hitCandidates.sort((a,b)=>a.dist-b.dist);
    nearCandidates.sort((a,b)=>a.dist-b.dist);
    const inv=new pc.Mat4(), localOrigin=new pc.Vec3(), localDir=new pc.Vec3();
    const v0=new pc.Vec3(), v1=new pc.Vec3(), v2=new pc.Vec3();
    const e1=new pc.Vec3(), e2=new pc.Vec3(), pvec=new pc.Vec3(), tvec=new pc.Vec3(), qvec=new pc.Vec3();
    let bestT=Infinity, bestInst:pc.MeshInstance|undefined, bestWorld:[number,number,number]|undefined;
    const limit=Math.min(hitCandidates.length,48);
    for(let c=0;c<limit;c++){
      if(hitCandidates[c].dist>bestT) break;
      const inst=hitCandidates[c].instance;
      const snap=inst.mesh ? meshSnapData.get(inst.mesh) : undefined;
      if(!snap) continue;
      const {positions,indices}=snap;
      const worldMat=inst.node.getWorldTransform();
      inv.copy(worldMat).invert();
      inv.transformPoint(unitRay.origin,localOrigin);
      inv.transformVector(unitRay.direction,localDir);
      const triCount=indices.length;
      const triStep=triCount>240000 ? 6 : 3;
      for(let i=0;i+2<triCount;i+=triStep){
        const i0=indices[i]*3, i1=indices[i+1]*3, i2=indices[i+2]*3;
        v0.set(positions[i0],positions[i0+1],positions[i0+2]);
        v1.set(positions[i1],positions[i1+1],positions[i1+2]);
        v2.set(positions[i2],positions[i2+1],positions[i2+2]);
        e1.sub2(v1,v0); e2.sub2(v2,v0);
        pvec.cross(localDir,e2);
        const det=e1.dot(pvec);
        if(Math.abs(det)<1e-8) continue;
        const invDet=1/det;
        tvec.sub2(localOrigin,v0);
        const u=tvec.dot(pvec)*invDet;
        if(u<0 || u>1) continue;
        qvec.cross(tvec,e1);
        const v=localDir.dot(qvec)*invDet;
        if(v<0 || u+v>1) continue;
        const t=e2.dot(qvec)*invDet;
        if(t>0 && t<bestT){
          const wx=unitRay.origin.x+unitRay.direction.x*t;
          const wy=unitRay.origin.y+unitRay.direction.y*t;
          const wz=unitRay.origin.z+unitRay.direction.z*t;
          if(this.clipRules.length && !this.isPointInsideClip(wx,wy,wz)) continue;
          bestT=t;
          bestInst=inst;
          bestWorld=[wx,wy,wz];
        }
      }
    }
    // Check feature snap (vertex / midpoint / edge) on hit mesh first, then nearby outer-edge meshes
    if(bestInst && bestWorld){
      const snapped=this.snapPoint(bestInst,bestWorld,camera,rect,clientX,clientY);
      if(snapped.kind!=='表面'){
        const scr=camera.worldToScreen(new pc.Vec3(...snapped.point));
        if(scr.z>0) return {point:snapped.point,kind:snapped.kind,screen:{x:scr.x,y:scr.y}};
      }
      // Also check up to 4 nearest foreground meshes whose corner/edge may sit right on top of the surface
      const nearbyLimit=Math.min(nearCandidates.length,6);
      for(let c=0;c<nearbyLimit;c++){
        const inst=nearCandidates[c].instance;
        if(inst===bestInst) continue;
        if(nearCandidates[c].dist>bestT+1.5) break;
        const alt=this.snapFeatureOnly(inst,camera,mx,my,bestT+0.5);
        if(alt){
          const scr=camera.worldToScreen(new pc.Vec3(...alt.point));
          if(scr.z>0) return {point:alt.point,kind:alt.kind,screen:{x:scr.x,y:scr.y}};
        }
      }
      const scr=camera.worldToScreen(new pc.Vec3(...snapped.point));
      if(scr.z<=0) return;
      return {point:snapped.point,kind:snapped.kind,screen:{x:scr.x,y:scr.y}};
    }
    // Ray barely missed silhouette: still snap to outer corners / edges within cursor margin
    const missLimit=Math.min(nearCandidates.length,8);
    let bestMiss:{point:[number,number,number];kind:string;score:number}|undefined;
    for(let c=0;c<missLimit;c++){
      const inst=nearCandidates[c].instance;
      const alt=this.snapFeatureOnly(inst,camera,mx,my,Infinity);
      if(alt && (!bestMiss || alt.score<bestMiss.score)) bestMiss=alt;
    }
    if(bestMiss){
      const scr=camera.worldToScreen(new pc.Vec3(...bestMiss.point));
      if(scr.z>0) return {point:bestMiss.point,kind:bestMiss.kind,screen:{x:scr.x,y:scr.y}};
    }
  }
  private snapFeatureOnly(
    instance:pc.MeshInstance,
    camera:pc.CameraComponent,
    mx:number,
    my:number,
    maxDepth:number,
  ):{point:[number,number,number];kind:string;score:number}|undefined{
    const snap=instance.mesh ? meshSnapData.get(instance.mesh) : undefined;
    if(!snap) return;
    const {positions,indices}=snap;
    const mat=instance.node.getWorldTransform();
    const vCount=positions.length/3;
    const tmp=new pc.Vec3(), scr=new pc.Vec3();
    const nearVerts=new Map<number,{wx:number;wy:number;wz:number;sx:number;sy:number;sz:number;dist:number}>();
    const VERTEX_RADIUS=18;
    const EDGE_RADIUS=13;
    const REGION_RADIUS=96;
    let bestVScore=Infinity;
    let bestV:{point:[number,number,number];dist:number;sz:number}|undefined;
    // Project vertices (only allocate/store those near cursor region for fast edge/corner analysis)
    const sxArr=new Float32Array(vCount);
    const syArr=new Float32Array(vCount);
    const szArr=new Float32Array(vCount);
    const wxArr=new Float32Array(vCount);
    const wyArr=new Float32Array(vCount);
    const wzArr=new Float32Array(vCount);
    const clipped=this.clipRules.length>0;
    for(let i=0;i<vCount;i++){
      tmp.set(positions[i*3],positions[i*3+1],positions[i*3+2]);
      mat.transformPoint(tmp,tmp);
      if(clipped && !this.isPointInsideClip(tmp.x,tmp.y,tmp.z)){ szArr[i]=-1; continue; }
      wxArr[i]=tmp.x;wyArr[i]=tmp.y;wzArr[i]=tmp.z;
      camera.worldToScreen(tmp,scr);
      sxArr[i]=scr.x;syArr[i]=scr.y;szArr[i]=scr.z;
      if(scr.z<=0 || scr.z>maxDepth) continue;
      const d=Math.hypot(scr.x-mx,scr.y-my);
      if(d<=REGION_RADIUS){
        nearVerts.set(i,{wx:tmp.x,wy:tmp.y,wz:tmp.z,sx:scr.x,sy:scr.y,sz:scr.z,dist:d});
      }
      if(d<VERTEX_RADIUS){
        // Prefer closer screen distance, tie-break by closer depth to camera
        const score=d+scr.z*0.02;
        if(score<bestVScore){
          bestVScore=score;
          bestV={point:[tmp.x,tmp.y,tmp.z],dist:d,sz:scr.z};
        }
      }
    }
    if(!nearVerts.size && !bestV) return;

    // Collect real feature edges (boundary or dihedral crease > ~15 deg) among triangles touching cursor region
    type EdgeRec={a:number;b:number;nx:number;ny:number;nz:number;count:number;sharp:boolean};
    const edges=new Map<string,EdgeRec>();
    const qKey=(idx:number)=>`${Math.round(wxArr[idx]*1000)},${Math.round(wyArr[idx]*1000)},${Math.round(wzArr[idx]*1000)}`;
    const triCount=indices.length;
    for(let i=0;i+2<triCount;i+=3){
      const i0=indices[i], i1=indices[i+1], i2=indices[i+2];
      if(szArr[i0]<=0 || szArr[i1]<=0 || szArr[i2]<=0) continue;
      // Fast 2D bbox reject against cursor + EDGE_RADIUS
      const minX=Math.min(sxArr[i0],sxArr[i1],sxArr[i2]);
      const maxX=Math.max(sxArr[i0],sxArr[i1],sxArr[i2]);
      const minY=Math.min(syArr[i0],syArr[i1],syArr[i2]);
      const maxY=Math.max(syArr[i0],syArr[i1],syArr[i2]);
      if(mx<minX-EDGE_RADIUS-6 || mx>maxX+EDGE_RADIUS+6 || my<minY-EDGE_RADIUS-6 || my>maxY+EDGE_RADIUS+6) continue;
      // Face normal in world space
      const ax=wxArr[i1]-wxArr[i0], ay=wyArr[i1]-wyArr[i0], az=wzArr[i1]-wzArr[i0];
      const bx=wxArr[i2]-wxArr[i0], by=wyArr[i2]-wyArr[i0], bz=wzArr[i2]-wzArr[i0];
      let nx=ay*bz-az*by, ny=az*bx-ax*bz, nz=ax*by-ay*bx;
      const nLen=Math.hypot(nx,ny,nz);
      if(nLen<1e-10) continue;
      nx/=nLen; ny/=nLen; nz/=nLen;
      const tri:[number,number,number]=[i0,i1,i2];
      for(let e=0;e<3;e++){
        const u=tri[e], v=tri[(e+1)%3];
        const ku=qKey(u), kv=qKey(v);
        if(ku===kv) continue;
        const key=ku<kv?`${ku}|${kv}`:`${kv}|${ku}`;
        const prev=edges.get(key);
        if(!prev){
          edges.set(key,{a:u,b:v,nx,ny,nz,count:1,sharp:true});
        }else{
          prev.count++;
          const dot=Math.abs(prev.nx*nx+prev.ny*ny+prev.nz*nz);
          if(prev.count===2 && dot>0.965) prev.sharp=false; // coplanar triangulation diagonal
          else if(dot<=0.965) prev.sharp=true;
        }
      }
    }

    // Prefer true corner/feature vertices on sharp edges when available
    let bestCornerScore=Infinity;
    let bestCorner:{point:[number,number,number];dist:number}|undefined;
    let bestEdgeScore=Infinity;
    let bestEdge:{point:[number,number,number];kind:string;dist:number}|undefined;
    for(const rec of edges.values()){
      if(!rec.sharp) continue;
      const a=rec.a, b=rec.b;
      for(const vi of [a,b]){
        if(szArr[vi]>maxDepth) continue;
        const d=Math.hypot(sxArr[vi]-mx,syArr[vi]-my);
        if(d<VERTEX_RADIUS){
          const score=d+szArr[vi]*0.02;
          if(score<bestCornerScore){
            bestCornerScore=score;
            bestCorner={point:[wxArr[vi],wyArr[vi],wzArr[vi]],dist:d};
          }
        }
      }
      const ax=sxArr[a], ay=syArr[a], dx=sxArr[b]-ax, dy=syArr[b]-ay;
      const len2=dx*dx+dy*dy;
      if(len2<4) continue;
      let t=((mx-ax)*dx+(my-ay)*dy)/len2;
      if(t<0 || t>1) continue;
      const d=Math.hypot(mx-(ax+t*dx),my-(ay+t*dy));
      if(d<EDGE_RADIUS){
        const sz=szArr[a]+(szArr[b]-szArr[a])*t;
        if(sz>maxDepth) continue;
        const score=d+sz*0.02;
        if(score<bestEdgeScore){
          bestEdgeScore=score;
          const mid=Math.abs(t-0.5)<0.09;
          if(mid) t=0.5;
          bestEdge={
            point:[
              wxArr[a]+(wxArr[b]-wxArr[a])*t,
              wyArr[a]+(wyArr[b]-wyArr[a])*t,
              wzArr[a]+(wzArr[b]-wzArr[a])*t,
            ],
            kind:mid?'边中点':'边线',
            dist:d,
          };
        }
      }
    }
    if(bestCorner) return {point:bestCorner.point,kind:'顶点',score:bestCornerScore};
    if(bestV) return {point:bestV.point,kind:'顶点',score:bestVScore};
    if(bestEdge) return {point:bestEdge.point,kind:bestEdge.kind,score:bestEdgeScore+2};
  }
  snapPoint(
    instance:pc.MeshInstance,
    worldHit:[number,number,number],
    camera:pc.CameraComponent,
    rect:DOMRect,
    clientX:number,
    clientY:number,
  ):{point:[number,number,number];kind:string}{
    const mx=clientX-rect.left, my=clientY-rect.top;
    const hitScr=camera.worldToScreen(new pc.Vec3(...worldHit));
    const maxDepth=hitScr.z>0 ? hitScr.z+1.5 : Infinity;
    const feat=this.snapFeatureOnly(instance,camera,mx,my,maxDepth);
    if(feat) return {point:feat.point,kind:feat.kind};
    return {point:worldHit,kind:'表面'};
  }
  setVisible(part:Part,value:boolean){
    if(value)this.hidden.delete(part.id);else this.hidden.add(part.id);
    this.applyVisibility();
  }
  setSections(rules:ViewerSection[]){
    this.clipRules=rules.filter(r=>r.enabled);
    this.clipBoxInv=this.clipRules.map(r=>
      r.axis==='box'
        ? new pc.Mat4().setTRS(new pc.Vec3(...r.box.translation),new pc.Quat().setFromEulerAngles(...r.box.rotation_degrees),new pc.Vec3(...r.box.scale)).invert()
        : new pc.Mat4(),
    );
    applySections(this.normal,[rules]);
    applySections(this.selected,[rules]);
    this.applyVisibility();
  }
  private isPointInsideClip(x:number,y:number,z:number):boolean{
    for(let i=0;i<this.clipRules.length;i++){
      const r=this.clipRules[i];
      if(r.axis==='box'){
        const d=this.clipBoxInv[i].data;
        const lx=d[0]*x+d[4]*y+d[8]*z+d[12];
        const ly=d[1]*x+d[5]*y+d[9]*z+d[13];
        const lz=d[2]*x+d[6]*y+d[10]*z+d[14];
        if(Math.abs(lx)>0.5 || Math.abs(ly)>0.5 || Math.abs(lz)>0.5) return false;
      }else{
        const v=r.axis==='x'?x:r.axis==='y'?y:z;
        if(r.positive ? v<r.cut : v>r.cut) return false;
      }
    }
    return true;
  }
  private passesClip(instance:pc.MeshInstance):boolean{
    if(!this.clipRules.length) return true;
    const aabb=instance.aabb;
    const min=aabb.getMin(), max=aabb.getMax(), center=aabb.center, half=aabb.halfExtents;
    for(const rule of this.clipRules){
      if(rule.axis==='box'){
        const [tx,ty,tz]=rule.box.translation;
        const [rx,ry,rz]=rule.box.rotation_degrees;
        const [sx,sy,sz]=rule.box.scale;
        const hx=Math.max(1e-4,Math.abs(sx)/2), hy=Math.max(1e-4,Math.abs(sy)/2), hz=Math.max(1e-4,Math.abs(sz)/2);
        if(rx || ry || rz){
          const inv=new pc.Mat4().setTRS(new pc.Vec3(tx,ty,tz),new pc.Quat().setFromEulerAngles(rx,ry,rz),new pc.Vec3(1,1,1)).invert();
          const localCenter=inv.transformPoint(center,new pc.Vec3());
          const radius=half.length();
          if(Math.abs(localCenter.x)>hx+radius || Math.abs(localCenter.y)>hy+radius || Math.abs(localCenter.z)>hz+radius) return false;
        }else if(Math.abs(center.x-tx)>hx+half.x || Math.abs(center.y-ty)>hy+half.y || Math.abs(center.z-tz)>hz+half.z){
          return false;
        }
      }else{
        const axis=rule.axis;
        if(rule.positive ? max[axis]<rule.cut : min[axis]>rule.cut) return false;
      }
    }
    return true;
  }
  private applyVisibility(){
    for(const [instance,leaf] of this.instances){
      instance.visible=this.isPartVisible(leaf) && this.passesClip(instance);
    }
  }
  highlight(part?:Part){
    for(const [instance,leaf] of this.instances){
      let p:Part|undefined=leaf;
      while(p && p!==part)p=p.parent;
      instance.material=part && p ? this.selected : this.normal;
    }
  }
  boundsOf(part:Part):pc.BoundingBox|undefined{
    let visibleBounds:pc.BoundingBox|undefined;
    let allBounds:pc.BoundingBox|undefined;
    for(const [instance,leaf] of this.instances){
      let p:Part|undefined=leaf;
      while(p && p!==part) p=p.parent;
      if(!p) continue;
      const aabb=instance.aabb;
      if(allBounds) allBounds.add(aabb); else allBounds=aabb.clone();
      if(instance.visible){
        if(visibleBounds) visibleBounds.add(aabb); else visibleBounds=aabb.clone();
      }
    }
    return visibleBounds || allBounds;
  }
  destroy(){
    this.content.destroy();
    for(const {mesh} of this.meshes.values()) if(mesh){mesh.decRefCount();if(mesh.refCount===0)mesh.destroy();}
    this.selected.destroy();this.normal.destroy();this.data.close();
  }
}
