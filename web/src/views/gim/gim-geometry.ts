import earcut from 'earcut';
import * as pc from 'playcanvas';
import {matrix} from './gim-data';

type Point=[number,number,number];
export const meshSnapData = new WeakMap<pc.Mesh, { positions: Float32Array; indices: Uint32Array }>();
export function geometry(data:Uint8Array, stl:boolean, device:pc.GraphicsDevice, skipped:Set<string>) {
  const positions:number[]=[], colors:number[]=[], indices:number[]=[];
  let transform=new pc.Mat4(), color=[160,170,175];
  const vec=new pc.Vec3();
  function vertex(x:number,y:number,z:number) {
    transform.transformPoint(vec.set(x,y,z),vec);
    positions.push(vec.x,vec.y,vec.z); colors.push(...color,255);
    return positions.length/3-1;
  }
  function connect(a:number[],b:number[]) {
    for(let i=0;i<a.length;i++){
      const j=(i+1)%a.length;
      indices.push(a[i],a[j],b[j],a[i],b[j],b[i]);
    }
  }
  function circle(radius:number,z:number) {
    return Array.from({length:12},(_,i)=>vertex(radius*Math.cos(i*Math.PI/6),radius*Math.sin(i*Math.PI/6),z));
  }
  function lathe(profile:number[][]) {
    let prev=circle(profile[0][0],profile[0][1]);
    for(const [radius,z] of profile.slice(1)){const next=circle(radius,z);connect(prev,next);prev=next;}
  }
  if(stl) {
    const view=new DataView(data.buffer,data.byteOffset,data.byteLength);
    if(data.length<84 || 84+50*view.getUint32(80,true)!==data.length) {skipped.add('非二进制 STL');return;}
    for(let p=84;p<data.length;p+=50) for(let j=0;j<3;j++){
      const k=p+12+j*12;
      indices.push(vertex(view.getFloat32(k,true),view.getFloat32(k+4,true),view.getFloat32(k+8,true)));
    }
  } else {
    const doc=new DOMParser().parseFromString(new TextDecoder().decode(data),'application/xml');
    if(doc.querySelector('parsererror')) throw Error('MOD 几何 XML 无效');
    for(const entity of doc.querySelectorAll('Entity')){
      if(entity.getAttribute('Visible')==='false') continue;
      const shape=entity.firstElementChild;
      if(!shape) continue;
      const n=(key:string)=>Number(shape.getAttribute(key));
      transform=matrix(entity.querySelector('TransformMatrix')?.getAttribute('Value')||undefined);
      const c=entity.querySelector('Color');
      color=['R','G','B'].map(k=>Number(c?.getAttribute(k)??165));
      const h=n('H'),r=n('R');
      switch(shape.tagName){
        case 'Cuboid':
        case 'OffsetRectangularTable': {
          const rect=(l:number,w:number,z:number,x=0,y=0)=>[[-1,-1],[1,-1],[1,1],[-1,1]].map(([a,b])=>vertex(x+a*l/2,y+b*w/2,z));
          const base=rect(n('L')||n('LL'),n('W')||n('LW'),0);
          const top=rect(n('L')||n('TL'),n('W')||n('TW'),h,n('XOFF'),n('YOFF'));
          connect(base,top);indices.push(base[0],base[2],base[1],base[0],base[3],base[2],top[0],top[1],top[2],top[0],top[2],top[3]);break;
        }
        case 'Cylinder':case 'TruncatedCone':
          lathe([[0,0],[r||n('BR'),0],[r||n('TR'),h],[0,h]]);break;
        case 'CircularGasket':
          lathe([[n('IR'),0],[n('OR'),0],[n('OR'),h],[n('IR'),h],[n('IR'),0]]);break;
        case 'Sphere':
          lathe(Array.from({length:9},(_,i)=>[r*Math.sin(i*Math.PI/8),-r*Math.cos(i*Math.PI/8)]));break;
        case 'PorcelainBushing':case 'ConePorcelainBushing': {
          const count=Math.min(256,Math.max(1,n('N'))), profile=[[0,0],[r||n('BR'),0]];
          for(let i=0;i<count;i++) profile.push([n('R1')||n('BR1'),h*(i+0.35)/count],[n('R2')||n('TR2'),h*(i+0.55)/count],[r||n('TR'),h*(i+1)/count]);
          profile.push([0,h]);lathe(profile);break;
        }
        case 'StretchedBody': {
          const points=(shape.getAttribute('Array')||'').split(';').map(p=>p.split(',').map(Number)).filter(p=>p.length===3);
          const normal=(shape.getAttribute('Normal')||'0,0,1').split(',').map(Number);
          if(points.length<3) break;
          const axis=normal.map(Math.abs).indexOf(Math.max(...normal.map(Math.abs)));
          const cap=earcut(points.flatMap(p=>p.filter((_,j)=>j!==axis)));
          const bottom=points.map(p=>vertex(p[0],p[1],p[2]));
          const top=points.map(p=>vertex(p[0]+n('L')*normal[0],p[1]+n('L')*normal[1],p[2]+n('L')*normal[2]));
          connect(bottom,top);
          for(const i of cap)indices.push(top[i]);
          for(const i of cap.reverse())indices.push(bottom[i]);
          break;
        }
        case 'Ring': {
          const angle=n('Rad') || 2*Math.PI;
          let prev:number[]=[];
          for(let j=0;j<=16;j++){
            const a=angle*j/16;
            const ring=Array.from({length:8},(_,i)=>{
              const b=i*Math.PI/4,rad=r+n('DR')*Math.cos(b);
              return vertex(rad*Math.cos(a),rad*Math.sin(a),n('DR')*Math.sin(b));
            });
            if(j)connect(prev,ring);prev=ring;
          }
          break;
        }
        case 'RotationalEllipsoid':{
          let prev:number[]=[];
          for(let j=0;j<=8;j++){
            const b=j*Math.PI/8;
            const ring=Array.from({length:12},(_,i)=>vertex(n('LR')*Math.sin(b)*Math.cos(i*Math.PI/6),
              n('WR')*Math.sin(b)*Math.sin(i*Math.PI/6),h*Math.cos(b)));
            if(j)connect(prev,ring);prev=ring;
          } break;
        }
        case 'Wire': {
          const points=(shape.getAttribute('FitCoordArray')||[shape.getAttribute('StartCoord'),shape.getAttribute('EndCoord')].join(';')).split(';')
            .map(s=>s.split(',').map(Number)).filter(a=>a.length===3&&a.every(Number.isFinite));
          let prev:number[]=[];
          for(let i=0;i<points.length;i++){
            const point=new pc.Vec3(...points[i] as Point);
            const dir=new pc.Vec3(...points[Math.min(i+1,points.length-1)] as Point).sub(new pc.Vec3(...points[Math.max(i-1,0)] as Point)).normalize();
            const u=new pc.Vec3().cross(dir,Math.abs(dir.z)<0.9?pc.Vec3.BACK:pc.Vec3.UP).normalize();
            const v=new pc.Vec3().cross(dir,u);
            const ring=Array.from({length:8},(_,j)=>{
              const q=point.clone().addScaled(u,n('D')/2*Math.cos(j*Math.PI/4)).addScaled(v,n('D')/2*Math.sin(j*Math.PI/4));
              return vertex(q.x,q.y,q.z);
            });
            if(prev.length) connect(prev,ring);prev=ring;
          }
          break;
        }
        default:skipped.add(shape.tagName);
      }
    }
  }
  if(!indices.length) return;
  const mesh=new pc.Mesh(device);
  const normals=pc.calculateNormals(positions,indices);
  for(let i=0;i<positions.length/3;i++){
    const shade=0.7+0.3*(0.36*normals[i*3]-0.48*normals[i*3+1]+0.8*normals[i*3+2]);
    for(let c=0;c<3;c++) colors[4*i+c]=Math.round(colors[4*i+c]*shade);
  }
  mesh.setPositions(positions);mesh.setIndices(indices);mesh.setColors32(colors);
  mesh.setNormals(normals);mesh.update();
  meshSnapData.set(mesh,{positions:new Float32Array(positions),indices:new Uint32Array(indices)});
  return mesh;
}
