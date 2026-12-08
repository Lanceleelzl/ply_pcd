<script setup lang="ts">
import { markRaw, computed, nextTick, onMounted, onUnmounted, reactive, ref, shallowRef, toRaw, watch } from 'vue';
import CoordinateAnnotations, { type AnnotationMarkData } from './CoordinateAnnotations.vue';
import { pickLocalMediaFiles } from './annotation-media';
import SceneMeasurements from './SceneMeasurements.vue';
import type { MeasurementToolMode } from './measurement-math';
import ViewportCube from '../../components/ViewportCube.vue';
import ViewportWatermark from '../../components/ViewportWatermark.vue';
import SourceRootsModal from '../../components/SourceRootsModal.vue';
import { providers, readMapService, type Provider, type RasterLayer } from './map-service';
import type { MapOptions } from './project-map';
import type { ViewerSection } from './viewer-sections';
import ViewerIcon from './ViewerIcon.vue';
import TransformEditor from '../../components/home/TransformEditor.vue';
import type { TransformParameters } from '../../coordinate-math';
import { readOrigin, cgcsProjections, isGeographic, metricCode, convertOrigin, geographicPosition, sceneOffset, type GeoOrigin } from './viewer-origin';
import { mountViewControls } from '../workbench/view-controls';
import '../../view-gizmo.css';
import {
  DEFAULT_GAUSSIAN_DISPLAY,
  GaussianViewer,
  gaussianAntiAliases,
  gaussianToneMappings,
  renderQualities,
  viewerBackgrounds,
  type GaussianAntiAlias,
  type GaussianToneMapping,
  type RenderQuality,
  type ViewerBackground,
} from '../../engine/modules/GaussianViewer';
import { getGlobalNavSpeed, getGlobalSplatBudget, setGlobalSplatBudget } from '../../engine/core/Application';
import {
  describeVectorHeightFallback,
  VIEWER_VECTOR_DISPLAY_OPTIONS,
  type CoordDisplayFormat,
  type CoordLabelMode,
  type GaussianProjectionMode,
  type LabelLeaderMode,
  type TowerGroupInfo,
  type TowerLabelStyle,
  type TowerOverride,
} from './vector-projection';
import {
  collectDirectoryFiles,
  ensureHandlePermission,
  pickDirectoryHandle,
  pickFile,
  type PickedDirectoryHandle,
  type PickedFileHandle,
  type PickedHandle,
} from '../../shared/directory-selection';
import { openLazyStreamDirectory, releaseLocalDirMount } from './local-stream-source';
import {
  attachStoredHandles,
  deleteSceneRecord,
  downloadSceneConfig,
  getAnnotationMediaHandles,
  listSavedScenes,
  parseSceneConfig,
  sanitizeAnnotationMedia,
  sanitizeTowerOverrides,
  sanitizeVectorDataForSave,
  saveAnnotationMediaHandles,
  saveSceneRecord,
  type AnnotationMediaKind,
  type SavedAnnotationRecord,
  type SavedLayerRecord,
  type SavedSceneRecord,
  type SavedVectorRecord,
} from '../gim/gim-scene-store';
import type { VectorData } from './vector-data';
import { localModel } from './local-model';
import { readLocalLas } from './local-las';
import {copcApi,submitCopc,type CopcJob} from '../../api/copc';
import {getApiKey} from '../../api/api-auth';
import {useBackgroundCacheStore} from '../../stores/background-cache-store';
import {gimFingerprint,isCollapsedWrapper,readGim,treeNodeFor,type GimData,type Part} from '../gim/gim-data';
import GimTree from '../gim/GimTree.vue';
import SemanticTree from '../gim/SemanticTree.vue';
import SemanticInspector from '../gim/SemanticInspector.vue';
import SemanticGenerateModal from '../gim/SemanticGenerateModal.vue';
import { apiFetch } from '../../api/api-auth';
import {
  buildDiagonalObb,
  buildThreePointBaseObb,
  loadSemanticLedger,
  obbsBounds,
  obbToTransform,
  parseSemanticDataset,
  saveSemanticLedger,
  transformToObb,
  type SemanticDataset,
  type SemanticEntity,
  type SemanticHighlightMode,
  type SemanticLedgerEntry,
  type SemanticObb,
  type SemanticSubVolumeTarget,
} from '../gim/semantic-layer';
import {
  buildScopedExportPayload,
  parseReviewXlsxImport,
  type ExportFormat,
  type ExportScope,
} from '../gim/semantic-export';
const props=defineProps<{gimMode?:boolean}>();
const gimPicker=ref<HTMLInputElement>();
const gimLoading=ref<{title:string;detail:string;percent?:number}|null>(null);
const modelLoading=ref<{title:string;detail:string;percent?:number}|null>(null);
const activeLoading=computed(()=>gimLoading.value??modelLoading.value);
const sceneLoadingTitle=ref('');
const staticGaussianNames=computed(()=>layers.filter(l=>!l.loading && l.visible && !l.gim && l.format && /^(PLY|PLY Compressed|SPZ|SOG)$/i.test(l.format)).map(l=>l.name));
const streamedGaussianNames=computed(()=>layers.filter(l=>!l.loading && l.visible && !l.gim && l.format && /^(流式 SOG|LCC2?)$/i.test(l.format)).map(l=>l.name));
const renderQualityHint=computed(()=>{
  if(!staticGaussianNames.value.length) return '';
  if(streamedGaussianNames.value.length){
    return `渲染质量预算仅对流式模型（${streamedGaussianNames.value.join('、')}）生效；单文件模型（${staticGaussianNames.value.join('、')}）将全量渲染并占用总预算。`;
  }
  return `渲染质量预算仅对流式 SOG、LCC、LCC2 等多级 LOD 数据生效；当前单文件模型（${staticGaussianNames.value.join('、')}）不支持按预算裁剪，此设置不会生效，将按全量高斯渲染。`;
});
type GimState={hidden:Set<number>;storageKey:string;data:GimData;digest?:string;chosen?:Part;loadingId?:number;revision:number;azimuth?:number};
async function setPartVisible(part:Part,visible:boolean){
  const layer=selected.value;
  const state=layer?.gim;
  if(!layer||!state||!viewer)return;
  if(visible){
    state.hidden.delete(part.id);
    viewer.gimPartVisible(layer.id,part,true);
    for(let p=part.parent;p;p=p.parent){
      if(state.hidden.has(p.id)){
        state.hidden.delete(p.id);
        viewer.gimPartVisible(layer.id,p,true);
      }
    }
    if(part.kind==='ifc' && !part.children.length){
      const res=resources.get(layer.id);
      if(!res)return;
      state.loadingId=part.id;
      layer.status='正在加载 '+part.label;
      gimLoading.value={title:'正在加载内嵌 IFC',detail:part.label};
      try{
        const added=await viewer.loadGimIfc(layer.id,part,res.controller.signal);
        state.revision++;
        layer.status='已叠加 '+part.label+'（'+added+' 个几何实例）';
      }catch(error){
        state.hidden.add(part.id);
        viewer.gimPartVisible(layer.id,part,false);
        layer.status=String(error);
      }finally{
        if(state.loadingId===part.id)state.loadingId=undefined;
        gimLoading.value=null;
      }
    }
  }else{
    state.hidden.add(part.id);
    viewer.gimPartVisible(layer.id,part,false);
  }
}
function choosePart(part:Part){
  const state=selected.value?.gim;
  if(!state)return;
  state.chosen=treeNodeFor(part);
  viewer?.highlightGim(selectedId.value,state.chosen);
}
function focusPart(part:Part){
  choosePart(part);
  if(!viewer?.focusGimPart(selectedId.value,part)){
    showNotice(part.kind==='ifc' ? '请先勾选该 IFC 文件后再双击定位' : '当前构件无可聚焦的几何');
  }
}
type PropertySection={name:string;rows:[string,string][];defaultOpen:boolean};
function mergeGroupedRows(rawRows:Part['rows']){
  const groupOrder=['设计参数','基本属性','工程属性','IFC'];
  const byGroup=new Map<string,[string,string][]>();
  for(const [rawGroup,rawKey,rawVal] of rawRows){
    const group=rawGroup?.trim() || '其他属性';
    const key=rawKey?.trim() || '';
    const val=rawVal?.trim() || '';
    if(!key && !val) continue;
    let list=byGroup.get(group);
    if(!list){ list=[]; byGroup.set(group,list); }
    const existing=key ? list.find(item=>item[0]===key) : undefined;
    if(existing){
      if(!existing[1] && val) existing[1]=val;
      else if(val && existing[1]!==val) list.push([key,val]);
    }else{
      list.push([key || '属性',val]);
    }
  }
  const rank=(name:string)=>{const i=groupOrder.indexOf(name);return i>=0?i:groupOrder.length;};
  return [...byGroup.entries()].sort((a,b)=>rank(a[0])-rank(b[0]));
}
const propertyGroups=computed<PropertySection[]>(()=>{
  const chosen=selected.value?.gim?.chosen;
  if(!chosen)return [];
  const ownRows:Part['rows']=[];
  for(const child of chosen.children){
    if(isCollapsedWrapper(child) && child.rows.length) ownRows.push(...child.rows);
  }
  if(chosen.rows.length) ownRows.push(...chosen.rows);
  return mergeGroupedRows(ownRows).map(([name,rows],idx)=>({name,rows,defaultOpen:idx<3}));
});
function parseBlha(raw?:string){
  if(!raw)return;
  const parts=raw.split(',').map(v=>Number(v.trim()));
  if(parts.length<3 || !parts.slice(0,3).every(Number.isFinite))return;
  const [lat,lng,height,azimuth]=parts;
  if(Math.abs(lat)>90 || Math.abs(lng)>180)return;
  return {lat,lng,height,azimuth:Number.isFinite(azimuth)?azimuth:undefined};
}
function normalizeAngle(deg:number){
  const v=(((deg%360)+540)%360)-180;
  return Math.round(v*1e6)/1e6;
}
function fillOriginFromBlha(layer:typeof layers[number]){
  const parsed=parseBlha(layer.gim?.data.blha);
  if(!parsed)return;
  layer.originDraft={
    epsg:'4490',
    offset:[String(parsed.lng),String(parsed.lat),String(parsed.height)],
    azimuth:parsed.azimuth!==undefined?String(parsed.azimuth):'',
    heightDatum:layer.originDraft?.heightDatum || '待确认',
    message:'已按工程 BLHA 填入 CGCS2000 经纬度'+(parsed.azimuth!==undefined?`与方位角 ${parsed.azimuth}°（Z 轴旋转 ${Number(normalizeAngle(parsed.azimuth).toFixed(3))}°）`:'')+'，确认后点击「应用坐标」。',
  };
}
function saveGimPose(layer:typeof layers[number]){
  if(!layer.gim||!layer.origin)return;
  try{
    localStorage.setItem(layer.gim.storageKey,JSON.stringify({origin:layer.origin,baseline:layer.baseline,
      transform:layer.transform,heightDatum:layer.heightDatum,azimuth:layer.gim.azimuth,reference:base}));
    showNotice('已保存此 GIM 的坐标与变换');
  }catch(error){message.value=String(error);}
}
function restoreGimPose(layer:typeof layers[number]){
  if(!layer.gim)return;
  try{
    const raw=localStorage.getItem(layer.gim.storageKey);
    if(!raw)return;
    const saved=JSON.parse(raw);
    const valid=(value:unknown)=>Array.isArray(value)&&value.length===3&&value.every(Number.isFinite);
    for(const pose of [saved.baseline,saved.transform]){
      if(!pose || !valid(pose.translation)||!valid(pose.rotation_degrees)||!valid(pose.scale)||pose.scale.includes(0))
        throw Error('保存的变换矩阵无效');
    }
    for(const origin of [saved.origin,saved.reference])
      if(!origin||!Number.isInteger(origin.epsg)||!valid(origin.offset))throw Error('保存的坐标无效');
    if(!base)rememberBase(saved.reference);
    layer.baseline=saved.baseline;layer.transform=saved.transform;
    if(typeof saved.azimuth==='number' && Number.isFinite(saved.azimuth)) layer.gim.azimuth=saved.azimuth;
    positionLayer(layer,saved.origin,base ?? saved.reference,layer.gim.azimuth ?? 0);
    layer.projected=!isGeographic(saved.origin.epsg);layer.heightDatum=saved.heightDatum;
    layer.originDraft=undefined;viewer?.transform(layer.id,layer.transform);
  }catch(error){message.value='无法恢复 GIM 配准：'+String(error);}
}
async function displayGimRoot(layer:typeof layers[number]){
  const state=layer.gim;
  if(!state||!viewer)return;
  layer.loading=true;
  try{
    layer.status='正在生成全站几何';
    gimLoading.value={title:'正在生成全站三维几何',detail:layer.name,percent:0};
    const result=await viewer.displayGim(layer.id,state.data.root,resources.get(layer.id)!.controller.signal,(count,total)=>{
      const percent=total?Math.min(100,Math.round(count*100/total)):100;
      layer.status='已生成 '+count+' / '+total+' 个几何构件';
      gimLoading.value={title:'正在生成全站三维几何',detail:`已处理 ${count.toLocaleString('zh-CN')} / ${total.toLocaleString('zh-CN')} 个构件`,percent};
    });
    state.chosen=undefined;
    layer.status=result.count+' 个可见几何实例'+(result.skipped.length?' · 未绘制类型：'+result.skipped.join('、'):'');
  }catch(error){layer.status=String(error);}
  finally{layer.loading=false;gimLoading.value=null;}
}
const ALIGN_CLIP_ID = -999;
let press=[0,0];
const canvasGesture = {
  id: null as number | null,
  button: -1,
  startX: 0,
  startY: 0,
  maxDist: 0,
  activePointers: new Set<number>(),
  multiTouch: false,
};
function onCanvasPointerDown(event: PointerEvent) {
  canvasGesture.activePointers.add(event.pointerId);
  if (canvasGesture.activePointers.size > 1) {
    canvasGesture.multiTouch = true;
    canvasGesture.id = null;
    return;
  }
  canvasGesture.multiTouch = false;
  canvasGesture.id = event.pointerId;
  canvasGesture.button = event.button;
  canvasGesture.startX = event.clientX;
  canvasGesture.startY = event.clientY;
  canvasGesture.maxDist = 0;
  press = [event.clientX, event.clientY];
}
function onCanvasPointerCancel(event: PointerEvent) {
  canvasGesture.activePointers.delete(event.pointerId);
  if (canvasGesture.id === event.pointerId) canvasGesture.id = null;
}
type AlignRole = 'source' | 'target';
type AlignRef = { pair: 0 | 1; role: AlignRole };
type AlignPair = { source?: [number, number, number]; target?: [number, number, number]; sourceSnap?: string };
const align=reactive<{
  active:boolean;
  step:AlignRef|null;
  pairs:[AlignPair, AlignPair];
  selectedPoint:AlignRef|null;
  snapGim:boolean;
  fineNav:boolean;
  autoClip:boolean;
  hover?:{point:[number,number,number];kind:string;screen:{x:number;y:number}};
  screens:{source?:{x:number;y:number};target?:{x:number;y:number}}[];
}>({
  active:false,
  step:null,
  pairs:[{},{}],
  selectedPoint:null,
  snapGim:true,
  fineNav:true,
  autoClip:false,
  screens:[],
});
const alignSolution=computed(()=>{
  const p0=align.pairs[0], p1=align.pairs[1];
  const has0=!!(p0.source && p0.target);
  const has1=!!(p1.source && p1.target);
  if(!has0 && !has1) return undefined;
  if(has0 && has1){
    const s1=p0.source!, t1=p0.target!, s2=p1.source!, t2=p1.target!;
    const sdx=s2[0]-s1[0], sdy=s2[1]-s1[1], tdx=t2[0]-t1[0], tdy=t2[1]-t1[1];
    const sLen=Math.hypot(sdx,sdy), tLen=Math.hypot(tdx,tdy);
    if(sLen>0.05 && tLen>0.05){
      const dRad=Math.atan2(tdy,tdx)-Math.atan2(sdy,sdx);
      const dDeg=normalizeAngle(dRad*180/Math.PI);
      const sMid:[number,number,number]=[(s1[0]+s2[0])/2,(s1[1]+s2[1])/2,(s1[2]+s2[2])/2];
      const tMid:[number,number,number]=[(t1[0]+t2[0])/2,(t1[1]+t2[1])/2,(t1[2]+t2[2])/2];
      const delta:[number,number,number]=[tMid[0]-sMid[0],tMid[1]-sMid[1],tMid[2]-sMid[2]];
      const residual=Math.abs(tLen-sLen);
      return {mode:'rigid' as const,dDeg,dRad,sMid,tMid,delta,residual};
    }
  }
  const active=has0?p0:p1;
  const s=active.source!, t=active.target!;
  return {mode:'translate' as const,dDeg:0,dRad:0,sMid:s,tMid:t,delta:[t[0]-s[0],t[1]-s[1],t[2]-s[2]] as [number,number,number],residual:0};
});
function syncAlignClip(){
  const idx=sceneTarget.sections.findIndex(s=>s.id===ALIGN_CLIP_ID);
  const pts:([number,number,number])[]=[];
  for(const p of align.pairs){ if(p.source) pts.push(p.source); if(p.target) pts.push(p.target); }
  if(!align.active || !align.autoClip || pts.length<2){
    if(idx>=0){
      sceneTarget.sections.splice(idx,1);
      viewer?.setSections(0,sceneTarget.sections);
    }
    return;
  }
  let minX=Infinity,minY=Infinity,minZ=Infinity,maxX=-Infinity,maxY=-Infinity,maxZ=-Infinity;
  for(const [x,y,z] of pts){
    if(x<minX)minX=x; if(y<minY)minY=y; if(z<minZ)minZ=z;
    if(x>maxX)maxX=x; if(y>maxY)maxY=y; if(z>maxZ)maxZ=z;
  }
  const span=Math.hypot(maxX-minX,maxY-minY,maxZ-minZ);
  const pad=Math.max(4,Math.min(30,span*0.65));
  const box:TransformParameters={
    translation:[(minX+maxX)/2,(minY+maxY)/2,(minZ+maxZ)/2],
    rotation_degrees:[0,0,0],
    scale:[maxX-minX+pad*2,maxY-minY+pad*2,maxZ-minZ+pad*2],
  };
  if(idx>=0){
    sceneTarget.sections[idx].box=box;
    sceneTarget.sections[idx].enabled=true;
    sceneTarget.sections[idx].boundary=true;
  }else{
    sceneTarget.sections.push({id:ALIGN_CLIP_ID,axis:'box',box,cut:0,enabled:true,boundary:true,positive:true});
  }
  sceneTarget.activeSection=ALIGN_CLIP_ID;
  viewer?.setSections(0,sceneTarget.sections);
}
function syncAlignNav(){
  viewer?.setNavigationScale(align.active && align.fineNav ? 0.25 : 1);
}
function syncAlignOverlay(){
  viewer?.setAlignOverlay(
    align.active ? align.pairs.map(p=>({source:p.source,target:p.target})) : [],
    align.active ? screens=>{align.screens=screens;} : undefined,
  );
}
function attachAlignHandle(){
  if(!align.active || !align.selectedPoint){ viewer?.setAnnotationHandle(); return; }
  const {pair,role}=align.selectedPoint;
  const pt=align.pairs[pair][role];
  if(!pt){ viewer?.setAnnotationHandle(); return; }
  viewer?.setAnnotationHandle(pt,world=>{
    align.pairs[pair][role]=[world[0],world[1],world[2]];
    if(role==='source') align.pairs[pair].sourceSnap=undefined;
    syncAlignOverlay();
    syncAlignClip();
  });
}
function isAlignSelected(pair:0|1,role:AlignRole){
  return align.selectedPoint?.pair===pair && align.selectedPoint?.role===role;
}
function isAlignPicking(pair:0|1,role:AlignRole){
  return align.step?.pair===pair && align.step?.role===role;
}
function selectAlignPoint(pair:0|1,role:AlignRole){
  if(!align.pairs[pair][role])return;
  align.step=null;
  align.hover=undefined;
  align.selectedPoint=isAlignSelected(pair,role)?null:{pair,role};
  attachAlignHandle();
}
function startAlignPick(pair:0|1,role:AlignRole){
  stopMeasureTool();
  align.step={pair,role};
  align.selectedPoint=null;
  align.hover=undefined;
  viewer?.setAnnotationHandle();
}
function toggleAlignClip(){
  if(!alignSolution.value)return;
  align.autoClip=!align.autoClip;
  syncAlignClip();
}
function stopAlignTool(){
  if(!align.active)return;
  align.active=false;
  align.step=null;
  align.pairs=[{},{}];
  align.selectedPoint=null;
  align.autoClip=false;
  align.hover=undefined;
  align.screens=[];
  viewer?.setAnnotationHandle();
  syncAlignOverlay();
  syncAlignClip();
  syncAlignNav();
}
function toggleAlignTool(){
  if(align.active){ stopAlignTool(); return; }
  align.active=true;
  align.step={pair:0,role:'source'};
  align.pairs=[{},{}];
  align.selectedPoint=null;
  align.autoClip=false;
  align.hover=undefined;
  align.screens=[];
  syncAlignOverlay();
  syncAlignNav();
}
function clearAlignPoints(){
  align.pairs=[{},{}];
  align.selectedPoint=null;
  align.step={pair:0,role:'source'};
  align.autoClip=false;
  align.hover=undefined;
  align.screens=[];
  viewer?.setAnnotationHandle();
  syncAlignOverlay();
  syncAlignClip();
}
function applyAlignShift(){
  const layer=selected.value;
  const sol=alignSolution.value;
  if(!layer||!sol||!viewer)return;
  const [px,py,pz]=layer.transform.translation;
  let nx:number, ny:number, nz:number, nrz=layer.transform.rotation_degrees[2];
  if(sol.mode==='rigid'){
    const cos=Math.cos(sol.dRad), sin=Math.sin(sol.dRad);
    const rx=px-sol.sMid[0], ry=py-sol.sMid[1];
    nx=sol.tMid[0]+cos*rx-sin*ry;
    ny=sol.tMid[1]+sin*rx+cos*ry;
    nz=pz+(sol.tMid[2]-sol.sMid[2]);
    nrz=normalizeAngle(layer.transform.rotation_degrees[2]+sol.dDeg);
  }else{
    nx=px+sol.delta[0];
    ny=py+sol.delta[1];
    nz=pz+sol.delta[2];
  }
  const next:TransformParameters={
    translation:[Math.round(nx*1e4)/1e4,Math.round(ny*1e4)/1e4,Math.round(nz*1e4)/1e4],
    rotation_degrees:[layer.transform.rotation_degrees[0],layer.transform.rotation_degrees[1],nrz],
    scale:[...layer.transform.scale],
  };
  layer.transform=next;
  viewer.transform(layer.id,next);
  align.autoClip=false;
  const clipIdx=sceneTarget.sections.findIndex(s=>s.id===ALIGN_CLIP_ID);
  if(clipIdx>=0){ sceneTarget.sections.splice(clipIdx,1); viewer.setSections(0,sceneTarget.sections); }
  for(const pair of align.pairs){
    if(pair.source && pair.target){
      if(sol.mode==='rigid'){
        const cos=Math.cos(sol.dRad), sin=Math.sin(sol.dRad);
        const rx=pair.source[0]-sol.sMid[0], ry=pair.source[1]-sol.sMid[1];
        pair.source=[sol.tMid[0]+cos*rx-sin*ry,sol.tMid[1]+sin*rx+cos*ry,pair.source[2]+(sol.tMid[2]-sol.sMid[2])];
      }else{
        pair.source=[...pair.target];
      }
      pair.sourceSnap=undefined;
    }
  }
  syncAlignOverlay();
  attachAlignHandle();
  showNotice(sol.mode==='rigid'
    ? `已旋转并平移对齐（ΔZ 旋转 ${sol.dDeg.toFixed(3)}°，误差 ${sol.residual.toFixed(3)} m）`
    : `已平移对齐（ΔX ${sol.delta[0].toFixed(3)} m，ΔY ${sol.delta[1].toFixed(3)} m，ΔZ ${sol.delta[2].toFixed(3)} m）`);
}
let hoverRaf=0;
let pendingHoverPos:[number,number]|undefined;
function canHoverSnapRole(role?:AlignRole):boolean{
  if(!align.active || !align.snapGim || !role) return false;
  if(role==='source') return !!selected.value?.gim;
  return layers.some(l=>l.id!==selectedId.value && l.visible && !!l.gim);
}
function runHoverSnap(cx:number,cy:number,role:AlignRole){
  return role==='source'
    ? viewer?.hoverGimSnap(cx,cy,selectedId.value)
    : viewer?.hoverGimSnap(cx,cy,undefined,selectedId.value);
}
function hoverAlignSnap(event:PointerEvent){
  const role=align.step?.role;
  if(!canHoverSnapRole(role) || event.buttons){
    pendingHoverPos=undefined;
    if(align.hover) align.hover=undefined;
  } else {
    pendingHoverPos=[event.clientX,event.clientY];
    if(!hoverRaf){
      hoverRaf=requestAnimationFrame(()=>{
        hoverRaf=0;
        const curRole=align.step?.role;
        if(!pendingHoverPos || !canHoverSnapRole(curRole)) return;
        const [cx,cy]=pendingHoverPos;
        align.hover=runHoverSnap(cx,cy,curRole!);
      });
    }
  }
  if (canvasGesture.id === event.pointerId) {
    const dist = Math.hypot(event.clientX - canvasGesture.startX, event.clientY - canvasGesture.startY);
    if (dist > canvasGesture.maxDist) canvasGesture.maxDist = dist;
  }
  hoverSemanticDraw(event);
}
async function pickPart(event:PointerEvent){
  canvasGesture.activePointers.delete(event.pointerId);
  const validTap =
    canvasGesture.id === event.pointerId &&
    canvasGesture.button === event.button &&
    !canvasGesture.multiTouch &&
    canvasGesture.maxDist <= 4 &&
    Math.hypot(event.clientX - canvasGesture.startX, event.clientY - canvasGesture.startY) <= 4;
  if (canvasGesture.id === event.pointerId) canvasGesture.id = null;
  if (!validTap) return;
  if (measureMode.value || measurementsRef.value?.isEditing()) {
    if (event.button === 0) {
      await measurementsRef.value?.handleCanvasClick(event);
    } else if (event.button === 2) {
      measurementsRef.value?.handleRightClickFinish();
    }
    return;
  }
  if (event.button === 2) {
    if (!align.active && !clipPick.active && !semanticDraw.active) {
      void viewer?.moveToClickPoint(event.clientX, event.clientY);
    }
    return;
  }
  if(event.button!==0)return;
  if(align.active){
    if(viewer?.consumeAnnotationInteraction())return;
    if(!align.step)return;
    try{
      const {pair,role}=align.step;
      let hit:{point:[number,number,number];snap?:string}|undefined;
      if(canHoverSnapRole(role)){
        const live=runHoverSnap(event.clientX,event.clientY,role) || align.hover;
        if(live) hit={point:live.point,snap:live.kind};
      }
      if(!hit){
        const mode=role==='source'?'selected':'other';
        hit=await viewer?.pickWorldPoint(event.clientX,event.clientY,mode,selectedId.value,align.snapGim);
      }
      if(!hit){ showNotice(role==='source'?'未命中模型表面，请点击模型上的特征点':'未命中目标场景表面，请点击高斯或参考模型'); return; }
      align.pairs[pair][role]=hit.point;
      if(role==='source') align.pairs[pair].sourceSnap=hit.snap;
      align.hover=undefined;
      if(role==='source' && !align.pairs[pair].target){
        align.step={pair,role:'target'};
        align.selectedPoint=null;
        if(hit.snap) showNotice(`已捕捉 GIM ${hit.snap}（点对 ${pair+1}），请点击目标参考点`);
      }else{
        align.step=null;
        align.selectedPoint={pair,role};
      }
      syncAlignOverlay();
      attachAlignHandle();
      syncAlignClip();
    }catch(error){message.value=String(error);}
    return;
  }
  if (clipPick.active) {
    try {
      let hit = await viewer?.pickWorldPoint(event.clientX, event.clientY, 'any', undefined, true);
      if (!hit) {
        const snap = viewer?.hoverGimSnap(event.clientX, event.clientY);
        if (snap) hit = { point: snap.point, snap: snap.kind };
      }
      if (!hit) {
        showNotice('未命中模型表面，请点击模型上的对角点');
        return;
      }
      if (!clipPick.first) {
        clipPick.first = hit.point;
        showNotice('已选第 1 个对角点，请点击第 2 个对角点');
        return;
      }
      const p1 = clipPick.first, p2 = hit.point;
      const box: TransformParameters = {
        translation: [
          Math.round(((p1[0] + p2[0]) / 2) * 1e4) / 1e4,
          Math.round(((p1[1] + p2[1]) / 2) * 1e4) / 1e4,
          Math.round(((p1[2] + p2[2]) / 2) * 1e4) / 1e4,
        ],
        rotation_degrees: [0, 0, 0],
        scale: [
          Math.round(Math.max(0.5, Math.abs(p2[0] - p1[0])) * 1e4) / 1e4,
          Math.round(Math.max(0.5, Math.abs(p2[1] - p1[1])) * 1e4) / 1e4,
          Math.round(Math.max(1.5, Math.abs(p2[2] - p1[2])) * 1e4) / 1e4,
        ],
      };
      const owner = target.value;
      const rule = owner?.sections.find((s) => s.id === clipPick.ruleId);
      if (owner && rule && rule.axis === 'box') {
        rule.box = box;
        rule.boundary = true;
        viewer?.setSections(owner.id, owner.sections);
        viewer?.editBoxNode(rule.box);
      }
      stopClipBoxPick();
      showNotice('已按两点对角生成剖切盒');
    } catch (error) {
      message.value = String(error);
    }
    return;
  }
  if (semanticDraw.active && semanticSelectedEntity.value) {
    try {
      await handleSemanticDrawClick(event);
    } catch (error) {
      message.value = String(error);
    }
    return;
  }
  if (semanticLayer.value && semanticVisible.value && managerTab.value !== 'annotations' && !transformOpen.value && !editingSemanticSubVolume.value) {
    const picked = viewer?.pickSemanticTarget(event.clientX, event.clientY);
    if (picked) {
      semanticExpanded.value = true;
      if (picked.subVolume) {
        semanticSelectedId.value = picked.entity.label_id;
        semanticActiveBay.value = picked.entity.bay_name;
        selectSemanticSubVolume(picked.subVolume.name, false, false);
      } else {
        selectSemanticEntity(picked.entity, false);
      }
      return;
    }
  }
  if(!props.gimMode || managerTab.value==='annotations'||transformOpen.value)return;
  try{
    const hit=await viewer?.pickGim(event.clientX,event.clientY);
    if(hit){selectLayer(hit.id);choosePart(hit.part);}
  }catch(error){message.value=String(error);}
}
const pointChoices=ref<{file:File;path:string;sidecar?:File}[]>([]);
const semanticLayer = ref<SemanticDataset>();
const semanticVisible = ref(true);
const semanticExpanded = ref(true);
const semanticSelectedId = ref<number>();
const semanticHoveredId = ref<number>();
const semanticHighlightMode = ref<SemanticHighlightMode>('highlight');
const semanticBoxScope = ref<'all' | 'bay' | 'selected'>('bay');
const semanticActiveBay = ref<string>();
const semanticLedger = ref<Record<number, SemanticLedgerEntry>>({});
const semanticActiveSubName = ref<string>();
const semanticSubEditing = ref(false);
type SemanticDrawMode = 'diagonal' | 'three-point';
const semanticDraw = reactive<{
  active: boolean;
  mode: SemanticDrawMode;
  pointName: string;
  points: [number, number, number][];
  previewObb?: SemanticObb;
  hover?: { point: [number, number, number]; kind: string; screen: { x: number; y: number } };
  dims: { x: number; y: number; z: number };
}>({
  active: false,
  mode: 'diagonal',
  pointName: '',
  points: [],
  dims: { x: 0.3, y: 0.3, z: 0.3 },
});

const semanticSelectedEntity = computed(() =>
  semanticLayer.value?.entities.find(e => e.label_id === semanticSelectedId.value),
);

const activeSemanticSubVolume = computed(() => {
  if (semanticSelectedId.value === undefined || !semanticActiveSubName.value) return undefined;
  return semanticLedger.value[semanticSelectedId.value]?.subVolumes?.[semanticActiveSubName.value];
});

const editingSemanticSubVolume = computed(() =>
  semanticSubEditing.value ? activeSemanticSubVolume.value : undefined,
);

const semanticDrawStepText = computed(() => {
  if (!semanticDraw.active) return '';
  if (semanticDraw.points.length === 0) {
    return semanticDraw.mode === 'diagonal' ? '点击第 1 个角点' : '点击底面第 1 点';
  }
  if (semanticDraw.mode === 'diagonal') return '移动并点击对角第 2 点（或直接输入尺寸）';
  if (semanticDraw.points.length === 1) return '移动并点击底面第 2 点（定长与朝向）';
  if (semanticDraw.points.length === 2) return '移动并点击底面第 3 点（定宽）';
  return '上下移动并点击定高';
});

const activeSnapHover = computed(() =>
  align.active ? align.hover : (semanticDraw.active ? semanticDraw.hover : undefined),
);

let semDrawRaf = 0;
let semDrawPos: [number, number] | undefined;
let semSurfacePickTimer = 0;
let semSurfacePickSeq = 0;

function syncSemanticDimsFromObb(obb: SemanticObb) {
  semanticDraw.dims.x = Math.round(obb.size[0] * 100) / 100;
  semanticDraw.dims.y = Math.round(obb.size[1] * 100) / 100;
  semanticDraw.dims.z = Math.round(obb.size[2] * 100) / 100;
}

function setSemanticDrawMode(mode: SemanticDrawMode) {
  if (semanticDraw.mode === mode) return;
  semanticDraw.mode = mode;
  if (semanticDraw.points.length > 1) {
    semanticDraw.points = [semanticDraw.points[0]];
  }
  semanticDraw.previewObb = undefined;
  viewer?.setSemanticPreviewObb(undefined);
}

