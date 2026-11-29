<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, toRaw, watch } from 'vue';
import CoordinateAnnotations from './CoordinateAnnotations.vue';
import ViewportCube from '../../components/ViewportCube.vue';
import { providers, readMapService, type Provider, type RasterLayer } from './map-service';
import type { MapOptions } from './project-map';
import type { ViewerSection } from './viewer-sections';
import ViewerIcon from './ViewerIcon.vue';
import TransformEditor from '../../components/home/TransformEditor.vue';
import type { TransformParameters } from '../../coordinate-math';
import { readOrigin, cgcsProjections, isGeographic, metricCode, convertOrigin, geographicPosition, sceneOffset, type GeoOrigin } from './viewer-origin';
import { mountViewControls } from '../workbench/view-controls';
import '../../view-gizmo.css';
import { GaussianViewer } from '../../engine/modules/GaussianViewer';
import { collectDirectoryFiles, pickDirectory, type PickedDirectoryHandle } from '../../shared/directory-selection';
import { localModel } from './local-model';
import { readLocalLas } from './local-las';
import {copcApi,submitCopc,type CopcJob} from '../../api/copc';
import {getApiKey} from '../../api/api-auth';
import {useBackgroundCacheStore} from '../../stores/background-cache-store';
const pointChoices=ref<{file:File;path:string;sidecar?:File}[]>([]);
const canvas = ref<HTMLCanvasElement>(),
  viewport = ref<HTMLElement>();
const filePicker = ref<HTMLInputElement>(),
  directoryPicker = ref<HTMLInputElement>();
const kmlPicker=ref<HTMLInputElement>(),shpPicker=ref<HTMLInputElement>();
const vectors=reactive<{id:number;name:string;format:string;crs:string;visible:boolean;overlay:boolean;heights:string;features:{name:string;attributes:Record<string,unknown>}[]}[]>([]);
const vectorFeature=ref(0);
const currentVector=computed(()=>vectors.find(v=>v.id===selectedId.value));
function selectVector(id:number,focus=false){
  selectedId.value=id; panel.value='vector';vectorFeature.value=0;
  if(focus)viewer?.focusLayer(id);
}
function removeVector(id:number){
  viewer?.removeLayer(id);
  vectors.splice(vectors.findIndex(v=>v.id===id),1);
  if(selectedId.value===id){selectedId.value=0;panel.value=undefined;}
}
function chooseVector(format:'kml'|'shp'){
  if(menu.value)menu.value.open=false;
  (format==='shp'?shpPicker:kmlPicker).value?.click();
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
  await previous;
  message.value='正在读取矢量数据';
  try {
    const {readVectors}=await import('./vector-data');
    const datasets=await readVectors(files,name=>window.prompt(name+' 缺少投影定义，请输入源 EPSG 编号或投影 WKT'),paths);
    for(const data of datasets){
      lifetime.signal.throwIfAborted();
      const shape=data.features[0].shapes[0],point=shape.rings[0][0];
      const origin:GeoOrigin=base??{epsg:4326,offset:mapLoaded.value?[lng.value,lat.value,altitude.value]:[point[0],point[1],shape.mode==='绝对高度'?point[2]:0]};
      const id=nextLayerId++;
      const firstVisibleLayer=!vectors.some(v=>v.visible) && !layers.some(l=>l.visible && viewer?.loaded(l.id));
      await viewer.addVector(id,data,origin);
      if(!base)rememberBase(origin);
      vectors.push({id,name:data.name,format:data.format,crs:data.crs,visible:true,overlay:false,
        heights:[...new Set(data.features.flatMap(f=>f.shapes.map(s=>s.mode)))].join('、'),
        features:data.features.map(f=>({name:f.name,attributes:f.attributes}))});
      layersOpen.value=true;selectVector(id,firstVisibleLayer);
    }
    message.value='';
  }catch(error){message.value=String(error);}
  finally{done();}
}
const menu = ref<HTMLDetailsElement>();
const layers = reactive<
  {
    id: number;
    name: string;
    format?: string;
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
    originDraft?: { epsg: string; offset: [string, string, string]; heightDatum: string; message: string };
    baseline?: TransformParameters;
    transform: TransformParameters;
  }[]
