import {markRaw} from 'vue';
import { Mat4 } from 'playcanvas';
import { unzipSync } from 'fflate';
import { ZipReadFileSystem } from '@playcanvas/splat-transform';
import { blobSource } from '../viewer/blob-source';
import { apiFetch } from '../../api/api-auth';

type Row = [string,string,string];
type Index = {objects:Record<string,Record<string,string>>; attrs:Record<string,Row[]>; counts:Record<string,number>};
export interface Part {
  id:number; kind:string; parent?:Part; label:string; source:string; matrix:Mat4;
  children:Part[]; rows:Row[]; geometry?:string;
  sys1?:string; sys2?:string;
}
export function isGeometryPart(part:Part):boolean {
  return /\.(phm|mod|stl)$/i.test(part.source);
}
export function isCollapsedWrapper(part:Part):boolean {
  return part.source.startsWith('dev/') && !!part.parent?.source.startsWith('cbm/');
}
export function treeChildren(part:Part):Part[] {
  const result:Part[]=[];
  for(const child of part.children){
    if(isGeometryPart(child)) continue;
    if(isCollapsedWrapper(child)) result.push(...treeChildren(child));
    else result.push(child);
  }
  return result;
}
export function treeNodeFor(part:Part):Part {
  let cur:Part|undefined=part;
  while(cur && (isGeometryPart(cur) || isCollapsedWrapper(cur)) && cur.parent) cur=cur.parent;
  return cur || part;
}
export function collectDevices(root:Part):Part[] {
  const devices:Part[]=[];
  function walk(node:Part){
    if(node.kind==='F4System'){ devices.push(node); return; }
    if(node.kind==='ifc-group' || node.kind==='ifc') return;
    for(const child of node.children) walk(child);
  }
  walk(root);
  return devices.sort((a,b)=>a.label.localeCompare(b.label,'zh-CN',{numeric:true}));
}
export function matrix(value?:string) {
  const result = new Mat4();
  if (value) {
    const elements=value.split(',').map(Number);
    if (elements.length!==16 || !elements.every(Number.isFinite)) throw Error('构件变换矩阵无效');
    result.set(elements);
  }
  return result;
}
const parsedZipCache = new Map<string, Blob>();
const MAX_LOCAL_CACHE = 3;

function rememberZip(fingerprint: string, blob: Blob) {
  parsedZipCache.delete(fingerprint);
  parsedZipCache.set(fingerprint, blob);
  while (parsedZipCache.size > MAX_LOCAL_CACHE) {
    const oldest = parsedZipCache.keys().next().value;
    if (oldest !== undefined) parsedZipCache.delete(oldest);
  }
}

export async function gimFingerprint(file: File): Promise<string> {
  const digest = await crypto.subtle.digest('SHA-256', await file.arrayBuffer());
  return Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('');
}