function updateSemanticDrawPreview(cursorPt: [number, number, number]) {
  const pts = semanticDraw.points;
  if (pts.length === 0) {
    semanticDraw.previewObb = undefined;
    viewer?.setSemanticPreviewObb(undefined);
    return;
  }
  let obb: SemanticObb | undefined;
  let guide: [[number, number, number], [number, number, number]] | undefined;
  if (semanticDraw.mode === 'diagonal') {
    obb = buildDiagonalObb(pts[0], cursorPt);
  } else if (pts.length === 1) {
    const p2Flat: [number, number, number] = [cursorPt[0], cursorPt[1], pts[0][2]];
    obb = buildThreePointBaseObb(pts[0], p2Flat);
    guide = [pts[0], p2Flat];
  } else if (pts.length === 2) {
    const p3Flat: [number, number, number] = [cursorPt[0], cursorPt[1], pts[0][2]];
    obb = buildThreePointBaseObb(pts[0], pts[1], p3Flat);
  } else {
    const hSigned = cursorPt[2] - pts[0][2];
    obb = buildThreePointBaseObb(pts[0], pts[1], pts[2], hSigned);
  }
  semanticDraw.previewObb = obb;
  if (obb) syncSemanticDimsFromObb(obb);
  viewer?.setSemanticPreviewObb(obb, guide);
}

function hoverSemanticDraw(event: PointerEvent) {
  if (!semanticDraw.active || event.buttons) {
    semDrawPos = undefined;
    if (semanticDraw.hover) semanticDraw.hover = undefined;
    return;
  }
  semDrawPos = [event.clientX, event.clientY];
  if (semDrawRaf) return;
  semDrawRaf = requestAnimationFrame(() => {
    semDrawRaf = 0;
    if (!semanticDraw.active || !semDrawPos) return;
    const [cx, cy] = semDrawPos;
    const pts = semanticDraw.points;

    // Step 3 in three-point mode: vertical extrusion on camera-facing vertical plane
    if (semanticDraw.mode === 'three-point' && pts.length === 3) {
      const hit = viewer?.rayCameraFacingPlane(cx, cy, pts[2], true);
      if (hit) {
        const scr = viewer?.projectWorldPoint(hit);
        semanticDraw.hover = scr ? { point: hit, kind: '定高', screen: scr } : undefined;
        updateSemanticDrawPreview(hit);
      }
      return;
    }

    // Try fast GIM vertex/midpoint/edge/face snap first
    const gimSnap = viewer?.hoverGimSnap(cx, cy);
    if (gimSnap) {
      const pt: [number, number, number] =
        semanticDraw.mode === 'three-point' && pts.length >= 1
          ? [gimSnap.point[0], gimSnap.point[1], pts[0][2]]
          : gimSnap.point;
      semanticDraw.hover = { point: pt, kind: gimSnap.kind, screen: gimSnap.screen };
      if (pts.length >= 1) updateSemanticDrawPreview(pt);
      return;
    }

    // In three-point mode after P1, project directly onto horizontal base plane at P1.z (60 FPS)
    if (semanticDraw.mode === 'three-point' && pts.length >= 1) {
      const planePt = viewer?.rayPlaneIntersect(cx, cy, pts[0], [0, 0, 1]);
      if (planePt) {
        const scr = viewer?.projectWorldPoint(planePt);
        semanticDraw.hover = scr ? { point: planePt, kind: '底面', screen: scr } : undefined;
        updateSemanticDrawPreview(planePt);
      }
      return;
    }

    // Diagonal mode after P1: immediate fallback on camera-facing plane so box moves smoothly
    if (semanticDraw.mode === 'diagonal' && pts.length === 1) {
      const fallbackPt = viewer?.rayCameraFacingPlane(cx, cy, pts[0], false);
      if (fallbackPt) updateSemanticDrawPreview(fallbackPt);
    }

    // Throttled Gaussian splat surface snap for P1 or diagonal P2
    if (!semSurfacePickTimer) {
      const seq = ++semSurfacePickSeq;
      semSurfacePickTimer = window.setTimeout(async () => {
        semSurfacePickTimer = 0;
        if (!semanticDraw.active || !semDrawPos || seq !== semSurfacePickSeq) return;
        const [sx, sy] = semDrawPos;
        const hit = await viewer?.pickWorldPoint(sx, sy, 'any', undefined, true);
        if (!semanticDraw.active || seq !== semSurfacePickSeq) return;
        if (hit) {
          const scr = viewer?.projectWorldPoint(hit.point);
          semanticDraw.hover = scr ? { point: hit.point, kind: hit.snap || '表面', screen: scr } : undefined;
          if (semanticDraw.points.length >= 1) updateSemanticDrawPreview(hit.point);
        } else {
          semanticDraw.hover = undefined;
        }
      }, 75);
    }
  });
}

function commitSemanticSubVolume(obb: SemanticObb) {
  const ent = semanticSelectedEntity.value;
  if (!ent) return;
  const pointName = semanticDraw.pointName;
  const existing = semanticLedger.value[ent.label_id] ?? {
    ledgerCode: '',
    ledgerName: '',
    voltageLevel: ent.area_name.match(/\d+kV/i)?.[0] ?? '',
    inspectionNote: '',
    reviewStatus: ent.status === 'needs_review' ? 'needs_review' : 'pending',
  };
  updateSemanticLedger(ent.label_id, {
    ...existing,
    subVolumes: {
      ...(existing.subVolumes ?? {}),
      [pointName]: { name: pointName, obb },
    },
  });
  semanticDraw.active = false;
  semanticDraw.pointName = '';
  semanticDraw.points = [];
  semanticDraw.previewObb = undefined;
  semanticDraw.hover = undefined;
  viewer?.setSemanticPreviewObb(undefined);
  semanticActiveSubName.value = pointName;
  semanticSubEditing.value = true;
  syncSemanticDimsFromObb(obb);
  syncSemanticOverlay();
  updateTool(true);
  showNotice(`已生成「${pointName}」语义体，可拖拽微调后点击「完成确认」`);
}

async function handleSemanticDrawClick(event: PointerEvent) {
  const pts = semanticDraw.points;
  const resolveSurfacePoint = async (): Promise<[number, number, number] | undefined> => {
    const liveGim = viewer?.hoverGimSnap(event.clientX, event.clientY);
    if (liveGim) return liveGim.point;
    const hit = await viewer?.pickWorldPoint(event.clientX, event.clientY, 'any', undefined, true);
    if (hit) return hit.point;
    if (semanticDraw.hover) return semanticDraw.hover.point;
    return undefined;
  };

  if (pts.length === 0) {
    const p1 = await resolveSurfacePoint();
    if (!p1) {
      showNotice('未命中模型表面，请点击目标构件表面的角点');
      return;
    }
    semanticDraw.points = [p1];
    semanticDraw.dims = { x: 0.3, y: 0.3, z: 0.3 };
    showNotice(semanticDraw.mode === 'diagonal'
      ? `「${semanticDraw.pointName}」已选第 1 点，请移动并点击对角第 2 点`
      : `「${semanticDraw.pointName}」已选底面第 1 点，请点击底面第 2 点`);
    return;
  }

  if (semanticDraw.mode === 'diagonal') {
    const p2 = (await resolveSurfacePoint()) ?? viewer?.rayCameraFacingPlane(event.clientX, event.clientY, pts[0], false);
    if (!p2) return;
    commitSemanticSubVolume(buildDiagonalObb(pts[0], p2));
    return;
  }

  // Three-point base + vertical extrude
  if (pts.length === 1) {
    const liveGim = viewer?.hoverGimSnap(event.clientX, event.clientY);
    const raw = liveGim?.point ?? viewer?.rayPlaneIntersect(event.clientX, event.clientY, pts[0], [0, 0, 1]);
    if (!raw) return;
    const p2: [number, number, number] = [raw[0], raw[1], pts[0][2]];
    semanticDraw.points = [pts[0], p2];
    showNotice('已定底面边长，请点击底面第 3 点确定宽度');
    return;
  }
  if (pts.length === 2) {
    const liveGim = viewer?.hoverGimSnap(event.clientX, event.clientY);
    const raw = liveGim?.point ?? viewer?.rayPlaneIntersect(event.clientX, event.clientY, pts[0], [0, 0, 1]);
    if (!raw) return;
    const p3: [number, number, number] = [raw[0], raw[1], pts[0][2]];
    semanticDraw.points = [pts[0], pts[1], p3];
    showNotice('已定底面，请上下移动鼠标并点击确定高度');
    return;
  }
  const hit = viewer?.rayCameraFacingPlane(event.clientX, event.clientY, pts[2], true);
  if (!hit) return;
  const hSigned = hit[2] - pts[0][2];
  commitSemanticSubVolume(buildThreePointBaseObb(pts[0], pts[1], pts[2], hSigned));
}

function applySemanticManualDims(commit = false) {
  const sx = Math.max(0.05, Number(semanticDraw.dims.x) || 0.05);
  const sy = Math.max(0.05, Number(semanticDraw.dims.y) || 0.05);
  const sz = Math.max(0.05, Number(semanticDraw.dims.z) || 0.05);
  if (semanticDraw.active && semanticDraw.points.length >= 1) {
    const p1 = semanticDraw.points[0];
    const base = semanticDraw.previewObb;
    const obb: SemanticObb = base
      ? { ...base, size: [sx, sy, sz] }
      : {
          type: 'box',
          action: 'keep',
          center: [p1[0] + sx / 2, p1[1] + sy / 2, p1[2] + sz / 2],
          size: [sx, sy, sz],
          rotation: [1, 0, 0, 0],
        };
    semanticDraw.previewObb = obb;
    viewer?.setSemanticPreviewObb(obb);
    if (commit) commitSemanticSubVolume(obb);
    return;
  }
  const sub = editingSemanticSubVolume.value;
  const ent = semanticSelectedEntity.value;
  if (!sub || !ent) return;
  const existing = semanticLedger.value[ent.label_id];
  if (!existing?.subVolumes?.[sub.name]) return;
  const nextObb: SemanticObb = { ...sub.obb, size: [sx, sy, sz] };
  updateSemanticLedger(ent.label_id, {
    ...existing,
    subVolumes: {
      ...existing.subVolumes,
      [sub.name]: { ...sub, obb: nextObb },
    },
  });
  viewer?.editBoxNode(obbToTransform(nextObb));
  syncSemanticOverlay();
}

function onSemanticSubBoxChanged(value: TransformParameters) {
  const sub = editingSemanticSubVolume.value;
  const ent = semanticSelectedEntity.value;
  if (!sub || !ent) return;
  const existing = semanticLedger.value[ent.label_id];
  if (!existing?.subVolumes?.[sub.name]) return;
  const nextObb = transformToObb(value);
  updateSemanticLedger(ent.label_id, {
    ...existing,
    subVolumes: {
      ...existing.subVolumes,
      [sub.name]: { ...sub, obb: nextObb },
    },
  });
  syncSemanticDimsFromObb(nextObb);
  syncSemanticOverlay();
}

function startSemanticSubDraw(pointName: string) {
  if (!semanticSelectedEntity.value) return;
  stopMeasureTool();
  semanticSubEditing.value = false;
  semanticActiveSubName.value = undefined;
  semanticDraw.active = true;
  semanticDraw.pointName = pointName;
  semanticDraw.points = [];
  semanticDraw.previewObb = undefined;
  semanticDraw.hover = undefined;
  viewer?.setSemanticPreviewObb(undefined);
  updateTool();
  showNotice(`正在为「${pointName}」绘制语义体：请在场景捕捉并点击第 1 点`);
}

function cancelSemanticSubDraw() {
  semanticDraw.active = false;
  semanticDraw.pointName = '';
  semanticDraw.points = [];
  semanticDraw.previewObb = undefined;
  semanticDraw.hover = undefined;
  viewer?.setSemanticPreviewObb(undefined);
  updateTool();
}

function finishSemanticSubEdit() {
  const name = semanticActiveSubName.value;
  semanticSubEditing.value = false;
  syncSemanticOverlay();
  updateTool();
  if (name) showNotice(`已完成确认「${name}」语义体`);
}

function selectSemanticSubFromTree(entity: SemanticEntity, subName: string) {
  if (semanticDraw.active) cancelSemanticSubDraw();
  semanticSelectedId.value = entity.label_id;
  semanticActiveBay.value = entity.bay_name;
  selectSemanticSubVolume(subName, false);
}

function selectSemanticSubVolume(pointName: string | undefined, edit = false, focus = true) {
  if (semanticDraw.active) cancelSemanticSubDraw();
  semanticActiveSubName.value = pointName;
  semanticSubEditing.value = Boolean(pointName && edit);
  syncSemanticOverlay();
  if (pointName && semanticSelectedId.value !== undefined) {
    const sub = semanticLedger.value[semanticSelectedId.value]?.subVolumes?.[pointName];
    if (sub) {
      syncSemanticDimsFromObb(sub.obb);
      if (focus) {
        const bounds = obbsBounds([sub.obb]);
        if (bounds) viewer?.focusBounds(bounds.min, bounds.max);
      }
    }
  }
  updateTool(Boolean(pointName && edit));
}

function editSemanticSubVolume(pointName: string) {
  selectSemanticSubVolume(pointName, true);
}

function deleteSemanticSubVolume(pointName: string) {
  const ent = semanticSelectedEntity.value;
  if (!ent) return;
  const existing = semanticLedger.value[ent.label_id];
  if (!existing?.subVolumes?.[pointName]) return;
  const nextSubs = { ...existing.subVolumes };
  delete nextSubs[pointName];
  updateSemanticLedger(ent.label_id, { ...existing, subVolumes: nextSubs });
  if (semanticActiveSubName.value === pointName) {
    semanticActiveSubName.value = undefined;
    semanticSubEditing.value = false;
  }
  syncSemanticOverlay();
  updateTool();
  showNotice(`已删除「${pointName}」补绘语义体`);
}

function visibleSemanticEntities(): SemanticEntity[] {
  const ds = semanticLayer.value;
  if (!ds || !semanticVisible.value) return [];
  if (semanticBoxScope.value === 'selected') {
    return semanticSelectedEntity.value ? [semanticSelectedEntity.value] : [];
  }
  if (semanticBoxScope.value === 'bay' && semanticActiveBay.value) {
    return ds.entities.filter(e => e.bay_name === semanticActiveBay.value);
  }
  return ds.entities;
}

function semanticEntityCombinedObbs(entity: SemanticEntity): SemanticObb[] {
  const subs = semanticLedger.value[entity.label_id]?.subVolumes;
  if (!subs) return entity.obbs;
  const subObbs = Object.values(subs).map(s => s.obb);
  return subObbs.length ? [...entity.obbs, ...subObbs] : entity.obbs;
}

function semanticObbSignature(obb: SemanticObb): string {
  return `${obb.center.join(',')}:${obb.size.join(',')}:${obb.rotation.join(',')}`;
}

function syncSemanticOverlay() {
  if (!viewer) return;
  const visibleEnts = visibleSemanticEntities();
  const subTargets: SemanticSubVolumeTarget[] = [];
  if (semanticVisible.value) {
    for (const ent of visibleEnts) {
      const subs = semanticLedger.value[ent.label_id]?.subVolumes;
      if (!subs) continue;
      for (const subVolume of Object.values(subs)) {
        subTargets.push({ entity: ent, subVolume });
      }
    }
  }
  const subObbs = subTargets.map(t => t.subVolume.obb);
  const selectedEnt = semanticSelectedId.value !== undefined
    ? visibleEnts.find(e => e.label_id === semanticSelectedId.value)
    : undefined;
  const activeSub = selectedEnt && semanticActiveSubName.value
    ? semanticLedger.value[selectedEnt.label_id]?.subVolumes?.[semanticActiveSubName.value]
    : undefined;
  let highlightObbs: SemanticObb[] | undefined;
  let highlightKey: string | undefined;
  if (activeSub && selectedEnt) {
    highlightObbs = [activeSub.obb];
    highlightKey = `${selectedEnt.label_id}:sub:${activeSub.name}:${semanticObbSignature(activeSub.obb)}`;
  } else if (selectedEnt) {
    const combinedObbs = semanticEntityCombinedObbs(selectedEnt);
    highlightObbs = combinedObbs;
    highlightKey = `${selectedEnt.label_id}:all:${combinedObbs.map(semanticObbSignature).join('|')}`;
  }
  viewer.setSemanticOverlay(
    visibleEnts,
    semanticSelectedId.value,
    semanticHoveredId.value,
    semanticHighlightMode.value,
    subObbs,
    highlightObbs,
    highlightKey,
    subTargets,
    activeSub?.name,
  );
}

function selectSemanticEntity(entity: SemanticEntity, focus = true) {
  cancelSemanticSubDraw();
  semanticActiveSubName.value = undefined;
  semanticSubEditing.value = false;
  semanticSelectedId.value = entity.label_id;
  semanticActiveBay.value = entity.bay_name;
  syncSemanticOverlay();
  updateTool();
  if (focus) {
    const bounds = obbsBounds(semanticEntityCombinedObbs(entity));
    if (bounds) viewer?.focusBounds(bounds.min, bounds.max);
  }
}

function focusSemanticLayer() {
  const ds = semanticLayer.value;
  if (!ds) return;
  const allObbs = ds.entities.flatMap(semanticEntityCombinedObbs);
  const bounds = obbsBounds(allObbs);
  if (bounds) viewer?.focusBounds(bounds.min, bounds.max);
}

function unloadSemanticLayer() {
  cancelSemanticSubDraw();
  semanticLayer.value = undefined;
  semanticSelectedId.value = undefined;
  semanticHoveredId.value = undefined;
  semanticActiveBay.value = undefined;
  semanticActiveSubName.value = undefined;
  semanticSubEditing.value = false;
  viewer?.setSemanticOverlay([], undefined, undefined, 'none');
  updateTool();
}

function updateSemanticLedger(labelId: number, entry: SemanticLedgerEntry) {
  semanticLedger.value = { ...semanticLedger.value, [labelId]: entry };
  if (semanticLayer.value) saveSemanticLedger(semanticLayer.value.id, semanticLedger.value);
}

