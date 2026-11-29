import * as pc from 'playcanvas';
import earcut from 'earcut';
import { geographicToScene,type GeoOrigin } from './viewer-origin';
import type { PointLabel, VectorData } from './vector-data';
export type GroundHeight=(lon:number,lat:number)=>number;

const MAX_ATLAS_SIZE=2048;
const MAX_LABEL_CSS_WIDTH=260;
const LABEL_PADDING=2;
const LABEL_FONT_FAMILY='"Microsoft YaHei UI","PingFang SC","Noto Sans CJK SC",sans-serif';

interface LabelGlyph {
  page:number;
  u0:number; v0:number; u1:number; v1:number;
  width:number; height:number;
}

export function labelFontSize(scale:number):number {
  const clamped=Math.min(Math.max(Number.isFinite(scale)?scale:1,0.75),1.6);
  return Math.round(14*clamped);
}

function normalizeLabelText(text:string):string {
  return text.replace(/\s+/g,' ').trim();
}

function labelKey(label:PointLabel):string {
  return `${normalizeLabelText(label.text)}\0${label.color}\0${labelFontSize(label.scale)}`;
}

function hexRgbaToCss(hex:string):string {
  if(!/^#[a-f\d]{8}$/i.test(hex)) return '#ffffff';
  const r=parseInt(hex.slice(1,3),16), g=parseInt(hex.slice(3,5),16), b=parseInt(hex.slice(5,7),16), a=parseInt(hex.slice(7,9),16)/255;
  return `rgba(${r},${g},${b},${a.toFixed(3)})`;
}

function truncateText(ctx:CanvasRenderingContext2D, text:string, maxWidth:number):string {
  if(ctx.measureText(text).width<=maxWidth) return text;
  let lo=0, hi=text.length;
  while(lo<hi){
    const mid=(lo+hi+1)>>1;
    if(ctx.measureText(text.slice(0,mid)+'…').width<=maxWidth) lo=mid;
    else hi=mid-1;
  }
  return lo>0 ? text.slice(0,lo)+'…' : '…';
}

function roundedRect(ctx:CanvasRenderingContext2D, x:number, y:number, w:number, h:number, r:number){
  const radius=Math.min(r,w/2,h/2);
  ctx.beginPath();
  ctx.moveTo(x+radius,y);
  ctx.arcTo(x+w,y,x+w,y+h,radius);
  ctx.arcTo(x+w,y+h,x,y+h,radius);
  ctx.arcTo(x,y+h,x,y,radius);
  ctx.arcTo(x,y,x+w,y,radius);
  ctx.closePath();
}

export class VectorLayer {
  readonly root=new pc.Entity('矢量图层');
  readonly bounds=new pc.BoundingBox();
  private draw?:pc.Entity;
  private overlayLayer?:number;
  setOverlay(layerId?:number){
    this.overlayLayer=layerId;
    for(const material of this.materials) material.depthTest=layerId===undefined;
    for(const child of this.draw?.children??[]) {
      (child as pc.Entity).render!.layers=[layerId??pc.LAYERID_WORLD];
    }
  }
  private materials:pc.Material[]=[];
  private textures=new Map<Blob,pc.Texture>();
  private labelTextures:pc.Texture[]=[];
  private labelGlyphs=new Map<string,LabelGlyph>();
  private labelDpr=1;
  private labelsBuilt=false;
  private shapes;
  constructor(private app:pc.Application,data:VectorData,base:GeoOrigin){
    const project=geographicToScene(base);
    this.shapes=data.features.flatMap(f=>f.shapes.map(shape=>({...shape,vertices:shape.rings.map(r=>r.map(p=>project(p)))})));
  }
  get usesTerrain(){return this.shapes.some(s=>s.mode!=='绝对高度');}
  async loadIcons(){
    for(const blob of new Set(this.shapes.map(s=>s.icon))){
      if(!blob)continue;
      const bitmap=await createImageBitmap(blob);
      const canvas=document.createElement('canvas');canvas.width=bitmap.width;canvas.height=bitmap.height;
      canvas.getContext('2d')!.drawImage(bitmap,0,0);bitmap.close();
      const texture=new pc.Texture(this.app.graphicsDevice,{mipmaps:false,flipY:false,name:"vector-icon-"+this.textures.size});
      texture.setSource(canvas);this.textures.set(blob,texture);
    }
    this.buildLabelAtlas();
  }
  private buildLabelAtlas(){
    if(this.labelsBuilt) return;
    this.labelsBuilt=true;
    const unique=new Map<string,{text:string;color:string;fontPx:number}>();
    for(const shape of this.shapes){
      if(shape.kind!=='Point' || !shape.label) continue;
      const text=normalizeLabelText(shape.label.text);
      if(!text) continue;
      const key=labelKey(shape.label);
      if(!unique.has(key)) unique.set(key,{text,color:shape.label.color,fontPx:labelFontSize(shape.label.scale)});
    }
    if(!unique.size) return;
    const targetCanvas=this.app.graphicsDevice.canvas;
    const actualDpr=targetCanvas.clientWidth>0 ? this.app.graphicsDevice.width/targetCanvas.clientWidth : (typeof window!=='undefined' ? window.devicePixelRatio||1 : 1);
    const dpr=Math.min(Math.max(actualDpr,1),2);
    this.labelDpr=dpr;
    const measureCanvas=document.createElement('canvas');
    const measureCtx=measureCanvas.getContext('2d')!;
    const maxTextPx=Math.round(MAX_LABEL_CSS_WIDTH*dpr);
    interface Item { key:string; display:string; color:string; font:string; width:number; height:number; }
    const items:Item[]=[];
    for(const [key,entry] of unique){
      const font=`600 ${Math.round(entry.fontPx*dpr)}px ${LABEL_FONT_FAMILY}`;
      measureCtx.font=font;
      const display=truncateText(measureCtx,entry.text,maxTextPx);
      const textWidth=measureCtx.measureText(display).width;
      const padX=Math.max(5,Math.round(entry.fontPx*0.45))*dpr;
      const padY=Math.max(2,Math.round(entry.fontPx*0.2))*dpr;
      const lineHeight=Math.round(entry.fontPx*1.25*dpr);
      const width=Math.min(MAX_ATLAS_SIZE-LABEL_PADDING*2,Math.max(2,Math.ceil((textWidth+padX*2)/2)*2));
      const height=Math.min(MAX_ATLAS_SIZE-LABEL_PADDING*2,Math.max(2,Math.ceil((lineHeight+padY*2)/2)*2));
      items.push({key,display,color:entry.color,font,width,height});
    }
    interface Placed extends Item { x:number; y:number; }
    const pages:{items:Placed[]; width:number; height:number}[]=[];
    let current:{items:Placed[]; width:number; height:number}={items:[],width:0,height:0};
    let cursorX=LABEL_PADDING, cursorY=LABEL_PADDING, rowHeight=0;
    const flush=()=>{
      if(!current.items.length) return;
      pages.push({items:current.items,width:Math.max(1,current.width+LABEL_PADDING),height:Math.max(1,cursorY+rowHeight+LABEL_PADDING)});
      current={items:[],width:0,height:0};
      cursorX=LABEL_PADDING; cursorY=LABEL_PADDING; rowHeight=0;
    };
    for(const item of items){
      if(cursorX+item.width+LABEL_PADDING>MAX_ATLAS_SIZE){
        cursorX=LABEL_PADDING;
        cursorY+=rowHeight+LABEL_PADDING;
        rowHeight=0;
      }
      if(cursorY+item.height+LABEL_PADDING>MAX_ATLAS_SIZE){
        flush();
      }
      current.items.push({...item,x:cursorX,y:cursorY});
      current.width=Math.max(current.width,cursorX+item.width);
      cursorX+=item.width+LABEL_PADDING;
      rowHeight=Math.max(rowHeight,item.height);
    }
    flush();
    pages.forEach((page,pageIndex)=>{
      const canvas=document.createElement('canvas');
      canvas.width=page.width;
      canvas.height=page.height;
      const ctx=canvas.getContext('2d')!;
      ctx.clearRect(0,0,page.width,page.height);
      const strokeInset=0.5*dpr;
      const radius=3*dpr;
      for(const item of page.items){
        ctx.save();
        roundedRect(ctx,item.x+strokeInset,item.y+strokeInset,item.width-strokeInset*2,item.height-strokeInset*2,radius);
        ctx.fillStyle='rgba(8,14,24,0.86)';
        ctx.fill();
        ctx.lineWidth=Math.max(1,dpr);
        ctx.strokeStyle='rgba(210,232,255,0.45)';
        ctx.stroke();
        ctx.font=item.font;
        ctx.textAlign='center';
        ctx.textBaseline='middle';
        ctx.shadowColor='rgba(0,0,0,0.85)';
        ctx.shadowBlur=1.5*dpr;
        ctx.fillStyle=hexRgbaToCss(item.color);
        ctx.fillText(item.display,item.x+item.width/2,item.y+item.height/2+0.5*dpr);
        ctx.restore();
        this.labelGlyphs.set(item.key,{
          page:pageIndex,
          u0:item.x/page.width,
          v0:item.y/page.height,
          u1:(item.x+item.width)/page.width,
          v1:(item.y+item.height)/page.height,
          width:item.width,
          height:item.height,
        });
      }
      const texture=new pc.Texture(this.app.graphicsDevice,{
        mipmaps:false,
        flipY:false,
        minFilter:pc.FILTER_LINEAR,
        magFilter:pc.FILTER_LINEAR,
        addressU:pc.ADDRESS_CLAMP_TO_EDGE,
        addressV:pc.ADDRESS_CLAMP_TO_EDGE,
        name:'vector-label-atlas-'+pageIndex,
      });
      texture.setSource(canvas);
      this.labelTextures.push(texture);
    });
  }
  rebuild(ground:GroundHeight){
    this.buildLabelAtlas();
    const groups=new Map<string,{positions:number[];indices:number[];type:number;color:string;texture?:pc.Texture}>();
    const labelBatches=new Map<number,{positions:number[];uvs:number[];offsets:number[];indices:number[]}>();
    const min=new pc.Vec3(Infinity,Infinity,Infinity),max=new pc.Vec3(-Infinity,-Infinity,-Infinity);
    for(const shape of this.shapes){
      const rings=shape.vertices.map((r,i)=>r.map(([x,y,z],j)=>{
        const [lon,lat,h]=shape.rings[i][j];
        const v=new pc.Vec3(x,y,shape.mode==='绝对高度'?z:ground(lon,lat)+(shape.mode==='相对地面'?h:0));
        min.min(v);max.max(v);return v;
      }));
      const vertices=rings.flat();
      const batch=(type:number,color:string,indices:number[])=>{
        const texture=shape.icon&&type===pc.PRIMITIVE_POINTS?this.textures.get(shape.icon):undefined;
        const key=[type,color,texture?.name].join('/');
        let g=groups.get(key);
        if(!g){g={type,color,positions:[],indices:[],texture};groups.set(key,g);}
        const offset=g.positions.length/3;
        for(const v of vertices)g.positions.push(v.x,v.y,v.z);
        for(const idx of indices)g.indices.push(offset+idx);
      };
      if(shape.kind==='Point'){
        if(shape.iconScale!==0) batch(pc.PRIMITIVE_POINTS,shape.color,vertices.map((_,i)=>i));
        const glyph=shape.label ? this.labelGlyphs.get(labelKey(shape.label)) : undefined;
        if(glyph){
          let lb=labelBatches.get(glyph.page);
          if(!lb){lb={positions:[],uvs:[],offsets:[],indices:[]};labelBatches.set(glyph.page,lb);}
          const x0=-glyph.width/2, x1=glyph.width/2;
          const markerGap=shape.iconScale===0 ? -glyph.height/2 : (shape.icon ? 12 : 4)+Math.round(5*this.labelDpr);
          const y0=markerGap, y1=markerGap+glyph.height;
          for(const v of vertices){
            const base=lb.positions.length/3;
            lb.positions.push(v.x,v.y,v.z, v.x,v.y,v.z, v.x,v.y,v.z, v.x,v.y,v.z);
            lb.uvs.push(glyph.u0,glyph.v1, glyph.u1,glyph.v1, glyph.u1,glyph.v0, glyph.u0,glyph.v0);
            lb.offsets.push(x0,y0, x1,y0, x1,y1, x0,y1);
            lb.indices.push(base,base+1,base+2, base,base+2,base+3);
          }
        }
        continue;
      }
      let offset=0;
      const edges:number[]=[],holes:number[]=[];
      for(const ring of rings){
        if(offset)holes.push(offset);
        for(let i=1;i<ring.length;i++)edges.push(offset+i-1,offset+i);
        if(shape.kind==='Polygon'&&!ring[0].equals(ring[ring.length-1]))edges.push(offset+ring.length-1,offset);
        offset+=ring.length;
      }
      batch(pc.PRIMITIVE_LINES,shape.color,edges);
      if(shape.kind==='Polygon'&&!shape.fill.endsWith('00'))
        batch(pc.PRIMITIVE_TRIANGLES,shape.fill,earcut(vertices.flatMap(v=>[v.x,v.y]),holes));
    }
    this.draw?.destroy();this.materials.forEach(m=>m.destroy());this.materials=[];
    this.draw=new pc.Entity();this.root.addChild(this.draw);
    for(const g of groups.values()){
      const mesh=new pc.Mesh(this.app.graphicsDevice);
      mesh.setPositions(g.positions);mesh.setIndices(g.indices);mesh.update(g.type);
      const mat=new pc.ShaderMaterial({uniqueName:'VectorOverlay'+(g.texture?'Icon':'Color'),attributes:{aPosition:pc.SEMANTIC_POSITION},
        vertexGLSL:'attribute vec3 aPosition; uniform mat4 matrix_model; uniform mat4 matrix_viewProjection; uniform float markerSize; void main(){gl_Position=matrix_viewProjection*matrix_model*vec4(aPosition,1.0); gl_Position.z-=0.000002*gl_Position.w; gl_PointSize=markerSize;}',
        fragmentGLSL:'precision highp float; uniform vec4 tint; '+(g.texture?'uniform sampler2D icon;':'')+'void main(){gl_FragColor=tint'+(g.texture?'*texture2D(icon,gl_PointCoord)':'')+'; if(gl_FragColor.a<0.01)discard;}'});
      mat.cull=pc.CULLFACE_NONE;mat.depthWrite=false;mat.blendType=pc.BLEND_NORMAL;
      mat.depthTest=this.overlayLayer===undefined;
      mat.setParameter('tint',new Float32Array([1,3,5,7].map(i=>parseInt(g.color.slice(i,i+2),16)/255)));
      mat.setParameter('markerSize',g.texture?24:8);if(g.texture)mat.setParameter('icon',g.texture);
      this.materials.push(mat);
      const child=new pc.Entity();const mi=new pc.MeshInstance(mesh,mat);mi.pick=false;child.addComponent('render',{layers:[this.overlayLayer??pc.LAYERID_WORLD],meshInstances:[mi]});this.draw.addChild(child);
    }
    for(const [pageIndex,lb] of labelBatches){
      const texture=this.labelTextures[pageIndex];
      if(!texture || !lb.indices.length) continue;
      const mesh=new pc.Mesh(this.app.graphicsDevice);
      mesh.setPositions(lb.positions);
      mesh.setUvs(0,lb.uvs);
      mesh.setUvs(1,lb.offsets);
      mesh.setIndices(lb.indices);
      mesh.update(pc.PRIMITIVE_TRIANGLES);
      const mat=new pc.ShaderMaterial({
        uniqueName:'VectorOverlayLabel',
        attributes:{aPosition:pc.SEMANTIC_POSITION,aUv0:pc.SEMANTIC_TEXCOORD0,aOffset:pc.SEMANTIC_TEXCOORD1},
        vertexGLSL:'attribute vec3 aPosition; attribute vec2 aUv0; attribute vec2 aOffset; uniform mat4 matrix_model; uniform mat4 matrix_viewProjection; uniform vec4 screen_size; varying vec2 vUv; void main(){vUv=aUv0; vec4 clip=matrix_viewProjection*matrix_model*vec4(aPosition,1.0); if(clip.w>0.0){clip.z-=0.000004*clip.w; vec2 ndc=clip.xy/clip.w; vec2 snapped=(floor(ndc*0.5*screen_size.xy+0.5)*2.0)/screen_size.xy; clip.xy=(snapped+aOffset*2.0/screen_size.xy)*clip.w;} gl_Position=clip;}',
        fragmentGLSL:'precision highp float; uniform sampler2D labelAtlas; varying vec2 vUv; void main(){vec4 c=texture2D(labelAtlas,vUv); if(c.a<0.01)discard; gl_FragColor=c;}',
      });
      mat.cull=pc.CULLFACE_NONE;mat.depthWrite=false;mat.blendType=pc.BLEND_NORMAL;
      mat.depthTest=this.overlayLayer===undefined;
      mat.setParameter('labelAtlas',texture);
      this.materials.push(mat);
      const child=new pc.Entity();const mi=new pc.MeshInstance(mesh,mat);mi.pick=false;
      child.addComponent('render',{layers:[this.overlayLayer??pc.LAYERID_WORLD],meshInstances:[mi]});
      this.draw.addChild(child);
    }
    this.bounds.setMinMax(min,max);
  }
  destroy(){
    this.root.destroy();
    this.materials.forEach(m=>m.destroy());
    this.textures.forEach(t=>t.destroy());
    this.labelTextures.forEach(t=>t.destroy());
  }
}
