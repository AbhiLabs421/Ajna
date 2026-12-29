"""The page that draws a video. Kept as text so it ships inside a zip or an exe."""

PAGE = r"""<!doctype html><meta charset="utf-8"><title>ajna video</title><body><script>
'use strict';
const base=location.pathname,send=(p,b)=>fetch(base+p,{method:'POST',body:b});
const clamp=(x,a=0,b=1)=>Math.min(b,Math.max(a,x)),ease=x=>{x=clamp(x);return x*x*(3-2*x)},mix=(a,b,t)=>a+(b-a)*t,out=x=>1-Math.pow(1-clamp(x),3);
let J,W,H,FPS,S,TALL,cv,g,gl,glc,ACC,INK,SOFT,env=[],words=[],lines=[],LEN=0,layer=null;const ENV=100;

// ---------------------------------------------------------------- 3D
let P,L,white;const Fo=1/Math.tan(.36),DIST=9;
const sh=(t,s)=>{const x=gl.createShader(t);gl.shaderSource(x,s);gl.compileShader(x);if(!gl.getShaderParameter(x,gl.COMPILE_STATUS))throw Error(gl.getShaderInfoLog(x));return x};
function start3d(){glc=new OffscreenCanvas(cv.width,cv.height);gl=glc.getContext('webgl2',{antialias:true,alpha:true,premultipliedAlpha:true});if(!gl)throw Error('this browser has no WebGL');
  P=gl.createProgram();
  gl.attachShader(P,sh(gl.VERTEX_SHADER,`attribute vec3 a,n;attribute vec2 u;uniform mat4 p,m;varying vec3 N,V;varying vec2 U;void main(){vec4 w=m*vec4(a,1.);N=mat3(m)*n;V=w.xyz;U=u;gl_Position=p*w;}`));
  gl.attachShader(P,sh(gl.FRAGMENT_SHADER,`precision highp float;varying vec3 N,V;varying vec2 U;uniform vec3 c;uniform float k;uniform sampler2D s;
  void main(){vec3 n=normalize(N),e=normalize(-V),l=normalize(vec3(-.45,.75,.9)-V*.02);float d=max(dot(n,l),0.),f=max(dot(n,normalize(vec3(.9,-.2,.5))),0.),h=pow(max(dot(n,normalize(l+e)),0.),60.);
  vec4 t=k>.5?texture2D(s,U):vec4(1.);float al=k>1.5?t.a:1.;if(al<.04)discard;vec3 q=k>.5&&k<1.5?t.rgb:c;
  vec3 r=q*(.30+.78*d)+q*vec3(.42,.36,.9)*f*.35+vec3(h*(k>.5&&k<1.5?.06:.4));gl_FragColor=vec4(r*al,al);}`));
  gl.linkProgram(P);gl.useProgram(P);L={};for(const n of['p','m','c','k'])L[n]=gl.getUniformLocation(P,n);
  gl.enable(gl.DEPTH_TEST);gl.enable(gl.BLEND);gl.blendFunc(gl.ONE,gl.ONE_MINUS_SRC_ALPHA);
  gl.uniformMatrix4fv(L.p,false,new Float32Array([Fo*H/W,0,0,0,0,Fo,0,0,0,0,-1.02,-1,0,0,-.4,0]))}
const mesh=t=>{const b=gl.createBuffer();gl.bindBuffer(gl.ARRAY_BUFFER,b);gl.bufferData(gl.ARRAY_BUFFER,new Float32Array(t),gl.STATIC_DRAW);return{b,n:t.length/8}};
const mul=(a,b)=>{const r=new Float32Array(16);for(let c=0;c<4;c++)for(let i=0;i<4;i++)for(let k=0;k<4;k++)r[c*4+i]+=a[k*4+i]*b[c*4+k];return r},all=(...m)=>m.reduce(mul);
const tr=(x,y,z=0)=>new Float32Array([1,0,0,0,0,1,0,0,0,0,1,0,x,y,z,1]),sc=(x,y=x,z=x)=>new Float32Array([x,0,0,0,0,y,0,0,0,0,z,0,0,0,0,1]);
const ry=a=>{const c=Math.cos(a),s=Math.sin(a);return new Float32Array([c,0,-s,0,0,1,0,0,s,0,c,0,0,0,0,1])},rx=a=>{const c=Math.cos(a),s=Math.sin(a);return new Float32Array([1,0,0,0,0,c,s,0,0,-s,c,0,0,0,0,1])};
// world units measured in pixels, with (0,0) at a point of the picture
const at=(x,y)=>{const u=DIST/(Fo*H/2);return mul(tr((x-W/2)*u,(H/2-y)*u,-DIST),sc(u))};
const seen=(m,p)=>{const v=[0,1,2].map(i=>m[i]*p[0]+m[4+i]*p[1]+m[8+i]*p[2]+m[12+i]);return[W/2+v[0]/-v[2]*Fo*H/2,H/2-v[1]/-v[2]*Fo*H/2]};
const rgb=h=>[1,3,5].map(i=>parseInt(h.substr(i,2),16)/255);
function draw(m,mat,col,k=0,tex=null){gl.bindBuffer(gl.ARRAY_BUFFER,m.b);[['a',3,0],['n',3,12],['u',2,24]].forEach(([n,s,o])=>{const l=gl.getAttribLocation(P,n);gl.enableVertexAttribArray(l);gl.vertexAttribPointer(l,s,gl.FLOAT,false,32,o)});
  gl.bindTexture(gl.TEXTURE_2D,tex||white);gl.uniformMatrix4fv(L.m,false,mat);gl.uniform3fv(L.c,rgb(col));gl.uniform1f(L.k,k);gl.drawArrays(gl.TRIANGLES,0,m.n)}
const clear=()=>{gl.clearColor(0,0,0,0);gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT)},put=()=>g.drawImage(glc,0,0,W,H);
function texture(img){const t=gl.createTexture();gl.bindTexture(gl.TEXTURE_2D,t);gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,gl.RGBA,gl.UNSIGNED_BYTE,img);gl.generateMipmap(gl.TEXTURE_2D);
  gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR_MIPMAP_LINEAR);for(const w of[gl.TEXTURE_WRAP_S,gl.TEXTURE_WRAP_T])gl.texParameteri(gl.TEXTURE_2D,w,gl.CLAMP_TO_EDGE);return t}
function boxMesh(){const o=[],f=[[0,0,1],[0,0,-1],[1,0,0],[-1,0,0],[0,1,0],[0,-1,0]];for(const n of f){const a=n[0]?[0,1,0]:[1,0,0],b=[n[1]*a[2]-n[2]*a[1],n[2]*a[0]-n[0]*a[2],n[0]*a[1]-n[1]*a[0]];
    for(const[i,j]of[[-1,-1],[1,-1],[1,1],[-1,-1],[1,1],[-1,1]])o.push(...[0,1,2].map(k=>n[k]+a[k]*i+b[k]*j),...n,(i+1)/2,(1-j)/2)}return mesh(o)}
let cube;const quad=(w,h,z)=>{const o=[];for(const[x,y]of[[-1,-1],[1,-1],[1,1],[-1,-1],[1,1],[-1,1]])o.push(x*w/2,y*h/2,z,0,0,Math.sign(z)||1,(x+1)/2,(1-y)/2);return mesh(o)};
// Any letter in any script becomes solid: its outline is traced into side walls and its face is a crisp picture.
function solid(str,px){const c=new OffscreenCanvas(8,8),pad=8;let x=c.getContext('2d');x.font=DISP(px,800);const w=Math.ceil(x.measureText(str).width)+pad*2,h=Math.ceil(px*1.5);c.width=w*2;c.height=h*2;x=c.getContext('2d');x.scale(2,2);x.font=DISP(px,800);x.fillStyle='#fff';x.textBaseline='alphabetic';x.fillText(str,pad,px*1.1);
  const tex=texture(c),s=new OffscreenCanvas(w,h),y=s.getContext('2d',{willReadFrequently:true});y.imageSmoothingQuality='high';y.drawImage(c,0,0,w,h);const d=y.getImageData(0,0,w,h).data,A=(i,j)=>i<0||j<0||i>=w||j>=h?0:d[(j*w+i)*4+3];
  const dep=px*.13,o=[],soft=(i,j)=>{let r=0;for(let a=-1;a<=1;a++)for(let b=-1;b<=1;b++)r+=A(i+a,j+b);return r},nor=(X,Y)=>{const i=Math.round(X),j=Math.round(Y),gx=soft(i-2,j)-soft(i+2,j),gy=soft(i,j-2)-soft(i,j+2),l=Math.hypot(gx,gy)||1;return[gx/l,-gy/l,0]};
  for(let j=-1;j<h;j++)for(let i=-1;i<w;i++){const v=[A(i,j),A(i+1,j),A(i+1,j+1),A(i,j+1)],e=[];for(let k=0;k<4;k++){const a=v[k],b=v[(k+1)%4];if(a>127!==b>127){const t=(127.5-a)/(b-a),p=[[i,j],[i+1,j],[i+1,j+1],[i,j+1]];e.push([mix(p[k][0],p[(k+1)%4][0],t),mix(p[k][1],p[(k+1)%4][1],t)])}}
    for(let k=0;k+1<e.length;k+=2){const[a,b]=[e[k],e[k+1]],na=nor(...a),nb=nor(...b),q=(z,p,n)=>o.push(p[0]+.5-w/2,h/2-p[1]-.5,z,...n,0,0);q(-dep,a,na);q(-dep,b,nb);q(dep,b,nb);q(-dep,a,na);q(dep,b,nb);q(dep,a,na)}}
  return{side:mesh(o),front:quad(w,h,dep),back:quad(w,h,-dep),tex,w:w-pad*2}}
function drawSolid(s,m,col){if(s.side.n)draw(s.side,m,col);draw(s.back,m,col,2,s.tex);draw(s.front,m,col,2,s.tex)}

// ---------------------------------------------------------------- text
const DISP=(n,w=600)=>w+' '+n+'px Bahnschrift, "Avenir Next", "Segoe UI", "Nirmala UI", Roboto, "Noto Sans", sans-serif',MONO=n=>n+'px "Cascadia Mono", Consolas, Menlo, "DejaVu Sans Mono", monospace',BODY=(n,w=600)=>w+' '+n+'px "Segoe UI", "Nirmala UI", "Helvetica Neue", Roboto, "Noto Sans", sans-serif';
const text=(s,x,y,f,c,al='left')=>{g.font=f;g.fillStyle=c;g.textAlign=al;g.textBaseline='alphabetic';g.fillText(s,x,y)};
function wrap(s,f,w){g.font=f;const r=[];let l='';for(let t of s.split(' ')){while(g.measureText(t).width>w){let n=t.length-1;while(n>1&&g.measureText(t.slice(0,n)).width>w)n--;if(l){r.push(l);l=''}r.push(t.slice(0,n));t=t.slice(n)}
    if(l&&g.measureText(l+' '+t).width>w){r.push(l);l=t}else l=l?l+' '+t:t}if(l)r.push(l);return r}
const para=(s,x,y,f,lead,c,w,al)=>{const r=wrap(s,f,w);r.forEach((l,i)=>text(l,x,y+i*lead,f,c,al));return r.length*lead};
const lin=(x0,y0,x1,y1,...s)=>{const r=g.createLinearGradient(x0,y0,x1,y1);s.forEach((c,i)=>r.addColorStop(i/(s.length-1),c));return r},rad=(x,y,r0,r1,...s)=>{const r=g.createRadialGradient(x,y,r0,x,y,r1);s.forEach((c,i)=>r.addColorStop(i/(s.length-1),c));return r};
function shadow(x,y,a,b,k){if(k<=0)return;g.save();g.translate(x,y);g.scale(1,b/a);g.fillStyle=rad(0,0,0,a,`rgba(4,2,18,${k})`,'rgba(4,2,18,0)');g.fillRect(-a,-a,a*2,a*2);g.restore()}

// ---------------------------------------------------------------- the presenters
const shapes={a:[.95,.15,0],e:[.55,.6,0],i:[.38,.8,0],o:[.72,-.3,.75],u:[.36,-.5,1],y:[.35,.6,0],w:[.25,-.6,1],m:[0,0,0],b:[0,0,0],p:[0,0,0],f:[.1,.1,0],v:[.1,.1,0],l:[.4,.2,0],r:[.32,-.1,.3],s:[.18,.45,0],z:[.18,.45,0],c:[.25,.3,0],t:[.22,.25,0],d:[.25,.2,0],n:[.24,.2,0],h:[.4,.1,0],g:[.3,.1,0],k:[.3,.1,0],j:[.25,-.1,.4],q:[.3,-.3,.6],x:[.2,.3,0]};
const level=t=>{const i=t*ENV,a=Math.floor(i);return mix(env[a]||0,env[a+1]||0,i-a)};
let wi=0;function wordAt(t){while(wi>0&&words[wi]&&t<words[wi].t)wi--;if(wi>=words.length)wi=Math.max(0,words.length-1);while(wi+1<words.length&&t>=words[wi+1].t)wi++;const w=words[wi];return w&&t>=w.t&&t<w.e?w:null}
function mouthAt(t){const w=wordAt(t);if(!w||!w.key)return[0,0,0];const s=w.key,p=clamp((t-w.t)/(w.e-w.t),0,.999)*s.length-.5,a=Math.floor(p),q=ease(p-a),A=shapes[s[clamp(a,0,s.length-1)]],B=shapes[s[clamp(a+1,0,s.length-1)]];return A.map((v,i)=>mix(v,B[i],q))}
function mouth(t){const r=[0,0,0];for(let k=-2;k<=2;k++){const m=mouthAt(t+k*.018),v=clamp(level(t+k*.018)*1.5);r[0]+=m[0]*v/5;r[1]+=m[1]*Math.min(1,v*2)/5;r[2]+=m[2]*Math.min(1,v*2)/5}return r}
const blink=t=>{let r=0;const k=Math.floor(t/3.1);for(let i=k-1;i<=k+1;i++){const f=Math.sin(i*12.9898+4)*43758.5453,b=i*3.1+(f-Math.floor(f))*2.2+.4;r=Math.max(r,1-Math.abs(t-b)/.09)}return clamp(r)};
function shape(c,...p){g.beginPath();g.moveTo(p[0],p[1]);for(let i=2;i<p.length;i+=6)g.bezierCurveTo(...p.slice(i,i+6));g.closePath();if(c){g.fillStyle=c;g.fill()}}
const oval=(c,x,y,a,b,r=0)=>{g.fillStyle=c;g.beginPath();g.ellipse(x,y,a,b,r,0,7);g.fill()};
const both=f=>{for(const d of[-1,1]){g.save();g.scale(d,1);f(d);g.restore()}};
function torso(A,SK){const[a,b,c]=A.top,wide=A.male?1.07:1,n=A.male?1.18:1;
  shape(lin(0,150,0,330,SK[1],SK[2]),-40*n,90,-40*n,150,-44*n,176,-86,196,-40,260,40,260,86,196,44*n,176,40*n,150,40*n,90,10,120,-10,120,-40*n,90);
  oval('rgba(70,30,20,.34)',0,138,44*n,30);
  g.save();g.scale(wide,1);const body=(k,dip)=>shape(k,-56,184,-110,200,-196,206,-222,262,-240,320,-246,400,-250,470,-150,470,150,470,250,470,246,400,240,320,222,262,196,206,110,200,56,184,40,dip,-40,dip,-56,184);
  if(A.wear==='blazer'){shape(lin(0,190,0,420,c,'#cfc6d2'),-78,196,-40,262,40,262,78,196,120,300,120,430,110,460,40,460,-40,460,-110,460,-120,430,-120,300,-78,196);
    if(A.style!=='scarf')shape(SK[1],-50,186,-34,236,-14,262,0,276,14,262,34,236,50,186,20,200,-20,200,-50,186);
    both(()=>{shape(lin(40,190,200,460,a,b),62,178,110,200,196,206,222,262,240,320,246,400,250,470,150,470,60,470,10,470,14,400,66,300,62,178);shape(b,62,178,92,196,104,210,112,232,100,250,96,256,84,262,92,280,60,380,14,452,20,380,66,290,62,178)})}
  else if(A.wear==='kurta'){body(lin(-100,190,120,470,a,b),226);shape(b,-13,224,-13,300,-13,380,-13,450,-6,456,6,456,13,450,13,380,13,300,13,224,6,230,-6,230,-13,224);both(()=>shape(b,58,178,66,190,60,214,12,240,6,236,4,230,2,224,34,214,46,200,50,180,53,177,56,177,58,178));for(let i=0;i<4;i++)oval(c,0,262+i*44,4.2,4.2)}
  else{body(lin(-100,190,120,470,a,b),A.wear==='hoodie'?230:252);
    if(A.wear==='hoodie'){both(()=>shape(lin(0,150,0,270,c,b),46,150,86,160,112,196,96,232,70,262,30,270,0,272,0,262,0,250,0,240,34,232,54,206,46,150));both(()=>{g.strokeStyle='#eceef5';g.lineWidth=5;g.lineCap='round';g.beginPath();g.moveTo(30,262);g.quadraticCurveTo(36,310,30,350);g.stroke()})}
    else{g.strokeStyle=b;g.lineWidth=9;g.beginPath();g.moveTo(-57,186);g.bezierCurveTo(-40,254,40,254,57,186);g.stroke()}}
  both(()=>{g.strokeStyle='rgba(10,5,20,.28)';g.lineWidth=2;g.beginPath();g.moveTo(178,300);g.bezierCurveTo(168,360,170,410,176,470);g.stroke()});g.restore()}
function hairBack(A,hc){const f=lin(-120,-150,120,220,hc[0],hc[1]);
  if(A.style==='long')shape(f,0,-172,-120,-176,-140,-70,-132,20,-128,110,-168,170,-138,238,-70,262,70,262,138,238,168,170,128,110,132,20,140,-70,120,-176,0,-172);
  if(A.style==='bob')shape(f,0,-174,-122,-178,-146,-70,-138,20,-138,76,-148,112,-116,134,-60,148,60,148,116,134,148,112,138,76,138,20,146,-70,122,-178,0,-174);
  if(A.style==='afro'){oval(f,0,-62,150,146);for(let i=0;i<22;i++){const a=i/22*6.283;oval(f,Math.cos(a)*138,-62+Math.sin(a)*132,34,34)}}
  if(A.style==='scarf'){shape(f,0,-186,-128,-188,-146,-70,-130,40,-124,130,-150,176,-128,226,-70,300,70,300,128,226,150,176,124,130,130,40,146,-70,128,-188,0,-186)}
  if(A.male&&A.style!=='scarf'){oval(hc[1],0,-52,106,96)}}
function hairFront(A,hc){const st=A.style,f=st==='afro'?lin(-120,-150,120,220,hc[0],hc[1]):lin(-90,-180,90,-20,hc[0],hc[1]),shine=(...q)=>{g.strokeStyle='rgba(255,235,215,.09)';g.lineWidth=5;g.lineCap='round';for(const[a,b,c,d,e,h]of q){g.beginPath();g.moveTo(a,b);g.quadraticCurveTo(c,d,e,h);g.stroke()}};
  if(st==='long'||st==='bob'){const y=st==='bob'?74:84;shape(f,18,-120,-40,-108,-88,-70,-94,6,-100,40,-104,60,-112,y,-136,20,-138,-92,-94,-140,-60,-176,-10,-180,18,-174,40,-160,30,-130,18,-120);shape(f,14,-122,54,-112,88,-72,94,6,100,40,104,60,112,y,136,20,138,-92,96,-138,66,-174,36,-180,8,-174,0,-150,4,-130,14,-122);shine([-50,-150,-100,-110,-106,-30],[-24,-158,-82,-120,-88,-40],[52,-152,102,-110,108,-30])}
  const crown=(top,...hl)=>shape(f,-98,12,-114,-36,-122,-108,-86,-150,-50,top,46,top-4,86,-150,122,-108,114,-36,98,12,...hl);
  if(st==='short'){crown(-196,94,-16,94,-52,84,-74,60,-106,14,-96,-22,-110,-52,-112,-76,-98,-84,-72,-94,-52,-94,-16,-98,12);shine([-40,-164,10,-176,56,-150],[-58,-142,0,-156,70,-128])}
  if(st==='curls'){crown(-186,94,-16,94,-52,86,-70,60,-96,20,-92,-10,-98,-50,-100,-76,-90,-86,-68,-94,-52,-94,-16,-98,12);for(const[x,y,r]of[[-96,-96,26],[-78,-132,30],[-44,-160,32],[-4,-172,34],[38,-166,32],[74,-138,30],[96,-100,26],[-54,-112,22],[-18,-114,24],[22,-112,24],[58,-108,22]]){oval(f,x,y,r,r);g.strokeStyle='rgba(255,240,205,.16)';g.lineWidth=3;g.beginPath();g.arc(x,y,r*.6,3.5,5.4);g.stroke()}}
  if(st==='fringe'){crown(-190,94,-20,93,-44,88,-56,62,-66,30,-60,4,-82,-24,-62,-62,-60,-88,-52,-94,-44,-94,-18,-98,12);shine([-60,-150,-30,-120,-40,-76],[10,-170,40,-130,30,-78],[50,-160,84,-120,80,-70])}
  if(st==='afro'){for(let i=0;i<15;i++){const a=Math.PI*(1.03+i/14*.94);oval(f,Math.cos(a)*104,-34+Math.sin(a)*102,25,25)}for(let i=0;i<26;i++){const a=i*2.4,r=60+i%5*17,x=Math.cos(a)*r*1.1,y=-118+Math.sin(a)*r*.42;if(y>-112)continue;g.strokeStyle='rgba(255,225,195,.10)';g.lineWidth=3;g.beginPath();g.arc(x,y,11,a,a+3.4);g.stroke()}}
  if(st==='scarf'){g.beginPath();g.moveTo(-126,70);g.bezierCurveTo(-150,-70,-128,-188,0,-186);g.bezierCurveTo(128,-188,150,-70,126,70);g.bezierCurveTo(118,120,80,150,60,168);g.bezierCurveTo(96,90,96,40,92,-10);g.bezierCurveTo(88,-80,60,-112,0,-112);g.bezierCurveTo(-60,-112,-88,-80,-92,-10);g.bezierCurveTo(-96,40,-96,90,-60,168);g.bezierCurveTo(-80,150,-118,120,-126,70);g.closePath();g.fillStyle=f;g.fill();
    g.strokeStyle='rgba(0,0,0,.16)';g.lineWidth=3;for(const q of[[-104,-60,-60,-140,20,-150],[108,-40,84,-120,20,-150],[-112,20,-116,90,-70,150]]){g.beginPath();g.moveTo(q[0],q[1]);g.quadraticCurveTo(...q.slice(2));g.stroke()}}}
function robot(t,x,y,s,A){const lv=level(t),yaw=.55*Math.sin(t*.62)+.3*Math.sin(t*1.37+1),bl=blink(t),[a,b,c]=A.top;g.save();g.translate(x,y);g.scale(s,s);
  g.fillStyle='#4d556b';g.beginPath();g.roundRect(-30,96,60,110,12);g.fill();g.fillStyle='#6b748d';for(let i=0;i<3;i++)g.fillRect(-34,126+i*20,68,8);
  g.fillStyle=lin(-160,190,160,470,a,b);g.beginPath();g.roundRect(-205,196,410,340,84);g.fill();g.fillStyle='rgba(20,24,44,.9)';g.beginPath();g.roundRect(-76,270,152,92,18);g.fill();for(let i=0;i<9;i++){const h=5+58*clamp(level(t-(8-i)*.05));g.fillStyle=c;g.fillRect(-58+i*13.4,316-h/2,7,h)}
  g.translate(yaw*7,Math.sin(t*.9)*2+lv*3*Math.sin(t*5));g.rotate(.03*Math.sin(t*.8));
  g.strokeStyle='#6b748d';g.lineWidth=7;g.beginPath();g.moveTo(0,-140);g.lineTo(0,-186);g.stroke();oval(rad(0,-194,2,34+lv*20,c,'rgba(243,166,59,0)'),0,-194,34+lv*20,34+lv*20);oval(c,0,-194,12,12);
  both(()=>{g.fillStyle='#9aa3b9';g.beginPath();g.roundRect(116,-46,26,74,10);g.fill()});g.fillStyle=lin(-110,-140,110,120,A.skin[0],A.skin[1],A.skin[2]);g.beginPath();g.roundRect(-126,-142,252,250,62);g.fill();
  g.fillStyle='#141a33';g.beginPath();g.roundRect(-100,-104,200,172,44);g.fill();g.save();g.translate(yaw*9,0);both(()=>{const h=Math.max(5,44*(1-bl));g.fillStyle=rad(44,-34,2,60,'rgba(125,225,255,.45)','rgba(125,225,255,0)');g.fillRect(-20,-100,130,130);g.fillStyle='#8be6ff';g.beginPath();g.roundRect(29,-34-h/2,30,h,Math.min(15,h/2));g.fill()});
  const n=11;for(let i=0;i<n;i++){const k=1-Math.abs(i-5)/6,h=5+34*clamp(level(t-Math.abs(i-5)*.02))*k;g.fillStyle='#8be6ff';g.beginPath();g.roundRect(-44+i*8.2,30-h/2,5,h,2.5);g.fill()}g.restore();
  g.fillStyle='rgba(255,255,255,.35)';g.beginPath();g.roundRect(-92,-130,90,10,5);g.fill();g.restore()}
function person(t,x,y,s,A){if(A.robot)return robot(t,x,y,s,A);
  const lv=level(t),[mo,mw,mr]=mouth(t),SK=A.skin,m=A.male?1:0,yaw=.55*Math.sin(t*.62)+.3*Math.sin(t*1.37+1),nod=Math.sin(t*.9)*2+lv*3.2*Math.sin(t*5.1),tilt=.022*Math.sin(t*.8)+.012*Math.sin(t*2.1),bl=blink(t);
  g.save();g.translate(x,y);g.scale(s,s);g.save();g.translate(yaw*2,nod*.6);hairBack(A,A.hair);g.restore();
  g.save();g.translate(0,Math.sin(t*1.5)*1.6);torso(A,SK);if(A.style==='scarf')shape(lin(0,110,0,300,A.hair[0],A.hair[1]),-92,120,-110,190,-96,250,-30,292,0,304,30,296,70,276,110,230,104,180,92,120,40,190,-40,190,-92,120);g.restore();
  g.save();g.translate(yaw*5,nod);g.rotate(tilt);
  if(A.style!=='scarf')for(const d of[-1,1]){oval(SK[2],d*95-yaw*3,8,13,23,d*.12);if(A.ears)oval(ACC,d*97-yaw*3,34,5.5,5.5)}
  const jaw=mo*9,X=(a,b)=>mix(a,b,m),face=c=>{const q=[X(95,97),X(42,56),X(78,88),X(92,102)+jaw*.5,X(40,54),X(124,132)+jaw,X(18,28),X(142,146)+jaw];shape(c,0,-140,-74,-140,-98,-86,-96,-20,-q[0],q[1],-q[2],q[3],-q[4],q[5],-q[6],q[7],q[6],q[7],q[4],q[5],q[2],q[3],q[0],q[1],96,-20,98,-86,74,-140,0,-140)};
  face(lin(-100,-60,100,90,SK[0],SK[1],SK[1],SK[1]));g.save();face();g.clip();const F=c=>{g.fillStyle=c;g.fillRect(-130,-150,260,330)};
  F(rad(-30+yaw*8,-60,5,120,'rgba(255,236,210,.42)','rgba(255,236,210,0)'));F(rad(100-yaw*20,60,20,120,'rgba(90,40,30,.38)','rgba(90,40,30,0)'));F(rad(0,175+jaw,10,75,'rgba(90,40,30,.42)','rgba(90,40,30,0)'));
  if(!m)for(const d of[-1,1])F(rad(d*55+yaw*7,48,3,34,'rgba(214,82,76,.17)','rgba(214,82,76,0)'));g.fillStyle=lin(0,-135,0,-58,'rgba(50,20,28,.48)','rgba(50,20,28,0)');g.fillRect(-120,-150,240,94);
  if(A.beard){const c=rgb(A.hair[1]).map(v=>Math.round(v*255)).join(','),k=A.beard>1?.93:.2;g.fillStyle=`rgba(${c},${k})`;g.beginPath();g.moveTo(-110,14);g.lineTo(-110,190);g.lineTo(110,190);g.lineTo(110,14);g.bezierCurveTo(92,30,88,62,70,72);g.bezierCurveTo(54,72,46,54,20,57);g.quadraticCurveTo(0,63,-20,57);g.bezierCurveTo(-46,54,-54,72,-70,72);g.bezierCurveTo(-88,62,-92,30,-110,14);g.closePath();if(A.beard===1){g.filter=`blur(${16*S*s}px)`}g.fill();g.filter='none'}
  g.restore();g.save();g.translate(yaw*7,nod*.5);
  for(const d of[-1,1]){g.save();g.translate(d*39,-6);g.scale(1-d*yaw*.05,1);oval('rgba(90,40,40,.24)',0,-6,28,17);const op=1-bl,k=m?.86:1,up=-13*op*k+3*bl,lo=10*op*k+4*bl,eye=()=>{g.beginPath();g.moveTo(-23,2);g.bezierCurveTo(-13,up*1.35,12,up*1.35,23,-1);g.bezierCurveTo(12,lo*1.2,-12,lo*1.2,-23,2);g.closePath()};
    eye();g.fillStyle='#fbf6f0';g.fill();g.save();eye();g.clip();const gx=yaw*2.4+Math.sin(t*.41)*1.4;oval(rad(gx,-1,1,11.5,'#7a4526','#3a1d10'),gx,-1,11,11);oval('#120807',gx,-1,5,5);oval('rgba(255,255,255,.95)',gx-3.6,-5,2.9,2.9);oval('rgba(255,255,255,.4)',gx+4,3,1.6,1.6);g.fillStyle='rgba(50,20,25,.26)';g.fillRect(-26,-20,52,Math.max(0,up*.35+17));g.restore();
    g.lineCap='round';g.strokeStyle='#1c0f14';g.lineWidth=m?3:4;g.beginPath();g.moveTo(-23,2);g.bezierCurveTo(-13,up*1.35,12,up*1.35,23,-1);g.stroke();if(!m){g.lineWidth=2.6;g.beginPath();g.moveTo(d*22,d>0?-1:1);g.lineTo(d*29,-6+bl*8);g.stroke()}
    g.strokeStyle='rgba(90,45,40,.5)';g.lineWidth=1.5;g.beginPath();g.moveTo(-19,-9+bl*4);g.bezierCurveTo(-10,-20+bl*8,10,-20+bl*8,20,-10+bl*4);g.stroke();
    const br=-lv*3.5+(m?3:0),th=m?4:0;g.fillStyle=A.style==='bob'?'#8d8f9c':A.style==='scarf'?'#2a1820':A.hair[1];g.beginPath();g.moveTo(-d*23,-30+br);g.bezierCurveTo(-d*6,-39+br-th,d*14,-40+br-th,d*31,-27+br);g.bezierCurveTo(d*12,-33+br+th*.3,-d*6,-31+br+th*.4,-d*23,-22+br+th*.4);g.closePath();g.fill();g.restore()}
  if(A.bindi)oval(ACC,0,-50,4.6,5.6);
  shape(lin(-6,0,16,0,'rgba(110,55,35,0)','rgba(110,55,35,.36)'),2,-14,8,10,16,28,17+m*3,40,10,48,4,46,0,46,2,20,0,0,2,-14);oval('rgba(255,238,220,.28)',-2,34,4.5,6.5);
  g.strokeStyle='rgba(90,42,30,.7)';g.lineWidth=2.2;const nw=1+m*.18;g.beginPath();g.moveTo(-15*nw,41);g.bezierCurveTo(-12*nw,48,-6,45,0,49);g.bezierCurveTo(6,45,12*nw,48,15*nw,41);g.stroke();
  const hw=28*(1+.16*mw-.34*mr)*(1+m*.06),h=30*mo,my=80+h*.18+m*3,sm=5*(1-mo)*(1-mr),fat=m?.7:1;if(A.beard!==2)oval('rgba(100,45,35,.2)',0,my+h*.8+19,20,5);
  const inner=()=>{g.beginPath();g.moveTo(-hw*.86,my-sm);g.bezierCurveTo(-hw*.4,my-h*.42-1,hw*.4,my-h*.42-1,hw*.86,my-sm);g.bezierCurveTo(hw*.55,my+h*.95+1.5,-hw*.55,my+h*.95+1.5,-hw*.86,my-sm);g.closePath()};
  g.beginPath();g.moveTo(-hw,my-sm);g.bezierCurveTo(-hw*.6,my-9*fat-h*.3,-hw*.25,my-13*fat-h*.36,0,my-8*fat-h*.34);g.bezierCurveTo(hw*.25,my-13*fat-h*.36,hw*.6,my-9*fat-h*.3,hw,my-sm);g.bezierCurveTo(hw*.65,my+h*1.05+13*fat,-hw*.65,my+h*1.05+13*fat,-hw,my-sm);g.closePath();g.fillStyle=A.lips;g.fill();g.fillStyle=lin(0,my-12,0,my+4,'rgba(60,0,15,.26)','rgba(60,0,15,0)');g.fill();
  inner();g.fillStyle='#3d0f18';g.fill();if(h>2){g.save();inner();g.clip();g.fillStyle='#fdf8f1';g.beginPath();g.roundRect(-hw*.66,my-h*.5-4,hw*1.32,Math.min(11,h*.45)+4,4);g.fill();oval('#b84c55',0,my+h*.86,hw*.5,h*.32);g.restore()}
  if(!m)oval('rgba(255,225,215,.32)',-3,my+h*.86+6.5,hw*.34,2.2);
  if(A.glasses){g.strokeStyle=A.male?'#1b1c24':'#6b3d5e';g.lineWidth=5;for(const d of[-1,1]){g.beginPath();g.roundRect(d*40-31,-30,62,49,A.male?14:23);g.fillStyle='rgba(255,255,255,.07)';g.fill();g.stroke();g.beginPath();g.moveTo(d*71,-12);g.lineTo(d*94-yaw*8,-8);g.stroke()}g.beginPath();g.moveTo(-9,-10);g.quadraticCurveTo(0,-17,9,-10);g.stroke()}
  g.restore();hairFront(A,A.hair);g.restore();g.restore()}

// ---------------------------------------------------------------- the scenes
const face=s=>J.avatars[s.avatar]||null;
function area(s){if(!face(s))return TALL?{x:44,y:250,w:632,h:620}:{x:140,y:96,w:1000,h:500};return TALL?{x:44,y:84,w:632,h:470}:{x:56,y:92,w:700,h:510}}
const spot=s=>s.show==='none'?(TALL?[360,600,1.45]:[640,300,1.22]):(TALL?[360,812,1.14]:[1010,300,1.22]);
const said=(s,w)=>{w=w.toLowerCase();const f=s.words.find(x=>x.s.toLowerCase().replace(/[^\p{L}\p{N}]/gu,'')===w);return f?f.t:null};
const spread=(s,i,n)=>mix(s.start+.35,Math.max(s.end-.7,s.start+.5),n<2?0:i/n);
const heading=(s,A,k)=>{if(!s.title)return 0;g.globalAlpha*=k;const n=para(s.title,A.x,A.y+40,DISP(42,700),50,ACC,A.w);g.globalAlpha/=k||1;return n+16};
const SHOW={
  none(){},
  title(s,t,A,v){const M=s.mesh,u=t-s.from-.15,gone=1-ease((s.to-t)/.4),cx=A.x+A.w/2,cy=A.y+A.h*(s.sub||s.code?.4:.5);clear();shadow(cx,cy+M.h/2+34,M.w*.56,34,.55*out(u)*v);
    M.items.forEach((l,i)=>{const e=out((u-i*Math.min(.13,.9/M.items.length))/.9),wob=Math.sin(t*1.1-i*.45)*.3;if(e<=0)return;drawSolid(l.s,all(at(cx,cy),ry(.13*Math.sin(t*.5)),tr(l.x,l.y+(1-e)*-H*.5-gone*(90+20*i)),ry((1-e)*2.6+wob),rx(-.06),sc(M.k)),l.c)});g.globalAlpha=v;put();
    let y=cy+M.h/2+92;const k=out((u-.7)/.6);g.globalAlpha=v*k;if(s.code){text(s.code,cx,y,MONO(Math.min(32,A.w/(s.code.length*.62))),INK,'center');y+=50}if(s.sub)para(s.sub,cx,y,DISP(30,400),38,s.code?SOFT:INK,A.w,'center')},
  points(s,t,A,v){g.globalAlpha=v;let y=A.y+heading(s,A,out((t-s.from)/.5))+30;const f=s.points.length>4?26:29,n=s.points.length;clear();
    s.points.forEach((p,i)=>{const k=out((t-s.cue[i])/.5),r=wrap(p,DISP(f,400),A.w-54);if(k>0){draw(cube,all(at(A.x+15,y+11),rx(.5+(1-k)*3),ry(t*.8+i),sc(10*k)),ACC);g.globalAlpha=v*k;r.forEach((l,j)=>text(l,A.x+46+(1-k)*24,y+20+j*(f+9),DISP(f,400),INK))}y+=r.length*(f+9)+20});g.globalAlpha=v;put()},
  terminal(s,t,A,v){const f=Math.min(23,(A.w-48)/(28*.6)),cw=f*.6,most=Math.floor((A.w-52)/cw),cut=(x,n)=>{const r=[];for(let i=0;i<Math.max(1,x.length);i+=n)r.push(x.substr(i,n));return r};const cmd=cut(s.command,most-2),res=s.output.flatMap(l=>cut(l,Math.floor((A.w-52)/(cw*.84)))).slice(0,14);
    const h=70+cmd.length*32+(res.length?14+res.length*27:0),y=A.y+Math.max(0,(A.h-h)/2-30),e=out((t-s.from)/.6),x=A.x-(1-e)*60;g.globalAlpha=v;g.fillStyle='rgba(6,4,20,.82)';g.beginPath();g.roundRect(x,y,A.w,h,10);g.fill();g.strokeStyle=SOFT+'59';g.lineWidth=1.5;g.stroke();
    let left=Math.floor(clamp((t-s.type)/s.typing)*s.command.length);cmd.forEach((l,i)=>{const q=l.slice(0,Math.max(0,left));left-=l.length;if(!i)text('>',x+24,y+46,MONO(f),ACC);text(q,x+24+cw*2,y+46+i*32,MONO(f),INK)});
    res.forEach((l,i)=>{if(t>s.type+s.typing+.3+i*.12)text(l,x+24,y+46+cmd.length*32+12+i*27,MONO(f*.84),SOFT)})},
  count(s,t,A,v){const n=s.of,cols=n<=10?n:n<=50?10:TALL?10:20,rows=Math.ceil(n/cols),room=A.h-190,c=Math.min(A.w*.94/cols,room/rows,74),cx=A.x+A.w/2,cy=A.y+room/2+10;clear();const m=all(at(cx,cy),ry(.2*Math.sin(t*.6)+.1),rx(.12));
    for(let i=0;i<n;i++){const e=out((t-s.from-.25-i*.9/n)/.6);if(e<=0)continue;const hit=i<s.value?ease((t-s.hit-i*1.3/n)/.35):0;draw(cube,all(m,tr((i%cols-(cols-1)/2)*c,((rows-1)/2-Math.floor(i/cols))*c+(1-e)*300),rx(hit*Math.PI),sc(c*.37*e)),hit>.5?ACC:s.dim)}g.globalAlpha=v;put();
    const k=out((t-s.hit)/.5),y=A.y+A.h-60,w=(g.font=DISP(92,700),g.measureText(String(s.value)).width);g.globalAlpha=v*k;text(String(s.value),A.x+8,y+34,DISP(92,700),ACC);para(`of ${n}${s.title?': '+s.title:''}`,A.x+w+28,y-4,DISP(28,400),36,INK,A.w-w-36)},
  bars(s,t,A,v){g.globalAlpha=v;const top=A.y+heading(s,A,out((t-s.from)/.5))+44,floor=A.y+A.h-52,n=s.bars.length,step=A.w/n,bw=Math.min(step*.3,46),max=Math.max(...s.bars.map(b=>b.value))||1;clear();const lab=[];
    s.bars.forEach((b,i)=>{const e=out((t-s.from-.3-i*.14)/.9),h=Math.max(3,(floor-top)*b.value/max*e),x=A.x+step*(i+.5),m=all(at(x,floor),rx(.16),ry(-.42+.06*Math.sin(t*.7)));draw(cube,all(m,tr(0,h/2),sc(bw,h/2,bw*.8)),b.value===max?ACC:s.dim);lab.push([b,x,seen(m,[0,h,0])[1],e])});put();
    for(const[b,x,y,e]of lab){g.globalAlpha=v*e;text(b.show,x,y-26,DISP(27,700),INK,'center');wrap(b.label,DISP(22,400),step-8).slice(0,2).forEach((l,j)=>text(l,x,floor+38+j*25,DISP(22,400),SOFT,'center'))}},
  picture(s,t,A,v){g.globalAlpha=v;const top=heading(s,A,out((t-s.from)/.5)),room=A.h-top-16,k=Math.min(A.w*.9/s.pw,room/s.ph),w=s.pw*k,h=s.ph*k,p=out((t-s.from-.1)/1.1),gone=ease((t-s.to+.4)/.4),cx=A.x+A.w/2,cy=A.y+top+room/2;clear();shadow(cx,cy+h/2+16,w*.5,20,.5*p*(1-gone)*v);
    const m=all(at(cx,cy),tr(gone*-W*.3,(1-p)*-H*.7),ry(mix(3.4,-.2,p)+.1*Math.sin(t*.9)),rx(-.04));draw(cube,all(m,sc(w/2,h/2,3)),'#c9c6d6');draw(s.quad,all(m,sc(k,k,1)),'#ffffff',1,s.tex);put()}};
function subtitle(t){const c=lines.find(l=>t>=l.a-.05&&t<l.b);if(!c)return;const n=TALL?34:29,y=TALL?1130:676,f=BODY(n);g.font=f;const gap=g.measureText(' ').width,ws=c.w.map(w=>g.measureText(w.s).width),tot=ws.reduce((a,b)=>a+b+gap,-gap),k=Math.min(1,(W-70)/tot);
  g.save();g.translate(W/2,y);g.scale(k,k);let x=-tot/2;g.fillStyle='rgba(9,6,24,.84)';g.beginPath();g.roundRect(x-22,-n*1.24,tot+44,n*1.8,8);g.fill();c.w.forEach((w,i)=>{text(w.s,x,0,f,t>=w.t&&t<w.e?ACC:INK);x+=ws[i]+gap});g.restore()}
function frame(t){let i=J.scenes.findIndex(s=>t<s.to);if(i<0)i=J.scenes.length-1;const s=J.scenes[i],b=J.scenes[i-1];
  g.setTransform(S,0,0,S,0,0);g.globalAlpha=1;const p0=b&&face(b)?spot(b):null,p1=face(s)?spot(s):null,same=b&&b.avatar===s.avatar,move=ease((t-s.from)/.6),gx=p1?mix(same&&p0?p0[0]:p1[0],p1[0],move):W/2;
  g.fillStyle=rad(mix(W/2,gx,.72),H*.42,60,Math.max(W,H)*.72,J.colors[0],J.colors[1],J.colors[2]);g.fillRect(0,0,W,H);
  const v=ease((t-s.from)/.4)*(i===J.scenes.length-1&&!s.fade?1:ease((s.to-t)/.35));SHOW[s.show](s,t,area(s),v);g.globalAlpha=1;
  const show=(p,a,dx,dy,who)=>{if(a<=0)return;const main=g;if(a<1){layer=layer||new OffscreenCanvas(cv.width,cv.height);g=layer.getContext('2d');g.setTransform(1,0,0,1,0,0);g.clearRect(0,0,cv.width,cv.height);g.setTransform(S,0,0,S,0,0)}
    shadow(p[0],H,330,150,.5);person(t,p[0]+dx,p[1]+dy,p[2],who);if(a<1){g=main;g.globalAlpha=a;g.drawImage(layer,0,0,W,H);g.globalAlpha=1}};
  if(p0&&!same)show(p0,1-ease((t-s.from)/.35),0,ease((t-s.from)/.35)*40,face(b));
  if(p1){const p=same&&p0?p1.map((q,k)=>mix(p0[k],q,move)):p1,come=same?1:out((t-s.from)/(i?.45:.7));show(p,come,(1-come)*110,0,face(s))}
  subtitle(t);const last=LEN-t;if(last<.35){g.globalAlpha=1-ease(last/.35);g.fillStyle='#000';g.fillRect(0,0,W,H);g.globalAlpha=1}}

// ---------------------------------------------------------------- time, sound, and the file
function titleMesh(s){const A=area(s),px=150,c=new OffscreenCanvas(8,8).getContext('2d');c.font=DISP(px,800);const joined=/[\u0590-\u08ff\u0900-\u0dff\u0e00-\u0fff]/.test(s.title),W1=x=>c.measureText(x).width;
  let best=null;const ws=s.title.split(' ');for(let n=1;n<=Math.min(4,ws.length);n++){const rows=[];const goal=W1(s.title)/n;let l='';for(const w of ws){if(l&&rows.length<n-1&&W1(l+' '+w)>goal*1.08){rows.push(l);l=w}else l=l?l+' '+w:w}rows.push(l);const w=Math.max(...rows.map(W1)),k=Math.min(A.w*.9/w,A.h*(s.sub||s.code?.6:.8)/(rows.length*px*1.02),TALL?1.25:1.3);if(!best||k>best.k*1.02)best={rows,k,w}}
  const{rows,k,w}=best,items=[],cache={};let wn=0;rows.forEach((r,j)=>{const y=((rows.length-1)/2-j)*px*1.02*k;let x=-W1(r)/2,before='';for(const word of r.split(' ')){const parts=joined?[word]:[...word];parts.forEach((ch,i)=>{const x0=x+W1(before),cw=W1(before+ch)-W1(before);before+=ch;cache[ch]=cache[ch]||solid(ch,px);
      items.push({s:cache[ch],x:(x0+cw/2)*k,y:y+px*.02*k,c:(ws.length===1&&s.title.length<=6?i%2:wn%2)?INK:ACC})});before+=' ';wn++}});return{items,k,w:w*k,h:rows.length*px*.86*k}}
async function prepare(){const RATE=48000,oc=new OfflineAudioContext(2,RATE,RATE),load=async n=>await oc.decodeAudioData(await(await fetch(base+n)).arrayBuffer());let t=0;
  for(const s of J.scenes){s.buf=s.audio?await load(s.audio):null;const talk=s.buf?s.buf.duration:s.words.length/2.7/J.speed;s.from=t;s.start=t+(t?.4:.8);s.end=s.start+talk;s.to=Math.max(s.end+.3,s.seconds?s.from+s.seconds:0);t=s.to;
    if(!s.buf&&!s.words.length)s.start=s.end=s.from+.4;
    const known=s.words.some(w=>w[0]!==null),weight=w=>w.length+2+(/[.?!:]$/.test(w)?6:/[,;]$/.test(w)?3:0),sum=s.words.reduce((a,w)=>a+weight(w[1]),0);let at=0,last=0;
    s.words=s.words.map(([c,w])=>{const e=known?(c===null?last+.12:c):at/sum*talk;at+=weight(w);last=e;const key=w.toLowerCase().normalize('NFD').replace(/[^a-z]/g,'');return{s:w,t:s.start+e,key:key||(/\p{L}/u.test(w)?'aebo'.slice(0,clamp(w.length,1,4)):/\d/.test(w)?'aeo':'')}});
    s.words.forEach((w,i)=>w.e=Math.max(w.t+.08,Math.min(i+1<s.words.length?s.words[i+1].t:s.end,w.t+Math.max(.28,(w.key.length+/\d/.test(w.s)*4)*.12))));words.push(...s.words);
    let part=[];const max=TALL?25:42,size=a=>a.reduce((n,w)=>n+w.s.length+1,-1),push=()=>{const n=Math.ceil(size(part)/max),goal=size(part)/n;let row=[],made=1;for(const w of part){if(row.length&&made<n&&size(row)+w.s.length/2>goal){lines.push({w:row,a:row[0].t});row=[];made++}row.push(w)}if(row.length)lines.push({w:row,a:row[0].t});part=[]};
    s.words.forEach(w=>{part.push(w);if(/[.?!\u0964]$/.test(w.s)||(/[,;:]$/.test(w.s)&&size(part)>max*.5))push()});if(part.length)push();
    {const c=rgb(J.colors[0]).map((v,i)=>mix(v,rgb(SOFT)[i],.4));s.dim='#'+c.map(v=>Math.round(v*255).toString(16).padStart(2,'0')).join('')}
    if(s.show==='title')s.mesh=titleMesh(s);
    if(s.show==='points')s.cue=s.points.map((p,i)=>{const n=s.points.length,x=(p.toLowerCase().match(/[\p{L}\p{N}]{4,}/gu)||[]).map(w=>said(s,w)).filter(x=>x!==null);return x.length?Math.min(...x)-.15:spread(s,i,n)}).map((c,i,a)=>Math.max(s.from+.2,...a.slice(0,i+1)));
    if(s.show==='terminal'){s.type=s.from+.6;s.typing=clamp(s.command.length*.05,.4,Math.max(.6,(s.to-s.from)*.4))}
    if(s.show==='count'){const c=said(s,String(s.value));s.hit=c?c-.4:mix(s.from+1.3,s.end,.4)}
    if(s.show==='picture'){const i=await createImageBitmap(await(await fetch(base+s.file)).blob());s.pw=i.width;s.ph=i.height;const k=Math.min(1,2048/Math.max(i.width,i.height)),c=new OffscreenCanvas(Math.max(1,Math.round(i.width*k)),Math.max(1,Math.round(i.height*k)));c.getContext('2d').drawImage(i,0,0,c.width,c.height);s.tex=texture(c);s.quad=quad(i.width,i.height,3.6)}}
  lines.forEach((l,i)=>{const e=l.w[l.w.length-1];l.b=Math.min(lines[i+1]?lines[i+1].a-.05:1e9,e.e+.5)});LEN=t+.35;J.scenes[J.scenes.length-1].to=LEN+1;
  return{RATE,music:typeof J.music==='string'?await load(J.music):null}}
async function sound({RATE,music}){const N=Math.ceil(LEN*RATE),oc=new OfflineAudioContext(2,N,RATE),voice=new Float32Array(N);let loud=false;
  for(const s of J.scenes)if(s.buf){loud=true;let top=.001;for(let c=0;c<s.buf.numberOfChannels;c++)for(const x of s.buf.getChannelData(c))top=Math.max(top,Math.abs(x));const n=oc.createBufferSource(),v=oc.createGain();n.buffer=s.buf;v.gain.value=Math.min(4,.82/top);n.connect(v).connect(oc.destination);n.start(s.start);const d=s.buf.getChannelData(0),o=Math.round(s.start*RATE);for(let i=0;i<d.length&&o+i<N;i++)voice[o+i]=d[i]/top}
  const step=RATE/ENV;let top=.001;env=[];for(let i=0;i*step<N;i++){let q=0;for(let j=0;j<step;j+=2){const v=voice[i*step+j]||0;q+=v*v}env.push(Math.sqrt(q/step*2));top=Math.max(top,env[i])}
  env=loud?env.map((v,i)=>clamp(((env[i-1]||0)+2*v+(env[i+1]||0))/4/top*1.6)):env.map((_,i)=>wordAt(i/ENV)?.45+.3*Math.sin(i*.31)*Math.sin(i*.11):0);
  if(music){const n=oc.createBufferSource(),v=oc.createGain();n.buffer=music;n.loop=true;const k=loud?.12:.5;v.gain.setValueAtTime(0,0);v.gain.linearRampToValueAtTime(k,1);v.gain.setValueAtTime(k,Math.max(1,LEN-1.2));v.gain.linearRampToValueAtTime(0,LEN);n.connect(v).connect(oc.destination);n.start()}
  else if(J.music){const pad=oc.createGain(),lp=oc.createBiquadFilter();lp.type='lowpass';lp.frequency.value=700;pad.connect(lp).connect(oc.destination);const k=loud?.05:.12;pad.gain.setValueAtTime(0,0);pad.gain.linearRampToValueAtTime(k,1.2);pad.gain.setValueAtTime(k,Math.max(1.2,LEN-1.5));pad.gain.linearRampToValueAtTime(0,LEN-.05);
    const ch=[[146.8,220,293.7,370],[123.5,185,246.9,370],[98,196,293.7,392],[110,220,277.2,329.6]];for(let b=0;b*4<LEN;b++)ch[b%4].forEach((f,i)=>{const o=oc.createOscillator(),e=oc.createGain(),z=b*4;o.type='triangle';o.frequency.value=f;o.detune.value=i*3-4;e.gain.setValueAtTime(0,z);e.gain.linearRampToValueAtTime(.4,z+1.2);e.gain.setValueAtTime(.4,z+3.4);e.gain.linearRampToValueAtTime(0,z+4.8);o.connect(e).connect(pad);o.start(z);o.stop(z+5)})}
  const r=await oc.startRendering();for(let c=0;c<2;c++){const d=r.getChannelData(c);for(let i=0;i<d.length;i++)d[i]=clamp(d[i],-1,1)}return r}
const bytes=c=>{const b=new Uint8Array(c.byteLength);c.copyTo(b);return b},desc=m=>{const d=m.decoderConfig&&m.decoderConfig.description;return d?[...(d instanceof ArrayBuffer?new Uint8Array(d):new Uint8Array(d.buffer,d.byteOffset,d.byteLength))]:null};
async function film(mixed){if(!window.VideoEncoder)throw Error('it is too old (it has no VideoEncoder); update Chrome or Edge');
  let bad=null,vd,ad,cfg=null;const vs=[],as=[],keys=[],size={width:cv.width,height:cv.height};
  for(const codec of['avc1.640028','avc1.4d0028','avc1.42e028','avc1.42e01f']){const x={codec,...size,bitrate:Math.round(2.4e6*S*S),framerate:FPS,avc:{format:'avc'}};if((await VideoEncoder.isConfigSupported(x)).supported){cfg=x;break}}
  if(!cfg)throw Error('it cannot write H.264 video; use Chrome or Edge');
  const ve=new VideoEncoder({output:(c,m)=>{vd=vd||desc(m);if(c.type==='key')keys.push(vs.length+1);vs.push(bytes(c))},error:e=>bad=e});ve.configure(cfg);const N=Math.floor(LEN*FPS);
  for(let i=0;i<N;i++){frame(i/FPS);const f=new VideoFrame(cv,{timestamp:Math.round(i*1e6/FPS),duration:Math.round(1e6/FPS)});ve.encode(f,{keyFrame:i%60===0});f.close();while(ve.encodeQueueSize>6&&!bad)await new Promise(r=>setTimeout(r,2));if(bad)throw bad;if(i%15===0){await send('progress',JSON.stringify([i,N]))}}
  await ve.flush();if(bad)throw bad;if(vs.length!==N)throw Error(`${N} frames were drawn but ${vs.length} came back`);
  const RATE=mixed.sampleRate;let ac=null;for(const x of J.only_opus?['opus']:['mp4a.40.2','opus']){const q={codec:x,sampleRate:RATE,numberOfChannels:2,bitrate:128000};if((await AudioEncoder.isConfigSupported(q)).supported){ac=q;break}}
  if(!ac)throw Error('it cannot write sound');let step=ac.codec==='opus'?960:1024;
  const ae=new AudioEncoder({output:(c,m)=>{ad=ad||desc(m);as.push(bytes(c))},error:e=>bad=e});ae.configure(ac);
  for(let i=0;i<mixed.length;i+=4800){const n=Math.min(4800,mixed.length-i),d=new Float32Array(n*2);d.set(mixed.getChannelData(0).subarray(i,i+n));d.set(mixed.getChannelData(1).subarray(i,i+n),n);const x=new AudioData({format:'f32-planar',sampleRate:RATE,numberOfFrames:n,numberOfChannels:2,timestamp:Math.round(i*1e6/RATE),data:d});ae.encode(x);x.close()}
  await ae.flush();if(bad)throw bad;if(!ad)throw Error('it did not describe the sound');
  await send('meta',JSON.stringify({w:size.width,h:size.height,fps:FPS,video:{sizes:vs.map(x=>x.length),keys,desc:vd},audio:{codec:ac.codec==='opus'?'opus':'aac',sizes:as.map(x=>x.length),desc:ad,rate:RATE,channels:2,step}}));
  if(!(await send('blob',new Blob([...vs,...as]))).ok)return;
  // open what was written, as a player would, before calling it a video
  const v=document.createElement('video');v.muted=true;await new Promise((k,x)=>{v.onloadeddata=k;v.onerror=()=>x(Error('the finished file does not play: '+(v.error&&v.error.message)));v.src=base+'check.mp4'});
  if(v.videoWidth!==size.width||Math.abs(v.duration-N/FPS)>.25)throw Error(`the finished file is wrong: ${v.videoWidth} wide, ${v.duration} s`);v.removeAttribute('src');v.load()}
(async()=>{try{J=await(await fetch(base+'job')).json();({w:W,h:H,fps:FPS,scale:S}=J);TALL=H>W;[,,,ACC,INK,SOFT]=J.colors;
  if(J.sheet){W=1280;H=720}cv=document.createElement('canvas');cv.width=W*S;cv.height=H*S;g=cv.getContext('2d');
  const shot=async()=>send('still',await new Promise(r=>cv.toBlob(r)));
  if(J.sheet){g.setTransform(S,0,0,S,0,0);g.fillStyle=J.colors[1];g.fillRect(0,0,W,H);J.sheet.forEach((n,i)=>{const x=(i%4)*320,y=Math.floor(i/4)*360;g.save();g.beginPath();g.rect(x+6,y+6,308,348);g.clip();g.fillStyle=rad(x+160,y+130,20,260,J.colors[0],J.colors[1]);g.fillRect(x,y,320,360);person(1.2,x+160,y+150,.62,J.avatars[n]);g.fillStyle='rgba(9,6,24,.8)';g.fillRect(x,y+306,320,60);text(n,x+160,y+338,DISP(26,600),INK,'center');g.restore()});await shot();return await send('done','1')}
  start3d();white=texture(new OffscreenCanvas(1,1).getContext('2d').getImageData(0,0,1,1));cube=boxMesh();
  const mixed=await sound(await prepare());if(J.stills){for(const t of J.stills){frame(t<0?LEN+t:t);await shot()}return await send('done','1')}
  await film(mixed);await send('done','1')}catch(e){await send('error',String(e&&e.message||e))}})();
</script>"""