function triggerDownloadData(filename: string, data: string | Uint8Array, mime: string) {
  const blobPart: BlobPart = typeof data === 'string' ? data : new Uint8Array(data);
  const blob = new Blob([blobPart], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

const semanticExportMenu = ref<HTMLDetailsElement>();
const semanticExportScope = ref<ExportScope>('all');
const semanticGenOpen = ref(false);
const semanticTask = reactive<{
  active: boolean;
  taskId: string;
  status: string;
  progress: number;
  stage: string;
  gimLayerId?: number;
  gimDigest: string;
  gimName: string;
  matrixKey: string;
}>({
  active: false,
  taskId: '',
  status: '',
  progress: 0,
  stage: '',
  gimDigest: '',
  gimName: '',
  matrixKey: '',
});

const activeGimLayer = computed(() => {
  if (selected.value?.gim) return selected.value;
  return layers.find(l => l.gim && !l.loading);
});

const activeGimMatrix = computed(() => {
  const gl = activeGimLayer.value;
  return gl ? viewer?.getLayerWorldMatrixRowMajor(gl.id) : undefined;
});

function matrixFingerprint(m?: number[][]): string {
  if (!m) return '';
  return m.flat().map(v => v.toFixed(4)).join(',');
}

function handleSemanticExport(format: ExportFormat) {
  if (!semanticLayer.value) return;
  if (semanticExportMenu.value) semanticExportMenu.value.open = false;
  const scope = semanticExportScope.value;
  const payload = buildScopedExportPayload(
    semanticLayer.value,
    semanticLedger.value,
    scope,
    format,
    semanticActiveBay.value,
    semanticSelectedId.value,
  );
  if (payload.count === 0) {
    showNotice('当前导出范围内没有设备数据，请切换范围或先选中设备');
    return;
  }
  triggerDownloadData(payload.filename, payload.data, payload.mime);
  showNotice(`已导出 ${payload.filename}（共 ${payload.count} 个实体）`);
}

function triggerImportReviewXlsx() {
  if (!semanticLayer.value) return;
  if (semanticExportMenu.value) semanticExportMenu.value.open = false;
  const input = document.createElement('input');
  input.type = 'file';
  input.accept = '.xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet';
  input.onchange = async () => {
    const file = input.files?.[0];
    if (!file || !semanticLayer.value) return;
    try {
      const bytes = new Uint8Array(await file.arrayBuffer());
      const res = parseReviewXlsxImport(bytes, semanticLayer.value, semanticLedger.value);
      if (res.errors.length) {
        message.value = `Excel 回填校验失败（${res.errors.length} 处）：${res.errors[0]}`;
        return;
      }
      semanticLedger.value = res.nextLedger;
      saveSemanticLedger(semanticLayer.value.id, semanticLedger.value);
      for (const [lblIdStr, pts] of Object.entries(res.addedVirtualPoints)) {
        const ent = semanticLayer.value.entities.find(e => e.label_id === Number(lblIdStr));
        if (ent) {
          ent.virtual_inspection_points = [...(ent.virtual_inspection_points ?? []), ...pts];
        }
      }
      syncSemanticOverlay();
      showNotice(`Excel 回填成功：更新 ${res.updatedCount} 条台账，新增 ${res.addedPointCount} 个巡视点`);
    } catch (err) {
      message.value = err instanceof Error ? err.message : String(err);
    }
  };
  input.click();
}

let semanticPollToken = 0;

function onSemanticTaskSubmitted(info: {
  taskId: string;
  gimDigest: string;
  gimName: string;
  matrix: number[][];
  bayFilter: string;
}) {
  const token = ++semanticPollToken;
  semanticTask.active = true;
  semanticTask.taskId = info.taskId;
  semanticTask.status = 'running';
  semanticTask.progress = 2;
  semanticTask.stage = '已提交后端异步任务，准备执行...';
  semanticTask.gimLayerId = activeGimLayer.value?.id;
  semanticTask.gimDigest = info.gimDigest;
  semanticTask.gimName = info.gimName || '语义单体图层';
  semanticTask.matrixKey = matrixFingerprint(info.matrix);
  void pollSemanticTask(info.taskId, token);
}

async function pollSemanticTask(taskId: string, token: number) {
  let failCount = 0;
  while (token === semanticPollToken && !lifetime.signal.aborted) {
    try {
      const res = await apiFetch(`/api/v2/gim/semantic-tasks/${taskId}`, { method: 'GET', signal: lifetime.signal });
      if (!res.ok) {
        if (res.status === 404) {
          semanticTask.active = false;
          message.value = '语义化任务已过期或服务已重启，请重新提交';
          return;
        }
        throw new Error(`查询进度失败 (${res.status})`);
      }
      failCount = 0;
      const data = await res.json();
      if (token !== semanticPollToken) return;
      semanticTask.status = String(data.status || '');
      semanticTask.progress = Number(data.progress ?? 0);
      semanticTask.stage = String(data.stage || '');

      if (data.status === 'completed') {
        // Verify registration snapshot has not drifted while task was running
        if (semanticTask.gimLayerId !== undefined) {
          const currentMat = viewer?.getLayerWorldMatrixRowMajor(semanticTask.gimLayerId);
          if (!currentMat || matrixFingerprint(currentMat) !== semanticTask.matrixKey) {
            semanticTask.active = false;
            showNotice('计算已完成，但计算期间 GIM 配准已变动或图层已卸载，已阻止旧结果自动覆盖');
            return;
          }
        }
        semanticTask.stage = '正在加载语义图层到场景...';
        const resData = await apiFetch(`/api/v2/gim/semantic-tasks/${taskId}/result`, { method: 'GET', signal: lifetime.signal });
        if (!resData.ok) throw new Error('拉取语义化成果 JSON 失败');
        const rawJson = await resData.json();
        const parsed = parseSemanticDataset(rawJson, `${semanticTask.gimName}_semantic.json`);
        semanticLayer.value = parsed;
        semanticVisible.value = true;
        semanticExpanded.value = true;
        semanticSelectedId.value = undefined;
        semanticHoveredId.value = undefined;
        semanticActiveBay.value = parsed.entities[0]?.bay_name;
        semanticLedger.value = loadSemanticLedger(parsed.id);
        syncSemanticOverlay();
        semanticTask.active = false;
        showNotice(`语义化完成：已自动加载 ${parsed.entities.length} 个设备语义实体`);
        return;
      }
      if (data.status === 'cancelled') {
        semanticTask.active = false;
        showNotice('高斯单体语义化任务已取消');
        return;
      }
      if (data.status === 'failed') {
        semanticTask.active = false;
        message.value = `语义化任务失败：${data.error || '未知错误'}`;
        return;
      }
    } catch (err) {
      if (lifetime.signal.aborted || token !== semanticPollToken) return;
      failCount++;
      if (failCount >= 5) {
        semanticTask.active = false;
        message.value = `语义化进度轮询中断：${err instanceof Error ? err.message : String(err)}`;
        return;
      }
    }
    await new Promise(resolve => setTimeout(resolve, Math.min(3000, 900 + failCount * 500)));
  }
}

async function cancelRunningSemanticTask() {
  if (!semanticTask.active || !semanticTask.taskId) return;
  semanticTask.stage = '正在停止后台任务...';
  try {
    await apiFetch(`/api/v2/gim/semantic-tasks/${semanticTask.taskId}`, { method: 'DELETE' });
  } catch {
    // Polling loop will reconcile final state
  }
}

async function loadSemanticJsonFile(file: File) {
  try {
    const parsed = parseSemanticDataset(JSON.parse(await file.text()), file.name);
    semanticLayer.value = parsed;
    semanticVisible.value = true;
    semanticExpanded.value = true;
    semanticSelectedId.value = undefined;
    semanticHoveredId.value = undefined;
    semanticActiveBay.value = parsed.entities[0]?.bay_name;
    semanticLedger.value = loadSemanticLedger(parsed.id);
    syncSemanticOverlay();
    showNotice(`已加载语义单体图层「${parsed.name}」（${parsed.entities.length} 个设备实体）`);
  } catch (error) {
    message.value = error instanceof Error ? error.message : String(error);
  }
}

function chooseSemanticJson() {
  if (menu.value) menu.value.open = false;
  const input = document.createElement('input');
  input.type = 'file';
  input.accept = '.json,application/json';
  input.onchange = async () => {
    const file = input.files?.[0];
    if (file) await loadSemanticJsonFile(file);
  };
  input.click();
}

watch([semanticVisible, semanticHighlightMode, semanticBoxScope, semanticActiveBay, semanticHoveredId], () => {
  syncSemanticOverlay();
});
const canvas = ref<HTMLCanvasElement>(),
  viewport = ref<HTMLElement>();
const filePicker = ref<HTMLInputElement>(),
  directoryPicker = ref<HTMLInputElement>();
const vectorPicker=ref<HTMLInputElement>(),elevationPicker=ref<HTMLInputElement>();
interface VectorItem {
  id: number;
  name: string;
  format: string;
  crs: string;
  visible: boolean;
  overlay: boolean;
  projectToGaussian: boolean;
  projectionMode: GaussianProjectionMode;
  coordLabelMode: CoordLabelMode;
  coordFormat: CoordDisplayFormat;
  sideLabel: boolean;
  sideLabelOffset: number;
  labelLeaderMode: LabelLeaderMode;
  poleHeight: number;
  showLineLabels: boolean;
  showTowerFrames: boolean;
  showFrameCorners: boolean;
  showOuterAuxPoints: boolean;
  heightOffset: number;
  clampFrameToSlope: boolean;
  elevationFileName?: string;
  elevationSummary?: string;
  towerOverrides: Record<string, TowerOverride>;
  isTowerList: boolean;
  towers: TowerGroupInfo[];
  towersExpanded: boolean;
  expandedTowerId?: string;
  towerSearch: string;
  projecting: boolean;
  heights: string;
  features: { name: string; attributes: Record<string, unknown> }[];
  origin: GeoOrigin;
  rawData: VectorData;
  data: VectorData;
}
const vectors = reactive<VectorItem[]>([]);
const currentVector = computed(() => vectors.find((v) => v.id === selectedId.value));
const vectorSections = reactive({ display: false, elevation: true, label: false });
function setVectorLeaderMode(v: VectorItem, mode: LabelLeaderMode) {
  if (v.labelLeaderMode === mode) return;
  v.labelLeaderMode = mode;
  v.sideLabel = mode === 'side';
  void updateVectorOptions(v);
}
function toggleVectorOverlay(v: VectorItem) {
  v.overlay = !v.overlay;
  viewer?.setVectorOverlay(v.id, v.overlay);
}
function toggleVectorDisplayFlag(
  v: VectorItem,
  key: 'showLineLabels' | 'showTowerFrames' | 'showFrameCorners' | 'showOuterAuxPoints',
) {
  v[key] = !v[key];
  void updateVectorOptions(v);
}
const vectorHeightHint = computed(() => {
  if (!currentVector.value) return undefined;
  const terrainActive =
    mapLoaded.value &&
    parentVisible.value &&
    mapOptions.dem &&
    !mapStatus.value.includes('已按平面显示');
  return describeVectorHeightFallback(
    currentVector.value.data,
    currentVector.value.projectionMode,
    terrainActive,
  );
});
async function updateVectorOptions(v: VectorItem, resampleSurface = false) {
  if (!viewer) return;
  v.projectToGaussian = v.projectionMode !== 'off';
  v.projecting = true;
  try {
    await viewer.setVectorOptions(
      v.id,
      {
        projectToGaussian: v.projectToGaussian,
        projectionMode: v.projectionMode,
        coordLabelMode: v.coordLabelMode,
        coordFormat: v.coordFormat,
        sideLabel: v.labelLeaderMode === 'side',
        sideLabelOffset: v.sideLabelOffset,
        labelLeaderMode: v.labelLeaderMode,
        poleHeight: v.poleHeight,
        showLineLabels: v.showLineLabels,
        showTowerFrames: v.showTowerFrames,
        showFrameCorners: v.showFrameCorners,
        showOuterAuxPoints: v.showOuterAuxPoints,
        heightOffset: Number.isFinite(v.heightOffset) ? v.heightOffset : 0,
        clampFrameToSlope: v.clampFrameToSlope,
        towerOverrides: { ...v.towerOverrides },
      },
      resampleSurface,
    );
    syncVectorTowers(v);
  } finally {
    v.projecting = false;
  }
}
function syncVectorTowers(v: VectorItem) {
  if (!viewer) return;
  const info = viewer.getVectorTowers(v.id);
  v.isTowerList = info.isTowerList;
  v.towers = info.items;
}
const filteredVectorTowers = computed(() => {
  const v = currentVector.value;
  if (!v) return [];
  const q = v.towerSearch.trim().toUpperCase();
  if (!q) return v.towers;
  return v.towers.filter((t) => t.name.toUpperCase().includes(q));
});
function getTowerOverride(v: VectorItem, towerId: string): TowerOverride {
  return v.towerOverrides[towerId] ?? {};
}
function isTowerVisible(v: VectorItem, towerId: string): boolean {
  return v.towerOverrides[towerId]?.visible !== false;
}
function getTowerLabelStyle(v: VectorItem, towerId: string): TowerLabelStyle {
  return v.towerOverrides[towerId]?.labelStyle ?? 'inherit';
}
function getTowerLabelOffset(v: VectorItem, towerId: string): number {
  return v.towerOverrides[towerId]?.labelOffset ?? v.sideLabelOffset;
}
function getTowerShowFrameVertices(v: VectorItem, towerId: string): boolean {
  const explicit = v.towerOverrides[towerId]?.showFrameVertices;
  if (explicit !== undefined) return explicit;
  return v.coordLabelMode === 'all';
}
function updateTowerOverride(v: VectorItem, towerId: string, patch: Partial<TowerOverride>) {
  const prev = v.towerOverrides[towerId] ?? {};
  v.towerOverrides[towerId] = { ...prev, ...patch };
  void updateVectorOptions(v, false);
}
function resetTowerOverride(v: VectorItem, towerId: string) {
  delete v.towerOverrides[towerId];
  void updateVectorOptions(v, false);
}
function focusTower(v: VectorItem, towerId: string) {
  if (!viewer) return;
  if (viewer.focusVectorTower(v.id, towerId)) {
    const match = v.towers.find((t) => t.id === towerId);
    if (match) showNotice(`已定位到 ${match.name}`);
  }
}
function locateMatchedTower(v: VectorItem) {
  const q = v.towerSearch.trim().toUpperCase();
  const list = filteredVectorTowers.value;
  if (!list.length) {
    showNotice(q ? `未找到匹配「${v.towerSearch.trim()}」的${v.isTowerList ? '塔位' : '要素'}` : '暂无可定位项');
    return;
  }
  const exact = q ? list.find((t) => t.name.toUpperCase() === q || t.name.toUpperCase().endsWith(q)) : undefined;
  const target = exact ?? list[0];
  v.towersExpanded = true;
  v.expandedTowerId = target.id;
  focusTower(v, target.id);
}
function chooseElevationFile() {
  elevationPicker.value?.click();
}
function selectElevationFile(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = '';
  if (file && currentVector.value) void applyElevationFileToVector(currentVector.value, file);
}
async function applyElevationFileToVector(v: VectorItem, file: File) {
  if (!viewer) return;
  v.projecting = true;
  try {
    const { parseCassDat, applyElevationControlPoints } = await import('./vector-elevation');
    const controls = parseCassDat(await file.text());
    const origin = base ?? v.origin;
    const bound = applyElevationControlPoints(v.rawData, controls, origin);
    v.data = markRaw(bound.data);
    v.heights = [...new Set(bound.data.features.flatMap((f) => f.shapes.map((s) => s.mode)))].join('、');
    v.elevationFileName = file.name;
    v.elevationSummary = `匹配 ${bound.matchedPoints} 个点位 / ${bound.controlPointCount} 个控制点`;
    v.projectionMode = 'off';
    v.projectToGaussian = false;
    await viewer.replaceVectorData(v.id, bound.data, origin, {
      projectToGaussian: false,
      projectionMode: 'off',
      coordLabelMode: v.coordLabelMode,
      coordFormat: v.coordFormat,
      sideLabel: v.labelLeaderMode === 'side',
      sideLabelOffset: v.sideLabelOffset,
      labelLeaderMode: v.labelLeaderMode,
      poleHeight: v.poleHeight,
      showLineLabels: v.showLineLabels,
      showTowerFrames: v.showTowerFrames,
      showFrameCorners: v.showFrameCorners,
      showOuterAuxPoints: v.showOuterAuxPoints,
      heightOffset: Number.isFinite(v.heightOffset) ? v.heightOffset : 0,
      clampFrameToSlope: v.clampFrameToSlope,
      towerOverrides: { ...v.towerOverrides },
    });
    viewer.setVectorOverlay(v.id, v.overlay);
    syncVectorTowers(v);
    showNotice(`已用 ${file.name} 配准高程（匹配 ${bound.matchedPoints} 点）`);
  } catch (error) {
    showNotice(error instanceof Error ? error.message : String(error));
  } finally {
    v.projecting = false;
  }
}
async function clearElevationFile(v: VectorItem) {
  if (!viewer) return;
  v.projecting = true;
  try {
    const origin = base ?? v.origin;
    v.data = markRaw(v.rawData);
    v.heights = [...new Set(v.rawData.features.flatMap((f) => f.shapes.map((s) => s.mode)))].join('、');
    v.elevationFileName = undefined;
    v.elevationSummary = undefined;
    await viewer.replaceVectorData(v.id, v.rawData, origin, {
      projectToGaussian: v.projectToGaussian,
      projectionMode: v.projectionMode,
      coordLabelMode: v.coordLabelMode,
      coordFormat: v.coordFormat,
      sideLabel: v.labelLeaderMode === 'side',
      sideLabelOffset: v.sideLabelOffset,
      labelLeaderMode: v.labelLeaderMode,
      poleHeight: v.poleHeight,
      showLineLabels: v.showLineLabels,
      showTowerFrames: v.showTowerFrames,
      showFrameCorners: v.showFrameCorners,
      showOuterAuxPoints: v.showOuterAuxPoints,
      heightOffset: Number.isFinite(v.heightOffset) ? v.heightOffset : 0,
      clampFrameToSlope: v.clampFrameToSlope,
      towerOverrides: { ...v.towerOverrides },
    });
    viewer.setVectorOverlay(v.id, v.overlay);
    syncVectorTowers(v);
    showNotice('已清除高程配准，恢复原始矢量高程');
  } catch (error) {
    showNotice(error instanceof Error ? error.message : String(error));
  } finally {
    v.projecting = false;
  }
}
async function refreshVectorProjections() {
  if (!viewer || !vectors.some((v) => v.projectToGaussian)) return;
  await viewer.refreshVectorProjections();
}
function selectVector(id:number,focus=false){
  selectedId.value=id; panel.value='vector';
  if(focus)viewer?.focusLayer(id);
}
function removeVector(id:number){
  viewer?.removeLayer(id);
  vectors.splice(vectors.findIndex(v=>v.id===id),1);
  if(selectedId.value===id){selectedId.value=0;panel.value=undefined;}
}
function chooseVector(){
  if(menu.value)menu.value.open=false;
  vectorPicker.value?.click();
}
function selectVectors(event:Event){
  const input=event.target as HTMLInputElement, files=Array.from(input.files??[]);input.value='';
  void importVectors(files);
}
async function importVectors(files:File[],paths?:string[]){
  if(!files.length || !viewer)return;
  const previous=pending;
  let done!:()=>void;
  pending=new Promise(resolve=>{done=resolve;});
  try {
    await previous;
    const datFiles: File[] = [];
    const vectorFiles: File[] = [];
    const vectorPaths: string[] = [];
    files.forEach((file, idx) => {
      if (/\.dat$/i.test(file.name)) datFiles.push(file);
      else {
        vectorFiles.push(file);
        if (paths?.[idx]) vectorPaths.push(paths[idx]);
      }
    });
    if (datFiles.length && !vectorFiles.length) {
      if (currentVector.value) {
        await applyElevationFileToVector(currentVector.value, datFiles[0]);
      } else {
        showNotice('请与 KML／KMZ 一并选择 .DAT 高程文件，或在矢量属性中点选配准');
      }
      return;
    }
    message.value='正在读取矢量数据';
    const {readVectors}=await import('./vector-data');
    const datasets=await readVectors(vectorFiles,name=>window.prompt(name+' 缺少投影定义，请输入源 EPSG 编号或投影 WKT'),vectorPaths.length?vectorPaths:undefined);
    let pairedControls: Awaited<ReturnType<typeof import('./vector-elevation')['parseCassDat']>> = [];
    let pairedDatName: string | undefined;
    if (datFiles.length) {
      const { parseCassDat } = await import('./vector-elevation');
      for (const df of datFiles) pairedControls.push(...parseCassDat(await df.text()));
      pairedDatName = datFiles.map((f) => f.name).join('、');
    }
    for(const rawData of datasets){
      lifetime.signal.throwIfAborted();
      const shape=rawData.features[0].shapes[0],point=shape.rings[0][0];
      const origin:GeoOrigin=base??{epsg:4326,offset:mapLoaded.value?[lng.value,lat.value,altitude.value]:[point[0],point[1],shape.mode==='绝对高度'?point[2]:0]};
      const id=nextLayerId++;
      const firstVisibleLayer=!vectors.some(v=>v.visible) && !layers.some(l=>l.visible && viewer?.loaded(l.id));
      let displayData = rawData;
      let elevationFileName: string | undefined;
      let elevationSummary: string | undefined;
      const initialOptions = { ...VIEWER_VECTOR_DISPLAY_OPTIONS };
      if (pairedControls.length) {
        const { applyElevationControlPoints } = await import('./vector-elevation');
        const bound = applyElevationControlPoints(rawData, pairedControls, origin);
        displayData = bound.data;
        elevationFileName = pairedDatName;
        elevationSummary = `匹配 ${bound.matchedPoints} 个点位 / ${bound.controlPointCount} 个控制点`;
        initialOptions.projectionMode = 'off';
        initialOptions.projectToGaussian = false;
      }
      await viewer.addVector(id, displayData, origin, initialOptions);
      viewer.setVectorOverlay(id, true);
      if(!base)rememberBase(origin);
      const towerInfo = viewer.getVectorTowers(id);
      vectors.push({
        id,
        name: displayData.name,
        format: displayData.format,
        crs: displayData.crs,
        visible: true,
        overlay: true,
        projectToGaussian: initialOptions.projectToGaussian,
        projectionMode: initialOptions.projectionMode,
        coordLabelMode: initialOptions.coordLabelMode,
        coordFormat: initialOptions.coordFormat,
        sideLabel: initialOptions.sideLabel,
        sideLabelOffset: initialOptions.sideLabelOffset,
        labelLeaderMode: initialOptions.labelLeaderMode ?? 'pole',
        poleHeight: initialOptions.poleHeight ?? 1.5,
        showLineLabels: initialOptions.showLineLabels,
        showTowerFrames: initialOptions.showTowerFrames ?? false,
        showFrameCorners: initialOptions.showFrameCorners ?? false,
        showOuterAuxPoints: initialOptions.showOuterAuxPoints ?? false,
        heightOffset: initialOptions.heightOffset,
        clampFrameToSlope: false,
        elevationFileName,
        elevationSummary,
        towerOverrides: {},
        isTowerList: towerInfo.isTowerList,
        towers: towerInfo.items,
        towersExpanded: true,
        towerSearch: '',
        projecting: false,
        heights: [...new Set(displayData.features.flatMap((f) => f.shapes.map((s) => s.mode)))].join('、'),
        features: displayData.features.map((f) => ({ name: f.name, attributes: f.attributes })),
        origin,
        rawData: markRaw(rawData),
        data: markRaw(displayData),
      });
      if (elevationFileName) showNotice(`已用 ${elevationFileName} 自动配准高程`);
      selectVector(id,firstVisibleLayer);
    }
    message.value='';
  }catch(error){message.value=String(error);}
  finally{done();}
}
const menu = ref<HTMLDetailsElement>();
const sceneMenu = ref<HTMLDetailsElement>();
const sceneConfigPicker = ref<HTMLInputElement>();
const annotationsRef = ref<InstanceType<typeof CoordinateAnnotations>>();
const measurementsRef = ref<InstanceType<typeof SceneMeasurements>>();
const measureMenu = ref<HTMLDetailsElement>();
const qualityRulerWrap = ref<HTMLElement>();
type ManagerTab = 'annotations' | 'measurements';
const managerTab = ref<ManagerTab | null>(null);
const annotationCount = ref(0);
const measureMode = ref<MeasurementToolMode | null>(null);
const measureCount = ref(0);
const measureHint = ref('');
const measureButtonLabel = computed(() => {
  if (measureMode.value === 'distance') return '距离测量';
  if (measureMode.value === 'area') return '面积测量';
  if (measureMode.value === 'elevation') return '标高查询';
  return '测量工具';
});
function closeTopMenus(except?: HTMLElement | null) {
  for (const el of [menu.value, sceneMenu.value, semanticExportMenu.value, measureMenu.value]) {
    if (el && el !== except && el.open) el.open = false;
  }
  if (qualityRulerOpen.value && qualityRulerWrap.value !== except) {
    qualityRulerOpen.value = false;
  }
}
function onMenuEsc(el: HTMLDetailsElement | undefined, event: KeyboardEvent) {
  if (el?.open) {
    event.preventDefault();
    event.stopPropagation();
    el.open = false;
  }
}
function handleOutsideMenuPointerDown(event: PointerEvent) {
  const target = event.target as Node | null;
  for (const el of [menu.value, sceneMenu.value, semanticExportMenu.value, measureMenu.value]) {
    if (el?.open && (!target || !el.contains(target))) el.open = false;
  }
  if (qualityRulerOpen.value && qualityRulerWrap.value && (!target || !qualityRulerWrap.value.contains(target))) {
    qualityRulerOpen.value = false;
  }
}
function stopMeasureTool() {
  measurementsRef.value?.exitInteraction();
  if (!measureMode.value) return;
  measureMode.value = null;
  updateTool();
}
function openManagerTab(tab: ManagerTab) {
  settingsOpen.value = false;
  if (tab === 'annotations') {
    stopMeasureTool();
  } else if (panel.value === 'annotation') {
    panel.value = undefined;
  }
  managerTab.value = tab;
}
function toggleManagerTab(tab: ManagerTab) {
  if (managerTab.value === tab) {
    closeManagerPanel();
    return;
  }
  openManagerTab(tab);
}
function closeManagerPanel() {
  stopMeasureTool();
  managerTab.value = null;
  if (panel.value === 'annotation') panel.value = undefined;
}
function selectMeasureMode(mode: MeasurementToolMode) {
  if (measureMenu.value) measureMenu.value.open = false;
  if (measureMode.value === mode) {
    stopMeasureTool();
    return;
  }
  stopAlignTool();
  stopClipBoxPick();
  if (semanticDraw.active) cancelSemanticSubDraw();
  if (semanticSubEditing.value) semanticSubEditing.value = false;
  transformOpen.value = false;
  measureMode.value = mode;
  settingsOpen.value = false;
  managerTab.value = 'measurements';
  updateTool();
  canvas.value?.focus();
}
function clearMeasurements() {
  if (measureMenu.value) measureMenu.value.open = false;
  measurementsRef.value?.clearAll();
}
const RECENT_SCENES_PREVIEW_LIMIT = 10;
const recentScenes = shallowRef<SavedSceneRecord[]>([]);
const visibleRecentScenes = computed(() => recentScenes.value.slice(0, RECENT_SCENES_PREVIEW_LIMIT));
const extraRecentScenesCount = computed(() => Math.max(0, recentScenes.value.length - RECENT_SCENES_PREVIEW_LIMIT));
const historyScenesOpen = ref(false);
function openHistoryScenesDialog() {
  if (sceneMenu.value) sceneMenu.value.open = false;
  historyScenesOpen.value = true;
}
const saveDialog = reactive({ open: false, name: '', busy: false });
function clonePlain<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}
type PendingLayerLink = {
  layerIndex: number;
  record: SavedLayerRecord;
  files?: File[];
  paths?: string[];
  handle?: PickedHandle;
  ready: boolean;
};
type PendingMediaLink = {
  mediaId: string;
  kind: AnnotationMediaKind;
  name: string;
  annotationTitle: string;
  handle?: PickedFileHandle;
  file?: File;
  ready: boolean;
};
function isLoadableLayerItem(item: PendingLayerLink): boolean {
  if (item.files?.length) return true;
  return item.record.kind === 'directory' && item.handle?.kind === 'directory';
}
const relinkDialog = reactive<{
  open: boolean;
  scene?: SavedSceneRecord;
  items: PendingLayerLink[];
  mediaItems: PendingMediaLink[];
  busy: boolean;
}>({ open: false, items: [], mediaItems: [], busy: false });
const activeSceneId = ref<string | undefined>();
type LayerSource = { kind: 'gim' | 'file' | 'directory'; fileName: string; handle?: PickedHandle };
const layers = reactive<
  {
    id: number;
    name: string;
    format?: string;
    source?: LayerSource;
    gim?: GimState;
    splatCount?: number;
    sections: ViewerSection[];
    activeSection?: number;
    pointPixels: number;
    displayedPoints?: number;
    las?: File;
    pointHint?: string;
    operation?: 'convert' | 'full';
    visible: boolean;
    environment?: { file: {url:string;filename:string}; visible:boolean; expanded:boolean; busy:boolean };
    status: string;
    loading: boolean;
    geo: string;
    origin?: GeoOrigin;
    projected?: boolean;
    heightDatum: string;
    originDraft?: { epsg: string; offset: [string, string, string]; azimuth?: string; heightDatum: string; message: string };
    baseline?: TransformParameters;
    transform: TransformParameters;
  }[]
>([]);
const selectedId = ref(0);
const layersOpen = ref(true);
const settingsOpen = ref(false);
const sourceRootsOpen = ref(false);
type Panel = 'properties' | 'clip' | 'map' | 'vector' | 'annotation';
const panel = ref<Panel>();
function togglePanel(next: Panel) {
  const targetPanel = panel.value === next ? undefined : next;
  if (targetPanel === 'clip') stopMeasureTool();
  panel.value = targetPanel;
}
function toggleSettings() {
  settingsOpen.value = !settingsOpen.value;
  if (settingsOpen.value && managerTab.value) {
    closeManagerPanel();
  }
}
function selectLayer(id: number) {
  selectedId.value = id;
  panel.value = 'properties';
  const layer = layers.find((l) => l.id === id);
  if (layer?.gim) {
    layer.gim.chosen = undefined;
    viewer?.highlightGim(id, undefined);
  }
}
const selected = computed(() => layers.find((l) => l.id === selectedId.value));
const inspectingGimPart = computed(() => Boolean(selected.value?.gim?.chosen && selected.value.gim.chosen !== selected.value.gim.data.root));
const transformOpen = ref(false);
const clipPick = reactive<{ active: boolean; ruleId?: number; first?: [number, number, number] }>({ active: false });
function stopClipBoxPick() {
  if (!clipPick.active) return;
  clipPick.active = false;
  clipPick.ruleId = undefined;
  clipPick.first = undefined;
  updateTool();
}
function toggleClipBoxPick(rule: ViewerSection) {
  if (clipPick.active && clipPick.ruleId === rule.id) {
    stopClipBoxPick();
    showNotice('已取消两点定盒');
    return;
  }
  stopAlignTool();
  stopMeasureTool();
  clipPick.active = true;
  clipPick.ruleId = rule.id;
  clipPick.first = undefined;
  updateTool();
  showNotice('请点击场景中剖切盒的第 1 个对角点');
}
watch([panel, selectedId], () => { transformOpen.value = false; layerClipOpen.value=false; stopAlignTool(); stopClipBoxPick(); });
const sceneTarget = reactive({id:0, name:'整个场景', visible:true, loading:false, sections:[] as ViewerSection[], activeSection:undefined as number|undefined});
const layerClipOpen = ref(false);
const target = computed(() => panel.value==='clip' ? sceneTarget : selected.value);
const editingClip = computed(() => panel.value==='clip' || (panel.value==='properties' && layerClipOpen.value));
const active = computed(() => target.value?.sections.find(rule=>rule.id===target.value?.activeSection));
function updateTool(resetBoxHandles = false) {
  if (measureMode.value) {
    viewer?.axisTools(undefined);
    viewer?.edit(0, false, () => {});
    viewer?.setAnnotationHandle(undefined);
    return;
  }
  const rule = active.value;
  viewer?.axisTools(editingClip.value && target.value?.visible && !clipPick.active ? target.value.id : undefined);
  if (editingClip.value && target.value?.visible && rule?.axis==='box' && rule.boundary && !clipPick.active) {
    viewer?.editBoxNode(rule.box);
    viewer?.boxTool(value=>{rule.box=value;}, resetBoxHandles);
    return;
  }
  const activeSub = editingSemanticSubVolume.value;
  if (activeSub && !semanticDraw.active && !editingClip.value && !align.active && !clipPick.active && semanticVisible.value) {
    viewer?.editBoxNode(obbToTransform(activeSub.obb));
    viewer?.boxTool(onSemanticSubBoxChanged, resetBoxHandles);
    return;
  }
  const layer = selected.value;
  viewer?.edit(layer?.id ?? 0, panel.value === 'properties' && layer?.visible && !editingClip.value && !align.active && !clipPick.active ? transformOpen.value : false, (value) => {
    if (layer) layer.transform = value;
  });
}
let base: GeoOrigin | undefined;

const hasBase = ref(false), mapLoaded = ref(false), mapBusy = ref(false);
const mapStatus = ref(''), attribution = ref('');
const lng = ref(116.3974), lat = ref(39.9093), altitude = ref(0);
const profileKey = 'gaussian-viewer.map-profile.v1';
function readProfile() {
  try { return JSON.parse(localStorage.getItem(profileKey) || 'null'); } catch { return null; }
}
const profile = readProfile();
interface SourceProfile extends MapOptions {
  endpoint: string; protocol: 'WMS' | 'WMTS'; terrain: 'default' | 'tianditu' | 'local' | 'WMS' | 'WMTS';
}
function defaults(provider: Provider): SourceProfile {
  return { provider, key:'', keyParameter:'key', elevationParameter:'key', imagery:false, labels:false, dem:false, heightOffset:0, endpoint:'',
    protocol:provider==='wms'?'WMS':'WMTS', demUrl:'', encoding:'terrarium',terrain:'default' };
}
const profiles: Partial<Record<Provider,SourceProfile>> = Object.fromEntries(
  Object.entries(profile?.sources || {}).filter(([id])=>Object.hasOwn(providers,id)),
);
if (profile && !profile.sources) {
  profiles.tianditu = { ...defaults('tianditu'), key:String(profile.key || ''), imagery:profile.imagery!==false && !(profile.provider==='osm' && !profile.key),
    labels:!!profile.labels && !!profile.key, dem:!!profile.dem, heightOffset:Number(profile.heightOffset)||0 };
}
const initial = profiles[profile?.active as Provider] || profiles.tianditu || defaults('tianditu');
const mapOptions = reactive<SourceProfile>({...initial});
const draft = ref<SourceProfile>({...initial});
function syncMeterValue(event: Event) {
  const input = event.currentTarget as HTMLInputElement;
  queueMicrotask(() => { input.nextElementSibling?.setAttribute('data-value', input.value); });
}
const catalog = ref<RasterLayer[]>([]);
const elevations = ref<RasterLayer[]>(initial.elevationLayer?[initial.elevationLayer]:[]);
const reading = ref(false), switching = ref(false);
let discovery: AbortController | undefined;
let selectionRevision = 0;
function resetCatalog(terrain=false) {
  discovery?.abort(); reading.value=false;
  if (terrain) { elevations.value=[]; draft.value.elevationLayer=undefined; return; }
  catalog.value=[]; draft.value.imageLayer=undefined; draft.value.labelLayer=undefined;
}
async function discover(terrain=false) {
  resetCatalog(terrain);
  const request = discovery = new AbortController();
  reading.value=true; mapStatus.value='';
  try {
    const endpoint=terrain ? draft.value.elevationEndpoint || '' : draft.value.endpoint;
    const available = await readMapService(endpoint,
      terrain ? draft.value.terrain==='WMS'?'WMS':'WMTS' : draft.value.protocol,request.signal,
      {endpoint,key:terrain?draft.value.elevationKey || '':draft.value.key,parameter:terrain?draft.value.elevationParameter || 'key':draft.value.keyParameter});
    if (request.signal.aborted) return;
    if (terrain) {
      elevations.value=available.filter(l=>l.format==='image/png');
      if (!elevations.value.length) throw Error('高程服务须提供无损 PNG 高程瓦片');
      draft.value.elevationLayer=elevations.value[0]; return;
    }
    catalog.value=available; draft.value.imageLayer=available[0]; draft.value.labels=false;
  } catch (error) { if (!request.signal.aborted) mapStatus.value=String(error); }
  finally { if (!request.signal.aborted) reading.value=false; }
}
function changeSource(provider: Provider) {
  ++selectionRevision;
  if (switching.value) { ++mapRevision; viewer?.cancelMapChange(); mapBusy.value=false; }
  discovery?.abort(); reading.value=false; switching.value=false;
  draft.value={...(profiles[provider] || defaults(provider))};
  elevations.value=draft.value.elevationLayer?[draft.value.elevationLayer]:[];
  catalog.value=[draft.value.imageLayer,draft.value.labelLayer].filter((v): v is RasterLayer=>!!v);
  mapStatus.value='';
  if (profiles[provider]) void saveProfile();
}
catalog.value=[initial.imageLayer,initial.labelLayer].filter((v): v is RasterLayer=>!!v);
const configured = ref(!!profiles[initial.provider]), expanded = ref(false), parentVisible = ref(false);
const mapLayers = computed(()=> ([
  {key:'imagery', name:'影像'}, {key:'labels', name:'注记'}, {key:'dem', name:'地形'},
] as const).filter(l=>l.key!=='labels'||mapOptions.provider==='tianditu'||!!mapOptions.labelLayer));
async function saveProfile() {
  const next={...draft.value,key:draft.value.key.trim()};
  if (next.provider==='tianditu' && !next.key && (next.imagery||next.labels)) { mapStatus.value='请输入天地图浏览器端 Key'; return; }
  if (next.provider!=='tianditu' && next.imagery && !next.imageLayer) { mapStatus.value='请读取地图服务并选择影像图层'; return; }
  next.labels=next.labels && (next.provider==='tianditu'||!!next.labelLayer);
  if (next.terrain==='default') next.demUrl='';
  if (next.terrain==='default') next.encoding='terrarium';
  if (next.terrain!=='WMS' && next.terrain!=='WMTS') next.elevationLayer=undefined;
  else if (next.dem && !next.elevationLayer) { mapStatus.value='请读取高程服务并选择图层'; return; }
  if (next.terrain==='local' && !['{z}','{x}','{y}'].every(token=>next.demUrl.includes(token))) { mapStatus.value='地形地址须包含 {z}、{x}、{y}'; return; }
  const revision=++selectionRevision;
  switching.value=true;
  if (next.imagery || next.labels || next.dem) parentVisible.value = true;
  try {
    if (!await applyMap(next) || revision!==selectionRevision) return;
    Object.assign(mapOptions,{imageLayer:undefined,labelLayer:undefined,elevationLayer:undefined},next);
    configured.value=true;
    profiles[next.provider]=next;
    try { localStorage.setItem(profileKey,JSON.stringify({active:next.provider,sources:profiles})); }
    catch { mapStatus.value='地图已切换，浏览器未允许保存配置'; }
  } finally { if(revision===selectionRevision) switching.value=false; }
}
let mapRevision = 0;
let mapWasVisible = false;
function hasVisibleMapLayer(settings: SourceProfile = mapOptions) {
  return parentVisible.value && (settings.imagery || settings.labels || settings.dem);
}
function toggleMap() {
  parentVisible.value = !parentVisible.value;
  if (configured.value && (mapLoaded.value || hasVisibleMapLayer())) void applyMap();
}
function toggleMapLayer(kind: 'imagery'|'labels'|'dem') {
  mapOptions[kind]=!mapOptions[kind];
  if (draft.value.provider===mapOptions.provider) draft.value[kind]=mapOptions[kind];
  void applyMap();
}
function rememberBase(origin: GeoOrigin) {
  const point = geographicPosition(origin);
  base = origin; hasBase.value = true;
  [lng.value, lat.value] = point; altitude.value = origin.offset[2];
  if (configured.value && (mapLoaded.value || hasVisibleMapLayer())) void applyMap();
}
async function applyMap(settings: SourceProfile = mapOptions) {
  if (!viewer) return;
  mapStatus.value = '';
  if (settings.dem && settings.terrain==='tianditu' && !(settings.provider==='tianditu' ? settings.key : settings.elevationKey)?.trim()) {
    mapStatus.value='请输入天地图 DEM 服务 Key'; return;
  }
  if (settings.provider === 'tianditu' && parentVisible.value && (settings.imagery || settings.labels) && !settings.key.trim()) { mapStatus.value = '影像和注记需要天地图浏览器端 Key'; return; }
  if (![lng.value, lat.value, altitude.value, settings.heightOffset].every(Number.isFinite)) {
    mapStatus.value = '请填写场景原点的经纬度、高程和高度修正'; return;
  }
  const revision = ++mapRevision;
  mapBusy.value = true;
  try {
    await pending;
    if (revision !== mapRevision || lifetime.signal.aborted) return;
    const origin = base ?? { epsg: 4326, offset: [lng.value!, lat.value!, altitude.value!] as [number,number,number] };
    const options = { ...settings };
    if (!parentVisible.value) options.imagery = options.labels = options.dem = false;
    await viewer.loadMap(origin, options, value => { if (revision === mapRevision) mapStatus.value = value; });
    if (revision !== mapRevision) return;
    if (mapStatus.value.includes('失败')) showNotice(mapStatus.value.split(' · ')[0]);
    const visible = options.imagery || options.labels || options.dem;
    if (visible && !mapWasVisible) showGrid.value = false;
    mapWasVisible = visible;
    mapLoaded.value = true;

    const imagery = options.provider==='tianditu' ? '天地图（CGCS2000／球面墨卡托）'
      : providers[options.provider] + '（' + (options.imageLayer?.crs || options.labelLayer?.crs || '坐标系未知') + '）';
    const terrain = options.terrain==='tianditu' ? '天地图（CGCS2000／1985 国家高程基准）'
      : options.terrain==='default' ? 'Mapzen Terrain Tiles（EPSG:3857／高程基准未确认）'
      : '自定义 DEM（' + (options.elevationLayer?.crs || 'EPSG:3857') + '／高程基准未确认）';
    attribution.value = [(options.imagery || options.labels) && imagery, options.dem && 'DEM：'+terrain].filter(Boolean).join(' · ');
    return true;
  } catch (error) {
    if (revision === mapRevision) {
      mapStatus.value = error instanceof Error ? error.message : String(error);
      showNotice(mapStatus.value);
    }
  }
  finally { if (revision === mapRevision) mapBusy.value = false; }
}
let controls: ReturnType<typeof mountViewControls> | undefined;
const notice = ref('');
let limitTimer: ReturnType<typeof setTimeout>;
function showNotice(text: string) {
  notice.value = text;
  clearTimeout(limitTimer);
  limitTimer = setTimeout(() => { notice.value = ''; }, 2000);
}
const navSpeedFactor = ref(getGlobalNavSpeed());
const speedDragging = ref(false);
let speedDrag: { pointerId: number; startX: number; startFactor: number } | undefined;

function onSpeedPointerDown(event: PointerEvent) {
  if (event.button !== 0 || !viewer) return;
  const el = event.currentTarget as HTMLElement | null;
  el?.setPointerCapture(event.pointerId);
  speedDragging.value = true;
  speedDrag = {
    pointerId: event.pointerId,
    startX: event.clientX,
    startFactor: viewer.getSpeedFactor(),
  };
}

function onSpeedPointerMove(event: PointerEvent) {
  if (!speedDrag || event.pointerId !== speedDrag.pointerId || !viewer) return;
  const dx = event.clientX - speedDrag.startX;
  // Exponential scrub: every 60px right = 1.5x faster, left = 1.5x slower
  const nextFactor = speedDrag.startFactor * Math.pow(1.5, dx / 60);
  const scale = viewer.setSpeedFactor(nextFactor);
  navSpeedFactor.value = viewer.getSpeedFactor();
  showNotice(`漫游速度：${scale.toFixed(2)}×（${navSpeedFactor.value.toFixed(2)}x）`);
}

function onSpeedPointerUp(event: PointerEvent) {
  if (!speedDrag || event.pointerId !== speedDrag.pointerId) return;
  const el = event.currentTarget as HTMLElement | null;
  if (el?.hasPointerCapture(event.pointerId)) el.releasePointerCapture(event.pointerId);
  speedDragging.value = false;
  speedDrag = undefined;
}

function onSpeedWheel(event: WheelEvent) {
  if (!viewer) return;
  event.preventDefault();
  const scale = viewer.adjustSpeed(event.deltaY < 0 ? 1.25 : 1 / 1.25);
  navSpeedFactor.value = viewer.getSpeedFactor();
  showNotice(`漫游速度：${scale.toFixed(2)}×（${navSpeedFactor.value.toFixed(2)}x）`);
}

function resetNavSpeed() {
  if (!viewer) return;
  const scale = viewer.setSpeedFactor(1);
  navSpeedFactor.value = viewer.getSpeedFactor();
  showNotice(`漫游速度已复位：${scale.toFixed(2)}×`);
}

function formatSpeedFactor(val: number): string {
  return val >= 10 ? `${val.toFixed(0)}x` : val >= 1 ? `${val.toFixed(1)}x` : `${val.toFixed(2)}x`;
}

function handleSpeedKey(event: KeyboardEvent) {
  if (!viewer || event.ctrlKey || event.metaKey || event.altKey) return;
  const target = event.target as HTMLElement | null;
  if (target && /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName)) return;
  const plus = event.code === 'Equal' || event.code === 'NumpadAdd' || event.key === '+';
  const minus = event.code === 'Minus' || event.code === 'NumpadSubtract' || event.key === '-';
  if (!plus && !minus) return;
  event.preventDefault();
  const scale = viewer.adjustSpeed(plus ? 1.5 : 1 / 1.5);
  navSpeedFactor.value = viewer.getSpeedFactor();
  showNotice(`漫游速度：${scale.toFixed(2)}×${align.active && align.fineNav ? '（精细模式）' : ''}`);
}
onMounted(() => {
  window.addEventListener('keydown', handleSpeedKey, { signal: lifetime.signal });
  window.addEventListener('pointerdown', handleOutsideMenuPointerDown, { capture: true, signal: lifetime.signal });
  window.addEventListener('blur', () => closeTopMenus(), { signal: lifetime.signal });
  void listSavedScenes().then((items) => { recentScenes.value = items; });
  controls = mountViewControls(viewport.value!, {
    direction: (value) => viewer?.direction(value),
    orbit: (x, y) => viewer?.orbit(x, y),
    projection: (o) => viewer?.projection(o),
  });
  try {
    viewer = new GaussianViewer(canvas.value!, viewport.value!, value => { stats.value = value; }, o => controls?.update(o), () => showNotice('已缩放至全球范围'),
      dimensions => { renderDimensions.value = dimensions; });
    const hw = viewer.detectHardwareBudgetLimit();
    gpuHardwareInfo.value = hw;
    const storedBudget = getGlobalSplatBudget();
    if (!storedBudget.hasCustomMax) {
      qualityMaxMillion.value = hw.recommendedMaxMillion;
      setGlobalSplatBudget(qualityBudgetMillion.value, hw.recommendedMaxMillion, false);
    }
    applyBudgetMillion(qualityBudgetMillion.value);
    if (configured.value && hasVisibleMapLayer()) void applyMap();
  } catch (error) { message.value = String(error); }
});
const nativeResolution = ref<boolean>(DEFAULT_GAUSSIAN_DISPLAY.nativeResolution);
const renderDimensions = ref('');
watch(nativeResolution, enabled => viewer?.setNativeResolution(enabled));
const gaussianToneMapping = ref<GaussianToneMapping>(DEFAULT_GAUSSIAN_DISPLAY.toneMapping);
watch(gaussianToneMapping, mode => viewer?.setGaussianToneMapping(mode));
const exposure = ref<number>(DEFAULT_GAUSSIAN_DISPLAY.exposure);
watch(exposure, value => viewer?.setExposure(value));
const gaussianAntiAlias = ref<GaussianAntiAlias>(DEFAULT_GAUSSIAN_DISPLAY.antiAlias);
watch(gaussianAntiAlias, mode => viewer?.setGaussianAntiAlias(mode));
const gaussianAntiAliasFilterSize = ref<number>(DEFAULT_GAUSSIAN_DISPLAY.antiAliasFilterSize);
watch(gaussianAntiAliasFilterSize, size => viewer?.setGaussianAntiAliasFilterSize(size));
const alphaClipForward = ref<number>(DEFAULT_GAUSSIAN_DISPLAY.alphaClipForward);
watch(alphaClipForward, threshold => viewer?.setAlphaClipForward(threshold));
const viewerBackground = ref<ViewerBackground>(DEFAULT_GAUSSIAN_DISPLAY.background);
watch(viewerBackground, preset => viewer?.setViewerBackground(preset));
const contrast = ref<number>(DEFAULT_GAUSSIAN_DISPLAY.contrast);
const saturation = ref<number>(DEFAULT_GAUSSIAN_DISPLAY.saturation);
const highlights = ref<number>(DEFAULT_GAUSSIAN_DISPLAY.highlights);
const shadows = ref<number>(DEFAULT_GAUSSIAN_DISPLAY.shadows);
const sharpness = ref<number>(DEFAULT_GAUSSIAN_DISPLAY.sharpness);
watch([contrast, saturation, highlights, shadows, sharpness], ([c, sat, hi, sh, sharp]) => {
  viewer?.setColorGrading({ contrast: c, saturation: sat, highlights: hi, shadows: sh, sharpness: sharp });
});
const cameraFov = ref<number>(DEFAULT_GAUSSIAN_DISPLAY.fov);
watch(cameraFov, fov => viewer?.setCameraFov(fov));
const shUpdateAngle = ref<number>(DEFAULT_GAUSSIAN_DISPLAY.shUpdateAngle);
watch(shUpdateAngle, angle => viewer?.setShUpdateAngle(angle));
const minPixelSize = ref<number>(DEFAULT_GAUSSIAN_DISPLAY.minPixelSize);
watch(minPixelSize, pixels => viewer?.setMinPixelSize(pixels));
const highPrecisionBuffer = ref<boolean>(DEFAULT_GAUSSIAN_DISPLAY.highPrecisionBuffer);
watch(highPrecisionBuffer, enabled => viewer?.setHighPrecisionBuffer(enabled));
const radialSorting = ref<boolean>(DEFAULT_GAUSSIAN_DISPLAY.radialSorting);
watch(radialSorting, enabled => viewer?.setRadialSorting(enabled));
const resetGaussianDisplay = () => {
  gaussianToneMapping.value = DEFAULT_GAUSSIAN_DISPLAY.toneMapping;
  exposure.value = DEFAULT_GAUSSIAN_DISPLAY.exposure;
  gaussianAntiAlias.value = DEFAULT_GAUSSIAN_DISPLAY.antiAlias;
  gaussianAntiAliasFilterSize.value = DEFAULT_GAUSSIAN_DISPLAY.antiAliasFilterSize;
  alphaClipForward.value = DEFAULT_GAUSSIAN_DISPLAY.alphaClipForward;
  viewerBackground.value = DEFAULT_GAUSSIAN_DISPLAY.background;
};
const isDefaultGaussianDisplay = computed(() =>
  gaussianToneMapping.value === DEFAULT_GAUSSIAN_DISPLAY.toneMapping &&
  Math.abs(exposure.value - DEFAULT_GAUSSIAN_DISPLAY.exposure) < 1e-4 &&
  gaussianAntiAlias.value === DEFAULT_GAUSSIAN_DISPLAY.antiAlias &&
  Math.abs(gaussianAntiAliasFilterSize.value - DEFAULT_GAUSSIAN_DISPLAY.antiAliasFilterSize) < 1e-4 &&
  Math.abs(alphaClipForward.value - DEFAULT_GAUSSIAN_DISPLAY.alphaClipForward) < 1e-4 &&
  viewerBackground.value === DEFAULT_GAUSSIAN_DISPLAY.background
);
const resetColorGrading = () => {
  contrast.value = DEFAULT_GAUSSIAN_DISPLAY.contrast;
  saturation.value = DEFAULT_GAUSSIAN_DISPLAY.saturation;
  highlights.value = DEFAULT_GAUSSIAN_DISPLAY.highlights;
  shadows.value = DEFAULT_GAUSSIAN_DISPLAY.shadows;
  sharpness.value = DEFAULT_GAUSSIAN_DISPLAY.sharpness;
};
const isDefaultColorGrading = computed(() =>
  Math.abs(contrast.value - DEFAULT_GAUSSIAN_DISPLAY.contrast) < 1e-4 &&
  Math.abs(saturation.value - DEFAULT_GAUSSIAN_DISPLAY.saturation) < 1e-4 &&
  Math.abs(highlights.value - DEFAULT_GAUSSIAN_DISPLAY.highlights) < 1e-4 &&
  Math.abs(shadows.value - DEFAULT_GAUSSIAN_DISPLAY.shadows) < 1e-4 &&
  Math.abs(sharpness.value - DEFAULT_GAUSSIAN_DISPLAY.sharpness) < 1e-4
);
const renderQuality = ref<RenderQuality>(DEFAULT_GAUSSIAN_DISPLAY.renderQuality);
const qualityRulerOpen = ref(false);
const qualityMinMillion = 100; // 100 万
const initialGlobalBudget = getGlobalSplatBudget();
const qualityMaxMillion = ref(initialGlobalBudget.maxMillion); // 默认 2000 万，初始化后按硬件自动更新并可在设置里修改
const qualityBudgetMillion = ref(initialGlobalBudget.budgetMillion); // 当前刻度值（单位：万点，全局持久化同步）
const gpuHardwareInfo = ref<{ gpu: string; maxTextureSize: number; recommendedMaxMillion: number }>();
const QUALITY_TICKS = 20; // 0..20 共 21 个刻度齿（每 5 格 1 个大刻度，中间 4 个小刻度）

