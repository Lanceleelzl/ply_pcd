import { IfcAPI } from 'web-ifc';
import wasmUrl from 'web-ifc/web-ifc.wasm?url';
import * as pc from 'playcanvas';
import {markRaw} from 'vue';
import {meshSnapData} from './gim-geometry';
import type {GimData,Part} from './gim-data';

export async function openIfc(data:GimData,scope:Part,device:pc.GraphicsDevice,signal:AbortSignal){
  const bytes=await data.bytes(scope.source);
  const api=new IfcAPI();
  await api.Init(()=>wasmUrl,true);
  signal.throwIfAborted();
  const model=api.OpenModel(bytes,{COORDINATE_TO_ORIGIN:false});
  if(model<0)throw Error('IFC 文件无法打开');
  const meshes=new Map<string,pc.Mesh>();
  const parts:Part[]=[];
  try{
    api.StreamAllMeshes(model,flat=>{
      const line=api.GetLine(model,flat.expressID);
      const positions:number[]=[], colors:number[]=[], indices:number[]=[];
      for(let i=0;i<flat.geometries.size();i++){
        const placed=flat.geometries.get(i);
        const geom=api.GetGeometry(model,placed.geometryExpressID);
        try{
          const vertices=api.GetVertexArray(geom.GetVertexData(),geom.GetVertexDataSize());
          const faces=api.GetIndexArray(geom.GetIndexData(),geom.GetIndexDataSize());
          const offset=positions.length/3, transform=new pc.Mat4().set(placed.flatTransformation);
          const pt=new pc.Vec3(), c=placed.color;
          for(let j=0;j<vertices.length;j+=6){
            transform.transformPoint(pt.set(vertices[j],vertices[j+1],vertices[j+2]),pt);
            // web-ifc produces Y-up metres; the common GIM scene uses Z-up millimetres.
            positions.push(pt.x*1000,-pt.z*1000,pt.y*1000);
            colors.push(Math.round(255*c.x),Math.round(255*c.y),Math.round(255*c.z),255);
          }
          for(const index of faces)indices.push(offset+index);
        }finally{geom.delete();}
      }
      if(!indices.length)return;
      const source=scope.source+'#'+flat.expressID;
      const rows:Part['rows']=[['IFC','类型',api.GetNameFromTypeCode(line.type)],['IFC','Express ID',String(flat.expressID)]];
      for(const [name,field] of Object.entries(line)){
        const entry=field as {type?:number;value?:unknown}|null;
        if(entry?.type===5)continue;
        const value=entry?.value;
        if(typeof value==='string' || typeof value==='number')rows.push(['IFC',name,String(value)]);
      }
      const part:Part=markRaw({id:data.parts.length+parts.length,parent:scope,source,geometry:source,
        kind:'ifc-element',label:line.Name?.value||rows[0][2],matrix:new pc.Mat4(),rows,children:[]});
      const mesh=new pc.Mesh(device);
      const normals=pc.calculateNormals(positions,indices);
      for(let i=0;i<positions.length/3;i++){
        const shade=0.7+0.3*(0.36*normals[i*3]-0.48*normals[i*3+1]+0.8*normals[i*3+2]);
        for(let c=0;c<3;c++) colors[4*i+c]=Math.round(colors[4*i+c]*shade);
      }
      mesh.setPositions(positions);mesh.setNormals(normals);mesh.setColors32(colors);
      mesh.setIndices(indices);mesh.update();
      meshSnapData.set(mesh,{positions:new Float32Array(positions),indices:new Uint32Array(indices)});
      meshes.set(source,mesh);parts.push(part);
    });
    signal.throwIfAborted();
    data.parts.push(...parts);scope.children=parts;
    return meshes;
  }catch(error){for(const mesh of meshes.values())mesh.destroy();throw error;}
  finally{api.CloseModel(model);}
}