export async function readGim(
  file: File,
  signal: AbortSignal,
  fingerprint?: string,
  onStage?: (stage: 'memory' | 'server-cache' | 'parse') => void,
) {
  let blob = fingerprint ? parsedZipCache.get(fingerprint) : undefined;
  if (blob) {
    onStage?.('memory');
  } else {
    if (fingerprint) {
      const cached = await apiFetch(`/api/v2/gim/cache/${fingerprint}`, { method: 'GET', signal });
      if (cached.ok) {
        onStage?.('server-cache');
        blob = await cached.blob();
      }
    }
    if (!blob) {
      onStage?.('parse');
      const form = new FormData();
      form.append('file', file);
      const response = await apiFetch('/api/v2/gim/parse', { method: 'POST', body: form, signal });
      if (!response.ok) throw Error((await response.json().catch(() => ({}))).detail || 'GIM 解析服务不可用');
      blob = await response.blob();
    }
    if (fingerprint) rememberZip(fingerprint, blob);
  }
  const zip=new ZipReadFileSystem(blobSource(blob));
  const rawBuffer=new Uint8Array(await blob.arrayBuffer());
  signal.throwIfAborted();
  const unpacked=unzipSync(rawBuffer,{filter:file=>!file.name.endsWith('.ifc')});
  const bytes=async (key:string) => {
    const entry=unpacked[key];
    if(entry) return entry;
    const source=await zip.createSource(key);
    try { return await source.read().readAll(); } finally {source.close();}
  };
  try {
    const index:Index=JSON.parse(new TextDecoder().decode(await bytes('index.json')));
    const project=index.objects['cbm/project.cbm'];
    const parts:Part[]=[], missing=new Set<string>();
    function visit(name:string, parent?:Part, edge?:string, childIndex=new Map<string,string>()):Part {
      const ext=name.split('.').pop()!.toLowerCase();
      const source=(['mod','stl','gl'].includes(ext)?'mod':ext)+'/'+name.toLowerCase();
      if(parts.length>300000) throw Error('装配树超出浏览器容量');
      for(let p=parent;p;p=p.parent) if(p.source===source) throw Error('装配树存在循环引用');
      const obj=index.objects[source] || {};
      const family=obj.BASEFAMILY;
      const section=source.replace(/\.[^.]+$/,'.prop');
      const familyProps=family && ext+'/'+family.toLowerCase().replace(/\.fam$/,'.prop');
      const rows=[...(index.attrs[section] || index.attrs[familyProps] || [])];
      if(family) rows.push(...(index.attrs[ext+'/'+family.toLowerCase()]||[]));
      for(let fi=1;fi<=4;fi++){
        const bf=obj['BASEFAMILY'+fi];
        if(!bf)continue;
        const bfKey=ext+'/'+bf.toLowerCase();
        const bfProp=bfKey.replace(/\.fam$/,'.prop');
        if(index.attrs[bfProp]) rows.push(...index.attrs[bfProp]);
        if(index.attrs[bfKey]) rows.push(...index.attrs[bfKey]);
      }
      const field=(key:string)=>rows.find(r=>r[1]===key && r[2])?.[2];
      const pointerSym=index.objects['dev/'+obj.OBJECTMODELPOINTER?.toLowerCase()]?.SYMBOLNAME;
      const label=obj.SYMBOLNAME || field('工程名称') || pointerSym || field('部件名称') || field('工程中名称') ||
        obj.SYSTEMNAME3 || obj.SYSTEMNAME2 || field('名称') || obj.PARTNAME ||
        (obj.SYSCLASSIFYNAME ? '系统 ' + obj.SYSCLASSIFYNAME : '') || obj.ENTITYNAME || parent?.label || name;
      const local=matrix(edge).mul(matrix(obj.TRANSFORMMATRIX));
      const part:Part={id:parts.length,kind:obj.ENTITYNAME||ext,source,label,rows,parent,children:[],
        matrix:parent ? new Mat4().mul2(parent.matrix,local) : local,
        sys1:obj.SYSTEMNAME1?.trim()||undefined,sys2:obj.SYSTEMNAME2?.trim()||undefined};
      markRaw(part);parts.push(part);
      if(ext==='mod'||ext==='stl') part.geometry=source;
      else if(!index.objects[source]) missing.add(source);
      // A CBM PARTINDEX describes the same child instance placed by the DEV.
      const indexed=new Map<string,string>();
      if(ext==='cbm') for(const [key,value] of Object.entries(obj)){
        if(!/^SUBDEVICE\d+$/.test(key))continue;
        const pointer=index.objects['cbm/'+value.toLowerCase()]?.OBJECTMODELPOINTER;
        if(pointer)indexed.set(pointer.toLowerCase(),value);
      }
      const allIndexed=new Set(indexed.values());
      if(obj.OBJECTMODELPOINTER)part.children.push(visit(obj.OBJECTMODELPOINTER,part,undefined,indexed));
      for(const [key,value] of Object.entries(obj)) {
        const match=/^(SUBSYSTEM|SOLIDMODEL|SUBDEVICE)(\d+)$/.exec(key);
        if(!match || !value)continue;
        if(ext==='cbm' && match[1]==='SUBDEVICE' && obj.OBJECTMODELPOINTER &&
          allIndexed.has(value) && ![...indexed.values()].includes(value)) continue;
        const child=childIndex.get(value.toLowerCase()) || value;
        childIndex.delete(value.toLowerCase());
        part.children.push(visit(child,part,obj['TRANSFORMMATRIX'+match[2]]));
      }
      return part;
    }
    const root=visit(project.SUBSYSTEM);
    // Reorganize F2System -> F3System into SYSTEMNAME1 -> SYSTEMNAME2 hierarchy and drop empty F3System bays.
    const cleanSysName=(raw?:string)=>!raw || raw==='&其他' ? '其他系统' : raw;
    const hasAnyGeometry=(node:Part):boolean=>!!node.geometry || node.children.some(hasAnyGeometry);
    const bySys1=new Map<string,Map<string,Part[]>>();
    const passthrough:Part[]=[];
    for(const child of root.children){
      if(child.kind!=='F2System'){ passthrough.push(child); continue; }
      for(const f3 of child.children){
        if(f3.kind==='F3System'){
          if(!hasAnyGeometry(f3)) continue;
          const s1=cleanSysName(f3.sys1), s2=cleanSysName(f3.sys2);
          let s2Map=bySys1.get(s1);
          if(!s2Map){ s2Map=new Map(); bySys1.set(s1,s2Map); }
          let list=s2Map.get(s2);
          if(!list){ list=[]; s2Map.set(s2,list); }
          list.push(f3);
        }else if(hasAnyGeometry(f3)){
          passthrough.push(f3);
        }
      }
    }
    if(bySys1.size){
      const grouped:Part[]=[];
      for(const [s1,s2Map] of [...bySys1.entries()].sort((a,b)=>a[0]==='其他系统'?1:b[0]==='其他系统'?-1:a[0].localeCompare(b[0],'zh-CN',{numeric:true}))){
        const g1:Part=markRaw({id:parts.length,parent:root,source:'sys1/'+s1,label:s1,kind:'system-group',matrix:new Mat4(),children:[],rows:[]});
        parts.push(g1);
        for(const [s2,f3List] of [...s2Map.entries()].sort((a,b)=>a[0].localeCompare(b[0],'zh-CN',{numeric:true}))){
          f3List.sort((a,b)=>a.label.localeCompare(b.label,'zh-CN',{numeric:true}));
          if(s2===s1 || s2Map.size===1 && s2==='其他系统'){
            for(const f3 of f3List){ f3.parent=g1; g1.children.push(f3); }
          }else{
            const g2:Part=markRaw({id:parts.length,parent:g1,source:'sys2/'+s1+'/'+s2,label:s2,kind:'system-group',matrix:new Mat4(),children:[],rows:[]});
            parts.push(g2);
            for(const f3 of f3List){ f3.parent=g2; g2.children.push(f3); }
            g1.children.push(g2);
          }
        }
        grouped.push(g1);
      }
      root.children=[...grouped,...passthrough];
    }
    const ifcFiles:Part[]=[];
    let ifcGroup:Part|undefined;
    const keys=await zip.list();
    const ifcKeys=keys.filter(key=>key.endsWith('.ifc'));
    if(ifcKeys.length){
      ifcGroup=markRaw({id:parts.length,parent:root,source:'ifc',label:'内嵌 IFC',
        kind:'ifc-group',matrix:new Mat4(),children:[],rows:[]});
      parts.push(ifcGroup);
      for(const source of ifcKeys){
        const part:Part=markRaw({id:parts.length,parent:ifcGroup,source,label:source.slice(source.lastIndexOf('/')+1),
          kind:'ifc',matrix:new Mat4(),children:[],rows:[]});
        ifcFiles.push(part);ifcGroup.children.push(part);parts.push(part);
      }
      root.children.push(ifcGroup);
    }
    return {root,parts,ifcGroup,ifcFiles,bytes,close:()=>zip.close(),blha:project.BLHA||'',counts:index.counts,missing};
  } catch(e) { zip.close(); throw e; }
}
export type GimData=Awaited<ReturnType<typeof readGim>>;