const qualityTierLabel = computed(() => {
  const ratio = (qualityBudgetMillion.value - qualityMinMillion) / Math.max(1, qualityMaxMillion.value - qualityMinMillion);
  if (ratio <= 0.12) return '极速';
  if (ratio <= 0.35) return '偏低';
  if (ratio <= 0.62) return '标准';
  if (ratio <= 0.85) return '高清';
  return '极致';
});

const qualityActiveTick = computed(() => {
  const span = Math.max(1, qualityMaxMillion.value - qualityMinMillion);
  const ratio = Math.max(0, Math.min(1, (qualityBudgetMillion.value - qualityMinMillion) / span));
  return Math.round(ratio * QUALITY_TICKS);
});

function applyBudgetMillion(million: number) {
  const clamped = Math.round(Math.max(qualityMinMillion, Math.min(qualityMaxMillion.value, million)));
  qualityBudgetMillion.value = clamped;
  setGlobalSplatBudget(clamped, qualityMaxMillion.value);
  viewer?.setSplatBudget(clamped * 10_000, clamped >= qualityMaxMillion.value);
}

function selectQualityTick(tickIndex: number) {
  const ratio = Math.max(0, Math.min(1, tickIndex / QUALITY_TICKS));
  const million = qualityMinMillion + ratio * (qualityMaxMillion.value - qualityMinMillion);
  applyBudgetMillion(Math.round(million / 50) * 50 || qualityMinMillion);
}

let rulerDragging = false;
function scrubQualityRuler(event: PointerEvent) {
  const el = event.currentTarget as HTMLElement | null;
  if (!el) return;
  const rect = el.getBoundingClientRect();
  if (rect.width <= 0) return;
  const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
  selectQualityTick(Math.round(ratio * QUALITY_TICKS));
}

function onRulerPointerDown(event: PointerEvent) {
  if (event.button !== 0) return;
  rulerDragging = true;
  (event.currentTarget as HTMLElement | null)?.setPointerCapture(event.pointerId);
  scrubQualityRuler(event);
}

function onRulerPointerMove(event: PointerEvent) {
  if (!rulerDragging) return;
  scrubQualityRuler(event);
}

function onRulerPointerUp(event: PointerEvent) {
  if (!rulerDragging) return;
  rulerDragging = false;
  const el = event.currentTarget as HTMLElement | null;
  if (el?.hasPointerCapture(event.pointerId)) el.releasePointerCapture(event.pointerId);
}

function resetQualityMaxToHardware() {
  if (!gpuHardwareInfo.value) return;
  qualityMaxMillion.value = gpuHardwareInfo.value.recommendedMaxMillion;
  setGlobalSplatBudget(Math.min(qualityBudgetMillion.value, qualityMaxMillion.value), qualityMaxMillion.value, false);
  if (qualityBudgetMillion.value > qualityMaxMillion.value) {
    applyBudgetMillion(qualityMaxMillion.value);
  }
}

watch(qualityMaxMillion, (maxVal) => {
  const safe = Math.round(Math.max(300, Math.min(6000, Number(maxVal) || 2000)));
  if (safe !== maxVal) { qualityMaxMillion.value = safe; return; }
  const isCustom = gpuHardwareInfo.value ? safe !== gpuHardwareInfo.value.recommendedMaxMillion : true;
  setGlobalSplatBudget(Math.min(qualityBudgetMillion.value, safe), safe, isCustom);
  if (qualityBudgetMillion.value > safe) applyBudgetMillion(safe);
});

watch(renderQuality, (value) => {
  applyBudgetMillion(Math.round(renderQualities[value].budget / 10_000));
});
const vectorLabelMaxDist = ref<number>(400);
watch(vectorLabelMaxDist, dist => viewer?.setVectorLabelMaxDist(dist));
const showGrid = ref(true), showAxes = ref(true);
const projectionMode = ref<'perspective' | 'ortho'>('perspective');
watch([showGrid, showAxes], ([grid, axes]) => {
  if (viewer) { viewer.showGrid = grid; viewer.showAxes = axes; }
});
watch(
  () => layers.some(layer => !layer.loading),
  (hasLoaded, hadLoaded) => {
    if (hasLoaded && !hadLoaded) {
      showGrid.value = false;
      showAxes.value = false;
    }
  },
);
watch(projectionMode, (mode) => {
  viewer?.projection(mode === 'ortho');
});
const message = ref(''),
  stats = ref('');