>([]);
const selectedId = ref(0);
const layersOpen = ref(false);
type Panel = 'properties' | 'clip' | 'settings' | 'map' | 'vector' | 'annotations';
const panel = ref<Panel>();
function togglePanel(next: Panel) {
  panel.value = panel.value === next ? undefined : next;
}
function selectLayer(id: number) {
  selectedId.value = id;
  panel.value = 'properties';
}
const selected = computed(() => layers.find((l) => l.id === selectedId.value));
const transformOpen = ref(false);
watch([panel, selectedId], () => { transformOpen.value = false; layerClipOpen.value=false; });
const sceneTarget = reactive({id:0, name:'整个场景', visible:true, loading:false, sections:[] as ViewerSection[], activeSection:undefined as number|undefined});
const layerClipOpen = ref(false);
const target = computed(() => panel.value==='clip' ? sceneTarget : selected.value);
const editingClip = computed(() => panel.value==='clip' || (panel.value==='properties' && layerClipOpen.value));
const active = computed(() => target.value?.sections.find(rule=>rule.id===target.value?.activeSection));
function updateTool() {
  const rule = active.value;
  viewer?.axisTools(editingClip.value && target.value?.visible ? target.value.id : undefined);
  if (editingClip.value && target.value?.visible && rule?.axis==='box' && rule.boundary) {
    viewer?.editBoxNode(rule.box);
    viewer?.boxTool(value=>{rule.box=value;});
    return;
  }
  const layer = selected.value;
  viewer?.edit(layer?.id ?? 0, panel.value === 'properties' && layer?.visible && !editingClip.value ? transformOpen.value : false, (value) => {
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
  return { provider, key:'', keyParameter:'key', elevationParameter:'key', imagery:true, labels:false, dem:false, heightOffset:0, endpoint:'',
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
const configured = ref(!!profiles[initial.provider]), expanded = ref(true), parentVisible = ref(true);
if (configured.value) layersOpen.value = true;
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
  try {
    if (!await applyMap(next) || revision!==selectionRevision) return;
    Object.assign(mapOptions,{imageLayer:undefined,labelLayer:undefined,elevationLayer:undefined},next);
    configured.value=layersOpen.value=true;
    profiles[next.provider]=next;
    try { localStorage.setItem(profileKey,JSON.stringify({active:next.provider,sources:profiles})); }
    catch { mapStatus.value='地图已切换，浏览器未允许保存配置'; }
  } finally { if(revision===selectionRevision) switching.value=false; }
}
let mapRevision = 0;
let mapWasVisible = false;
watch(parentVisible, () => {
  if (configured.value) void applyMap();
});
function toggleMapLayer(kind: 'imagery'|'labels'|'dem') {
  mapOptions[kind]=!mapOptions[kind];
  if (draft.value.provider===mapOptions.provider) draft.value[kind]=mapOptions[kind];
  void applyMap();
}
function rememberBase(origin: GeoOrigin) {
  const point = geographicPosition(origin);
  base = origin; hasBase.value = true;
  [lng.value, lat.value] = point; altitude.value = origin.offset[2];
  if (configured.value) void applyMap();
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
    mapLoaded.value = layersOpen.value = true;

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
onMounted(() => {
  controls = mountViewControls(viewport.value!, {
    direction: (value) => viewer?.direction(value),
    orbit: (x, y) => viewer?.orbit(x, y),
    projection: (o) => viewer?.projection(o),
  });
  try {
    viewer = new GaussianViewer(canvas.value!, viewport.value!, value => { stats.value = value; }, o => controls?.update(o), () => showNotice('已缩放至全球范围'));
    if (configured.value) void applyMap();
  } catch (error) { message.value = String(error); }
});
const showGrid = ref(true), showAxes = ref(true);
watch([showGrid, showAxes], ([grid, axes]) => {
  if (viewer) { viewer.showGrid = grid; viewer.showAxes = axes; }
});
const message = ref(''),
  stats = ref('');
let nextSectionId = 1;
const newAxis = ref<ViewerSection['axis']>('box');
const boxAlreadyPresent = computed(() => newAxis.value === 'box' && target.value?.sections.some(rule => rule.axis === 'box'));
const lifetime = new AbortController();
watch([panel, editingClip, active, selectedId, transformOpen, () => active.value?.boundary, () => target.value?.visible], updateTool);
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
const resources = new Map<number, { urls: string[]; controller: AbortController }>();
function releaseLayer(id: number) {
  const resource = resources.get(id);
  resources.delete(id);
  if (resource && [...resources.values()].includes(resource)) return;
  resource?.controller.abort();
  resource?.urls.forEach(url => URL.revokeObjectURL(url));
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
function positionLayer(layer: typeof layers[number], origin: GeoOrigin, reference = base ?? origin) {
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
  const next: TransformParameters = { translation, rotation_degrees: [0, 0, angle], scale: [scale, scale, 1] };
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
    heightDatum:selected.value.heightDatum, epsg: String(origin.epsg), offset: origin.offset.map(String) as [string, string, string], message: '',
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
    const origin = {epsg,offset};
    if(layer.origin?.epsg===epsg && offset.every((v,i)=>v===layer.origin!.offset[i])) {
      layer.heightDatum=draft.heightDatum;
      layer.originDraft=undefined;
      return;
    }
    const establishBase = !base || (layers.length === 1 && !!layer.origin);
    positionLayer(layer, origin, establishBase ? origin : base);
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
) {
  if (!files.length) return;
  if (directory && !paths.some(p=>/(?:^|\/)(lod-meta\.json|meta\.json|[^/]+\.lcc2?)$/i.test(p))) {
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
  const id = nextLayerId++;
  const controller = new AbortController(), urls: string[] = [];
  resources.set(id, { controller, urls });
  layers.push({
    id,
    name: directory ? paths[0].split('/')[0] : files[0].name,
    visible: true,
    sections: [],
    projected: false,
    heightDatum: '待确认',
    pointPixels: 0,
    status: '正在读取本地模型',
    loading: true,
    geo: '未确定地理原点',
    transform: { translation: [0, 0, 0], rotation_degrees: [0, 0, 0], scale: [1, 1, 1] },
  });
  layersOpen.value = true;
  selectLayer(id);
  const layer = layers[layers.length - 1];
  const previous = pending;
  let done!: () => void;
  pending = new Promise<void>((resolve) => {
    done = resolve;
  });
  await previous;
  try {
    lifetime.signal.throwIfAborted();
    let candidate: GeoOrigin | undefined;
    const entries = new Map(files.map((file, i) => [paths[i], file]));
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
    if (sidecar) {
      try {
        const {matchCopc}=await import('./local-copc');
        const copc=await matchCopc(files[0],sidecar,controller.signal);
        model={filename:sidecar.name,url:'',copc};
        layer.format='COPC';
        if (copc.origin) onOrigin(copc.origin);
      } catch (error) { controller.signal.throwIfAborted(); layer.pointHint='同名 COPC 无法使用：'+String(error); }
    }
    model??=await localModel(entries,urls,controller.signal,onOrigin,reason=>{layer.geo=reason;},format=>{layer.format=format;});
    if (model.points) {
      layer.las=files[0];
      if (directoryChecked && model.points.total>model.points.cloud.count)
        layer.pointHint ||= '同目录未找到同名 COPC，当前显示抽稀预览。';
    }
    lifetime.signal.throwIfAborted();
    if (!viewer) throw new Error('三维视口初始化失败，请刷新页面重试');
    if (model.environment) layer.environment={file:model.environment, visible:false, expanded:false, busy:false};
    const loading = viewer.add(id, model, (value) => {
      layer.status = value;
    });
    viewer.visible(id, layer.visible);
    viewer.transform(id, layer.transform);
    const result = await loading;
    layer.splatCount = result?.count;
    if (result?.displayed !== undefined) layer.displayedPoints = result.displayed;
    if (layer.format === 'PLY' && result?.compressed) layer.format = 'PLY Compressed';
    if (viewer.loaded(id) && !candidate)
      layer.originDraft = { epsg: '', offset: ['', '', ''], heightDatum:'待确认', message: '' };
    if (viewer.loaded(id) && candidate) {
      if (!base) rememberBase(candidate);
      if (layer.visible) viewer.focusLayer(id);
    }
    updateTool();
  } catch (error) {
    layer.status = String(error);
  } finally {
    layer.loading = false;
    done();
  }
}
async function choose(directory: boolean) {
  if (menu.value) menu.value.open = false;
  if (!directory) { filePicker.value?.click(); return; }
  try {
    const picked = await pickDirectory(() => directoryPicker.value?.click());
    if (picked) await open(picked.files, true, picked.paths);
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
        message.value = '请在「加载模型」中选择「加载数据集目录」';
        return;
      }
      const files: File[] = [],
        paths: string[] = [];
      await collectDirectoryFiles(handle, handle.name, files, paths);
      await open(files, true, paths);
    } catch (error) {
      message.value = String(error);
    }
  } else if (file) await open([file], false);
}
function select(event: Event, directory: boolean) {
  const input = event.target as HTMLInputElement;
  const files = Array.from(input.files ?? []);
  input.value = '';
  void open(files, directory);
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
  <main ref="viewport" class="viewer" @dragover.prevent @drop.prevent="drop">
    <canvas ref="canvas" tabindex="0" aria-label="高斯浏览场景" />
    <div class="bars">
      <div class="bar primary">
        <nav aria-label="当前位置"><RouterLink to="/">高斯视界</RouterLink><span aria-hidden="true">›</span><b>高斯浏览</b></nav>
        <details ref="menu" class="load" @keydown.esc="menu && (menu.open = false)"
          @focusout="event => { if (menu && !menu.contains(event.relatedTarget as Node)) menu.open = false; }">
          <summary><ViewerIcon name="folder" />加载模型<ViewerIcon name="down" /></summary>
          <div class="choices">
            <button @click="choose(false)">加载模型文件</button>
            <button @click="choose(true)">加载数据集目录</button>
            <button @click="chooseVector('kml')">加载 KMZ／KML</button>
            <button @click="chooseVector('shp')">加载 SHP</button>
          </div>
        </details>
      </div>
      <div class="bar tools" role="group" aria-label="视图与面板">
        <button title="回中" @click="viewer?.fit()"><ViewerIcon name="center" />回中</button>
        <label class="projection"><ViewerIcon name="cube" /><select aria-label="视图" @change="viewer?.projection(($event.target as HTMLSelectElement).value === 'ortho')"><option>透视</option><option value="ortho">轴测</option></select></label>
        <i class="divider" aria-hidden="true" />
        <button :aria-expanded="panel === 'annotations'" @click="togglePanel('annotations')">坐标标注</button>
        <button :aria-expanded="panel === 'clip'" @click="togglePanel('clip')"><ViewerIcon name="clip" />剖切</button>
        <button :aria-expanded="panel === 'map'" @click="togglePanel('map')"><ViewerIcon name="map" />地图</button>
        <button :aria-expanded="layersOpen" @click="layersOpen = !layersOpen"><ViewerIcon name="layers" />图层</button>
        <button :aria-expanded="panel === 'settings'" @click="togglePanel('settings')"><ViewerIcon name="settings" />设置</button>
      </div>
    </div>
    <aside v-if="layersOpen || panel" class="dock">
      <section v-if="layersOpen" class="viewer-panel layer-panel" aria-label="图层">
        <header><h2>图层</h2><button aria-label="关闭图层" @click="layersOpen = false"><ViewerIcon name="close" /></button></header>
        <div class="layer-list">
          <div v-if="configured" class="map-group">
            <div class="layer-row"><button class="layer-name" :aria-expanded="expanded" @click="expanded = !expanded"><span class="layer-title">地图</span></button>
              <button aria-label="显示地图" :title="parentVisible ? '隐藏' : '显示'" :aria-pressed="parentVisible" @click="parentVisible = !parentVisible"><ViewerIcon :name="parentVisible ? 'eye' : 'hidden'" /></button></div>
            <div v-if="expanded" class="map-children" role="group" aria-label="地图子图层">
              <div v-for="layer in mapLayers" :key="layer.key" class="layer-row">
                <span class="map-child-name">{{ layer.name }}</span>
                <button :aria-label="'显示' + layer.name" :aria-pressed="mapOptions[layer.key]" :title="mapOptions[layer.key] ? '隐藏' : '显示'" :disabled="!parentVisible" @click="toggleMapLayer(layer.key)"><ViewerIcon :name="mapOptions[layer.key] ? 'eye' : 'hidden'" /></button>
              </div>
            </div>
          </div>
          <p v-if="!layers.length && !vectors.length && !configured" class="empty">尚未加载图层</p>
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
            <button title="复制图层" :aria-label="'复制图层 '+layer.name" :disabled="layer.loading || layer.environment?.busy || !viewer?.loaded(layer.id)" @click="duplicateLayer(layer)"><ViewerIcon name="copy" /></button>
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
      <section v-if="panel" class="viewer-panel" :aria-label="{annotations:'坐标标注',properties:'模型属性',clip:'剖切',settings:'显示设置',map:'地图',vector:'矢量属性'}[panel]">
        <header><h2>{{ {annotations:'坐标标注',properties:'模型属性',clip:'剖切',settings:'显示设置',map:'地图',vector:'矢量属性'}[panel] }}</h2>
          <button aria-label="关闭面板" @click="panel = undefined"><ViewerIcon name="close" /></button></header>
        <div class="panel-body">
          <div v-if="panel === 'annotations'" id="annotation-fields"></div>
          <template v-if="panel==='vector' && currentVector">
            <b>{{ currentVector.name }}</b>
            <label class="toggle">透视显示<input type="checkbox" v-model="currentVector.overlay" @change="viewer?.setVectorOverlay(currentVector.id,currentVector.overlay)"></label>
            <div v-for="(v,k) in {'格式':currentVector.format,'源坐标系':currentVector.crs,'高度模式':currentVector.heights,'要素数':currentVector.features.length}" :key="k" class="field"><span>{{ k }}</span><span>{{ v }}</span></div>
            <label class="field">要素<select aria-label="要素" v-model.number="vectorFeature"><option v-for="(f,i) in currentVector.features" :key="i" :value="i">{{ f.name || '要素 '+(i+1) }}</option></select></label>
            <div v-for="(v,k) in currentVector.features[vectorFeature]?.attributes" :key="k" class="field"><span>{{ k }}</span><span>{{ v }}</span></div>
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
            <div class="field"><span>模型名称</span><input v-model="selected.name" aria-label="图层名称" /></div>
            <div class="field"><span>数据格式</span><span>{{ selected.format || '—' }}</span></div>
            <div class="field"><span>{{ selected.format === 'LAS' || selected.format === 'COPC' ? '点云点数' : '高斯点数' }}</span><span>{{ selected.splatCount?.toLocaleString('zh-CN') ?? '—' }}</span></div>
            <div v-if="selected.format === 'LAS' && selected.displayedPoints !== undefined && selected.displayedPoints !== selected.splatCount" class="field"><span>预览点数</span><span>{{ selected.displayedPoints.toLocaleString('zh-CN') }}</span></div>
            <small v-if="selected.status && !selected.operation" role="status">{{ selected.status }}</small>
            <label v-if="selected.las || selected.format === 'COPC'" class="field">像素大小<select v-model.number="selected.pointPixels" @change="viewer?.setPointSize(selected.id,selected.pointPixels)">
              <option :value="0">自动</option><option v-for="n in 4" :key="n" :value="n">{{ n }} 像素</option>
            </select></label>
            <template v-if="selected.las">
              <small v-if="selected.pointHint">{{ selected.pointHint }}</small>
              <button v-if="selected.displayedPoints !== selected.splatCount" class="apply-origin" :disabled="selected.loading" :aria-busy="selected.operation==='full'" @click="loadFull(selected)">{{ selected.operation==='full' ? selected.status : '加载全量点云' }}</button>
              <button type="button" class="apply-origin" :disabled="selected.loading" :aria-busy="selected.operation==='convert'" @click="convertLayer(selected)">{{ selected.operation==='convert' ? selected.status : '转换为 COPC' }}</button>
            </template>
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
              <label class="field">PLY 读取<input type="file" accept=".ply" @change="readPlyFields($event, selected)" /></label>
              <button type="submit" class="apply-origin">应用坐标</button>
              <button v-if="selected.origin" type="button" class="cancel-origin" @click="selected.originDraft = undefined">取消修改</button>
              <small v-if="selected.originDraft.message" role="status">{{ selected.originDraft.message }}</small>
            </form>
            </details>
            <TransformEditor heading="变换" collapsible-matrix @expanded="transformOpen = $event" :key="selected.id" :model="selected.name" :model-value="selected.transform" :reset-value="selected.baseline"
              @update:model-value="value => { if (selected) { selected.transform = value; viewer?.transform(selected.id, value); } }" />
          </template>
          <component v-if="target && (panel==='properties' || panel==='clip')" :is="panel==='clip' ? 'div' : 'details'" :key="panel+'-'+target.id" :class="panel==='properties' ? 'coordinate-section' : ''"
            @toggle.self="layerClipOpen = ($event.target as HTMLDetailsElement).open">
            <summary v-if="panel==='properties'">剖切</summary>
            <b v-else>整个场景</b>
            <div class="clip-controls">
              <div class="section-actions">
                <label class="field">剖切方式<select v-model="newAxis"><option value="box">旋转剖切盒</option><option v-for="a in ['x','y','z']" :value="a">{{ a.toUpperCase() }} 轴</option></select></label>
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
                    <div class="field section-property"><span>剖切类型</span><span>{{ rule.axis==='box' ? '剖切盒' : rule.axis.toUpperCase()+' 轴剖切面' }}</span></div>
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
          <template v-if="panel === 'settings'">
            <label class="toggle">XOY 平面网格<input v-model="showGrid" type="checkbox" /></label>
            <label class="toggle">XYZ 坐标轴<input v-model="showAxes" type="checkbox" /></label>
          </template>
        </div>
      </section>
    </aside>
    <CoordinateAnnotations v-if="canvas" :canvas="canvas" :engine="() => viewer" :active="panel === 'annotations'" :models="layers.filter(l=>!l.loading && viewer?.loaded(l.id))" :preferred="selectedId" @select="panel = 'annotations'" />
    <div class="view-gizmo viewer-gizmo" aria-label="快速视角"><ViewportCube /></div>
    <dialog :open="pointChoices.length>0" class="point-choices">
      <strong>选择点云</strong>
      <button v-for="c in pointChoices" :key="c.path" @click="pointChoices=[]; open([c.file],false,[c.file.name],c.sidecar,true)">{{ c.path }}</button>
      <button @click="pointChoices=[]">取消</button>
    </dialog>
    <input ref="kmlPicker" hidden type="file" multiple accept=".kmz,.kml" @change="selectVectors">
    <input ref="shpPicker" hidden type="file" multiple accept=".shp,.shx,.dbf,.prj,.cpg,.zip" @change="selectVectors">
    <input ref="filePicker" hidden type="file" accept=".ply,.spz,.sog,.zip,.las,.copc.laz" @change="select($event, false)" />
    <input ref="directoryPicker" hidden type="file" webkitdirectory multiple @change="select($event, true)" />
    <div v-if="notice" class="world-limit" role="status">{{ notice }}</div>
    <footer><span role="status">{{ message || (layers.find(l => l.status === '正在读取本地模型') ? '正在读取本地模型' : '') || stats || '可拖入本地模型文件或文件夹' }}</span>
      <span v-if="mapLoaded && parentVisible">{{ attribution }}</span>
      <span class="guide">WASD 移动 · 左键环绕 · 右键平移 · 滚轮缩放</span></footer>
  </main>
</template>
<style scoped src="./viewer.css"></style>
