import { readFileSync } from 'node:fs'

/**
 * Startup intro ("Source to Mark"). Plays on the "Starting SurgicalAI" splash
 * only; error pages stay static. The mark is built from the same
 * surgical-ai-logo.svg the splash already ships, so the two cannot drift.
 */
const INTRO_OPENING_HOLD_MS = 700
export const INTRO_MS = 2800 + INTRO_OPENING_HOLD_MS
export const INTRO_MIN_HOLD_MS = INTRO_MS + 200

const logoSvg = readFileSync(new URL('./surgical-ai-logo.svg', import.meta.url), 'utf8')

export function introLayers() {
  const inner = logoSvg.replace(/^[\s\S]*?<svg[^>]*>/, '').replace(/<\/svg>\s*$/, '')
  const layers = inner.match(/<path[^>]*\/>|<g[\s\S]*?<\/g>/g) || []
  if (layers.length !== 10) throw new Error(`surgical-ai-logo.svg: expected 10 layers, found ${layers.length}`)
  return layers
}

export function introMarkup() {
  return '<canvas id="intro" width="1440" height="900" aria-hidden="true"></canvas>'
}

export function introScript() {
  const layers = JSON.stringify(introLayers()).replace(/</g, '\\u003c')
  return `(function(){
const LAYERS=${layers},DUR=${INTRO_MS}/1000;
const c=document.getElementById('intro'),status=document.getElementById('status'),g=c.getContext('2d');
const K=(window.devicePixelRatio||1)>=1.5?2:1;c.width=1440*K;c.height=900*K;
const img=LAYERS.map(p=>{const i=new Image;i.src='data:image/svg+xml;charset=utf-8,'+encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="2310" height="681" viewBox="0 0 770 227">'+p+'</svg>');return i});
function fit(){const s=Math.min(innerWidth/1440,innerHeight/900);document.documentElement.style.setProperty('--s',s)}
fit();addEventListener('resize',fit);
const clamp=x=>Math.max(0,Math.min(1,x)),mix=(a,b,t)=>a+(b-a)*t,e=(a,b,t)=>{let u=clamp((t-a)/(b-a));return u*u*(3-2*u)},line=(p,color,w=1)=>{g.beginPath();p.forEach(([x,y])=>g.lineTo(x,y));g.strokeStyle=color;g.lineWidth=w;g.stroke()},glow=(x,y,r,a)=>{let z=g.createRadialGradient(x,y,0,x,y,r);z.addColorStop(0,'rgba(81,177,255,'+a+')');z.addColorStop(1,'rgba(54,125,227,0)');g.fillStyle=z;g.fillRect(x-r,y-r,2*r,2*r)};
function draw(elapsed){
// Pause at the first text fade keyframe, after all letters have been revealed.
const holdAt=.41,t=elapsed<=holdAt?elapsed:Math.max(holdAt,elapsed-${INTRO_OPENING_HOLD_MS}/1000);
g.setTransform(K,0,0,K,0,0);g.globalAlpha=1;g.fillStyle='#0d1117';g.fillRect(0,0,1440,900);g.translate(720,450);let fold=e(.44,1.04,t),out=e(1.56,2.32,t),pulse=Math.sin(Math.PI*e(.35,1.98,t));glow(-153*out,-32,630,.095+.11*pulse);glow(0,0,235,.13*pulse);
g.save();g.transform(1,-.36,1,.36,0,0);let s=38+fold*14-out*6;for(let k=-19;k<=19;k++){let a=(.055+.11*pulse)*(1-Math.abs(k)/20);line([[k*s,-1100],[k*s,1100]],'rgba(106,163,209,'+a+')');line([[-1100,k*s],[1100,k*s]],'rgba(106,163,209,'+a+')')}g.restore();
let vign=g.createRadialGradient(0,0,90,0,0,750);vign.addColorStop(0,'#0d111700');vign.addColorStop(1,'#0d1117');g.fillStyle=vign;g.fillRect(-720,-450,1440,900);
let colors=['#82baff','#bfa4fc','#68dfca','#a4b8d0'];
for(let j=0;j<32;j++){let side=j%2?1:-1,n=Math.floor(j/2),y=(n-7.5)*43,progress=e(.32+(j%5)*.043,1.15+(j%5)*.05,t),x=side*(320+(j*71)%310),b=side*(75+(n%3)*18),yy=(n-7.5)*11;g.globalAlpha=(1-progress)*(.18+.64*e(.25,.77,t));let px=mix(x,b,progress),py=mix(y,yy,progress);let len=(25+(j*37)%90)*(1-progress);line([[px+side*len,py],[px,py],[px-side*len*.36,py-side*len*.36*(y>0?side:-side)]],colors[j%4],1.6);g.fillStyle=colors[j%4];g.fillRect(px-2,py-2,4,4)}g.globalAlpha=1;
g.save();g.scale(1+.13*fold,1+.13*fold);g.font='bold 45px monospace';g.textBaseline='middle';let dx=27.1;g.globalAlpha=1-e(.43,.81,t);g.fillStyle='#93aaca';g.fillText('<',-7*dx+fold*92,0);g.fillText('/>',5*dx-fold*92,0);g.fillStyle='#85d9ff';let name='SurgicalAI';for(let j=0;j<10;j++){g.globalAlpha=(.65+.35*e(j*.022,j*.022+.12,t))*(1-e(.41+j*.017,.73+j*.017,t));g.fillStyle=j>=8?'#c9b2ff':'#e2f2ff';g.fillText(name[j],(j-6)*dx*(1-fold),-fold*(j-5)*19)}g.restore();
g.save();g.translate(-153.33*out,0);let scale=1.12-.55*out+.13*(1-fold);g.scale(scale,scale);g.translate(-116,-113.5);
let wire=e(.42,.82,t)*(1-e(1.08,1.62,t));g.globalAlpha=wire;g.save();g.translate(116,113);g.scale(1.65-.65*fold,1.65-.65*fold);g.translate(-116,-113);g.setLineDash([950]);g.lineDashOffset=950*(1-e(.42,1.13,t));line([[0,35],[59,0],[232,0],[232,190],[195,227],[0,227],[0,35],[195,35],[232,0]],'#89d7ff',1.6);line([[195,227],[195,35]],'#89d7ff',1.6);g.restore();
function paint(i,a,x=0,y=0){g.globalAlpha=clamp(a);g.drawImage(img[i],x,y,770,227)}
for(let i of [1,0,2,3,4,5,6]){let h=e(.57+i*.056,1.22+i*.045,t),k=1-h;g.save();g.translate(116,113);g.transform(1,k*-.27,k*.74,1-k*.53,k*(i===1?196:i===0?-78:(3-i)*44),k*(i===0?-227:i===1?25:(i-3)*75));g.translate(-116,-113);paint(i,h);g.restore()}
let path=[[156,86],[49,86],[49,131],[144,131],[144,176],[37,176]],p=e(1.19,1.69,t);if(p>0){g.save();g.beginPath();g.moveTo(...path[0]);let r=399*p,X,Y;for(let j=1;j<path.length;j++){let [x,y]=path[j-1],[u,v]=path[j],d=Math.hypot(u-x,v-y),q=clamp(r/d);X=mix(x,u,q);Y=mix(y,v,q);g.lineTo(X,Y);r-=d;if(r<=0)break}g.lineWidth=51;g.lineJoin='round';g.lineCap='round';g.strokeStyle='#203752';g.globalAlpha=1-e(1.61,1.73,t);g.lineWidth=21;g.stroke();glow(X,Y,40,.7);g.restore();let a=e(1.61,1.73,t);paint(7,a);paint(8,a)}
let w=e(1.65,2.36,t);g.save();g.beginPath();g.rect(252,0,520*w,227);g.clip();paint(9,e(1.65,1.91,t),0);g.restore();g.globalAlpha=Math.sin(Math.PI*w);let cursor=252+520*w;line([[cursor,60],[cursor,162]],'#8ad3ff',4);glow(cursor,113,55,.25);g.restore();g.globalAlpha=1;
}
let done=false;function finish(){if(done)return;done=true;draw(DUR);status.classList.add('on')}
Promise.all(img.map(i=>i.decode())).then(()=>{
  if(matchMedia('(prefers-reduced-motion: reduce)').matches){finish();return}
  const start=performance.now();
  (function tick(now){const t=(now-start)/1000;if(t>=DUR){finish();return}draw(t);requestAnimationFrame(tick)})(start);
}).catch(finish);
})();`
}