let nextSectionId = 1;
const newAxis = ref<ViewerSection['axis']>('box');
const boxAlreadyPresent = computed(() => newAxis.value === 'box' && target.value?.sections.some(rule => rule.axis === 'box'));
const lifetime = new AbortController();
watch([panel, editingClip, active, selectedId, transformOpen, () => align.active, () => active.value?.boundary, () => target.value?.visible], () => updateTool());
watch(() => target.value?.sections, sections=>{
  if (sections && target.value) viewer?.setSections(target.value.id,sections);
  if (active.value?.axis==='box') viewer?.editBoxNode(active.value.box);
}, {deep:true});
function addSection() {
  const layer = target.value;
  if (!layer || !viewer || (layer.id!==0 && !viewer.loaded(layer.id))) return;
  if (boxAlreadyPresent.value) {
    showNotice(layer.id===0?'场景只能有一个剖切盒':'每个图层只能有一个剖切盒');
    return;
  }
  const axis = newAxis.value;
  const box = viewer.initialSectionBox(layer.id);
  const id = nextSectionId++;
  layer.sections.push({id,axis,box,
    cut:axis==='box'?0:box.translation['xyz'.indexOf(axis)],enabled:layer.id!==sceneTarget.id || axis!=='box',boundary:true,positive:true});
  layer.activeSection=undefined;
}
function removeSection(id:number) {
  const layer=target.value;
  if (!layer) return;
  layer.sections=layer.sections.filter(rule=>rule.id!==id);
  if (layer.activeSection===id) layer.activeSection=undefined;
}
const boxFields = [
  { key: 'translation', label: '中心（米）' },
  { key: 'rotation_degrees', label: '旋转（度）' },
  { key: 'scale', label: '尺寸（米）' },
] as const;
function editCut(event: Event) {
  const input = event.target as HTMLInputElement;
  if (!active.value) return;
  if (Number.isFinite(input.valueAsNumber)) active.value.cut = input.valueAsNumber;
  else input.value = String(active.value.cut);
}
function editBox(event: Event, key: keyof TransformParameters, index: number) {
  if (!active.value) return;
  const box=active.value.box;
  const input = event.target as HTMLInputElement;
  const value = input.valueAsNumber;
  if (Number.isFinite(value) && (key !== 'scale' || value > 0)) {
    box[key][index] = value;
  } else input.value = String(box[key][index]);
}
let nextLayerId = 1;
const resources = new Map<number, { urls: string[]; controller: AbortController; lazyMountId?: string }>();
function releaseLayer(id: number) {
  const resource = resources.get(id);
  resources.delete(id);
  if (resource && [...resources.values()].includes(resource)) return;
  resource?.controller.abort();
  resource?.urls.forEach(url => URL.revokeObjectURL(url));
  releaseLocalDirMount(resource?.lazyMountId);
}
async function duplicateLayer(original:typeof layers[number]) {
  const resource=resources.get(original.id);
  if (!viewer || !resource || original.loading) return;
  const id=nextLayerId++;
  const copy=reactive(structuredClone(toRaw(original)));
  copy.id=id;
  copy.name=original.name+'－副本';
  copy.loading=true;
  resources.set(id,resource);
  layers.splice(layers.indexOf(original)+1,0,copy);
  selectLayer(id);
  try {
    await viewer.duplicate(original.id,id,message=>{copy.status=message;});
    if (lifetime.signal.aborted) return;
    viewer.transform(id,copy.transform);
    viewer.visible(id,copy.visible);
    viewer.setPointSize(id,copy.pointPixels);
    viewer.setSections(id,copy.sections);
    if (copy.environment?.visible) await viewer.showEnvironment(id,copy.environment.file,true);
  } catch(error) {
    copy.status=String(error);
  } finally { copy.loading=false; }
}
function unloadLayer(id: number) {
  const index = layers.findIndex(layer => layer.id === id);
  if (index < 0 || layers[index].loading) return;
  if (selectedId.value === id) {
    transformOpen.value = false;
    updateTool();
  }
  viewer?.removeLayer(id);
  releaseLayer(id);
  layers.splice(index, 1);
  if (selectedId.value === id) {
    selectedId.value = layers[Math.min(index, layers.length - 1)]?.id ?? 0;
    if (!selectedId.value && panel.value === 'properties') panel.value = undefined;
  }
}
let viewer: GaussianViewer | undefined;
let pending = Promise.resolve();
function positionLayer(layer: typeof layers[number], origin: GeoOrigin, reference = base ?? origin, azimuth = 0) {
  const translation = sceneOffset(origin, reference);
  let angle = 0, scale = 1;
  if (!isGeographic(origin.epsg) && origin.epsg !== reference.epsg) {
    const east = sceneOffset(
      { ...origin, offset: [origin.offset[0] + 1, origin.offset[1], origin.offset[2]] },
      reference,
    );
    const dx = east[0] - translation[0], dy = east[1] - translation[1];
    angle = (Math.atan2(dy, dx) * 180) / Math.PI;
    scale = Math.hypot(dx, dy);
  }
  const totalZ = azimuth ? normalizeAngle(angle + azimuth) : angle;
  const next: TransformParameters = { translation, rotation_degrees: [0, 0, totalZ], scale: [scale, scale, 1] };
  if (layer.baseline) {
    for (let i = 0; i < 3; i++) {
      layer.transform.translation[i] += translation[i] - layer.baseline.translation[i];
      layer.transform.rotation_degrees[i] += next.rotation_degrees[i] - layer.baseline.rotation_degrees[i];
      layer.transform.scale[i] *= next.scale[i] / layer.baseline.scale[i];
    }
  } else layer.transform = structuredClone(next);
  layer.baseline = next;
  layer.origin = origin;
}
const shownOrigin = computed(() => {
  const layer = selected.value;
  if (!layer?.origin) return;
  const origin = layer.origin;
  if (!layer.projected) return convertOrigin(origin, origin.epsg>=4490 && origin.epsg<=4554 ? 4490 : 4326);
  return convertOrigin(origin, metricCode(origin));
});
const projectionLabel = computed(() => {
  const origin = selected.value?.origin;
  if (!origin) return '投影坐标参考系';
  const code = metricCode(origin);
  const zone = code % 100, series = Math.floor(code / 100);
  if ((series === 326 || series === 327) && zone >= 1 && zone <= 60)
    return `WGS 84 / UTM zone ${zone}${series === 326 ? 'N' : 'S'}`;
  return `投影坐标参考系（EPSG:${code}）`;
});
function editCoordinates() {
  const origin = selected.value?.origin;
  if (origin && selected.value) selected.value.originDraft = {
    heightDatum:selected.value.heightDatum, epsg: String(origin.epsg), offset: origin.offset.map(String) as [string, string, string],
    azimuth: selected.value.gim?.azimuth !== undefined ? String(selected.value.gim.azimuth) : '', message: '',
  };
}
async function readPlyFields(event: Event, layer: typeof layers[number]) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = '';
  const draft = layer.originDraft;
  if (!file || !draft) return;
  try {
    const origin = await readOrigin(new Map([[file.name, file]]));
    if (!origin) throw Error('原始 PLY 文件头未提供有效 EPSG 和原点坐标');
    draft.epsg = String(origin.epsg);
    draft.offset = origin.offset.map(String) as [string, string, string];
    draft.message = '已读取坐标，核对后可应用';
  } catch (error) { draft.message = String(error); }
}
function applyLayerOrigin(layer: typeof layers[number]) {
  const draft = layer.originDraft;
  if (!viewer || !draft) return;
  try {
    const offset = draft.offset.map(Number) as GeoOrigin['offset'];
    const epsg = Number(draft.epsg);
    if (!Number.isInteger(epsg) || epsg <= 0 || draft.offset.some(v => !v.trim()) || !offset.every(Number.isFinite))
      throw Error('请填写有效的 EPSG 和三个原点坐标');
    const point = geographicPosition({ epsg, offset });
    if (!point.every(Number.isFinite) || Math.abs(point[0]) > 180 || Math.abs(point[1]) > 90)
      throw Error('原点超出经纬度范围，请核对坐标系和单位');
    const rawAzimuth = draft.azimuth?.trim() ?? '';
    const azimuth = rawAzimuth ? Number(rawAzimuth) : 0;
    if (rawAzimuth && !Number.isFinite(azimuth)) throw Error('请填写有效的方位角（度）');
    const origin = {epsg,offset};
    const prevAzimuth = layer.gim?.azimuth ?? 0;
    if(layer.origin?.epsg===epsg && offset.every((v,i)=>v===layer.origin!.offset[i]) && azimuth===prevAzimuth) {
      layer.heightDatum=draft.heightDatum;
      layer.originDraft=undefined;
      return;
    }
    if (layer.gim) layer.gim.azimuth = rawAzimuth ? azimuth : undefined;
    const establishBase = !base || (layers.length === 1 && !!layer.origin);
    positionLayer(layer, origin, establishBase ? origin : base, azimuth);
    viewer.transform(layer.id, layer.transform);
    if (establishBase) rememberBase(origin);
    layer.heightDatum=draft.heightDatum;
    layer.projected=!isGeographic(epsg);
    viewer.focusLayer(layer.id);
    layer.originDraft = undefined;
  } catch (error) { draft.message = String(error); }
}
async function toggleEnvironment(layer: (typeof layers)[number]) {
  const env=layer.environment;
  if (!env || env.busy || !layer.visible || !viewer) return;
  env.busy=true;
  try {
    await viewer.showEnvironment(layer.id,env.file,!env.visible);
    env.visible=!env.visible;
  } catch (error) { message.value='环境加载失败：'+String(error); }
  finally { env.busy=false; }
}
async function convertLayer(layer:typeof layers[number]) {
  const resource=resources.get(layer.id);
  if (!layer.las || !resource || !viewer || layer.loading) return;
  const {signal}=resource.controller;
  layer.operation='convert';
  layer.loading=true;
  layer.status='请在本机选择原始 LAS';
  try {
    let job=await submitCopc(layer.las,signal);
    useBackgroundCacheStore().trackCopc();
    while (job.status==='queued'||job.status==='converting') {
      layer.status=job.status==='queued' ? '等待转换' : '正在转换为 COPC';
      await new Promise(resolve=>setTimeout(resolve,800));
      job=await copcApi<CopcJob>('/'+job.id,{signal});
    }
    if (job.status!=='ready') throw Error(job.error||'后台转换失败');
    const {matchCopc}=await import('./local-copc');
    const data=await matchCopc(layer.las,{url:'/api/copc/jobs/'+job.id+'/result',key:getApiKey()},signal);
    signal.throwIfAborted();
    viewer.useCopc(layer.id,data,value=>{layer.status=value;});
    layer.pointPixels=0;
    delete layer.displayedPoints;
    layer.format='COPC';
    layer.pointHint='';
    layer.status='';
    layer.las=undefined;
  } catch (error) { layer.status=''; layer.pointHint=String(error); }
  finally { layer.loading=false; layer.operation=undefined; }
}
async function loadFull(layer:typeof layers[number]) {
  const resource=resources.get(layer.id);
  if (!layer.las || !viewer || !resource || layer.loading) return;
  layer.operation='full';
  layer.loading=true;
  layer.status='正在读取全部点';
  try {
    const points=await readLocalLas(layer.las,resource.controller.signal,true);
    resource.controller.signal.throwIfAborted();
    viewer.replacePoints(layer.id,points,layer.pointPixels);
    layer.displayedPoints=points.total;
    layer.status='';
    layer.pointHint='';
  } catch (error) { layer.status='全量加载失败：'+String(error); }
  finally { layer.loading=false; layer.operation=undefined; }
}
async function open(
  files: File[],
  directory: boolean,
  paths = files.map((file) => file.webkitRelativePath || file.name),
  sidecar?: File,
  directoryChecked=false,
  options?: { source?: LayerSource; preset?: SavedLayerRecord; directoryHandle?: PickedDirectoryHandle },
) {
  const directoryHandle = options?.directoryHandle;
  if (!files.length && !directoryHandle) return;
  if (directory && files.length && !paths.some(p=>/(?:^|\/)(lod-meta\.json|meta\.json|[^/]+\.lcc2?)$/i.test(p))) {
    const byPath=new Map(paths.map((p,i)=>[p.toLowerCase(),files[i]]));
    const choices=paths.flatMap((path,i)=>{
      if (/\.las$/i.test(path)) return [{path,file:files[i],sidecar:byPath.get(path.toLowerCase().replace(/\.las$/,'.copc.laz'))}];
      if (/\.copc\.laz$/i.test(path) && !byPath.has(path.toLowerCase().replace(/\.copc\.laz$/,'.las'))) return [{path,file:files[i],sidecar:undefined}];
      return [];
    });
    if (choices.length===1) { const c=choices[0]; return open([c.file],false,[c.file.name],c.sidecar,true); }
    if (choices.length>1) { pointChoices.value=choices; return; }
    if (paths.some(path=>/\.(shp|kml|kmz)$/i.test(path)) && !paths.some(path=>/\.(ply|sog|spz)$/i.test(path))) return importVectors(files,paths);
  }
  message.value = '';
  let gimHash: string | undefined;
  if (props.gimMode && files[0] && /\.gim$/i.test(files[0].name)) {
    gimLoading.value = { title: '正在校验 GIM 文件', detail: files[0].name };
    try {
      gimHash = await gimFingerprint(files[0]);
      if (lifetime.signal.aborted) return;
      const existing = layers.find(l => l.gim?.storageKey === 'gim-pose-v1:' + gimHash);
      if (existing) {
        gimLoading.value = null;
        selectLayer(existing.id);
        if (!existing.loading) viewer?.focusLayer(existing.id);
        showNotice('该 GIM 模型已加载，已直接复用现有图层');
        return;
      }
    } catch (error) {
      gimLoading.value = null;
      message.value = String(error);
      return;
    }
  }
  const id = nextLayerId++;
  const controller = new AbortController(), urls: string[] = [];
  const resourceEntry: { urls: string[]; controller: AbortController; lazyMountId?: string } = { controller, urls };
  resources.set(id, resourceEntry);
  const isGimFile = Boolean(props.gimMode && files[0] && /\.gim$/i.test(files[0].name));
  const defaultFileName = directory ? (directoryHandle?.name ?? paths[0].split('/')[0]) : files[0].name;
  const source: LayerSource = options?.source ?? {
    kind: isGimFile ? 'gim' : directory ? 'directory' : 'file',
    fileName: defaultFileName,
  };
  if (source.handle) source.handle = markRaw(source.handle);
  layers.push({
    id,
    name: options?.preset?.name || defaultFileName,
    source,
    visible: options?.preset ? options.preset.visible : true,
    sections: [],
    projected: false,
    heightDatum: '待确认',
    pointPixels: options?.preset?.pointPixels ?? 0,
    status: '正在读取本地模型',
    loading: true,
    geo: '未确定地理原点',
    transform: { translation: [0, 0, 0], rotation_degrees: [0, 0, 0], scale: [1, 1, 1] },
  });
  selectLayer(id);
  const layer = layers[layers.length - 1];
  const previous = pending;
  let done!: () => void;
  let pendingReleased = false;
  const releasePending = () => {
    if (!pendingReleased) {
      pendingReleased = true;
      done();
    }
  };
  pending = new Promise<void>((resolve) => {
    done = resolve;
  });
  let delegated = false;
  try {
    layer.status = '等待前序任务完成…';
    await previous;
    layer.status = '正在读取本地模型';
    lifetime.signal.throwIfAborted();
    controller.signal.throwIfAborted();
    if(props.gimMode && files[0] && /\.gim$/i.test(files[0].name)){
      if(!viewer)throw Error('三维视口未初始化');
      layer.format='GIM';layer.status='正在读取解析缓存或解析模型';
      try{
        const hash=gimHash || await gimFingerprint(files[0]);
        const data=markRaw(await readGim(files[0],controller.signal,hash,stage=>{
          if(stage==='memory'){
            layer.status='命中本地解析缓存，正在读取装配树';
            gimLoading.value={title:'复用本地解析缓存',detail:files[0].name+'（跳过重新解析）'};
          }else if(stage==='server-cache'){
            layer.status='命中服务端解析缓存，正在读取装配树';
            gimLoading.value={title:'复用服务端解析缓存',detail:files[0].name+'（跳过重新解包）'};
          }else{
            layer.status='正在上传并解析装配与属性';
            gimLoading.value={title:'正在解析 GIM 模型',detail:files[0].name+'（上传、解包与读取装配树）'};
          }
        }));
        if(lifetime.signal.aborted){data.close();return;}
        const storageKey='gim-pose-v1:'+hash;
        lifetime.signal.throwIfAborted();
        const hidden=new Set<number>();
        if(data.ifcGroup)hidden.add(data.ifcGroup.id);
        for(const ifc of data.ifcFiles)hidden.add(ifc.id);
        layer.gim={hidden,storageKey,data,digest:hash,revision:0};
        viewer.addGim(id,data);
        for(const partId of hidden)viewer.gimPartVisible(id,data.parts[partId],false);
        layer.originDraft={epsg:'',offset:['','',''],heightDatum:'待确认',message:''};
        if(options?.preset){
          const preset=options.preset;
          if(preset.gimHiddenIds){
            hidden.clear();
            for(const pid of preset.gimHiddenIds) if(data.parts[pid]) hidden.add(pid);
            for(const part of data.parts) viewer.gimPartVisible(id,part,!hidden.has(part.id));
          }
          if(preset.gimAzimuth!==undefined) layer.gim.azimuth=preset.gimAzimuth;
          if(preset.origin){
            layer.origin=clonePlain(preset.origin);
            layer.projected=preset.projected ?? !isGeographic(preset.origin.epsg);
            layer.heightDatum=preset.heightDatum || '待确认';
            layer.originDraft=undefined;
          }
          if(preset.baseline) layer.baseline=clonePlain(preset.baseline);
          layer.transform=clonePlain(preset.transform);
          layer.visible=preset.visible;
          layer.sections=clonePlain(preset.sections);
          for(const s of layer.sections) if(s.id>=nextSectionId) nextSectionId=s.id+1;
          viewer.visible(id,layer.visible);
          viewer.transform(id,layer.transform);
          viewer.setSections(id,layer.sections);
        }else{
          restoreGimPose(layer);
        }
        await displayGimRoot(layer);
        releasePending();
        if(options?.preset){
          if(options.preset.gimLoadedIfcs?.length && !(data.ifcGroup && hidden.has(data.ifcGroup.id))){
            const wanted=new Set(options.preset.gimLoadedIfcs);
            for(const ifc of data.ifcFiles){
              if(!wanted.has(ifc.source) || ifc.children.length || hidden.has(ifc.id)) continue;
              gimLoading.value={title:'正在恢复内嵌 IFC',detail:ifc.label};
              try{ await viewer.loadGimIfc(id,ifc,controller.signal); }catch{ /* ignore single IFC failure */ }
            }
            if(options.preset.gimHiddenIds){
              hidden.clear();
              for(const pid of options.preset.gimHiddenIds) if(data.parts[pid]) hidden.add(pid);
              for(const part of data.parts) viewer.gimPartVisible(id,part,!hidden.has(part.id));
            }
            layer.gim.revision++;
          }
          viewer.visible(id,layer.visible);
          viewer.transform(id,layer.transform);
          viewer.setSections(id,layer.sections);
        }
        return;
      }finally{
        gimLoading.value=null;
      }
    }
    let candidate: GeoOrigin | undefined;
    const totalBytes = files.reduce((sum, f) => sum + (f.size || 0), 0);
    const sizeLabel = totalBytes >= 1024 * 1024 ? `（${(totalBytes / (1024 * 1024)).toFixed(1)} MB）` : '';
    const loadingTitle = sceneLoadingTitle.value || `正在加载 ${layer.name}`;
    modelLoading.value = {
      title: loadingTitle,
      detail: `${layer.name}${sizeLabel} · 正在读取索引与坐标…`,
    };
    const onOrigin=(origin:GeoOrigin) => {
      try {
        positionLayer(layer, origin);
        layer.projected=!isGeographic(origin.epsg);
        candidate = origin;
      } catch (error) {
        layer.geo = `${error} · 按本地原点显示`;
      }
    };
    let model;
    if (directoryHandle && !files.length) {
      const lazy = await openLazyStreamDirectory(
        directoryHandle,
        urls,
        controller.signal,
        onOrigin,
        reason => { layer.geo = reason; },
        format => { layer.format = format; },
      );
      if (lazy) {
        resourceEntry.lazyMountId = lazy.mountId;
        model = lazy.model;
      } else {
        const scannedFiles: File[] = [];
        const scannedPaths: string[] = [];
        modelLoading.value = {
          title: loadingTitle,
          detail: `${layer.name} · 正在扫描目录文件…`,
        };
        await collectDirectoryFiles(directoryHandle, directoryHandle.name, scannedFiles, scannedPaths, (count) => {
          if (modelLoading.value) {
            modelLoading.value = {
              title: loadingTitle,
              detail: `${layer.name} · 正在扫描目录（已读取 ${count} 个文件）…`,
            };
          }
        });
        controller.signal.throwIfAborted();
        if (!scannedFiles.length) throw new Error('所选目录为空');
        if (!scannedPaths.some(p => /(?:^|\/)(lod-meta\.json|meta\.json|[^/]+\.lcc2?)$/i.test(p))) {
          // Non-gaussian directory (e.g. LAS/COPC/SHP/KML): remove placeholder layer and delegate to open()
          const idx = layers.findIndex(l => l.id === id);
          if (idx >= 0) layers.splice(idx, 1);
          releaseLayer(id);
          delegated = true;
          releasePending();
          return open(scannedFiles, true, scannedPaths, undefined, false, {
            source: options?.source,
            preset: options?.preset,
          });
        }
        files = scannedFiles;
        paths = scannedPaths;
      }
    }
    const entries = !model ? new Map(files.map((file, i) => [paths[i], file])) : undefined;
    if (!model && sidecar) {
      try {
        const {matchCopc}=await import('./local-copc');
        const copc=await matchCopc(files[0],sidecar,controller.signal);
        model={filename:sidecar.name,url:'',copc};
        layer.format='COPC';
        if (copc.origin) onOrigin(copc.origin);
      } catch (error) { controller.signal.throwIfAborted(); layer.pointHint='同名 COPC 无法使用：'+String(error); }
    }
    model??=await localModel(entries!,urls,controller.signal,onOrigin,reason=>{layer.geo=reason;},format=>{layer.format=format;});
    if (model.points) {
      layer.las=files[0];
      if (directoryChecked && model.points.total>model.points.cloud.count)
        layer.pointHint ||= '同目录未找到同名 COPC，当前显示抽稀预览。';
    }
    lifetime.signal.throwIfAborted();
    if (!viewer) throw new Error('三维视口初始化失败，请刷新页面重试');
    if (model.environment) layer.environment={file:model.environment, visible:false, expanded:false, busy:false};
    if (options?.preset) {
      const preset = options.preset;
      if (preset.origin) {
        layer.origin = clonePlain(preset.origin);
        layer.projected = preset.projected ?? !isGeographic(preset.origin.epsg);
        layer.heightDatum = preset.heightDatum || '待确认';
        layer.originDraft = undefined;
      }
      if (preset.baseline) layer.baseline = clonePlain(preset.baseline);
      layer.transform = clonePlain(preset.transform);
      layer.visible = preset.visible;
      if (preset.pointPixels !== undefined) layer.pointPixels = preset.pointPixels;
      layer.sections = clonePlain(preset.sections);
      for (const s of layer.sections) if (s.id >= nextSectionId) nextSectionId = s.id + 1;
    }
    layer.status = '正在解析并加载三维模型…';
    modelLoading.value = {
      title: loadingTitle,
      detail: `${layer.name}${sizeLabel} · 正在解析三维模型并上传显存…`,
    };
    const loading = viewer.add(
      id,
      model,
      (value) => {
        layer.status = value;
        if (value && modelLoading.value) {
          modelLoading.value = { ...modelLoading.value, detail: `${layer.name}${sizeLabel} · ${value}` };
        }
      },
      controller.signal,
      (percent, detail) => {
        modelLoading.value = {
          title: loadingTitle,
          detail: `${layer.name}${sizeLabel} · ${detail || '正在解析三维模型…'}`,
          percent,
        };
      },
    );
    viewer.visible(id, layer.visible);
    viewer.transform(id, layer.transform);
    const result = await loading;
    layer.splatCount = result?.count;
    if (result?.displayed !== undefined) layer.displayedPoints = result.displayed;
    if (layer.format === 'PLY' && result?.compressed) layer.format = 'PLY Compressed';
    if (options?.preset) {
      viewer.visible(id, layer.visible);
      viewer.transform(id, layer.transform);
      if (layer.pointPixels) viewer.setPointSize(id, layer.pointPixels);
      if (layer.sections.length) viewer.setSections(id, layer.sections);
      if (layer.environment && options.preset.environmentVisible) {
        layer.environment.visible = true;
        try { await viewer.showEnvironment(id, layer.environment.file, true); } catch { /* ignore */ }
      }
    } else {
      if (viewer.loaded(id) && !candidate)
        layer.originDraft = { epsg: '', offset: ['', '', ''], heightDatum:'待确认', message: '' };
      if (viewer.loaded(id) && candidate) {
        if (!base) rememberBase(candidate);
        if (layer.visible) viewer.focusLayer(id);
      }
    }
    updateTool();
    if (viewer.loaded(id) && vectors.some((v) => v.projectToGaussian)) {
      void refreshVectorProjections();
    }
  } catch (error) {
    layer.status = String(error);
  } finally {
    if (!delegated) {
      layer.loading = false;
      if (!sceneLoadingTitle.value) modelLoading.value = null;
      releasePending();
    }
  }
}
async function chooseGim() {
  if (menu.value) menu.value.open = false;
  try {
    const picked = await pickFile({ description: 'GIM 模型文件', extensions: ['.gim'] }, () => gimPicker.value?.click());
    if (picked) {
      await open([picked.file], false, [picked.file.name], undefined, false, {
        source: { kind: 'gim', fileName: picked.file.name, handle: picked.handle },
      });
    }
  } catch (error) {
    message.value = String(error);
  }
}
async function choose(directory: boolean) {
  if (menu.value) menu.value.open = false;
  if (!directory) {
    try {
      const picked = await pickFile(
        { description: '高斯 / 点云模型文件', extensions: ['.ply', '.spz', '.sog', '.zip', '.las', '.laz'] },
        () => filePicker.value?.click(),
      );
      if (picked) {
        await open([picked.file], false, [picked.file.name], undefined, false, {
          source: { kind: 'file', fileName: picked.file.name, handle: picked.handle },
        });
      }
    } catch (error) {
      message.value = String(error);
    }
    return;
  }
  try {
    const handle = await pickDirectoryHandle(() => directoryPicker.value?.click());
    if (handle) {
      await open([], true, [], undefined, false, {
        directoryHandle: handle,
        source: { kind: 'directory', fileName: handle.name, handle },
      });
    }
  } catch (error) {
    message.value = String(error);
  }
}
async function drop(event: DragEvent) {
  const transfer = event.dataTransfer;
  if (!transfer || transfer.items.length !== 1) {
    message.value = '请一次拖入一个模型文件或一个完整目录';
    return;
  }
  const item = transfer.items[0];
  const file = item.getAsFile();
  if (item.webkitGetAsEntry?.()?.isDirectory) {
    try {
      const handle = await (
        item as DataTransferItem & {
          getAsFileSystemHandle?(): Promise<PickedDirectoryHandle>;
        }
      ).getAsFileSystemHandle?.();
      if (!handle) {
        message.value = '请在「加载模型」中选择「加载目录（流式 SOG／LCC／LCC2）」';
        return;
      }
      await open([], true, [], undefined, false, {
        directoryHandle: handle,
        source: { kind: 'directory', fileName: handle.name, handle },
      });
    } catch (error) {
      message.value = String(error);
    }
  } else if (file) {
    if (/\.json$/i.test(file.name)) {
      try {
        const preview = JSON.parse(await file.text()) as Record<string, unknown>;
        if (preview && Array.isArray(preview.entities)) {
          await loadSemanticJsonFile(file);
          return;
        }
      } catch {
        // Fall through to normal file loader
      }
    }
    let handle: PickedFileHandle | undefined;
    try {
      const maybe = await (
        item as DataTransferItem & {
          getAsFileSystemHandle?(): Promise<PickedHandle>;
        }
      ).getAsFileSystemHandle?.();
      if (maybe?.kind === 'file') handle = maybe;
    } catch {
      // Fallback without persistent handle
    }
    const isGim = Boolean(props.gimMode && /\.gim$/i.test(file.name));
    await open([file], false, [file.name], undefined, false, {
      source: { kind: isGim ? 'gim' : 'file', fileName: file.name, handle },
    });
  }
}
function select(event: Event, directory: boolean) {
  const input = event.target as HTMLInputElement;
  const files = Array.from(input.files ?? []);
  input.value = '';
  void open(files, directory);
}
function normalizeSectionsForSave(sections: ViewerSection[]): ViewerSection[] {
  let seq = 1;
  for (const s of sections) if (s.id >= seq) seq = s.id + 1;
  return clonePlain(sections).map((s) => (s.id > 0 ? s : { ...s, id: seq++ }));
}
let pendingUnboundAnnotations: SavedAnnotationRecord[] = [];
function buildCurrentSceneRecord(name: string): SavedSceneRecord {
  const readyLayers = layers.filter((l) => !l.loading);
  const layerIdToIndex = new Map<number, number>();
  const layerIdToName = new Map<number, string>();
  const cleanLayers: SavedLayerRecord[] = readyLayers.map((l, idx) => {
    layerIdToIndex.set(l.id, idx);
    layerIdToName.set(l.id, l.name);
    const kind = l.source?.kind ?? (l.gim ? 'gim' : 'file');
    const fileName = l.source?.fileName || l.name;
    return {
      layerId: `layer-${idx + 1}`,
      kind,
      name: l.name,
      fileName,
      format: l.format,
      visible: l.visible,
      environmentVisible: l.environment?.visible,
      transform: clonePlain(toRaw(l.transform)),
      baseline: l.baseline ? clonePlain(toRaw(l.baseline)) : undefined,
      origin: l.origin ? clonePlain(toRaw(l.origin)) : undefined,
      projected: l.projected,
      heightDatum: l.heightDatum,
      gimAzimuth: l.gim?.azimuth,
      gimHiddenIds: l.gim ? [...l.gim.hidden] : undefined,
      gimLoadedIfcs: l.gim && !(l.gim.data.ifcGroup && l.gim.hidden.has(l.gim.data.ifcGroup.id))
        ? l.gim.data.ifcFiles
            .filter((f) => f.children.length > 0 && !l.gim!.hidden.has(f.id))
            .map((f) => f.source)
        : undefined,
      pointPixels: l.pointPixels,
      sections: normalizeSectionsForSave(toRaw(l.sections)),
      handle: l.source?.handle ? (toRaw(l.source.handle) as PickedHandle) : undefined,
    };
  });
  const activeAnnotations: SavedAnnotationRecord[] = (annotationsRef.value?.exportMarks() ?? []).flatMap((m) => {
    const layerIndex = layerIdToIndex.get(m.modelId);
    if (layerIndex === undefined) return [];
    const media = sanitizeAnnotationMedia(m.media);
    return [
      {
        id: m.id,
        layerId: cleanLayers[layerIndex]?.layerId,
        layerIndex,
        layerName: layerIdToName.get(m.modelId),
        point: [...m.point] as [number, number, number],
        title: m.title,
        content: m.content,
        showTitle: m.showTitle,
        showCoords: m.showCoords,
        showContent: m.showContent,
        showMedia: m.showMedia,
        visible: m.visible,
        color: m.color,
        ...(media ? { media } : {}),
      },
    ];
  });
  const activeIds = new Set(activeAnnotations.map((a) => a.id));
  const preservedUnbound = pendingUnboundAnnotations
    .filter((a) => !activeIds.has(a.id))
    .map((a) => clonePlain(a));
  const savedAnnotations: SavedAnnotationRecord[] = [...activeAnnotations, ...preservedUnbound];
  const savedVectors: SavedVectorRecord[] = vectors.map((v) => ({
    name: v.name,
    format: v.format,
    crs: v.crs,
    visible: v.visible,
    overlay: v.overlay,
    projectToGaussian: v.projectToGaussian,
    projectionMode: v.projectionMode,
    coordLabelMode: v.coordLabelMode,
    coordFormat: v.coordFormat,
    sideLabel: v.labelLeaderMode === 'side',
    sideLabelOffset: v.sideLabelOffset,
    labelLeaderMode: v.labelLeaderMode,
    poleHeight: v.poleHeight,
    showLineLabels: v.showLineLabels,
    showTowerFrames: v.showTowerFrames,
    showFrameCorners: v.showFrameCorners,
    showOuterAuxPoints: v.showOuterAuxPoints,
    heightOffset: Number.isFinite(v.heightOffset) ? v.heightOffset : 0,
    clampFrameToSlope: v.clampFrameToSlope,
    elevationFileName: v.elevationFileName,
    elevationSummary: v.elevationSummary,
    towerOverrides: sanitizeTowerOverrides(toRaw(v.towerOverrides)),
    data: sanitizeVectorDataForSave(toRaw(v.data)),
  }));
  return {
    schemaVersion: 1,
    id: activeSceneId.value || `scene-${Date.now()}`,
    name:
      name.trim() ||
      [...cleanLayers.map((l) => l.name), ...savedVectors.map((v) => v.name)].join(' + ') ||
      '未命名场景',
    savedAt: Date.now(),
    base: base ? clonePlain(base) : undefined,
    settings: {
      gaussianToneMapping: gaussianToneMapping.value,
      exposure: exposure.value,
      gaussianAntiAlias: gaussianAntiAlias.value,
      gaussianAntiAliasFilterSize: gaussianAntiAliasFilterSize.value,
      alphaClipForward: alphaClipForward.value,
      viewerBackground: viewerBackground.value,
      contrast: contrast.value,
      saturation: saturation.value,
      highlights: highlights.value,
      shadows: shadows.value,
      sharpness: sharpness.value,
      cameraFov: cameraFov.value,
      shUpdateAngle: shUpdateAngle.value,
      minPixelSize: minPixelSize.value,
      highPrecisionBuffer: highPrecisionBuffer.value,
      radialSorting: radialSorting.value,
      nativeResolution: nativeResolution.value,
      renderQuality: renderQuality.value,
      showGrid: showGrid.value,
      showAxes: showAxes.value,
      projection: projectionMode.value,
      labelMaxDist: vectorLabelMaxDist.value,
    },
    map: {
      visible: parentVisible.value,
      imagery: mapOptions.imagery,
      labels: mapOptions.labels,
      dem: mapOptions.dem,
      lng: lng.value,
      lat: lat.value,
      altitude: altitude.value,
    },
    sceneSections: normalizeSectionsForSave(toRaw(sceneTarget.sections)),
    layers: cleanLayers,
    vectors: savedVectors.length ? savedVectors : undefined,
    annotations: savedAnnotations.length ? savedAnnotations : undefined,
  };
}
function openSaveSceneDialog() {
  if (sceneMenu.value) sceneMenu.value.open = false;
  const ready = layers.filter((l) => !l.loading);
  if (!ready.length && !vectors.length) {
    showNotice('请先加载至少一个模型或矢量图层再保存场景');
    return;
  }
  const existing = recentScenes.value.find((s) => s.id === activeSceneId.value);
  saveDialog.name = existing?.name || [...ready.map((l) => l.name), ...vectors.map((v) => v.name)].join(' + ');
  saveDialog.open = true;
}
async function confirmSaveScene(alsoExport: boolean) {
  if (saveDialog.busy) return;
  saveDialog.busy = true;
  try {
    const record = buildCurrentSceneRecord(saveDialog.name);
    activeSceneId.value = record.id;
    const mediaHandles = annotationsRef.value?.exportMediaHandles() ?? [];
    if (mediaHandles.length) {
      try {
        await saveAnnotationMediaHandles(mediaHandles);
      } catch (handleErr) {
        console.warn('保存标注媒体文件句柄失败：', handleErr);
      }
    }
    try {
      recentScenes.value = await saveSceneRecord(record);
    } catch {
      const portable: SavedSceneRecord = { ...record, layers: record.layers.map(({ handle: _h, ...rest }) => rest) };
      recentScenes.value = await saveSceneRecord(portable);
    }
    if (alsoExport) downloadSceneConfig(record, props.gimMode ? '.gim-scene.json' : '.scene.json');
    saveDialog.open = false;
    const missingHandles = record.layers.filter((l) => !l.handle).length;
    showNotice(
      alsoExport
        ? `已保存并导出场景「${record.name}」`
        : missingHandles
          ? `已保存场景「${record.name}」（有 ${missingHandles} 个模型下次需重新定位）`
          : `已保存场景「${record.name}」`,
    );
  } catch (error) {
    message.value = '保存场景失败：' + String(error);
  } finally {
    saveDialog.busy = false;
  }
}
function triggerImportSceneConfig() {
  if (sceneMenu.value) sceneMenu.value.open = false;
  sceneConfigPicker.value?.click();
}
async function handleImportSceneConfig(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = '';
  if (!file) return;
  try {
    const text = await file.text();
    const parsed = parseSceneConfig(text);
    const hydrated = await attachStoredHandles(parsed);
    await openSavedScene(hydrated);
  } catch (error) {
    message.value = '导入场景配置失败：' + String(error);
  }
}
async function resolveLayerFilesFromHandle(
  record: SavedLayerRecord,
): Promise<{ files: File[]; paths: string[]; handle: PickedHandle } | null> {
  const handle = record.handle ? (toRaw(record.handle) as PickedHandle) : undefined;
  if (!handle) return null;
  const ok = await ensureHandlePermission(handle);
  if (!ok) return null;
  try {
    if (handle.kind === 'directory') {
      return { files: [], paths: [], handle: markRaw(handle) };
    }
    const file = await handle.getFile();
    return { files: [file], paths: [file.name], handle: markRaw(handle) };
  } catch {
    return null;
  }
}
async function resolveMediaFileFromHandle(
  handle?: PickedFileHandle,
): Promise<{ file: File; handle: PickedFileHandle } | null> {
  const rawHandle = handle ? (toRaw(handle) as PickedFileHandle) : undefined;
  if (!rawHandle) return null;
  const ok = await ensureHandlePermission(rawHandle);
  if (!ok) return null;
  try {
    const file = await rawHandle.getFile();
    return { file: markRaw(file), handle: markRaw(rawHandle) };
  } catch {
    return null;
  }
}
async function openSavedScene(record: SavedSceneRecord) {
  if (sceneMenu.value) sceneMenu.value.open = false;
  historyScenesOpen.value = false;
  if (layers.some((l) => l.loading)) {
    showNotice('请等待当前模型加载完成后再切换场景');
    return;
  }
  modelLoading.value = { title: `正在打开场景「${record.name}」`, detail: '正在读取本地文件授权…' };
  const items: PendingLayerLink[] = await Promise.all(
    record.layers.map(async (layerRec, idx) => {
      const resolved = await resolveLayerFilesFromHandle(layerRec);
      return {
        layerIndex: idx,
        record: layerRec,
        files: resolved?.files,
        paths: resolved?.paths,
        handle: resolved?.handle,
        ready: Boolean(resolved),
      };
    }),
  );
  const localMediaRefs: { mediaId: string; kind: AnnotationMediaKind; name: string; annotationTitle: string }[] = [];
  const seenMediaIds = new Set<string>();
  for (let annIdx = 0; annIdx < (record.annotations?.length ?? 0); annIdx++) {
    const ann = record.annotations![annIdx];
    const annTitle = ann.title?.trim() || `标注 ${annIdx + 1}`;
    for (const m of ann.media ?? []) {
      if (m.sourceType !== 'local-handle' || !m.id || seenMediaIds.has(m.id)) continue;
      seenMediaIds.add(m.id);
      localMediaRefs.push({
        mediaId: m.id,
        kind: m.kind,
        name: m.name,
        annotationTitle: annTitle,
      });
    }
  }
  const storedMediaHandles = localMediaRefs.length
    ? await getAnnotationMediaHandles(localMediaRefs.map((m) => ({ id: m.mediaId, name: m.name })))
    : new Map<string, PickedFileHandle>();
  const mediaItems: PendingMediaLink[] = await Promise.all(
    localMediaRefs.map(async (refItem) => {
      const handle = storedMediaHandles.get(refItem.mediaId);
      const resolved = await resolveMediaFileFromHandle(handle);
      return {
        ...refItem,
        handle: resolved?.handle ?? (handle ? markRaw(handle) : undefined),
        file: resolved?.file,
        ready: Boolean(resolved),
      };
    }),
  );
  if (items.every((item) => item.ready) && mediaItems.every((m) => m.ready)) {
    await loadSceneWithItems(record, items, mediaItems);
  } else {
    modelLoading.value = null;
    relinkDialog.scene = record;
    relinkDialog.items = items;
    relinkDialog.mediaItems = mediaItems;
    relinkDialog.open = true;
  }
}
async function authorizeMissingMedia(index: number) {
  const item = relinkDialog.mediaItems[index];
  if (!item?.handle) return;
  try {
    const resolved = await resolveMediaFileFromHandle(toRaw(item.handle) as PickedFileHandle);
    if (resolved) {
      item.file = resolved.file;
      item.handle = resolved.handle;
      item.ready = true;
    } else {
      item.handle = undefined;
      showNotice('未能授权读取原媒体文件（可能已移动或未允许），请点击重新选择');
    }
  } catch (error) {
    message.value = String(error);
  }
}
async function linkMissingMedia(index: number) {
  const item = relinkDialog.mediaItems[index];
  if (!item) return;
  try {
    const picked = await pickLocalMediaFiles(item.kind);
    if (!picked.length) return;
    const first = picked[0];
    item.file = markRaw(first.file);
    item.handle = first.handle ? markRaw(first.handle) : undefined;
    item.name = first.file.name || item.name;
    item.ready = true;
    if (first.handle) {
      void saveAnnotationMediaHandles([{ id: item.mediaId, handle: toRaw(first.handle), name: item.name }]).catch(() => {
        // Ignore IndexedDB persistence failure
      });
    }
  } catch (error) {
    message.value = String(error);
  }
}
async function authorizeMissingLayer(index: number) {
  const item = relinkDialog.items[index];
  if (!item?.record.handle) return;
  try {
    const resolved = await resolveLayerFilesFromHandle(item.record);
    if (resolved) {
      item.files = resolved.files;
      item.paths = resolved.paths;
      item.handle = resolved.handle;
      item.ready = true;
    } else {
      item.record = { ...item.record, handle: undefined };
      showNotice('未能授权读取原文件（可能已移动或未允许），请点击重新选择');
    }
  } catch (error) {
    message.value = String(error);
  }
}
async function linkMissingLayer(index: number) {
  const item = relinkDialog.items[index];
  if (!item) return;
  try {
    if (item.record.kind === 'directory') {
      const handle = await pickDirectoryHandle(() => showNotice('当前浏览器不支持目录句柄选择'));
      if (!handle) return;
      item.files = [];
      item.paths = [];
      item.handle = handle;
      item.ready = true;
    } else {
      const isGim = item.record.kind === 'gim';
      const picked = await pickFile(
        isGim
          ? { description: 'GIM 模型文件', extensions: ['.gim'] }
          : { description: '高斯 / 点云模型文件', extensions: ['.ply', '.spz', '.sog', '.zip', '.las', '.laz'] },
        () => showNotice('请使用支持本地文件句柄的浏览器'),
      );
      if (!picked) return;
      item.files = [picked.file];
      item.paths = [picked.file.name];
      item.handle = picked.handle;
      item.ready = true;
    }
  } catch (error) {
    message.value = String(error);
  }
}
async function confirmRelinkAndLoad() {
  if (!relinkDialog.scene || relinkDialog.busy) return;
  const readyItems = relinkDialog.items.filter((i) => i.ready && isLoadableLayerItem(i));
  if (relinkDialog.items.length > 0 && !readyItems.length) {
    showNotice('请至少定位一个模型文件');
    return;
  }
  relinkDialog.busy = true;
  const scene = relinkDialog.scene;
  const mediaItems = relinkDialog.mediaItems.map((m) => ({
    ...m,
    handle: m.handle ? (toRaw(m.handle) as PickedFileHandle) : undefined,
  }));
  try {
    relinkDialog.open = false;
    await loadSceneWithItems(scene, readyItems, mediaItems);
  } finally {
    relinkDialog.busy = false;
  }
}
async function loadSceneWithItems(
  record: SavedSceneRecord,
  items: PendingLayerLink[],
  mediaItems: PendingMediaLink[] = [],
) {
  stopAlignTool();
  stopMeasureTool();
  measurementsRef.value?.clearAll();
  annotationsRef.value?.clearMarks();
  transformOpen.value = false;
  layerClipOpen.value = false;
  for (const existing of [...layers]) {
    viewer?.removeLayer(existing.id);
    releaseLayer(existing.id);
  }
  layers.splice(0, layers.length);
  pending = Promise.resolve();
  for (const existingVector of [...vectors]) {
    viewer?.removeLayer(existingVector.id);
  }
  vectors.splice(0, vectors.length);
  selectedId.value = 0;
  sceneTarget.sections = [];
  sceneTarget.activeSection = undefined;
  viewer?.setSections(0, []);
  if (record.base) {
    rememberBase(clonePlain(record.base));
  } else {
    base = undefined;
    hasBase.value = false;
  }
  activeSceneId.value = record.id;
  const indexToLayerId = new Map<number, number>();
  const nameToLayerId = new Map<string, number>();
  const loadableItems = items.filter((it) => isLoadableLayerItem(it));
  sceneLoadingTitle.value = `正在打开场景「${record.name}」`;
  try {
  for (let itemIdx = 0; itemIdx < loadableItems.length; itemIdx++) {
    const item = loadableItems[itemIdx];
    sceneLoadingTitle.value = `正在打开场景「${record.name}」（${itemIdx + 1}/${loadableItems.length}）`;
    modelLoading.value = {
      title: sceneLoadingTitle.value,
      detail: `正在准备 ${item.record.fileName}…`,
    };
    const isDir = item.record.kind === 'directory';
    const rawHandle = item.handle ? (toRaw(item.handle) as PickedHandle) : undefined;
    const source: LayerSource = {
      kind: item.record.kind,
      fileName: item.record.fileName,
      handle: rawHandle,
    };
    const beforeIds = new Set(layers.map((l) => l.id));
    await open(item.files ?? [], isDir, item.paths ?? (item.files ?? []).map((f) => f.name), undefined, false, {
      directoryHandle: isDir && item.handle?.kind === 'directory' ? item.handle : undefined,
      source,
      preset: clonePlain({ ...item.record, handle: undefined }),
    });
    const created = layers.find((l) => !beforeIds.has(l.id));
    if (created && viewer?.loaded(created.id)) {
      indexToLayerId.set(item.layerIndex, created.id);
      if (!nameToLayerId.has(item.record.name)) nameToLayerId.set(item.record.name, created.id);
    }
  }
  if (record.vectors?.length && viewer) {
    modelLoading.value = {
      title: `正在打开场景「${record.name}」`,
      detail: `正在恢复 ${record.vectors.length} 个矢量图层…`,
    };
    for (const vecRec of record.vectors) {
      const data = sanitizeVectorDataForSave(vecRec.data);
      const firstShape = data.features[0]?.shapes[0];
      const firstPoint = firstShape?.rings[0]?.[0];
      if (!firstShape || !firstPoint) continue;
      const origin: GeoOrigin =
        base ?? {
          epsg: 4326,
          offset: mapLoaded.value
            ? [lng.value, lat.value, altitude.value]
            : [firstPoint[0], firstPoint[1], firstShape.mode === '绝对高度' ? firstPoint[2] : 0],
        };
      const id = nextLayerId++;
      const restoredTowerOverrides = sanitizeTowerOverrides(vecRec.towerOverrides) ?? {};
      const vecOptions = {
        projectToGaussian: vecRec.projectionMode !== 'off',
        projectionMode: vecRec.projectionMode,
        coordLabelMode: vecRec.coordLabelMode,
        coordFormat: vecRec.coordFormat,
        sideLabel: vecRec.sideLabel,
        sideLabelOffset: vecRec.sideLabelOffset,
        labelLeaderMode: vecRec.labelLeaderMode ?? (vecRec.sideLabel ? 'side' : 'above'),
        poleHeight: vecRec.poleHeight ?? 1.5,
        showLineLabels: vecRec.showLineLabels,
        showTowerFrames: vecRec.showTowerFrames ?? false,
        showFrameCorners: vecRec.showFrameCorners ?? false,
        showOuterAuxPoints: vecRec.showOuterAuxPoints ?? false,
        heightOffset: vecRec.heightOffset ?? 0,
        clampFrameToSlope: vecRec.clampFrameToSlope ?? false,
        towerOverrides: { ...restoredTowerOverrides },
      };
      try {
        await viewer.addVector(id, data, origin, vecOptions);
        if (!base) rememberBase(origin);
        viewer.visible(id, vecRec.visible);
        viewer.setVectorOverlay(id, vecRec.overlay);
        const towerInfo = viewer.getVectorTowers(id);
        vectors.push({
          id,
          name: vecRec.name,
          format: vecRec.format,
          crs: vecRec.crs,
          visible: vecRec.visible,
          overlay: vecRec.overlay,
          projectToGaussian: vecOptions.projectToGaussian,
          projectionMode: vecOptions.projectionMode,
          coordLabelMode: vecOptions.coordLabelMode,
          coordFormat: vecOptions.coordFormat,
          sideLabel: vecOptions.sideLabel,
          sideLabelOffset: vecOptions.sideLabelOffset,
          labelLeaderMode: vecOptions.labelLeaderMode,
          poleHeight: vecOptions.poleHeight,
          showLineLabels: vecOptions.showLineLabels,
          showTowerFrames: vecOptions.showTowerFrames,
          showFrameCorners: vecOptions.showFrameCorners,
          showOuterAuxPoints: vecOptions.showOuterAuxPoints,
          heightOffset: vecOptions.heightOffset,
          clampFrameToSlope: vecOptions.clampFrameToSlope,
          elevationFileName: vecRec.elevationFileName,
          elevationSummary: vecRec.elevationSummary,
          towerOverrides: restoredTowerOverrides,
          isTowerList: towerInfo.isTowerList,
          towers: towerInfo.items,
          towersExpanded: true,
          towerSearch: '',
          projecting: false,
          heights: [...new Set(data.features.flatMap((f) => f.shapes.map((s) => s.mode)))].join('、'),
          features: data.features.map((f) => ({ name: f.name, attributes: f.attributes })),
          origin,
          rawData: markRaw(data),
          data: markRaw(data),
        });
      } catch (error) {
        console.warn('恢复矢量图层失败：', vecRec.name, error);
      }
    }
  }
  pendingUnboundAnnotations = [];
  if (record.annotations?.length) {
    const stableIdToLayerId = new Map<string, number>();
    record.layers.forEach((l, idx) => {
      const loadedId = indexToLayerId.get(idx);
      if (l.layerId && loadedId !== undefined) stableIdToLayerId.set(l.layerId, loadedId);
    });
    const unbound: SavedAnnotationRecord[] = [];
    const restored: AnnotationMarkData[] = record.annotations.flatMap((ann) => {
      const modelId =
        (ann.layerId ? stableIdToLayerId.get(ann.layerId) : undefined) ??
        indexToLayerId.get(ann.layerIndex) ??
        (ann.layerName ? nameToLayerId.get(ann.layerName) : undefined);
      if (modelId === undefined) {
        unbound.push(clonePlain(ann));
        return [];
      }
      return [
        {
          id: ann.id,
          modelId,
          point: [...ann.point] as [number, number, number],
          title: ann.title,
          content: ann.content,
          showTitle: ann.showTitle,
          showCoords: ann.showCoords,
          showContent: ann.showContent,
          showMedia: ann.showMedia !== false,
          visible: ann.visible !== false,
          color: ann.color || '#057894',
          media: sanitizeAnnotationMedia(ann.media) ?? [],
        },
      ];
    });
    pendingUnboundAnnotations = unbound;
    if (restored.length) {
      await nextTick();
      const preResolvedHandles = new Map<string, PickedFileHandle>();
      const preResolvedFiles = new Map<string, File>();
      for (const item of mediaItems) {
        if (item.handle) preResolvedHandles.set(item.mediaId, item.handle);
        if (item.file) preResolvedFiles.set(item.mediaId, item.file);
      }
      const missingQueries = restored.flatMap((m) =>
        m.media
          .filter((item) => item.sourceType === 'local-handle' && !preResolvedFiles.has(item.id) && !preResolvedHandles.has(item.id))
          .map((item) => ({ id: item.id, name: item.name })),
      );
      if (missingQueries.length) {
        const fetched = await getAnnotationMediaHandles(missingQueries);
        for (const [id, handle] of fetched) preResolvedHandles.set(id, handle);
      }
      annotationsRef.value?.restoreMarks(
        restored,
        preResolvedHandles.size ? preResolvedHandles : undefined,
        preResolvedFiles.size ? preResolvedFiles : undefined,
      );
    }
  }
  if (record.settings) {
    if (record.settings.gaussianToneMapping !== undefined) {
      const savedTone = record.settings.gaussianToneMapping;
      const mode: GaussianToneMapping =
        typeof savedTone === 'boolean' ? (savedTone ? 'aces' : 'none') : savedTone;
      gaussianToneMapping.value = mode;
      viewer?.setGaussianToneMapping(mode);
    }
    if (record.settings.exposure !== undefined) {
      exposure.value = record.settings.exposure;
      viewer?.setExposure(record.settings.exposure);
    }
    if (record.settings.gaussianAntiAlias !== undefined) {
      gaussianAntiAlias.value = record.settings.gaussianAntiAlias;
      viewer?.setGaussianAntiAlias(record.settings.gaussianAntiAlias);
    }
    if (record.settings.gaussianAntiAliasFilterSize !== undefined) {
      gaussianAntiAliasFilterSize.value = record.settings.gaussianAntiAliasFilterSize;
      viewer?.setGaussianAntiAliasFilterSize(record.settings.gaussianAntiAliasFilterSize);
    }
    if (record.settings.alphaClipForward !== undefined) {
      alphaClipForward.value = record.settings.alphaClipForward;
      viewer?.setAlphaClipForward(record.settings.alphaClipForward);
    }
    if (record.settings.viewerBackground) {
      viewerBackground.value = record.settings.viewerBackground;
      viewer?.setViewerBackground(record.settings.viewerBackground);
    }
    if (record.settings.contrast !== undefined) contrast.value = record.settings.contrast;
    if (record.settings.saturation !== undefined) saturation.value = record.settings.saturation;
    if (record.settings.highlights !== undefined) highlights.value = record.settings.highlights;
    if (record.settings.shadows !== undefined) shadows.value = record.settings.shadows;
    if (record.settings.sharpness !== undefined) sharpness.value = record.settings.sharpness;
    viewer?.setColorGrading({
      contrast: contrast.value,
      saturation: saturation.value,
      highlights: highlights.value,
      shadows: shadows.value,
      sharpness: sharpness.value,
    });
    if (record.settings.cameraFov !== undefined) {
      cameraFov.value = record.settings.cameraFov;
      viewer?.setCameraFov(record.settings.cameraFov);
    }
    if (record.settings.shUpdateAngle !== undefined) {
      shUpdateAngle.value = record.settings.shUpdateAngle;
      viewer?.setShUpdateAngle(record.settings.shUpdateAngle);
    }
    if (record.settings.minPixelSize !== undefined) {
      minPixelSize.value = record.settings.minPixelSize;
      viewer?.setMinPixelSize(record.settings.minPixelSize);
    }
    if (record.settings.highPrecisionBuffer !== undefined) {
      highPrecisionBuffer.value = record.settings.highPrecisionBuffer;
      viewer?.setHighPrecisionBuffer(record.settings.highPrecisionBuffer);
    }
    if (record.settings.radialSorting !== undefined) {
      radialSorting.value = record.settings.radialSorting;
      viewer?.setRadialSorting(record.settings.radialSorting);
    }
    if (record.settings.nativeResolution !== undefined) {
      nativeResolution.value = record.settings.nativeResolution;
      viewer?.setNativeResolution(record.settings.nativeResolution);
    }
    if (record.settings.renderQuality && renderQualities[record.settings.renderQuality]) {
      renderQuality.value = record.settings.renderQuality;
      applyBudgetMillion(Math.round(renderQualities[record.settings.renderQuality].budget / 10_000));
    }
    if (record.settings.showGrid !== undefined) {
      showGrid.value = record.settings.showGrid;
      if (viewer) viewer.showGrid = record.settings.showGrid;
    }
    if (record.settings.showAxes !== undefined) {
      showAxes.value = record.settings.showAxes;
      if (viewer) viewer.showAxes = record.settings.showAxes;
    }
    if (record.settings.projection) {
      projectionMode.value = record.settings.projection;
      viewer?.projection(record.settings.projection === 'ortho');
    }
    if (record.settings.labelMaxDist !== undefined) {
      vectorLabelMaxDist.value = record.settings.labelMaxDist;
      viewer?.setVectorLabelMaxDist(record.settings.labelMaxDist);
    }
  }
  if (record.map) {
    parentVisible.value = record.map.visible;
    mapOptions.imagery = record.map.imagery;
    mapOptions.labels = record.map.labels;
    mapOptions.dem = record.map.dem;
    if (record.map.lng !== undefined) lng.value = record.map.lng;
    if (record.map.lat !== undefined) lat.value = record.map.lat;
    if (record.map.altitude !== undefined) altitude.value = record.map.altitude;
    if (configured.value && (mapLoaded.value || hasVisibleMapLayer())) void applyMap();
  }
  sceneTarget.sections = normalizeSectionsForSave(record.sceneSections || []);
  for (const s of sceneTarget.sections) if (s.id >= nextSectionId) nextSectionId = s.id + 1;
  viewer?.setSections(0, sceneTarget.sections);
  const updated: SavedSceneRecord = {
    schemaVersion: 1,
    id: record.id,
    name: record.name,
    savedAt: Date.now(),
    base: record.base ? clonePlain(record.base) : undefined,
    settings: record.settings ? clonePlain(record.settings) : undefined,
    map: record.map ? clonePlain(record.map) : undefined,
    sceneSections: normalizeSectionsForSave(record.sceneSections || []),
    layers: record.layers.map((l, idx) => {
      const { handle: prevHandle, ...rest } = l;
      const nextHandle = items.find((it) => it.layerIndex === idx)?.handle ?? prevHandle;
      return {
        ...clonePlain(rest),
        handle: nextHandle ? (toRaw(nextHandle) as PickedHandle) : undefined,
      };
    }),
    vectors: record.vectors?.length
      ? record.vectors.map((v) => ({ ...clonePlain(v), data: sanitizeVectorDataForSave(v.data) }))
      : undefined,
    annotations: record.annotations?.length ? clonePlain(record.annotations) : undefined,
  };
  try {
    recentScenes.value = await saveSceneRecord(updated);
  } catch {
    // Ignore IDB update failure on read-only environments
  }
  viewer?.fit();
  showNotice(`已加载场景「${record.name}」`);
  } finally {
    sceneLoadingTitle.value = '';
    modelLoading.value = null;
  }
}
async function removeRecentScene(id: string) {
  try {
    recentScenes.value = await deleteSceneRecord(id);
    if (activeSceneId.value === id) activeSceneId.value = undefined;
  } catch (error) {
    message.value = String(error);
  }
}
function exportRecentScene(record: SavedSceneRecord) {
  downloadSceneConfig(record, props.gimMode ? '.gim-scene.json' : '.scene.json');
  showNotice(`已导出场景配置「${record.name}」`);
}
function formatSceneTime(ts: number): string {
  const d = new Date(ts);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
onUnmounted(() => {
  discovery?.abort();
  clearTimeout(limitTimer);
  lifetime.abort();
  controls?.destroy();
  viewer?.destroy();
  for (const id of resources.keys()) releaseLayer(id);
});
</script>
<template>
  <main ref="viewport" class="viewer" :class="{'gim-view':gimMode}" @dragover.prevent @drop.prevent="drop">
    <canvas @pointerdown="onCanvasPointerDown" @pointermove="hoverAlignSnap" @pointerleave="align.hover=undefined; semanticDraw.hover=undefined" @pointerup="pickPart" @pointercancel="onCanvasPointerCancel" ref="canvas" tabindex="0" aria-label="高斯浏览场景" />
    <div class="bars">
      <div class="bar primary">
        <nav aria-label="当前位置"><RouterLink to="/">高斯视界</RouterLink><span aria-hidden="true">›</span><b>{{gimMode?'高斯·GIM':'高斯浏览'}}</b></nav>
        <details ref="menu" class="load" @keydown.esc="event => onMenuEsc(menu, event)"
          @focusout="event => { if (menu && !menu.contains(event.relatedTarget as Node)) menu.open = false; }">
          <summary><ViewerIcon name="folder" />加载模型<ViewerIcon name="down" /></summary>
          <div class="choices">
            <button v-if="gimMode" @click="chooseGim">加载 GIM 模型</button>
            <button @click="choose(false)">加载模型文件（PLY／SPZ／SOG／LAS／COPC）</button>
            <button @click="choose(true)">加载目录（流式 SOG／LCC／LCC2）</button>
            <button @click="chooseVector">加载 KML／KMZ／SHP</button>
            <button v-if="gimMode" @click="chooseSemanticJson">加载语义单体（JSON）</button>
          </div>
        </details>
        <details ref="sceneMenu" class="load scene-menu" @keydown.esc="event => onMenuEsc(sceneMenu, event)"
          @focusout="event => { if (sceneMenu && !sceneMenu.contains(event.relatedTarget as Node)) sceneMenu.open = false; }">
          <summary><ViewerIcon name="layers" />场景<ViewerIcon name="down" /></summary>
          <div class="choices scene-choices">
            <button :disabled="!layers.some(l => !l.loading) && !vectors.length" @click="openSaveSceneDialog">保存当前场景</button>
            <button @click="triggerImportSceneConfig">导入场景配置 (.json)</button>
            <div class="scene-sep">最近场景</div>
            <div v-if="!recentScenes.length" class="scene-empty">暂无已保存的最近场景</div>
            <div v-else class="scene-list">
              <div v-for="scene in visibleRecentScenes" :key="scene.id" class="scene-item" :class="{ current: scene.id === activeSceneId }">
                <button type="button" class="scene-open" @click="openSavedScene(scene)" :title="[...scene.layers.map(l => l.fileName), ...(scene.vectors ?? []).map(v => v.name)].join(' + ')">
                  <span class="scene-name">{{ scene.name }}</span>
                  <small>{{ scene.layers.length }} 个模型{{ scene.vectors?.length ? ` · ${scene.vectors.length} 个矢量` : '' }}{{ scene.annotations?.length ? ` · ${scene.annotations.length} 条标注` : '' }} · {{ formatSceneTime(scene.savedAt) }}</small>
                </button>
                <button type="button" class="scene-act" title="导出配置文件 (.json)" @click.stop="exportRecentScene(scene)">导出</button>
                <button type="button" class="scene-act danger" title="从最近场景移除" @click.stop="removeRecentScene(scene.id)">×</button>
              </div>
            </div>
            <button v-if="extraRecentScenesCount > 0" type="button" class="scene-more" @click="openHistoryScenesDialog">
              更多（还有 {{ extraRecentScenesCount }} 条）
            </button>
          </div>
        </details>
        <button v-if="gimMode" type="button" title="基于已配准 GIM 与原始 PLY 异步生成高斯语义单体" @click="semanticGenOpen = true">单体语义化</button>
        <details v-if="gimMode && semanticLayer" ref="semanticExportMenu" class="load sem-export-menu" @keydown.esc="event => onMenuEsc(semanticExportMenu, event)"
          @focusout="event => { if (semanticExportMenu && !semanticExportMenu.contains(event.relatedTarget as Node)) semanticExportMenu.open = false; }">
          <summary>导出语义<ViewerIcon name="down" /></summary>
          <div class="choices sem-export-panel">
            <div class="sem-export-scope">
              <button type="button" :class="{ active: semanticExportScope === 'all' }" @click="semanticExportScope = 'all'">全站</button>
              <button type="button" :class="{ active: semanticExportScope === 'bay' }" :disabled="!semanticActiveBay" @click="semanticExportScope = 'bay'">当前间隔</button>
              <button type="button" :class="{ active: semanticExportScope === 'selected' }" :disabled="semanticSelectedId === undefined" @click="semanticExportScope = 'selected'">当前设备</button>
            </div>
            <button type="button" @click="handleSemanticExport('xlsx')">Excel (.xlsx) · 台账复核与回导</button>
            <button type="button" @click="handleSemanticExport('csv')">CSV (.csv) · 扁平数据交换</button>
            <button type="button" @click="handleSemanticExport('json')">JSON (.json) · 完整语义与 OBB</button>
            <button type="button" @click="handleSemanticExport('xml')">XML (.xml) · 巡视点位模型</button>
            <div class="scene-sep">台账回填</div>
            <button type="button" @click="triggerImportReviewXlsx">导入 Excel (.xlsx) 回填更新</button>
          </div>
        </details>
      </div>
      <div v-if="gimMode && (semanticDraw.active || editingSemanticSubVolume)" class="sem-draw-dock" role="region" aria-label="语义框绘制与编辑工具条">
        <div class="bar sem-draw-bar">
          <template v-if="semanticDraw.active">
            <span class="sem-draw-title">补绘 · {{ semanticDraw.pointName }}</span>
            <i class="divider" aria-hidden="true" />
            <div class="sem-draw-modes" role="group" aria-label="绘制方式">
              <button type="button" :class="{ on: semanticDraw.mode === 'diagonal' }" @click="setSemanticDrawMode('diagonal')">对角线</button>
              <button type="button" :class="{ on: semanticDraw.mode === 'three-point' }" @click="setSemanticDrawMode('three-point')">三点拉伸</button>
            </div>
            <span class="sem-draw-step">{{ semanticDrawStepText }}</span>
            <button type="button" class="sem-draw-act primary" :disabled="semanticDraw.points.length < 1" @click="applySemanticManualDims(true)">完成确认</button>
            <button type="button" class="sem-draw-act danger" @click="cancelSemanticSubDraw">取消</button>
          </template>
          <template v-else-if="editingSemanticSubVolume">
            <span class="sem-draw-title">编辑 · {{ editingSemanticSubVolume.name }}</span>
            <i class="divider" aria-hidden="true" />
            <span class="sem-draw-step">拖拽箭头平移 · 圆环旋转 · 面柄推拉</span>
            <button type="button" class="sem-draw-act" @click="startSemanticSubDraw(editingSemanticSubVolume.name)">重绘</button>
            <button type="button" class="sem-draw-act primary" @click="finishSemanticSubEdit">完成确认</button>
          </template>
        </div>
        <div v-if="(semanticDraw.active && semanticDraw.points.length >= 1) || (!semanticDraw.active && editingSemanticSubVolume)" class="sem-draw-dims">
          <label><span>长</span><input v-model.number="semanticDraw.dims.x" type="number" min="0.05" max="100" step="0.01" @input="applySemanticManualDims(false)" @keydown.enter.prevent="applySemanticManualDims(true)" /><em>m</em></label>
          <label><span>宽</span><input v-model.number="semanticDraw.dims.y" type="number" min="0.05" max="100" step="0.01" @input="applySemanticManualDims(false)" @keydown.enter.prevent="applySemanticManualDims(true)" /><em>m</em></label>
          <label><span>高</span><input v-model.number="semanticDraw.dims.z" type="number" min="0.05" max="100" step="0.01" @input="applySemanticManualDims(false)" @keydown.enter.prevent="applySemanticManualDims(true)" /><em>m</em></label>
          <button v-if="semanticDraw.active" type="button" class="sem-draw-apply" @click="applySemanticManualDims(true)">确认生成</button>
        </div>
      </div>
      <div class="bar tools" role="group" aria-label="视图与面板">
        <button title="回中" @click="viewer?.fit()"><ViewerIcon name="center" />回中</button>
        <label class="projection"><ViewerIcon name="cube" /><select aria-label="视图" v-model="projectionMode"><option value="perspective">透视</option><option value="ortho">轴测</option></select></label>
        <i class="divider" aria-hidden="true" />
        <button :aria-expanded="managerTab === 'annotations'" @click="toggleManagerTab('annotations')">标注</button>
        <details ref="measureMenu" class="load measure-menu" @keydown.esc="event => onMenuEsc(measureMenu, event)"
          @focusout="event => { if (measureMenu && !measureMenu.contains(event.relatedTarget as Node)) measureMenu.open = false; }">
          <summary :class="{ 'measure-active': Boolean(measureMode) }" title="场景测量工具（距离测量、面积测量、标高查询）">
            <ViewerIcon name="ruler" />{{ measureButtonLabel }}<ViewerIcon name="down" />
          </summary>
          <div class="choices measure-choices">
            <button type="button" :class="{ active: measureMode === 'distance' }" @click="selectMeasureMode('distance')">
              <span>距离测量</span><small v-if="measureMode === 'distance'">✓</small>
            </button>
            <button type="button" :class="{ active: measureMode === 'area' }" @click="selectMeasureMode('area')">
              <span>面积测量</span><small v-if="measureMode === 'area'">✓</small>
            </button>
            <button type="button" :class="{ active: measureMode === 'elevation' }" @click="selectMeasureMode('elevation')">
              <span>标高查询</span><small v-if="measureMode === 'elevation'">✓</small>
            </button>
            <template v-if="measureMode || measureCount > 0">
              <div class="measure-menu-sep" aria-hidden="true" />
              <button type="button" @click="measureMenu && (measureMenu.open = false); toggleManagerTab('measurements')">
                测量面板{{ measureCount > 0 ? `（${measureCount}）` : '' }}
              </button>
              <button v-if="measureCount > 0" type="button" class="danger" @click="clearMeasurements">
                清空测量（{{ measureCount }}）
              </button>
              <button v-if="measureMode" type="button" @click="measureMenu && (measureMenu.open = false); stopMeasureTool()">
                退出测量
              </button>
            </template>
          </div>
        </details>
        <button :aria-expanded="panel === 'clip'" @click="togglePanel('clip')"><ViewerIcon name="clip" />剖切</button>
        <button :aria-expanded="panel === 'map'" @click="togglePanel('map')"><ViewerIcon name="map" />地图</button>
        <button :aria-expanded="layersOpen" @click="layersOpen = !layersOpen"><ViewerIcon name="layers" />图层</button>
        <i class="divider" aria-hidden="true" />
        <button
          type="button"
          class="speed-scrub-btn"
          :class="{ dragging: speedDragging }"
          title="按住左右拖拽调速 · 滚轮微调 · 双击复位 · 键盘 +/-"
          @pointerdown="onSpeedPointerDown"
          @pointermove="onSpeedPointerMove"
          @pointerup="onSpeedPointerUp"
          @pointercancel="onSpeedPointerUp"
          @wheel.prevent="onSpeedWheel"
          @dblclick="resetNavSpeed"
        >
          <span class="scrub-arrow" aria-hidden="true">‹</span>
          <span class="speed-text">速度 <b class="speed-val">{{ formatSpeedFactor(navSpeedFactor) }}</b></span>
          <span class="scrub-arrow" aria-hidden="true">›</span>
        </button>
        <div ref="qualityRulerWrap" class="quality-ruler-wrap">
          <button
            type="button"
            class="quality-toggle-btn"
            :aria-expanded="qualityRulerOpen"
            :title="renderQualityHint || `当前性能档位：${qualityTierLabel}（${qualityBudgetMillion}万 / 上限${qualityMaxMillion}万），点击展开流畅-精细刻度尺`"
            @click="qualityRulerOpen = !qualityRulerOpen"
          >
            性能
          </button>
          <div v-if="qualityRulerOpen" class="quality-ruler-pop" role="group" aria-label="性能刻度尺">
            <span class="ruler-end">流畅</span>
            <div
              class="ruler-track"
              :title="`当前：${qualityBudgetMillion}万 / 上限 ${qualityMaxMillion}万`"
              @pointerdown="onRulerPointerDown"
              @pointermove="onRulerPointerMove"
              @pointerup="onRulerPointerUp"
              @pointercancel="onRulerPointerUp"
            >
              <div class="ruler-fill" :style="{ width: `${(qualityActiveTick / QUALITY_TICKS) * 100}%` }" />
              <div class="ruler-ticks">
                <span
                  v-for="i in QUALITY_TICKS + 1"
                  :key="i - 1"
                  class="ruler-tick"
                  :class="{
                    major: (i - 1) % 5 === 0,
                    active: (i - 1) <= qualityActiveTick,
                    current: (i - 1) === qualityActiveTick,
                  }"
                />
              </div>
            </div>
            <span class="ruler-end">精细</span>
          </div>
        </div>
        <button :aria-expanded="settingsOpen" @click="toggleSettings"><ViewerIcon name="settings" />设置</button>
      </div>
    </div>
    <aside v-if="selected?.gim" class="gim-tree viewer-panel">
      <header><h2>构件树</h2></header>
      <GimTree :hidden="selected.gim.hidden" :root="selected.gim.data.root" :ifc-group="selected.gim.data.ifcGroup" :chosen="selected.gim.chosen"
        :loading-id="selected.gim.loadingId" :revision="selected.gim.revision"
        @visible="setPartVisible" @select="choosePart" @focus="focusPart"/>
    </aside>
    <aside v-else-if="gimMode && semanticLayer && semanticExpanded" class="gim-tree viewer-panel semantic-left-panel" aria-label="语义单体树">
      <header>
        <h2>语义单体树</h2>
        <button type="button" aria-label="关闭语义树" @click="semanticExpanded = false"><ViewerIcon name="close" /></button>
      </header>
      <div class="semantic-panel-body">
        <div class="semantic-scope-bar">
          <button type="button" :class="{ active: semanticBoxScope === 'bay' }" @click="semanticBoxScope = 'bay'">当前间隔</button>
          <button type="button" :class="{ active: semanticBoxScope === 'selected' }" @click="semanticBoxScope = 'selected'">仅选中项</button>
          <button type="button" :class="{ active: semanticBoxScope === 'all' }" @click="semanticBoxScope = 'all'">全显线框</button>
        </div>
        <SemanticTree
          :entities="semanticLayer.entities"
          :ledger="semanticLedger"
          :selected-id="semanticSelectedId"
          :active-sub-volume-name="semanticActiveSubName"
          @select="ent => selectSemanticEntity(ent, true)"
          @select-sub="selectSemanticSubFromTree"
          @hover="id => { semanticHoveredId = id; }"
          @select-bay="bay => { semanticActiveBay = bay; }"
        />
      </div>
    </aside>
    <aside v-if="layersOpen || panel" class="dock">
      <section v-if="layersOpen" class="viewer-panel layer-panel" aria-label="图层">
        <header><h2>图层</h2><button aria-label="关闭图层" @click="layersOpen = false"><ViewerIcon name="close" /></button></header>
        <div class="layer-list">
          <div v-if="configured" class="map-group">
            <div class="layer-row"><button class="layer-name" :aria-expanded="expanded" @click="expanded = !expanded"><span class="layer-title">地图</span></button>
              <button aria-label="显示地图" :title="parentVisible ? '隐藏' : '显示'" :aria-pressed="parentVisible" @click="toggleMap"><ViewerIcon :name="parentVisible ? 'eye' : 'hidden'" /></button></div>
            <div v-if="expanded" class="map-children" role="group" aria-label="地图子图层">
              <div v-for="layer in mapLayers" :key="layer.key" class="layer-row">
                <span class="map-child-name">{{ layer.name }}</span>
                <button :aria-label="'显示' + layer.name" :aria-pressed="mapOptions[layer.key]" :title="mapOptions[layer.key] ? '隐藏' : '显示'" :disabled="!parentVisible" @click="toggleMapLayer(layer.key)"><ViewerIcon :name="mapOptions[layer.key] ? 'eye' : 'hidden'" /></button>
              </div>
            </div>
          </div>
          <p v-if="!layers.length && !vectors.length && !semanticLayer && !configured" class="empty">尚未加载图层</p>
          <div v-if="semanticLayer" class="layer-row">
            <button class="layer-name" :aria-expanded="semanticExpanded" :aria-pressed="semanticExpanded" @click="semanticExpanded = !semanticExpanded">
              <span class="layer-title">单体 · {{ semanticLayer.name }} ({{ semanticLayer.entities.length }})</span>
            </button>
            <button type="button" title="卸载语义单体图层" aria-label="卸载语义单体图层" @click="unloadSemanticLayer"><ViewerIcon name="unload" /></button>
            <button type="button" title="定位到语义单体区域" aria-label="定位到语义单体区域" @click="focusSemanticLayer"><ViewerIcon name="locate" /></button>
            <button type="button" :aria-pressed="semanticVisible" title="显示/隐藏线框" aria-label="显示/隐藏语义线框" @click="semanticVisible = !semanticVisible"><ViewerIcon :name="semanticVisible ? 'eye' : 'hidden'" /></button>
          </div>
          <div v-for="v in vectors" :key="'vector-'+v.id" class="layer-row">
            <button class="layer-name" :aria-pressed="selectedId===v.id" @click="selectVector(v.id)"><span class="layer-title">{{ v.name }}</span></button>
            <button :aria-label="'卸载 '+v.name" title="卸载" @click="removeVector(v.id)"><ViewerIcon name="unload" /></button>
            <button :aria-label="'定位到 '+v.name" title="定位" @click="selectVector(v.id,true)"><ViewerIcon name="locate" /></button>
            <button :aria-label="'显示 '+v.name" :aria-pressed="v.visible" @click="v.visible=!v.visible;viewer?.visible(v.id,v.visible)"><ViewerIcon :name="v.visible?'eye':'hidden'" /></button>
          </div>
          <template v-for="layer in layers" :key="layer.id">
          <div class="layer-row" :aria-busy="layer.loading">
            <button class="layer-name" :aria-expanded="layer.environment?.expanded" :aria-pressed="selectedId === layer.id" :title="layer.name"
              @click="selectLayer(layer.id); if (layer.environment) layer.environment.expanded = !layer.environment.expanded">
              <span class="layer-title">{{ layer.name }}</span>
            </button>
            <button title="复制图层" :aria-label="'复制图层 '+layer.name" :disabled="!!layer.gim || layer.loading || layer.environment?.busy || !viewer?.loaded(layer.id)" @click="duplicateLayer(layer)"><ViewerIcon name="copy" /></button>
            <button type="button" :disabled="layer.loading" :aria-label="'卸载 ' + layer.name" title="卸载" @click="unloadLayer(layer.id)"><ViewerIcon name="unload" /></button>
            <button type="button" :disabled="layer.loading || !viewer?.loaded(layer.id)" :aria-label="'定位到 ' + layer.name"
              title="定位" @click="selectLayer(layer.id); viewer?.focusLayer(layer.id)"><ViewerIcon name="locate" /></button>
            <button class="visibility" :aria-pressed="layer.visible" :aria-label="'显示 ' + layer.name" :title="layer.visible ? '隐藏' : '显示'"
              @click="layer.visible = !layer.visible; viewer?.visible(layer.id, layer.visible)"><ViewerIcon :name="layer.visible ? 'eye' : 'hidden'" /></button>
          </div>
          <div v-if="layer.environment?.expanded" class="map-children" role="group" :aria-label="layer.name + ' 子图层'">
            <div class="layer-row" :aria-busy="layer.environment.busy">
              <span class="map-child-name">环境</span>
              <button aria-label="显示环境" :aria-pressed="layer.environment.visible" :title="layer.environment.visible ? '隐藏' : '显示'" :disabled="!layer.visible || layer.environment.busy || !viewer?.loaded(layer.id)" @click="toggleEnvironment(layer)"><ViewerIcon :name="layer.environment.visible && layer.visible ? 'eye' : 'hidden'" /></button>
            </div>
          </div>
          </template>
        </div>
      </section>
      <section v-if="panel" class="viewer-panel" :aria-label="{properties:'模型属性',clip:'剖切',map:'地图',vector:'矢量属性',annotation:'标注属性'}[panel]">
        <header><h2>{{ {properties:'模型属性',clip:'剖切',map:'地图',vector:'矢量属性',annotation:'标注属性'}[panel] }}</h2>
          <button aria-label="关闭面板" @click="panel = undefined"><ViewerIcon name="close" /></button></header>
        <div class="panel-body">
          <div v-if="panel === 'annotation'" id="annotation-editor-slot"></div>
          <template v-if="panel==='vector' && currentVector">
            <div class="vec-header">
              <strong class="vec-title" :title="currentVector.name">{{ currentVector.name }}</strong>
            </div>

            <div class="vec-card">
              <button type="button" class="vec-card-head" :aria-expanded="vectorSections.display" @click="vectorSections.display = !vectorSections.display">
                <span class="vec-card-title"><span class="vec-caret" :class="{ open: vectorSections.display }">▸</span>显示内容</span>
              </button>
              <div v-if="vectorSections.display" class="vec-card-body">
                <div class="vec-chip-grid">
                  <button type="button" class="vec-chip" :class="{ on: currentVector.overlay }" :aria-pressed="currentVector.overlay" title="穿透高斯模型与地形遮挡，始终可见" @click="toggleVectorOverlay(currentVector)">
                    <span class="vec-chip-dot"></span>透视显示
                  </button>
                  <button type="button" class="vec-chip" :class="{ on: currentVector.showLineLabels }" :aria-pressed="currentVector.showLineLabels" @click="toggleVectorDisplayFlag(currentVector, 'showLineLabels')">
                    <span class="vec-chip-dot"></span>线名称
                  </button>
                  <button v-if="currentVector.isTowerList" type="button" class="vec-chip" :class="{ on: currentVector.showTowerFrames }" :aria-pressed="currentVector.showTowerFrames" @click="toggleVectorDisplayFlag(currentVector, 'showTowerFrames')">
                    <span class="vec-chip-dot"></span>塔基方框
                  </button>
                  <button v-if="currentVector.isTowerList" type="button" class="vec-chip" :class="{ on: currentVector.showFrameCorners }" :aria-pressed="currentVector.showFrameCorners" @click="toggleVectorDisplayFlag(currentVector, 'showFrameCorners')">
                    <span class="vec-chip-dot"></span>方框角点
                  </button>
                  <button v-if="currentVector.isTowerList" type="button" class="vec-chip" :class="{ on: currentVector.showOuterAuxPoints }" :aria-pressed="currentVector.showOuterAuxPoints" @click="toggleVectorDisplayFlag(currentVector, 'showOuterAuxPoints')">
                    <span class="vec-chip-dot"></span>外围辅助点
                  </button>
                </div>
              </div>
            </div>

            <div class="vec-card">
              <button type="button" class="vec-card-head" :aria-expanded="vectorSections.elevation" @click="vectorSections.elevation = !vectorSections.elevation">
                <span class="vec-card-title"><span class="vec-caret" :class="{ open: vectorSections.elevation }">▸</span>高程与贴合</span>
              </button>
              <div v-if="vectorSections.elevation" class="vec-card-body">
                <label class="vec-stack-field">
                  <span>高程贴合模式</span>
                  <select aria-label="贴合模式" v-model="currentVector.projectionMode" :disabled="currentVector.projecting" @change="updateVectorOptions(currentVector, currentVector.projectionMode !== 'off')">
                    <option value="off">按原高／配准高程</option>
                    <option value="points-only">仅点位与标注贴合</option>
                    <option value="points-and-straight-lines">点与端点贴合（线段直连）</option>
                  </select>
                </label>
                <p v-if="vectorHeightHint" class="vector-height-hint" :class="vectorHeightHint.level" role="status">{{ vectorHeightHint.text }}</p>
                <button v-if="currentVector.projectionMode !== 'off'" type="button" class="apply-origin" :disabled="currentVector.projecting" @click="updateVectorOptions(currentVector, true)">{{ currentVector.projecting ? '正在采样高斯表面…' : '重新贴合高斯表面' }}</button>

                <div class="vec-dat-box">
                  <div class="vec-dat-row">
                    <span class="vec-sub-label">高程配准（.DAT）</span>
                    <span class="vector-elev-actions">
                      <button type="button" class="vector-elev-btn" :disabled="currentVector.projecting" @click="chooseElevationFile">{{ currentVector.elevationFileName ? '更换' : '导入 .DAT' }}</button>
                      <button v-if="currentVector.elevationFileName" type="button" class="vector-elev-btn secondary" :disabled="currentVector.projecting" @click="clearElevationFile(currentVector)">清除</button>
                    </span>
                  </div>
                </div>

                <label class="vec-inline-field">
                  <span>高程偏移 ΔH</span>
                  <span class="vector-offset-ctrl">
                    <input type="number" aria-label="高程偏移" step="0.5" v-model.number="currentVector.heightOffset" :disabled="currentVector.projecting" @change="updateVectorOptions(currentVector)">
                    <span class="vector-offset-unit">m</span>
                  </span>
                </label>

                <label v-if="currentVector.projectionMode === 'off' && currentVector.isTowerList" class="vec-toggle-row" title="以主塔实测高程为基准，在 ±2m 范围内将塔位及周边白框角点向下落模到真实坡面，立杆顶端统一抬升至设计高程上方">
                  <span>塔位及周边落模贴坡</span>
                  <input type="checkbox" v-model="currentVector.clampFrameToSlope" :disabled="currentVector.projecting" @change="updateVectorOptions(currentVector, false)">
                </label>
              </div>
            </div>

            <div class="vec-card">
              <button type="button" class="vec-card-head" :aria-expanded="vectorSections.label" @click="vectorSections.label = !vectorSections.label">
                <span class="vec-card-title"><span class="vec-caret" :class="{ open: vectorSections.label }">▸</span>标注样式</span>
              </button>
              <div v-if="vectorSections.label" class="vec-card-body">
                <div class="vec-stack-field">
                  <span>引线样式</span>
                  <div class="vec-seg" role="group" aria-label="标注引线样式">
                    <button type="button" :class="{ on: currentVector.labelLeaderMode === 'pole' }" :aria-pressed="currentVector.labelLeaderMode === 'pole'" @click="setVectorLeaderMode(currentVector, 'pole')">三维立杆</button>
                    <button type="button" :class="{ on: currentVector.labelLeaderMode === 'side' }" :aria-pressed="currentVector.labelLeaderMode === 'side'" @click="setVectorLeaderMode(currentVector, 'side')">旁侧引线</button>
                    <button type="button" :class="{ on: currentVector.labelLeaderMode === 'above' }" :aria-pressed="currentVector.labelLeaderMode === 'above'" @click="setVectorLeaderMode(currentVector, 'above')">正上居中</button>
                  </div>
                </div>
                <div v-if="currentVector.labelLeaderMode === 'pole'" class="vec-inline-field">
                  <span>立杆高度</span>
                  <span class="vector-range-ctrl">
                    <input type="range" aria-label="立杆高度" min="0.5" max="10" step="0.5" v-model.number="currentVector.poleHeight" @input="updateVectorOptions(currentVector)">
                    <span class="vector-range-val">{{ currentVector.poleHeight.toFixed(1) }} m</span>
                  </span>
                </div>
                <div v-else-if="currentVector.labelLeaderMode === 'side'" class="vec-inline-field">
                  <span>旁侧偏移</span>
                  <span class="vector-range-ctrl">
                    <input type="range" aria-label="旁侧偏移距离" min="12" max="180" step="4" v-model.number="currentVector.sideLabelOffset" @input="updateVectorOptions(currentVector)">
                    <span class="vector-range-val">{{ currentVector.sideLabelOffset }} px</span>
                  </span>
                </div>
                <label class="vec-stack-field">
                  <span>点位坐标标注</span>
                  <select aria-label="点位坐标标注" v-model="currentVector.coordLabelMode" @change="updateVectorOptions(currentVector)">
                    <option value="tower-default">仅主塔／非白框点（默认）</option>
                    <option value="all">全部点位</option>
                    <option value="off">关闭</option>
                  </select>
                </label>
                <label v-if="currentVector.coordLabelMode !== 'off'" class="vec-stack-field">
                  <span>坐标格式</span>
                  <select aria-label="坐标格式" v-model="currentVector.coordFormat" @change="updateVectorOptions(currentVector)">
                    <option value="auto">跟随模型坐标系</option>
                    <option value="projected">投影坐标（E / N / H）</option>
                    <option value="wgs84">WGS 84 经纬度</option>
                    <option value="local">场景局部 XYZ</option>
                  </select>
                </label>
              </div>
            </div>

            <div v-if="currentVector.towers.length" class="vec-card">
              <button type="button" class="vec-card-head" :aria-expanded="currentVector.towersExpanded" @click="currentVector.towersExpanded = !currentVector.towersExpanded">
                <span class="vec-card-title"><span class="vec-caret" :class="{ open: currentVector.towersExpanded }">▸</span>{{ currentVector.isTowerList ? '塔位列表' : '要素列表' }}</span>
                <span class="vec-badge">{{ currentVector.towers.length }}</span>
              </button>
              <div v-if="currentVector.towersExpanded" class="vec-card-body">
                <div class="vector-tower-search">
                  <input type="text" :aria-label="currentVector.isTowerList ? '搜索塔号' : '搜索要素'" v-model.trim="currentVector.towerSearch" :placeholder="currentVector.isTowerList ? '搜索塔号（如 Z17）回车定位' : '搜索名称回车定位'" @keydown.enter.prevent="locateMatchedTower(currentVector)">
                  <button type="button" title="定位首个匹配项" aria-label="定位首个匹配项" @click="locateMatchedTower(currentVector)"><ViewerIcon name="locate" /></button>
                </div>
                <div class="vector-tower-list" role="group" :aria-label="currentVector.isTowerList ? '塔位列表' : '要素列表'">
                  <p v-if="!filteredVectorTowers.length" class="vector-tower-empty">无匹配项</p>
                  <div v-for="t in filteredVectorTowers" :key="t.id" class="vector-tower-item">
                    <div class="layer-row">
                      <button type="button" class="layer-name" :aria-expanded="currentVector.expandedTowerId === t.id" @click="currentVector.expandedTowerId = currentVector.expandedTowerId === t.id ? undefined : t.id">
                        <span class="layer-title">{{ t.name }}</span>
                      </button>
                      <button type="button" :aria-label="'定位到 ' + t.name" title="定位" @click="focusTower(currentVector, t.id)"><ViewerIcon name="locate" /></button>
                      <button type="button" :aria-label="'显示 ' + t.name" :aria-pressed="isTowerVisible(currentVector, t.id)" :title="isTowerVisible(currentVector, t.id) ? '隐藏' : '显示'" @click="updateTowerOverride(currentVector, t.id, { visible: !isTowerVisible(currentVector, t.id) })"><ViewerIcon :name="isTowerVisible(currentVector, t.id) ? 'eye' : 'hidden'" /></button>
                    </div>
                    <div v-if="currentVector.expandedTowerId === t.id" class="tower-detail">
                      <label class="vec-stack-field">
                        <span>显示样式</span>
                        <select :aria-label="t.name + ' 显示样式'" :value="getTowerLabelStyle(currentVector, t.id)" @change="updateTowerOverride(currentVector, t.id, { labelStyle: ($event.target as HTMLSelectElement).value as TowerLabelStyle })">
                          <option value="inherit">跟随全局</option>
                          <option value="pole">竖向三维立杆</option>
                          <option value="side">旁侧斜向引线</option>
                          <option value="above">正上方居中</option>
                          <option value="hidden">隐藏标注</option>
                        </select>
                      </label>
                      <div v-if="getTowerLabelStyle(currentVector, t.id) === 'side' || (getTowerLabelStyle(currentVector, t.id) === 'inherit' && currentVector.labelLeaderMode === 'side')" class="vec-inline-field">
                        <span>文字偏移</span>
                        <span class="vector-range-ctrl">
                          <input type="range" :aria-label="t.name + ' 文字偏移'" min="12" max="180" step="4" :value="getTowerLabelOffset(currentVector, t.id)" @input="updateTowerOverride(currentVector, t.id, { labelOffset: Number(($event.target as HTMLInputElement).value) })">
                          <span class="vector-range-val">{{ getTowerLabelOffset(currentVector, t.id) }} px</span>
                        </span>
                      </div>
                      <label v-if="t.frameVertexCount > 0" class="vec-toggle-row">
                        <span>四周方框顶点标注（{{ t.frameVertexCount }}）</span>
                        <input type="checkbox" :checked="getTowerShowFrameVertices(currentVector, t.id)" @change="updateTowerOverride(currentVector, t.id, { showFrameVertices: ($event.target as HTMLInputElement).checked })">
                      </label>
                      <button v-if="Object.keys(getTowerOverride(currentVector, t.id)).length" type="button" class="vector-elev-btn secondary tower-reset-btn" @click="resetTowerOverride(currentVector, t.id)">恢复默认样式</button>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </template>
          <form v-if="panel === 'map'" class="map-form" @submit.prevent="saveProfile">
            <label class="field">地图源<select aria-label="地图源" :value="draft.provider" @change="changeSource(($event.target as HTMLSelectElement).value as Provider)">
              <option v-for="(name,id) in providers" :key="id" :value="id">{{ name }}</option>
            </select></label>
            <label v-if="draft.provider==='tianditu'" class="field">服务 Key<input v-model="draft.key" type="password" autocomplete="off"></label>
            <template v-else>
              <label class="field">服务地址<input v-model.trim="draft.endpoint" placeholder="https://…/服务地址" @input="resetCatalog()"></label>
              <label class="field">服务 Key<input v-model="draft.key" type="password" autocomplete="off" placeholder="匿名服务可留空"></label>
              <label v-if="draft.key" class="field">Key 参数名<input v-model.trim="draft.keyParameter" required></label>
              <button type="button" :disabled="reading || !draft.endpoint" @click="discover()">{{ reading ? '正在读取…' : '读取服务图层' }}</button>
              <template v-if="catalog.length">
                <label class="field">影像图层<select aria-label="影像图层" v-model="draft.imageLayer"><option v-for="l in catalog" :key="l.id" :value="l">{{ l.title }}</option></select></label>
                <label class="field">注记图层<select aria-label="注记图层" v-model="draft.labelLayer"><option :value="undefined">无</option><option v-for="l in catalog" :key="l.id" :value="l">{{ l.title }}</option></select></label>
              </template>
            </template>
            <label class="toggle">影像<input v-model="draft.imagery" type="checkbox"></label>
            <label v-if="draft.provider==='tianditu'||draft.labelLayer" class="toggle">注记<input v-model="draft.labels" type="checkbox"></label>
            <label class="toggle">地形<input v-model="draft.dem" type="checkbox"></label>
            <template v-if="draft.dem">
              <label class="field">高程来源<select aria-label="高程来源" v-model="draft.terrain" @change="resetCatalog(true)"><option value="default">Mapzen Terrain Tiles</option><option value="tianditu">天地图 DEM（1985 国家高程基准）</option><option value="local">本地 XYZ</option><option>WMS</option><option>WMTS</option></select></label>
              <label v-if="draft.terrain==='tianditu' && draft.provider!=='tianditu'" class="field">天地图 DEM Key<input v-model="draft.elevationKey" type="password" autocomplete="off"></label>
              <label v-if="draft.terrain==='local'"  class="field">地形地址<input v-model.trim="draft.demUrl" placeholder="/dem/{z}/{x}/{y}.png"></label>
              <template v-if="draft.terrain==='WMS'||draft.terrain==='WMTS'">
                <label class="field">高程服务<input v-model.trim="draft.elevationEndpoint" @input="resetCatalog(true)"></label>
                <label class="field">高程 Key<input v-model="draft.elevationKey" type="password" autocomplete="off" placeholder="匿名服务可留空"></label>
                <label v-if="draft.elevationKey" class="field">Key 参数名<input v-model.trim="draft.elevationParameter" required></label>
                <button type="button" :disabled="reading || !draft.elevationEndpoint" @click="discover(true)">读取高程图层</button>
                <label v-if="elevations.length" class="field">高程图层<select aria-label="高程图层" v-model="draft.elevationLayer"><option v-for="l in elevations" :key="l.id" :value="l">{{ l.title }}</option></select></label>
              </template>
              <label v-if="draft.terrain!=='default' && draft.terrain!=='tianditu'" class="field">高程编码<select aria-label="高程编码" v-model="draft.encoding"><option value="terrarium">Terrarium</option><option value="terrain-rgb">Terrain-RGB</option></select></label>
            </template>
            <label class="field">经度<input v-model.number="lng" :disabled="hasBase" required type="number" step="any" min="-180" max="180"></label>
            <label class="field">纬度<input v-model.number="lat" :disabled="hasBase" required type="number" step="any" min="-85" max="85"></label>
            <label class="field">原点高程<span class="meter-field"><input v-model.number="altitude" @input="syncMeterValue" :disabled="hasBase" required type="number" step="any" aria-label="原点高程，单位米"><span aria-hidden="true" :data-value="altitude">m</span></span></label>
            <label class="field">高程修正<span class="meter-field"><input v-model.number="draft.heightOffset" @input="syncMeterValue" required type="number" step="any" aria-label="高程修正，单位米"><span aria-hidden="true" :data-value="draft.heightOffset">m</span></span></label>
            <button type="button" @click="saveProfile" :disabled="mapBusy || reading || switching">{{ mapBusy ? '正在读取瓦片…' : '保存地图配置' }}</button>
            <small role="status">{{ mapStatus }}</small>
          </form>
          <template v-if="panel === 'properties' && selected">
            <template v-if="!inspectingGimPart">
              <div class="field"><span>模型名称</span><input v-model="selected.name" aria-label="图层名称" /></div>
              <div class="field"><span>数据格式</span><span>{{ selected.format || '—' }}</span></div>
            </template>
            <template v-if="selected.gim">
              <small v-if="selected.gim.chosen?.kind==='ifc' || selected.gim.chosen?.kind==='ifc-element'">IFC 采用文件自身放置坐标，请核对工程位置。</small>
              <template v-if="selected.gim.chosen">
                <h3>{{selected.gim.chosen.label}}</h3>
                <small v-if="!propertyGroups.length">当前节点无扩展属性</small>
                <details v-for="group in propertyGroups" :key="selected.gim.chosen.id + ':' + group.name" :open="group.defaultOpen" class="coordinate-section">
                  <summary>{{group.name}}（{{group.rows.length}}）</summary>
                  <div v-for="(row,j) in group.rows" :key="j" class="field"><span>{{row[0]}}</span><span>{{row[1]||'—'}}</span></div>
                </details>
              </template>
            </template>
            <div v-else class="field"><span>{{ selected.format === 'LAS' || selected.format === 'COPC' ? '点云点数' : '高斯点数' }}</span><span>{{ selected.splatCount?.toLocaleString('zh-CN') ?? '—' }}</span></div>
            <div v-if="selected.format === 'LAS' && selected.displayedPoints !== undefined && selected.displayedPoints !== selected.splatCount" class="field"><span>预览点数</span><span>{{ selected.displayedPoints.toLocaleString('zh-CN') }}</span></div>
            <small v-if="selected.status && !selected.operation && (!selected.gim || selected.loading)" role="status">{{ selected.status }}</small>
            <label v-if="selected.las || selected.format === 'COPC'" class="field">像素大小<select v-model.number="selected.pointPixels" @change="viewer?.setPointSize(selected.id,selected.pointPixels)">
              <option :value="0">自动</option><option v-for="n in 4" :key="n" :value="n">{{ n }} 像素</option>
            </select></label>
            <template v-if="selected.las">
              <small v-if="selected.pointHint">{{ selected.pointHint }}</small>
              <button v-if="selected.displayedPoints !== selected.splatCount" class="apply-origin" :disabled="selected.loading" :aria-busy="selected.operation==='full'" @click="loadFull(selected)">{{ selected.operation==='full' ? selected.status : '加载全量点云' }}</button>
              <button type="button" class="apply-origin" :disabled="selected.loading" :aria-busy="selected.operation==='convert'" @click="convertLayer(selected)">{{ selected.operation==='convert' ? selected.status : '转换为 COPC' }}</button>
            </template>
            <template v-if="!inspectingGimPart">
            <details :key="'coordinates-' + selected.id" class="coordinate-section" open>
              <summary>坐标</summary>
              <div v-if="shownOrigin && !selected.originDraft" class="map-form">
                <label class="field">原点显示格式<select v-model="selected.projected" aria-label="坐标类型">
                  <option :value="false">{{selected.origin && selected.origin.epsg>=4490 && selected.origin.epsg<=4554 ? 'CGCS2000' : 'WGS 84'}}（经纬度）</option><option :value="true">{{ projectionLabel }}</option>
                </select></label>
                <div class="field"><span>EPSG</span><span>{{ shownOrigin.epsg }}</span></div>
                <div v-for="(v, i) in shownOrigin.offset" :key="i" class="field">
                  <span>{{ (selected.projected ? ['东坐标 E', '北坐标 N', '高程'] : ['经度', '纬度', '高程'])[i] }}</span>
                  <span>{{ Number(v.toFixed(selected.projected || i === 2 ? 4 : 8)) }}{{ !selected.projected && i < 2 ? '°' : ' m' }}</span>
                </div>
                <div class="field"><span>模型水平基准</span><span>EPSG:{{selected.origin?.epsg}}</span></div>
                <div class="field"><span>模型高程基准</span><span>{{selected.heightDatum}}</span></div>
                <div v-if="selected.gim?.azimuth !== undefined" class="field"><span>工程方位角</span><span>{{selected.gim.azimuth}}°（Z 旋转 {{Number(normalizeAngle(selected.gim.azimuth).toFixed(3))}}°）</span></div>
                <button type="button" class="apply-origin" @click="editCoordinates">确认或修改模型坐标</button>
              </div>
              <small v-else-if="!selected.origin">{{ selected.geo }}</small>
            <form v-if="selected.originDraft" :key="selected.id" class="map-form" @submit.prevent="applyLayerOrigin(selected)">
              <label class="field">模型水平坐标系<select aria-label="模型水平坐标系" v-model="selected.originDraft.epsg">
                <option value="">请选择</option>
                <optgroup label="地理坐标"><option value="4326">WGS 84 经纬度</option><option value="4490">CGCS2000 经纬度</option></optgroup>
                <optgroup label="CGCS2000 高斯投影"><option v-for="p in cgcsProjections" :key="p.epsg" :value="String(p.epsg)">{{p.label}}</option></optgroup>
                <optgroup v-for="series in [326,327]" :key="series" :label="'WGS 84 / UTM '+(series===326?'北半球':'南半球')"><option v-for="zone in 60" :key="zone" :value="String(series*100+zone)">UTM {{zone}}{{series===326?'N':'S'}}</option></optgroup>
                <option v-if="selected.originDraft.epsg && !isGeographic(+selected.originDraft.epsg) && !cgcsProjections.some(p=>p.epsg===Number(selected?.originDraft?.epsg)) && ![326,327].includes(Math.floor(+selected.originDraft.epsg/100))" :value="selected.originDraft.epsg">EPSG:{{selected.originDraft.epsg}}</option>
              </select></label>
              <label class="field">模型高程基准<select v-model="selected.originDraft.heightDatum"><option>待确认</option><option>1985 国家高程基准</option><option>椭球高</option><option>项目独立高程</option></select></label>
              <label class="field">EPSG<input v-model="selected.originDraft.epsg" required inputmode="numeric" placeholder="如 32651 或 4326" /></label>
              <label v-for="i in [0,1,2]" :key="i" class="field">
                {{ isGeographic(Number(selected.originDraft.epsg)) ? ['经度（度）', '纬度（度）', '原点高程（米）'][i] : ['东坐标 E（米）','北坐标 N（米）','原点高程（米）'][i] }}
                <input v-model="selected.originDraft.offset[i]" required inputmode="decimal" />
              </label>
              <label v-if="selected.gim" class="field">方位角（度）<input v-model="selected.originDraft.azimuth" inputmode="decimal" placeholder="可选，如 324.7" /></label>
              <button v-if="selected.gim && parseBlha(selected.gim.data.blha)" type="button" class="apply-origin" @click="fillOriginFromBlha(selected)">按工程 BLHA 一键填入</button>
              <label v-if="!selected.gim" class="field">PLY 读取<input type="file" accept=".ply" @change="readPlyFields($event, selected)" /></label>
              <button type="submit" class="apply-origin">应用坐标</button>
              <button v-if="selected.origin" type="button" class="cancel-origin" @click="selected.originDraft = undefined">取消修改</button>
              <small v-if="selected.originDraft.message" role="status">{{ selected.originDraft.message }}</small>
            </form>
            </details>
            <button v-if="selected.gim && selected.origin" class="apply-origin" @click="saveGimPose(selected)">保存坐标与变换</button>
            <TransformEditor heading="变换" collapsible-matrix @expanded="expanded => { transformOpen = expanded; if (!expanded) stopAlignTool(); }" :key="selected.id" :model="selected.name" :model-value="selected.transform" :reset-value="selected.baseline"
              @update:model-value="value => { if (selected) { selected.transform = value; viewer?.transform(selected.id, value); } }">
              <template #footer>
              <div class="align-box">
                <button type="button" class="apply-origin" :class="{ 'align-active': align.active }" @click="toggleAlignTool">
                  {{ align.active ? '退出点对点对齐' : '点对点对齐（选点移动）' }}
                </button>
                <div v-if="align.active" class="align-card">
                  <small role="status">
                    {{ align.step ? `点对 ${align.step.pair+1}：请点击${align.step.role==='source'?'模型源点（悬停捕捉特征点）':'高斯／参考目标点'}` : '1 组点解平移，2 组点同时解算 Z 轴旋转＋平移' }}
                  </small>
                  <div class="align-toggles">
                    <label><input type="checkbox" v-model="align.snapGim">GIM 捕捉</label>
                    <label><input type="checkbox" v-model="align.fineNav" @change="syncAlignNav">精细操控</label>
                    <button type="button" class="align-clip-btn" :class="{ on: align.autoClip }" :disabled="!alignSolution" @click="toggleAlignClip">
                      {{ align.autoClip ? '关闭局部剖切' : '局部剖切' }}
                    </button>
                  </div>
                  <div v-for="(pair, idx) in align.pairs" :key="idx" class="align-pair-group">
                    <div class="align-pair-title">点对 {{ idx + 1 }}{{ idx === 1 ? '（可选，解旋转）' : '' }}</div>
                    <div class="align-row">
                      <span class="align-dot" :class="idx===0?'source':'source2'"></span>
                      <strong>源{{ idx+1 }}</strong>
                      <span class="align-coord" :title="pair.sourceSnap ? '捕捉：' + pair.sourceSnap : ''">{{ pair.source ? (pair.sourceSnap ? `[${pair.sourceSnap}] ` : '') + pair.source.map(v=>v.toFixed(3)).join(', ') : '未选取' }}</span>
                      <button type="button" @click="startAlignPick(idx as 0|1,'source')">{{ isAlignPicking(idx as 0|1,'source')?'选点中…':pair.source?'重选':'选点' }}</button>
                      <button type="button" :disabled="!pair.source" :class="{ on: isAlignSelected(idx as 0|1,'source') }" @click="selectAlignPoint(idx as 0|1,'source')">手柄</button>
                    </div>
                    <div class="align-row">
                      <span class="align-dot" :class="idx===0?'target':'target2'"></span>
                      <strong>目{{ idx+1 }}</strong>
                      <span class="align-coord">{{ pair.target ? pair.target.map(v=>v.toFixed(3)).join(', ') : '未选取' }}</span>
                      <button type="button" @click="startAlignPick(idx as 0|1,'target')">{{ isAlignPicking(idx as 0|1,'target')?'选点中…':pair.target?'重选':'选点' }}</button>
                      <button type="button" :disabled="!pair.target" :class="{ on: isAlignSelected(idx as 0|1,'target') }" @click="selectAlignPoint(idx as 0|1,'target')">手柄</button>
                    </div>
                  </div>
                  <div v-if="alignSolution" class="align-delta">
                    <span v-if="alignSolution.mode==='rigid'">旋转＋平移（误差 {{ alignSolution.residual.toFixed(3) }} m）</span>
                    <span v-else>平移量</span>
                    <code>{{ alignSolution.mode==='rigid' ? `ΔZ旋转 ${alignSolution.dDeg.toFixed(3)}° · ` : '' }}ΔX {{ alignSolution.delta[0].toFixed(3) }} · ΔY {{ alignSolution.delta[1].toFixed(3) }} · ΔZ {{ alignSolution.delta[2].toFixed(3) }} m</code>
                  </div>
                  <div class="align-actions">
                    <button type="button" class="apply-origin" :disabled="!alignSolution" @click="applyAlignShift">{{ alignSolution?.mode==='rigid' ? '应用旋转＋平移对齐' : '应用平移对齐' }}</button>
                    <button type="button" class="cancel-origin" :disabled="!align.pairs.some(p=>p.source||p.target)" @click="clearAlignPoints">清空</button>
                  </div>
                </div>
              </div>
              </template>
            </TransformEditor>
            </template>
          </template>
          <component v-if="target && (panel==='clip' || (panel==='properties' && !inspectingGimPart))" :is="panel==='clip' ? 'div' : 'details'" :key="panel+'-'+target.id" :class="panel==='properties' ? 'coordinate-section' : ''"
            @toggle.self="layerClipOpen = ($event.target as HTMLDetailsElement).open">
            <summary v-if="panel==='properties'">剖切</summary>
            <b v-else>整个场景</b>
            <div class="clip-controls">
              <div class="section-actions">
                <label class="field">剖切方式<select v-model="newAxis"><option value="box">剖切盒</option><option v-for="a in ['x','y','z']" :value="a">{{ a.toUpperCase() }} 轴</option></select></label>
                <button class="apply-origin" :disabled="target.loading || (target.id !== 0 && !viewer?.loaded(target.id))" @click="addSection">添加剖切</button>
              </div>
              <div v-if="target.sections.length" class="section-list" role="group" aria-label="剖切列表">
                <div v-for="(rule,index) in target.sections" :key="rule.id" class="section-item">
                  <div class="section-row" :class="{selected:active?.id===rule.id}">
                    <button class="layer-name" :aria-expanded="active?.id===rule.id" @click="target.activeSection=active?.id===rule.id ? undefined : rule.id"><span class="layer-title">剖切{{ index + 1 }}</span></button>
                    <label><input type="checkbox" v-model="rule.enabled" @change="!rule.enabled && (rule.boundary = false)">生效</label>
                    <label><input type="checkbox" v-model="rule.boundary">边界</label>
                    <button :aria-label="'删除剖切'+(index+1)" @click="removeSection(rule.id)">删除</button>
                  </div>
                  <div v-if="active?.id===rule.id" class="section-parameters">
                    <div class="field section-property">
                      <span>剖切类型</span>
                      <span class="section-type-row">
                        <span>{{ rule.axis==='box' ? '剖切盒' : rule.axis.toUpperCase()+' 轴剖切面' }}</span>
                        <button v-if="rule.axis==='box'" type="button" class="clip-pick-btn" :class="{ on: clipPick.active && clipPick.ruleId === rule.id }" @click="toggleClipBoxPick(rule)">
                          {{ clipPick.active && clipPick.ruleId === rule.id ? (clipPick.first ? '选第 2 点…' : '选第 1 点…') : '两点定盒' }}
                        </button>
                      </span>
                    </div>
                    <template v-if="rule.axis==='box'">
                      <div v-for="field in boxFields" :key="field.key" class="box-fields">
                        <span>{{ field.label }}</span>
                        <label v-for="(dim,i) in ['X','Y','Z']" :key="dim">
                          <input type="number" step="any" :aria-label="field.label + dim" :value="rule.box[field.key][i]" @change="editBox($event, field.key, i)" />
                          <span aria-hidden="true">{{ dim }}</span>
                        </label>
                      </div>
                    </template>
                    <template v-else>
                      <label class="field section-property">偏移（米）<input type="number" step="any" :value="rule.cut" @change="editCut"></label>
                      <div class="field section-property"><span id="section-direction-label">剖切方向</span><div class="section-direction" role="radiogroup" aria-labelledby="section-direction-label">
                        <label><input type="radio" name="section-direction" v-model="rule.positive" :value="true">正向</label>
                        <label><input type="radio" name="section-direction" v-model="rule.positive" :value="false">反向</label>
                      </div></div>
                    </template>
                  </div>
                </div>
              </div>
            </div>
          </component>
        </div>
      </section>
    </aside>
    <div class="viewer-right-dock">
      <div class="view-gizmo viewer-gizmo" aria-label="快速视角"><ViewportCube /></div>
      <aside v-show="managerTab" class="scene-manager-panel" role="region" aria-label="标注与测量管理">
        <div class="scene-mgr-tabs" role="tablist" aria-label="管理分类">
          <button
            type="button"
            role="tab"
            :aria-selected="managerTab === 'annotations'"
            :class="{ active: managerTab === 'annotations' }"
            @click="openManagerTab('annotations')"
          >
            标注 ({{ annotationCount }})
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="managerTab === 'measurements'"
            :class="{ active: managerTab === 'measurements' }"
            @click="openManagerTab('measurements')"
          >
            测量 ({{ measureCount }})
          </button>
          <button type="button" class="scene-mgr-close" aria-label="收起管理面板" @click="closeManagerPanel">×</button>
        </div>
        <div class="scene-mgr-body">
          <div v-show="managerTab === 'annotations'" id="annotation-manager-slot"></div>
          <div v-show="managerTab === 'measurements'" id="measure-manager-slot"></div>
        </div>
      </aside>
      <section v-if="settingsOpen" class="viewer-panel viewer-settings-panel" aria-label="显示设置">
        <header>
          <h2>显示设置</h2>
          <button aria-label="关闭显示设置" @click="settingsOpen = false"><ViewerIcon name="close" /></button>
        </header>
        <div class="panel-body">
          <div class="settings-group">
            <div class="settings-group-head">
              <span>本地数据</span>
            </div>
            <button type="button" class="apply-origin" @click="sourceRootsOpen = true">设置数据目录</button>
          </div>
          <div class="settings-group">
            <div class="settings-group-head">
              <span>画面效果</span>
              <button
                type="button"
                class="settings-reset-btn"
                :disabled="isDefaultGaussianDisplay"
                title="恢复默认画面效果"
                @click="resetGaussianDisplay"
              >重置</button>
            </div>
            <label class="field">色调映射
              <select v-model="gaussianToneMapping">
                <option v-for="(preset, key) in gaussianToneMappings" :key="key" :value="key">
                  {{ preset.label }}
                </option>
              </select>
            </label>
            <label class="field" :title="gaussianToneMapping === 'none' ? '原始色彩模式下曝光不生效，请切换色调映射曲线' : '调节整体画面亮度（0.85～0.95 更柔和）'">曝光度
              <span class="range-control" :class="{ disabled: gaussianToneMapping === 'none' }">
                <input v-model.number="exposure" type="range" min="0.5" max="1.5" step="0.02" :disabled="gaussianToneMapping === 'none'" />
                <output>{{ exposure.toFixed(2) }}</output>
              </span>
            </label>
            <label class="field" title="对细小和远景高斯点启用低通滤波透明度补偿，抑制树冠等区域发白发亮">抗锯齿补偿
              <select v-model="gaussianAntiAlias">
                <option v-for="(preset, key) in gaussianAntiAliases" :key="key" :value="key">
                  {{ preset.label }}
                </option>
              </select>
            </label>
            <label class="field" :title="gaussianAntiAlias === 'off' ? '抗锯齿补偿关闭时不生效' : '滤波方差（0.10 偏锐利，0.15～0.30 更柔和）'">滤波柔和度
              <span class="range-control" :class="{ disabled: gaussianAntiAlias === 'off' }">
                <input v-model.number="gaussianAntiAliasFilterSize" type="range" min="0.05" max="0.4" step="0.05" :disabled="gaussianAntiAlias === 'off'" />
                <output>{{ gaussianAntiAliasFilterSize.toFixed(2) }}</output>
              </span>
            </label>
            <label class="field" title="裁剪低透明度浮尘与半透明毛边，默认 0.004 保留最完整柔和过渡">边缘去噪
              <span class="range-control">
                <input v-model.number="alphaClipForward" type="range" min="0.004" max="0.08" step="0.004" />
                <output>{{ alphaClipForward.toFixed(3) }}</output>
              </span>
            </label>
            <label class="field">背景底色
              <select v-model="viewerBackground">
                <option v-for="(preset, key) in viewerBackgrounds" :key="key" :value="key">
                  {{ preset.label }}
                </option>
              </select>
            </label>
          </div>
          <div class="settings-group">
            <div class="settings-group-head">
              <span>高级调色</span>
              <button
                type="button"
                class="settings-reset-btn"
                :disabled="isDefaultColorGrading"
                title="恢复默认高级调色参数"
                @click="resetColorGrading"
              >重置</button>
            </div>
            <label class="field" title="微降对比度（0.92～0.96）可让亮暗过渡更柔和">对比度
              <span class="range-control">
                <input v-model.number="contrast" type="range" min="0.6" max="1.4" step="0.02" />
                <output>{{ contrast.toFixed(2) }}</output>
              </span>
            </label>
            <label class="field" title="略降饱和度可减少植被和亮部的刺眼感">饱和度
              <span class="range-control">
                <input v-model.number="saturation" type="range" min="0.5" max="1.5" step="0.02" />
                <output>{{ saturation.toFixed(2) }}</output>
              </span>
            </label>
            <label class="field" title="负值柔和压制树冠顶部与反光高光溢出，不影响暗部">高光抑制
              <span class="range-control">
                <input v-model.number="highlights" type="range" min="-1.5" max="1.5" step="0.05" />
                <output>{{ highlights >= 0 ? '+' + highlights.toFixed(2) : highlights.toFixed(2) }}</output>
              </span>
            </label>
            <label class="field" title="正值轻微提亮暗部细节，避免树冠阴影死黑">阴影提亮
              <span class="range-control">
                <input v-model.number="shadows" type="range" min="-1.5" max="1.5" step="0.05" />
                <output>{{ shadows >= 0 ? '+' + shadows.toFixed(2) : shadows.toFixed(2) }}</output>
              </span>
            </label>
            <label class="field" title="CAS 自适应微锐化，补回抗锯齿滤波后的细腻纹理">锐化增强
              <span class="range-control">
                <input v-model.number="sharpness" type="range" min="0" max="0.6" step="0.02" />
                <output>{{ sharpness.toFixed(2) }}</output>
              </span>
            </label>
          </div>
          <div class="settings-group">
            <div class="settings-group-head">
              <span>渲染与性能</span>
            </div>
            <label class="field">渲染分辨率
              <select v-model="nativeResolution" :title="renderDimensions ? `当前绘制像素：${renderDimensions}` : undefined">
                <option :value="true">原生（高清）</option>
                <option :value="false">标准（性能）</option>
              </select>
            </label>
            <label class="field" title="性能刻度尺最右端（精细）对应的高斯点预算上限，单位：万点">性能上限
              <div class="quality-max-row">
                <input v-model.number="qualityMaxMillion" type="number" min="300" max="6000" step="100" />
                <span class="quality-max-unit">万</span>
                <button v-if="gpuHardwareInfo" type="button" class="mini-reset-btn" title="按当前显卡自动填入推荐上限" @click="resetQualityMaxToHardware">推荐</button>
              </div>
            </label>
            <div v-if="gpuHardwareInfo" class="hw-hint-card">
              <div class="hw-hint-title">当前硬件</div>
              <div class="hw-hint-gpu">{{ gpuHardwareInfo.gpu }}</div>
              <div class="hw-hint-meta">建议上限 {{ gpuHardwareInfo.recommendedMaxMillion }} 万点 · 纹理上限 {{ gpuHardwareInfo.maxTextureSize }}</div>
            </div>
            <p v-if="renderQualityHint" class="quality-hint" role="note">{{ renderQualityHint }}</p>
            <label class="field" title="越小保留的远景细碎枝叶与线缆越多，越大越省性能">细节保留
              <select v-model.number="minPixelSize">
                <option :value="1">精细 · 1 px</option>
                <option :value="2">标准 · 2 px</option>
                <option :value="3">精简 · 3 px</option>
              </select>
            </label>
            <label class="field" title="高精度模式减少色彩断层与几何抖动，会略增显存占用">缓冲精度
              <select v-model="highPrecisionBuffer">
                <option :value="false">标准（紧凑）</option>
                <option :value="true">高精度（32 B）</option>
              </select>
            </label>
            <label class="field" title="调整透视视角宽窄（45° 畸变小更扎实，60° 视野更广）">视角 FOV
              <span class="range-control">
                <input v-model.number="cameraFov" type="range" min="30" max="75" step="1" />
                <output>{{ cameraFov }}°</output>
              </span>
            </label>
            <label class="field" title="球谐颜色随视角旋转的重算角度，越小反光过渡越丝滑">SH 刷新
              <select v-model.number="shUpdateAngle">
                <option :value="0">实时 · 0°</option>
                <option :value="2">细腻 · 2°</option>
                <option :value="10">标准 · 10°</option>
              </select>
            </label>
            <label class="toggle" title="按到相机真实距离排序，大角度旋转环视时减少画面闪烁">径向排序（防旋转闪烁）<input v-model="radialSorting" type="checkbox" /></label>
          </div>
          <div class="settings-group">
            <div class="settings-group-head">
              <span>场景辅助</span>
            </div>
            <label class="field">标注视距
              <select v-model.number="vectorLabelMaxDist">
                <option :value="150">近景 · 150 m</option>
                <option :value="400">中景 · 400 m</option>
                <option :value="1000">远景 · 1000 m</option>
                <option :value="0">不限距离</option>
              </select>
            </label>
            <label class="toggle">XOY 平面网格<input v-model="showGrid" type="checkbox" /></label>
            <label class="toggle">XYZ 坐标轴<input v-model="showAxes" type="checkbox" /></label>
          </div>
        </div>
      </section>
    </div>
    <CoordinateAnnotations
      ref="annotationsRef"
      v-if="canvas"
      :canvas="canvas"
      :engine="() => viewer"
      :active="managerTab === 'annotations'"
      :models="layers.filter(l=>!l.loading && viewer?.loaded(l.id))"
      :preferred="selectedId"
      teleport-target="#annotation-manager-slot"
      editor-target="#annotation-editor-slot"
      :editor-open="panel === 'annotation'"
      :max-dist="vectorLabelMaxDist"
      @select="openManagerTab('annotations')"
      @count-change="annotationCount = $event"
      @editor-open="open => { if (open) panel = 'annotation'; else if (panel === 'annotation') panel = undefined; }"
    />
    <SceneMeasurements
      ref="measurementsRef"
      v-if="canvas"
      :canvas="canvas"
      :engine="() => viewer"
      :mode="measureMode"
      :models="layers.filter(l=>!l.loading && viewer?.loaded(l.id))"
      :scene-base="hasBase ? base : undefined"
      embedded
      embedded-target="#measure-manager-slot"
      :embedded-active="managerTab === 'measurements'"
      @exit="stopMeasureTool"
      @count-change="measureCount = $event"
      @hint-change="measureHint = $event"
      @notice="showNotice"
      @request-open="openManagerTab('measurements')"
    />
    <dialog :open="pointChoices.length>0" class="point-choices">
      <strong>选择点云</strong>
      <button v-for="c in pointChoices" :key="c.path" @click="pointChoices=[]; open([c.file],false,[c.file.name],c.sidecar,true)">{{ c.path }}</button>
      <button @click="pointChoices=[]">取消</button>
    </dialog>
    <dialog :open="saveDialog.open" class="scene-dialog">
      <strong>保存场景配置</strong>
      <small>将记录当前已加载的模型、KML／SHP 矢量图层及贴合与标注参数、图层显隐、显示设置（色调映射／渲染分辨率／渲染质量／网格／坐标轴／透视轴测）、地图开关、坐标原点、配准矩阵、所有剖切框及标注数据，下次可直接恢复。</small>
      <input v-model="saveDialog.name" type="text" placeholder="输入场景名称" @keydown.enter="confirmSaveScene(false)" />
      <div class="scene-dialog-actions">
        <button type="button" class="primary" :disabled="saveDialog.busy" @click="confirmSaveScene(false)">保存到最近场景</button>
        <button type="button" :disabled="saveDialog.busy" @click="confirmSaveScene(true)">保存并导出 .json</button>
        <button type="button" @click="saveDialog.open = false">取消</button>
      </div>
    </dialog>
    <dialog :open="historyScenesOpen" class="scene-dialog scene-history-dialog" @keydown.esc="historyScenesOpen = false">
      <div class="scene-history-head">
        <strong>历史场景记录（{{ recentScenes.length }}）</strong>
        <button type="button" class="scene-history-close" aria-label="关闭历史场景记录" @click="historyScenesOpen = false">×</button>
      </div>
      <div v-if="!recentScenes.length" class="scene-empty">暂无已保存的历史场景</div>
      <div v-else class="scene-history-list">
        <div v-for="scene in recentScenes" :key="scene.id" class="scene-item" :class="{ current: scene.id === activeSceneId }">
          <button type="button" class="scene-open" @click="openSavedScene(scene)" :title="[...scene.layers.map(l => l.fileName), ...(scene.vectors ?? []).map(v => v.name)].join(' + ')">
            <span class="scene-name">{{ scene.name }}</span>
            <small>{{ scene.layers.length }} 个模型{{ scene.vectors?.length ? ` · ${scene.vectors.length} 个矢量` : '' }}{{ scene.annotations?.length ? ` · ${scene.annotations.length} 条标注` : '' }} · {{ formatSceneTime(scene.savedAt) }}</small>
          </button>
          <button type="button" class="scene-act" title="导出配置文件 (.json)" @click.stop="exportRecentScene(scene)">导出</button>
          <button type="button" class="scene-act danger" title="从历史记录移除" @click.stop="removeRecentScene(scene.id)">×</button>
        </div>
      </div>
      <div class="scene-dialog-actions">
        <button type="button" @click="historyScenesOpen = false">关闭</button>
      </div>
    </dialog>
    <dialog :open="relinkDialog.open" class="scene-dialog relink-dialog">
      <strong>授权或定位场景模型文件</strong>
      <small>已有文件句柄的模型可直接点「授权读取」一键恢复，无需重新找文件；未关联或已移动的模型点「选择文件」定位一次后会自动记住：</small>
      <div class="relink-list">
        <div v-for="(item, idx) in relinkDialog.items" :key="'layer-' + idx" class="relink-row">
          <div class="relink-meta">
            <span>{{ item.record.name }}</span>
            <small>{{ item.record.kind === 'gim' ? 'GIM 模型' : item.record.kind === 'directory' ? '数据集目录' : '模型文件' }} · {{ item.record.fileName }}</small>
          </div>
          <span v-if="item.ready" class="relink-ok">已就绪</span>
          <span v-else-if="item.record.handle" class="relink-actions">
            <button type="button" class="primary" @click="authorizeMissingLayer(idx)">授权读取</button>
            <button type="button" @click="linkMissingLayer(idx)">重选</button>
          </span>
          <button v-else type="button" @click="linkMissingLayer(idx)">{{ item.record.kind === 'directory' ? '选择目录' : '选择文件' }}</button>
        </div>
        <template v-if="relinkDialog.mediaItems.length">
          <div v-for="(m, idx) in relinkDialog.mediaItems" :key="'media-' + m.mediaId" class="relink-row">
            <div class="relink-meta">
              <span>{{ m.name }}</span>
              <small>标注{{ m.kind === 'video' ? '视频' : '图片' }} · {{ m.annotationTitle }}</small>
            </div>
            <span v-if="m.ready" class="relink-ok">已就绪</span>
            <span v-else-if="m.handle" class="relink-actions">
              <button type="button" class="primary" @click="authorizeMissingMedia(idx)">授权读取</button>
              <button type="button" @click="linkMissingMedia(idx)">重选</button>
            </span>
            <button v-else type="button" @click="linkMissingMedia(idx)">选择{{ m.kind === 'video' ? '视频' : '图片' }}</button>
          </div>
        </template>
      </div>
      <div class="scene-dialog-actions">
        <button type="button" class="primary" :disabled="relinkDialog.busy || (relinkDialog.items.length > 0 && !relinkDialog.items.some(i => i.ready))" @click="confirmRelinkAndLoad">
          开始加载场景（模型 {{ relinkDialog.items.filter(i => i.ready).length }} / {{ relinkDialog.items.length }}{{ relinkDialog.mediaItems.length ? ` · 媒体 ${relinkDialog.mediaItems.filter(m => m.ready).length} / ${relinkDialog.mediaItems.length}` : '' }}）
        </button>
        <button type="button" @click="relinkDialog.open = false">取消</button>
      </div>
    </dialog>
    <input ref="sceneConfigPicker" hidden type="file" accept=".json,.scene.json,.gim-scene.json" @change="handleImportSceneConfig" />
    <input ref="gimPicker" hidden type="file" accept=".gim" @change="select($event,false)">
    <input ref="vectorPicker" hidden type="file" multiple accept=".kml,.kmz,.shp,.shx,.dbf,.prj,.cpg,.zip,.dat" @change="selectVectors">
    <input ref="elevationPicker" hidden type="file" accept=".dat,.txt,.csv" @change="selectElevationFile">
    <input ref="filePicker" hidden type="file" accept=".ply,.spz,.sog,.zip,.las,.copc.laz" @change="select($event, false)" />
    <input ref="directoryPicker" hidden type="file" webkitdirectory multiple @change="select($event, true)" />
    <div v-if="activeSnapHover" class="snap-reticle" :class="activeSnapHover.kind==='顶点'?'vertex':activeSnapHover.kind==='边中点'?'mid':activeSnapHover.kind==='边线'?'edge':'face'"
      :style="{ left: activeSnapHover.screen.x + 'px', top: activeSnapHover.screen.y + 'px' }">
      <span class="snap-glyph" aria-hidden="true"></span>
      <span class="snap-tag">{{ activeSnapHover.kind }}</span>
    </div>
    <div v-if="align.active" class="align-pins" aria-label="点对点对齐标记">
      <template v-for="(scr, idx) in align.screens" :key="idx">
        <div v-if="scr?.source" class="align-anchor" :class="[idx===0?'source':'source2', { selected: isAlignSelected(idx as 0|1,'source') }]"
          :style="{ left: scr.source.x + 'px', top: scr.source.y + 'px' }">
          <span class="anchor-point" aria-hidden="true"></span>
          <span class="anchor-leader" aria-hidden="true"></span>
          <button type="button" class="align-pin" :class="idx===0?'source':'source2'" @click.stop="selectAlignPoint(idx as 0|1,'source')" title="点击激活源点三维平移手柄">
            源{{ idx+1 }}{{ align.pairs[idx].sourceSnap ? '·' + align.pairs[idx].sourceSnap : '' }}
          </button>
        </div>
        <div v-if="scr?.target" class="align-anchor" :class="[idx===0?'target':'target2', { selected: isAlignSelected(idx as 0|1,'target') }]"
          :style="{ left: scr.target.x + 'px', top: scr.target.y + 'px' }">
          <span class="anchor-point" aria-hidden="true"></span>
          <span class="anchor-leader" aria-hidden="true"></span>
          <button type="button" class="align-pin" :class="idx===0?'target':'target2'" @click.stop="selectAlignPoint(idx as 0|1,'target')" title="点击激活目标点三维平移手柄">
            目{{ idx+1 }}
          </button>
        </div>
      </template>
    </div>
    <div v-if="activeLoading" class="gim-loading" role="status" aria-live="polite">
      <div class="gim-spinner" aria-hidden="true"></div>
      <div class="gim-loading-body">
        <div class="gim-loading-head">
          <strong>{{ activeLoading.title }}</strong>
          <span v-if="activeLoading.percent !== undefined">{{ activeLoading.percent }}%</span>
        </div>
        <small>{{ activeLoading.detail }}</small>
        <div class="gim-progress-track">
          <div v-if="activeLoading.percent !== undefined" key="determinate" class="gim-progress-fill" :style="{ width: activeLoading.percent + '%' }"></div>
          <div v-else key="indeterminate" class="gim-progress-fill indeterminate"></div>
        </div>
      </div>
    </div>
    <div v-if="notice" class="world-limit" role="status">{{ notice }}</div>
    <SemanticInspector
      v-if="gimMode"
      :entity="semanticSelectedEntity"
      :ledger-entry="semanticSelectedId !== undefined ? semanticLedger[semanticSelectedId] : undefined"
      :highlight-mode="semanticHighlightMode"
      :drawing-point-name="semanticDraw.active ? semanticDraw.pointName : undefined"
      :can-confirm-draw="semanticDraw.active && semanticDraw.points.length >= 1"
      :active-sub-volume-name="semanticActiveSubName"
      :editing-sub-volume-name="editingSemanticSubVolume?.name"
      @close="cancelSemanticSubDraw(); semanticSubEditing = false; semanticActiveSubName = undefined; semanticSelectedId = undefined; syncSemanticOverlay(); updateTool()"
      @focus="semanticSelectedEntity && selectSemanticEntity(semanticSelectedEntity, true)"
      @update:highlight-mode="mode => { semanticHighlightMode = mode; }"
      @update-ledger="updateSemanticLedger"
      @start-draw="startSemanticSubDraw"
      @confirm-draw="applySemanticManualDims(true)"
      @cancel-draw="cancelSemanticSubDraw"
      @select-sub-volume="name => selectSemanticSubVolume(name, false)"
      @edit-sub-volume="editSemanticSubVolume"
      @finish-sub-edit="finishSemanticSubEdit"
      @delete-sub-volume="deleteSemanticSubVolume"
    />
    <SemanticGenerateModal
      v-if="gimMode"
      :open="semanticGenOpen"
      :gim-name="activeGimLayer?.name"
      :gim-digest="activeGimLayer?.gim?.digest"
      :initial-matrix="activeGimMatrix"
      @close="semanticGenOpen = false"
      @submitted="onSemanticTaskSubmitted"
    />
    <div v-if="semanticTask.active" class="sem-task-card" role="status" aria-live="polite">
      <div class="sem-task-head">
        <strong>高斯单体语义化</strong>
        <span>{{ Math.round(semanticTask.progress) }}%</span>
      </div>
      <small>{{ semanticTask.stage }}</small>
      <div class="sem-task-track">
        <div class="sem-task-fill" :style="{ width: `${Math.min(100, Math.max(2, semanticTask.progress))}%` }" />
      </div>
      <button type="button" class="sem-task-cancel" @click="cancelRunningSemanticTask">取消计算</button>
    </div>
    <SourceRootsModal :open="sourceRootsOpen" @close="sourceRootsOpen = false" />
    <ViewportWatermark :module="gimMode ? 'gim' : 'viewer'" :bottom-offset="10" :right-offset="12" />
    <footer><span role="status">{{ message || (layers.find(l => l.status === '正在读取本地模型') ? '正在读取本地模型' : '') || stats || '可拖入本地模型文件或文件夹' }}</span>
      <span v-if="mapLoaded && parentVisible">{{ attribution }}</span>
      <span class="guide">{{ measureHint || 'WASD 移动 · +/- 调速 · 左键原地转向 · 中键平移 · 右键点击移至目标 · 滚轮缩放' }}</span></footer>
  </main>
</template>
<style scoped src="./viewer.css"></style>

<style scoped>
.gim-view .dock{left:auto;right:10px}.gim-tree{position:absolute;left:10px;top:var(--dock-top);width:min(290px,28vw);max-height:calc(100vh - var(--dock-top) - 56px);z-index:2}.gim-view small{overflow-wrap:anywhere}
.gim-view .coordinate-section .field{grid-template-columns:minmax(76px,42%) minmax(0,1fr);align-items:start}.gim-view .coordinate-section .field>:first-child{overflow-wrap:anywhere}
.gim-loading{position:absolute;left:50%;top:calc(var(--dock-top) + 4px);transform:translateX(-50%);z-index:6;display:flex;align-items:center;gap:12px;min-width:min(300px,76vw);max-width:420px;padding:10px 16px;border-radius:10px;background:rgba(15,23,36,0.88);border:1px solid rgba(148,163,184,0.28);box-shadow:0 8px 24px rgba(0,0,0,0.4);backdrop-filter:blur(10px);color:#e2ecf7;pointer-events:none}
.gim-spinner{width:22px;height:22px;flex:0 0 22px;border-radius:50%;border:2.5px solid rgba(56,189,248,0.22);border-top-color:#38bdf8;animation:gim-spin .85s linear infinite}
.gim-loading-body{flex:1;min-width:0;display:grid;gap:6px}
.gim-loading-head{display:flex;align-items:baseline;justify-content:space-between;gap:12px;font-size:14px}
.gim-loading-head span{color:#38bdf8;font-variant-numeric:tabular-nums;font-weight:600}
.gim-loading-body small{color:#94a3b8;font-size:12px}
.gim-progress-track{position:relative;height:5px;border-radius:999px;background:rgba(148,163,184,0.2);overflow:hidden}
.gim-progress-fill{height:100%;border-radius:999px;background:linear-gradient(90deg,#0284c7,#38bdf8);transition:width .16s ease-out}
.gim-progress-fill.indeterminate{position:absolute;width:42%;animation:gim-slide 1.2s ease-in-out infinite}
@keyframes gim-spin{to{transform:rotate(360deg)}}
@keyframes gim-slide{0%{left:-42%}100%{left:100%}}
.align-box{display:grid;gap:6px;margin-top:8px}
.align-active{background:#0369a1 !important;border-color:#38bdf8 !important;color:#fff !important}
.align-card{display:grid;gap:6px;padding:8px;border-radius:8px;background:rgba(15,23,36,0.65);border:1px solid rgba(148,163,184,0.22)}
.align-toggles{display:flex;flex-wrap:wrap;align-items:center;gap:8px;font-size:11px;color:#cbd5e1}
.align-toggles label{display:inline-flex;align-items:center;gap:4px;cursor:pointer}
.align-clip-btn{margin-left:auto;padding:2px 7px;border-radius:4px;border:1px solid rgba(148,163,184,0.32);background:transparent;color:#e2ecf7;font-size:11px;cursor:pointer}
.align-clip-btn.on{background:#184d65;border-color:#38bdf8;color:#fff}
.align-clip-btn:disabled{opacity:.4;cursor:not-allowed}
.align-pair-group{display:grid;gap:4px;padding-top:4px;border-top:1px solid rgba(148,163,184,0.14)}
.align-pair-title{font-size:11px;color:#94a3b8;font-weight:600}
.align-row{display:flex;align-items:center;gap:5px;font-size:12px}
.align-dot{width:8px;height:8px;border-radius:50%;flex:0 0 8px}
.align-dot.source,.align-anchor.source .anchor-point{background:#38bdf8}
.align-dot.target,.align-anchor.target .anchor-point{background:#fb923c}
.align-dot.source2,.align-anchor.source2 .anchor-point{background:#34d399}
.align-dot.target2,.align-anchor.target2 .anchor-point{background:#e879f9}
.align-coord{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#94a3b8;font-variant-numeric:tabular-nums}
.align-row button{padding:2px 6px;border-radius:4px;border:1px solid rgba(148,163,184,0.28);background:transparent;color:#e2ecf7;font-size:11px;cursor:pointer}
.align-row button.on{background:#184d65;border-color:#38bdf8;color:#fff}
.align-row button:disabled{opacity:.4;cursor:not-allowed}
.align-delta{display:grid;gap:2px;font-size:11px;color:#94a3b8}
.align-delta code{color:#fde047;font-size:11px;overflow-wrap:anywhere}
.align-actions{display:grid;grid-template-columns:1fr auto;gap:6px}
.align-pins{position:absolute;inset:0;pointer-events:none;z-index:4;overflow:hidden}
.align-anchor{position:absolute;pointer-events:none}
.anchor-point{position:absolute;left:-3px;top:-3px;width:6px;height:6px;border-radius:50%;border:1.5px solid #fff;box-shadow:0 0 4px rgba(0,0,0,0.8)}
.anchor-leader{position:absolute;left:2px;top:2px;width:18px;height:1px;background:rgba(255,255,255,0.6);transform-origin:left center;transform:rotate(38deg)}
.align-pin{position:absolute;left:16px;top:12px;pointer-events:auto;padding:2px 7px;border-radius:999px;border:1px solid rgba(255,255,255,0.45);background:rgba(15,23,36,0.86);color:#f8fafc;font-size:11px;font-weight:600;white-space:nowrap;cursor:pointer;box-shadow:0 2px 10px rgba(0,0,0,0.45)}
.align-pin.source{border-color:#38bdf8}
.align-pin.target{border-color:#fb923c}
.align-pin.source2{border-color:#34d399}
.align-pin.target2{border-color:#e879f9}
.align-anchor.selected .align-pin{border-color:#fde047;box-shadow:0 0 0 2px rgba(253,224,71,0.45)}
.align-anchor.selected .anchor-point{box-shadow:0 0 0 2px #fde047}
.snap-reticle{position:absolute;pointer-events:none;z-index:5}
.snap-glyph{position:absolute;left:-7px;top:-7px;width:14px;height:14px;box-sizing:border-box;border:2px solid #fde047;box-shadow:0 0 8px rgba(253,224,71,0.75)}
.snap-reticle.vertex .snap-glyph{border-color:#fde047;background:rgba(253,224,71,0.2)}
.snap-reticle.mid .snap-glyph{border-color:#34d399;transform:rotate(45deg);background:rgba(52,211,153,0.2)}
.snap-reticle.edge .snap-glyph{border-color:#38bdf8;border-radius:3px}
.snap-reticle.face .snap-glyph{left:-5px;top:-5px;width:10px;height:10px;border-radius:50%;border-color:#93c5fd;border-width:1.5px;box-shadow:0 0 6px rgba(147,197,253,0.6)}
.snap-tag{position:absolute;left:12px;top:-18px;padding:1px 6px;border-radius:4px;background:rgba(15,23,36,0.9);border:1px solid rgba(253,224,71,0.6);color:#fef08a;font-size:10px;font-weight:600;white-space:nowrap}
.scene-choices{width:min(360px,86vw);max-width:min(360px,86vw);box-sizing:border-box}
.scene-choices button:disabled{opacity:.45;cursor:not-allowed}
.scene-sep{margin:6px 6px 4px;padding-top:6px;border-top:1px solid rgba(148,163,184,0.2);font-size:11px;color:#94a3b8;font-weight:600}
.scene-empty{padding:6px 10px 8px;font-size:12px;color:#64748b}
.scene-list{display:flex;flex-direction:column;gap:2px;max-height:min(56vh,460px);overflow-y:auto}
.scene-list .scene-item{flex:0 0 auto}
.scene-more{margin-top:4px;padding:6px 8px !important;border-top:1px solid rgba(148,163,184,0.2) !important;border-radius:0 0 6px 6px;justify-content:center !important;color:#7dd3fc !important;font-size:12px;font-weight:500}
.scene-more:hover{background:rgba(56,189,248,0.14) !important;color:#bae6fd !important}
.scene-history-dialog{width:min(480px,92vw)}
.scene-history-head{display:flex;align-items:center;justify-content:space-between;gap:8px}
.scene-history-close{width:26px;height:26px;padding:0;border:0;border-radius:6px;background:transparent;color:#94a3b8;font-size:16px;line-height:1;cursor:pointer}
.scene-history-close:hover{background:rgba(148,163,184,0.18);color:#f8fafc}
.scene-history-list{display:flex;flex-direction:column;gap:6px;max-height:min(60vh,460px);overflow-y:auto;padding-right:4px}
.scene-history-list .scene-item{flex:0 0 auto;padding:4px 6px;border-radius:8px;background:rgba(30,41,59,0.45);border:1px solid rgba(148,163,184,0.14)}
.scene-history-list .scene-item.current{background:rgba(56,189,248,0.14);border-color:rgba(56,189,248,0.35)}
.scene-history-list .scene-open,.scene-history-list .scene-act{background:transparent;border:0;cursor:pointer}
.scene-history-list .scene-open{padding:5px 6px !important;gap:3px}
.scene-history-list .scene-open:hover{background:rgba(148,163,184,0.14)}
.scene-item{display:flex;align-items:center;gap:4px;width:100%;max-width:100%;box-sizing:border-box;padding:2px 4px;border-radius:6px;overflow:hidden}
.scene-item.current{background:rgba(56,189,248,0.12)}
.scene-open{flex:1 1 0;min-width:0;width:0 !important;display:grid !important;grid-template-columns:minmax(0,1fr);gap:2px;text-align:left;padding:5px 6px !important;border-radius:5px;overflow:hidden;white-space:normal !important}
.scene-open .scene-name{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px;color:#e2ecf7}
.scene-open small{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11px;color:#94a3b8}
.scene-act{flex:0 0 auto;width:auto !important;white-space:nowrap;padding:3px 6px !important;font-size:11px !important;color:#94a3b8 !important;border-radius:4px}
.scene-act:hover{color:#e2ecf7 !important;background:rgba(148,163,184,0.18) !important}
.scene-act.danger:hover{color:#fca5a5 !important;background:rgba(239,68,68,0.2) !important}
.scene-dialog{position:fixed;left:50%;top:50%;transform:translate(-50%,-50%);margin:0;z-index:20;width:min(440px,90vw);padding:16px;border-radius:12px;border:1px solid rgba(148,163,184,0.3);background:rgba(15,23,36,0.96);color:#e2ecf7;box-shadow:0 16px 48px rgba(0,0,0,0.6);backdrop-filter:blur(12px)}
.scene-dialog[open]{display:grid;gap:10px}
.scene-dialog strong{font-size:14px}
.scene-dialog small{font-size:12px;color:#94a3b8;line-height:1.45}
.scene-dialog input[type="text"]{width:100%;box-sizing:border-box;padding:7px 10px;border-radius:6px;border:1px solid rgba(148,163,184,0.3);background:rgba(15,23,36,0.8);color:#f8fafc;font-size:13px}
.scene-dialog-actions{display:flex;flex-wrap:wrap;justify-content:flex-end;gap:8px;margin-top:4px}
.scene-dialog-actions button,.relink-row button{padding:6px 12px;border-radius:6px;border:1px solid rgba(148,163,184,0.3);background:rgba(30,41,59,0.85);color:#e2ecf7;font-size:12px;cursor:pointer}
.scene-dialog-actions button.primary{background:#0284c7;border-color:#38bdf8;color:#fff}
.scene-dialog-actions button:disabled{opacity:.45;cursor:not-allowed}
.relink-list{display:grid;gap:6px;max-height:240px;overflow:auto}
.relink-row{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:8px 10px;border-radius:8px;background:rgba(30,41,59,0.55);border:1px solid rgba(148,163,184,0.2)}
.relink-meta{min-width:0;display:grid;gap:2px}
.relink-meta span{font-size:12px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.relink-meta small{font-size:11px;color:#94a3b8;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.relink-ok{font-size:12px;color:#34d399;font-weight:600;white-space:nowrap}
.relink-actions{display:flex;align-items:center;gap:6px;flex:0 0 auto}
.relink-actions button.primary{background:#0284c7;border-color:#38bdf8;color:#fff}
.section-type-row{display:flex;align-items:center;justify-content:space-between;gap:8px}
.clip-pick-btn{padding:2px 8px;border-radius:4px;border:1px solid rgba(148,163,184,0.35);background:rgba(30,41,59,0.7);color:#e2ecf7;font-size:11px;cursor:pointer;white-space:nowrap}
.clip-pick-btn.on{background:#0284c7;border-color:#38bdf8;color:#fff}
.vector-range-field>span:first-child{white-space:nowrap}
.vector-range-ctrl{display:flex;align-items:center;gap:8px;min-width:0}
.vector-range-ctrl input[type="range"]{flex:1 1 auto;min-width:0;margin:0}
.vector-range-val{flex:0 0 46px;text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums;font-size:12px;color:#cbd5e1}
.vector-height-hint{margin:0;padding:6px 8px;border-radius:4px;font-size:12px;line-height:1.45;border:1px solid transparent}
.vector-height-hint.warn{color:#fde68a;background:rgba(245,158,11,0.12);border-color:rgba(245,158,11,0.32)}
.vector-height-hint.info{color:#bae6fd;background:rgba(56,189,248,0.1);border-color:rgba(56,189,248,0.28)}
.vector-elev-field>span:first-child,.vector-offset-field>span:first-child{white-space:nowrap}
.vector-elev-actions{display:flex;align-items:center;gap:6px;min-width:0}
.vector-elev-btn{padding:4px 8px;border-radius:4px;border:1px solid rgba(56,189,248,0.45);background:rgba(2,132,199,0.22);color:#e0f2fe;font-size:12px;cursor:pointer;white-space:nowrap}
.vector-elev-btn.secondary{border-color:rgba(148,163,184,0.35);background:rgba(30,41,59,0.7);color:#cbd5e1}
.vector-elev-btn:disabled{opacity:.45;cursor:not-allowed}
.vector-offset-ctrl{display:flex;align-items:center;gap:6px;min-width:0}
.vector-offset-ctrl input[type="number"]{flex:1 1 auto;min-width:0}
.vector-offset-unit{flex:0 0 auto;font-size:12px;color:#94a3b8}
.vector-tower-group{border-top:1px solid var(--line);padding-top:8px;display:grid;gap:6px}
.vector-tower-header{padding:0}
.vector-tower-body{display:grid;gap:6px}
.vector-tower-search{display:flex;align-items:center;gap:6px}
.panel-body .vector-tower-search input{flex:1 1 auto;min-width:0;height:28px;font-size:12px;padding:0 8px;box-sizing:border-box}
.panel-body .vector-tower-search button{flex:0 0 28px;width:28px;height:28px;min-height:28px;padding:0;margin:0;box-sizing:border-box;display:inline-flex;align-items:center;justify-content:center;border-radius:4px;border:1px solid rgba(56,189,248,0.45);background:rgba(2,132,199,0.22);color:#e0f2fe;cursor:pointer}
.vector-tower-list{max-height:260px;overflow:auto;display:grid;gap:2px;padding-right:2px;scrollbar-width:thin;scrollbar-color:#425369 transparent}
.vector-tower-empty{margin:4px 0;font-size:12px;color:#94a3b8;text-align:center}
.vector-tower-item{border-radius:4px;background:rgba(15,23,36,0.45)}
.vector-tower-item .layer-row{padding:2px 4px}
.tower-detail{display:grid;gap:8px;padding:8px 10px;border-top:1px solid rgba(148,163,184,0.14);font-size:12px}
.tower-reset-btn{justify-self:start;font-size:11px;padding:3px 8px}
.vec-header{display:grid;padding:2px 2px 2px}
.vec-title{font-size:13px;font-weight:600;color:#f1f5f9;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.vec-card{border-top:1px solid var(--line);padding-top:6px;display:grid;gap:6px}
.panel-body .vec-card-head{width:100%;display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 8px;margin:0;border:0;border-radius:4px;background:var(--row-surface);color:#e2e8f0;font-size:12px;font-weight:600;cursor:pointer;text-align:left;box-shadow:none}
.viewer .panel-body .vec-card-head:enabled:hover{background:#263448;color:#fff;box-shadow:none}
.vec-card-title{display:inline-flex;align-items:center;gap:6px;white-space:nowrap}
.vec-caret{display:inline-block;font-size:10px;color:#94a3b8;transition:transform .15s ease}
.vec-caret.open{transform:rotate(90deg);color:var(--active)}
.vec-badge{padding:1px 6px;border-radius:4px;font-size:11px;font-weight:500;color:#94a3b8;background:rgba(148,163,184,0.12);white-space:nowrap;max-width:140px;overflow:hidden;text-overflow:ellipsis}
.vec-badge.active{color:var(--active);background:#193644}
.vec-card-body{display:grid;gap:10px;padding:2px 2px 4px}
.vec-chip-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:4px}
.panel-body .vec-chip{display:inline-flex;align-items:center;gap:6px;height:30px;padding:0 8px;margin:0;border:0;border-radius:4px;background:var(--row-surface);color:#b9d2f0;font-size:12px;cursor:pointer;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;box-shadow:none}
.viewer .panel-body .vec-chip:enabled:hover{background:#263448;color:#fff;box-shadow:none}
.panel-body .vec-chip.on{background:#193644;color:var(--active);box-shadow:none}
.viewer .panel-body .vec-chip.on:enabled:hover{background:#214658;color:var(--active);box-shadow:none}
.vec-chip-dot{flex:0 0 6px;width:6px;height:6px;border-radius:50%;background:rgba(148,163,184,0.45)}
.panel-body .vec-chip.on .vec-chip-dot{background:var(--active)}
.vec-stack-field{display:grid;gap:5px;padding-top:2px;font-size:12px;color:#94a3b8}
.vec-stack-field>span{font-size:11px;color:#94a3b8;white-space:nowrap}
.panel-body .vec-stack-field select{width:100%;min-width:0;height:30px;font-size:12px}
.vec-inline-field{display:grid;grid-template-columns:auto minmax(0,1fr);align-items:center;gap:10px;font-size:12px;color:#94a3b8}
.vec-inline-field>span:first-child{white-space:nowrap}
.vec-toggle-row{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:12px;color:#cbd5e1;cursor:pointer}
.vec-toggle-row input[type="checkbox"]{margin:0}
.vec-dat-box{display:grid;gap:6px;padding:8px;border-radius:4px;background:var(--row-surface)}
.vec-dat-row{display:flex;align-items:center;justify-content:space-between;gap:6px}
.vec-sub-label{font-size:11px;color:#94a3b8;white-space:nowrap}
.vec-seg{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:2px;padding:2px;border-radius:4px;background:var(--row-surface)}
.panel-body .vec-seg button{height:26px;padding:0 4px;margin:0;border:0;border-radius:3px;background:transparent;color:#94a3b8;font-size:11px;cursor:pointer;white-space:nowrap;box-shadow:none}
.viewer .panel-body .vec-seg button:enabled:hover{background:#263448;color:#fff;box-shadow:none}
.panel-body .vec-seg button.on{background:#193644;color:var(--active);font-weight:600;box-shadow:none}
.viewer .panel-body .vec-seg button.on:enabled:hover{background:#193644;color:var(--active);box-shadow:none}
.quality-hint{margin:0;padding:6px 8px;border-radius:4px;font-size:12px;line-height:1.45;color:#fecaca;background:rgba(239,68,68,0.12);border:1px solid rgba(248,113,113,0.35)}
.semantic-left-panel{display:flex;flex-direction:column;width:296px}
.semantic-panel-body{display:flex;flex-direction:column;gap:6px;padding:8px;flex:1;min-height:0;overflow:hidden}
.semantic-scope-bar{display:grid;grid-template-columns:repeat(3,1fr);gap:4px}
.semantic-scope-bar button{padding:4px;border-radius:4px;border:1px solid rgba(148,163,184,0.25);background:rgba(30,41,59,0.7);color:#cbd5e1;font-size:11px;cursor:pointer}
.semantic-scope-bar button.active{border-color:#22d3ee;background:rgba(6,182,212,0.26);color:#ecfeff}
.sem-export-panel{min-width:230px}
.sem-export-scope{display:grid;grid-template-columns:repeat(3,1fr);gap:4px;padding:4px 6px 6px;border-bottom:1px solid rgba(148,163,184,0.16);margin-bottom:4px}
.sem-export-scope button{padding:3px 4px;border-radius:4px;border:1px solid rgba(148,163,184,0.25);background:rgba(30,41,59,0.7);color:#cbd5e1;font-size:11px;cursor:pointer;text-align:center}
.sem-export-scope button.active{border-color:#22d3ee;background:rgba(6,182,212,0.28);color:#ecfeff}
.sem-export-scope button:disabled{opacity:0.4;cursor:not-allowed}
.sem-task-card{position:fixed;left:16px;bottom:48px;z-index:45;width:300px;padding:10px 12px;border-radius:8px;border:1px solid rgba(56,189,248,0.4);background:rgba(15,23,42,0.92);backdrop-filter:blur(8px);color:#e2e8f0;display:flex;flex-direction:column;gap:6px;box-shadow:0 8px 24px rgba(0,0,0,0.45);font-size:12px}
.sem-task-head{display:flex;justify-content:space-between;align-items:center}
.sem-task-card small{color:#94a3b8;font-size:11px;line-height:1.35}
.sem-task-track{height:5px;border-radius:99px;background:rgba(148,163,184,0.2);overflow:hidden}
.sem-task-fill{height:100%;background:linear-gradient(90deg,#06b6d4,#38bdf8);transition:width .25s ease}
.sem-task-cancel{align-self:flex-end;padding:3px 10px;border-radius:4px;border:1px solid rgba(248,113,113,0.45);background:rgba(185,28,28,0.25);color:#fecaca;font-size:11px;cursor:pointer}
.speed-scrub-btn{cursor:ew-resize;user-select:none;font-variant-numeric:tabular-nums;width:104px;flex-shrink:0;justify-content:space-between;padding:0 6px;gap:2px;transition:border-color .15s,background .15s}
.speed-scrub-btn .speed-text{display:inline-flex;align-items:center;gap:4px;white-space:nowrap}
.speed-scrub-btn .speed-val{width:38px;text-align:right;display:inline-block;font-weight:500}
.speed-scrub-btn .scrub-arrow{font-size:13px;line-height:1;color:#38bdf8;opacity:0.25;transition:opacity .15s,transform .15s}
.speed-scrub-btn:hover,.speed-scrub-btn.dragging{border-color:rgba(56,189,248,0.65);background:rgba(14,165,233,0.16);color:#e0f2fe}
.speed-scrub-btn:hover .scrub-arrow,.speed-scrub-btn.dragging .scrub-arrow{opacity:1}
.speed-scrub-btn:hover .scrub-arrow:first-child,.speed-scrub-btn.dragging .scrub-arrow:first-child{transform:translateX(-1px)}
.speed-scrub-btn:hover .scrub-arrow:last-child,.speed-scrub-btn.dragging .scrub-arrow:last-child{transform:translateX(1px)}
.bar.tools{position:relative}
.quality-ruler-wrap{display:inline-flex;align-items:center}
.quality-toggle-btn{width:54px;flex-shrink:0;justify-content:center;white-space:nowrap}
.quality-ruler-pop{position:absolute;top:calc(100% + 10px);right:0;z-index:40;display:flex;align-items:center;gap:8px;padding:7px 12px;border-radius:6px;border:1px solid rgba(56,189,248,0.4);background:rgba(15,23,42,0.95);backdrop-filter:blur(8px);box-shadow:0 8px 24px rgba(0,0,0,0.45);white-space:nowrap;transform-origin:right center;animation:rulerSlideLeft .16s ease-out}
@keyframes rulerSlideLeft{from{opacity:0;transform:scaleX(0.85) translateX(8px)}to{opacity:1;transform:scaleX(1) translateX(0)}}
.ruler-end{font-size:11px;color:#94a3b8;user-select:none}
.ruler-val{font-size:11px;color:#67e8f9;font-variant-numeric:tabular-nums;width:44px;text-align:right;user-select:none}
.ruler-track{position:relative;width:168px;height:22px;display:flex;align-items:center;cursor:ew-resize;user-select:none}
.ruler-fill{position:absolute;left:0;bottom:3px;height:3px;border-radius:2px;background:linear-gradient(90deg,#0284c7,#22d3ee);pointer-events:none}
.ruler-ticks{position:relative;width:100%;height:100%;display:flex;align-items:flex-end;justify-content:space-between;padding-bottom:3px;pointer-events:none}
.ruler-tick{width:1.5px;height:7px;background:rgba(148,163,184,0.45);border-radius:1px;transition:height .1s,background .1s}
.ruler-tick.major{width:2px;height:13px;background:rgba(148,163,184,0.75)}
.ruler-tick.active{background:#38bdf8}
.ruler-tick.current{width:2.5px;height:16px;background:#22d3ee;box-shadow:0 0 6px rgba(34,211,238,0.85)}
.quality-max-row{display:flex;gap:6px;align-items:center;min-width:0}
.quality-max-row input{flex:1 1 auto;min-width:0}
.quality-max-unit{flex:0 0 auto;font-size:12px;color:#94a3b8}
.panel-body .mini-reset-btn{flex:0 0 auto;height:28px;min-height:28px;padding:0 10px;margin:0;border-radius:4px;border:1px solid rgba(56,189,248,0.48);background:rgba(2,132,199,0.22);color:#e0f2fe;font-size:12px;font-weight:500;cursor:pointer;white-space:nowrap;box-shadow:none;transition:background .15s,border-color .15s}
.viewer .panel-body .mini-reset-btn:enabled:hover{background:rgba(14,165,233,0.34);border-color:rgba(56,189,248,0.8);color:#fff;box-shadow:none}
.hw-hint-card{display:grid;gap:4px;padding:8px 10px;border-radius:6px;border:1px solid rgba(148,163,184,0.22);background:rgba(15,23,36,0.6);font-size:11px;line-height:1.45;color:#94a3b8}
.hw-hint-title{font-size:11px;font-weight:600;color:#cbd5e1}
.hw-hint-gpu{color:#94a3b8;word-break:break-word}
.hw-hint-meta{color:#67e8f9}
.sem-draw-dock{display:flex;flex-direction:column;align-items:flex-start;gap:6px;margin-right:auto;pointer-events:none;max-width:640px}
.sem-draw-bar{pointer-events:auto;border:1px solid rgba(56,189,248,0.45);background:rgba(15,23,42,0.94);gap:6px;padding:4px 8px}
.sem-draw-title{font-size:12px;font-weight:600;color:#67e8f9;white-space:nowrap;max-width:160px;overflow:hidden;text-overflow:ellipsis}
.sem-draw-modes{display:inline-flex;gap:2px;padding:2px;border-radius:4px;background:rgba(30,41,59,0.85)}
.sem-draw-modes button{height:24px;min-height:24px;padding:0 8px;border-radius:3px;font-size:11px;color:#94a3b8;white-space:nowrap}
.sem-draw-modes button.on{background:#193644;color:#22d3ee;font-weight:600}
.sem-draw-step{font-size:11px;color:#cbd5e1;white-space:nowrap}
.sem-draw-act{height:24px;min-height:24px;padding:0 8px;border-radius:4px;font-size:11px;border:1px solid rgba(148,163,184,0.35);background:rgba(30,41,59,0.8);color:#e2e8f0;white-space:nowrap}
.sem-draw-act.primary{border-color:rgba(56,189,248,0.6);background:rgba(2,132,199,0.3);color:#e0f2fe}
.sem-draw-act.danger{border-color:rgba(248,113,113,0.45);background:rgba(185,28,28,0.22);color:#fecaca}
.sem-draw-act:disabled{opacity:.45;cursor:not-allowed}
.sem-draw-dims{pointer-events:auto;display:flex;align-items:center;gap:8px;padding:5px 10px;border-radius:6px;border:1px solid rgba(56,189,248,0.38);background:rgba(15,23,42,0.94);backdrop-filter:blur(8px);box-shadow:0 8px 24px rgba(0,0,0,0.4);font-size:11px;color:#cbd5e1}
.sem-draw-dims label{display:inline-flex;align-items:center;gap:4px;white-space:nowrap}
.sem-draw-dims label span{color:#94a3b8}
.sem-draw-dims label em{font-style:normal;color:#64748b}
.sem-draw-dims input[type="number"]{width:62px;height:24px;padding:0 6px;border-radius:4px;border:1px solid rgba(148,163,184,0.32);background:rgba(30,41,59,0.9);color:#f1f5f9;font-size:12px;font-variant-numeric:tabular-nums}
.sem-draw-apply{height:24px;padding:0 10px;border-radius:4px;border:1px solid rgba(56,189,248,0.6);background:rgba(2,132,199,0.32);color:#e0f2fe;font-size:11px;cursor:pointer;white-space:nowrap}
.sem-draw-apply:hover{background:rgba(14,165,233,0.45);color:#fff}
</style>
