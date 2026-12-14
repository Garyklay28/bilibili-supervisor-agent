/* 정지 그림을 움직이는 카메라 + 글자·카드의 동작. 모든 값은 시각 t 만으로 정해진다(같은 입력 → 같은 영상).
   FILM = { D, cuts: [{ s, img, f: [x,y,w,h], tr: [종류, 길이], cam: [[t, x, y, 확대, 기울기]…], ember }], hits: [[t, 세기]…] } */
const W = 1920, H = 1080, CUTS = FILM.cuts, HIT = FILM.hits;
const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x));
const io = (x) => (x < .5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2);
function camAt(c, t) {
  const k = c.cam;
  if (t <= k[0][0]) return k[0].slice(1);
  for (let i = 0; i < k.length - 1; i++) if (t < k[i + 1][0]) { const p = io((t - k[i][0]) / (k[i + 1][0] - k[i][0])); return [1, 2, 3, 4].map((j) => j === 3 ? k[i][3] * Math.pow(k[i + 1][3] / k[i][3], p) : k[i][j] + (k[i + 1][j] - k[i][j]) * p); }
  return k.at(-1).slice(1);
}
function shake(t) {  // 손에 든 카메라처럼 아주 조금 흔들린다 + 강조하는 순간의 충격
  let x = Math.sin(t * 1.7) * .0016 + Math.sin(t * 3.1 + 1) * .0008, y = Math.sin(t * 2.1 + 2) * .0014 + Math.sin(t * 4.3) * .0006, r = Math.sin(t * 1.3 + .5) * .0022;
  for (const [h, a] of HIT) if (t >= h && t < h + .45) { const e = Math.exp(-(t - h) * 9) * a; x += Math.sin((t - h) * 95) * .010 * e; y += Math.cos((t - h) * 83) * .012 * e; r += Math.sin((t - h) * 70) * .010 * e; }
  return [x, y, r];
}
const gl = document.getElementById("gl").getContext("webgl", { preserveDrawingBuffer: true, antialias: false });
const VS = "attribute vec2 p;varying vec2 v;void main(){v=vec2(p.x*.5+.5,.5-p.y*.5);gl_Position=vec4(p,0.,1.);}";
const FS = `precision highp float;varying vec2 v;uniform sampler2D A,B,DA,DB;uniform vec4 ca,cb;uniform vec2 pa,pb;uniform float mode,k,t,hit;
float h21(vec2 p){p=fract(p*vec2(123.34,456.21));p+=dot(p,p+45.32);return fract(p.x*p.y);}
float ns(vec2 p){vec2 i=floor(p),f=fract(p);f=f*f*(3.-2.*f);return mix(mix(h21(i),h21(i+vec2(1,0)),f.x),mix(h21(i+vec2(0,1)),h21(i+1.),f.x),f.y);}
float fbm(vec2 p){float a=.5,s=0.;mat2 m=mat2(1.6,1.2,-1.2,1.6);for(int i=0;i<7;i++){s+=a*ns(p);p=m*p+vec2(3.1,7.7);a*=.52;}return s;}
vec2 uvOf(vec2 s,vec4 c,vec2 par,sampler2D D){vec2 q=(s-.5)*vec2(1.7778,1.);float a=c.w;q=mat2(cos(a),-sin(a),sin(a),cos(a))*q/c.z;vec2 u=c.xy+q/vec2(1.7778,1.);
 float d=texture2D(D,clamp(u,0.,1.)).r-.4;return clamp(u-par*d/max(1.,c.z*.7),.002,.998);}
vec3 one(sampler2D T,sampler2D D,vec2 s,vec4 c,vec2 par,float ab){vec2 o=(s-.5)*ab;return vec3(texture2D(T,uvOf(s+o,c,par,D)).r,texture2D(T,uvOf(s,c,par,D)).g,texture2D(T,uvOf(s-o,c,par,D)).b);}
void main(){vec2 s=v;float ab=.0018+hit*.012;vec3 a,b,c;
 if(mode<.5){c=one(B,DB,s,cb,pb,ab);}
 else if(mode<1.5){float e=k*k*(3.-2.*k);float w=sin(k*3.14159)*.22;a=vec3(0.);b=vec3(0.);for(int i=0;i<14;i++){float o=(float(i)/13.-.5)*w;a+=texture2D(A,uvOf(vec2(s.x+e*.9+o,s.y),ca,pa,DA)).rgb;b+=texture2D(B,uvOf(vec2(s.x+(e-1.)*.9+o,s.y),cb,pb,DB)).rgb;}c=mix(a/14.,b/14.,smoothstep(.42,.58,k));}
 else if(mode<2.5){float f=floor(t*24.);float row=floor(s.y*18.);float j=(h21(vec2(row,f))-.5)*.18*(1.-abs(k-.5)*1.2);vec2 u=vec2(s.x+j,s.y);float g=step(h21(vec2(floor(s.y*9.),f+floor(s.x*6.))),k);float m=.02*(1.-k);a=vec3(one(A,DA,u+vec2(m,0.),ca,pa,ab).r,one(A,DA,u,ca,pa,ab).g,one(A,DA,u-vec2(m,0.),ca,pa,ab).b);b=vec3(one(B,DB,u+vec2(m,0.),cb,pb,ab).r,one(B,DB,u,cb,pb,ab).g,one(B,DB,u-vec2(m,0.),cb,pb,ab).b);c=mix(a,b,g)+vec3(.1,.16,.2)*step(.93,h21(vec2(floor(s.y*120.),f)))*(1.-k);}
 else if(mode<3.5){float e=k*k;a=vec3(0.);b=vec3(0.);for(int i=0;i<14;i++){float o=float(i)/13.;float za=1.-e*(.55+.25*o);float zb=1.+(1.-k)*(1.-k)*(.5+.35*o);a+=texture2D(A,uvOf((s-.5)*za+.5,ca,pa,DA)).rgb;b+=texture2D(B,uvOf((s-.5)/zb+.5,cb,pb,DB)).rgb;}c=mix(a/14.,b/14.,smoothstep(.4,.62,k));c*=1.+.4*sin(k*3.14159);}
 else{a=one(A,DA,s,ca,pa,ab);b=one(B,DB,s,cb,pb,ab);float n=fbm(s*vec2(5.6,3.2)+vec2(0.,t*.12))*.72+(1.-length((s-vec2(.45,.55))*vec2(1.3,1.)))*.35;float th=1.16-k*1.3;float m=smoothstep(th-.004,th+.006,n);
  float e1=smoothstep(th-.028,th-.001,n)*(1.-smoothstep(th,th+.012,n));float e2=smoothstep(th-.10,th,n)*(1.-m);float ch=smoothstep(th-.16,th-.02,n)*(1.-m);float fl=.65+.7*fbm(s*vec2(26.,15.)+vec2(0.,t*3.));
  a=mix(a,a*vec3(.10,.06,.05),ch);c=mix(a,b,m)+(e2*e2*vec3(.85,.20,.03)*.75+e1*vec3(1.,.72,.32)*1.35)*fl;}
 float vg=smoothstep(1.2,.35,length((s-.5)*vec2(1.25,1.1)));c=pow(max(c,0.),vec3(.9))*1.06;c*=mix(.6,1.,vg);c+=(h21(s*vec2(1920.,1080.)+fract(t*7.13)*91.)-.5)*.05;
 c=mix(vec3(dot(c,vec3(.3,.59,.11))),c,1.08);gl_FragColor=vec4(c,1.);}`;
const sh = (ty, src) => { const o = gl.createShader(ty); gl.shaderSource(o, src); gl.compileShader(o); if (!gl.getShaderParameter(o, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(o)); return o; };
const pr = gl.createProgram(); gl.attachShader(pr, sh(gl.VERTEX_SHADER, VS)); gl.attachShader(pr, sh(gl.FRAGMENT_SHADER, FS)); gl.linkProgram(pr); gl.useProgram(pr);
gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer()); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1,-1,1,-1,-1,1,1,1]), gl.STATIC_DRAW);
const loc = gl.getAttribLocation(pr, "p"); gl.enableVertexAttribArray(loc); gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
const U = {}; for (const n of ["A","B","DA","DB","ca","cb","pa","pb","mode","k","t","hit"]) U[n] = gl.getUniformLocation(pr, n);
["A","B","DA","DB"].forEach((n, i) => gl.uniform1i(U[n], i));
const tex = {}, dep = {};
function upload(src) { const x = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, x); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, src); for (const [a, b] of [[gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE],[gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE],[gl.TEXTURE_MIN_FILTER, gl.LINEAR],[gl.TEXTURE_MAG_FILTER, gl.LINEAR]]) gl.texParameteri(gl.TEXTURE_2D, a, b); return x; }
// 깊이 어림: 아래쪽일수록 가깝고, 중요한 물건은 앞으로 나온다 → 카메라가 움직일 때 배경과 다르게 움직인다
function depth(f) {
  const c = document.createElement("canvas"); c.width = 480; c.height = 270; const g = c.getContext("2d"), d = g.createLinearGradient(0, 0, 0, 270);
  d.addColorStop(0, "#141414"); d.addColorStop(.55, "#4a4a4a"); d.addColorStop(1, "#b0b0b0"); g.fillStyle = d; g.fillRect(0, 0, 480, 270);
  if (f[2] < .7) { g.filter = "blur(16px)"; g.fillStyle = "#f0f0f0"; g.beginPath(); g.roundRect(f[0] * 480 - 6, f[1] * 270 - 6, f[2] * 480 + 12, f[3] * 270 + 12, 20); g.fill(); }
  return upload(c);
}
const flat = document.createElement("canvas"); flat.width = flat.height = 2; { const g = flat.getContext("2d"); g.fillStyle = "#666"; g.fillRect(0, 0, 2, 2); }  // 녹화는 깊이를 어림하지 않는다
for (const c of CUTS) dep[c.img] = dep[c.img] || (c.n ? upload(flat) : depth(c.f));
let ready = false;
const picture = (n) => new Promise((ok, no) => { const i = new Image(); i.onload = () => ok(upload(i)); i.onerror = () => no(new Error("image " + n)); i.src = "img/" + n; });
const load = Promise.all([...new Set(CUTS.filter((c) => !c.n).map((c) => c.img))].map((n) => picture(n).then((x) => { tex[n] = x; }))).then(() => { ready = true; });
/* 녹화: n 장의 프레임(초당 30). 그 시각에 필요한 것만 읽고, 오래된 것은 버린다 */
const FR = new Map(), KEEP = 8;
const cutAt = (t) => { let i = 0; while (i < CUTS.length - 1 && t >= CUTS[i + 1].s) i++; return i; };
const nameAt = (c, t) => c.n ? c.img + "/" + String(clamp(Math.floor((t - c.s) * 30 + .01), 0, c.n - 1) + 1).padStart(4, "0") + ".jpg" : c.img;
const texAt = (c, t) => c.n ? FR.get(nameAt(c, t)) : tex[c.img];
function frames(t) {
  const i = cutAt(t), want = [CUTS[i], CUTS[Math.max(0, i - 1)]].filter((c) => c.n).map((c) => nameAt(c, t)), miss = [...new Set(want)].filter((n) => !FR.has(n));
  return miss.length ? Promise.all(miss.map((n) => picture(n).then((x) => { if (FR.has(n)) gl.deleteTexture(x); else FR.set(n, x); }))).then(() => { for (const n of [...FR.keys()]) if (FR.size > KEEP && !want.includes(n)) { gl.deleteTexture(FR.get(n)); FR.delete(n); } }) : null;
}
const MODE = { cut: 0, whip: 1, glitch: 2, zoom: 3, burn: 4 }, A = 1.7778;
const par = (t, s) => [Math.sin((t - s) * .9 - .9) * .026, Math.cos((t - s) * .7) * .012];
const TRK = [...document.querySelectorAll(".trk")].map((el) => [el, el.dataset.uv.split(",").map(Number)]);
const em = document.getElementById("em").getContext("2d");
const rnd = (i, j) => { const x = Math.sin(i * 127.1 + j * 311.7) * 43758.5453; return x - Math.floor(x); };
function renderAt(t) {
  if (!ready) return;
  const i = cutAt(t), b = CUTS[i], a = CUTS[Math.max(0, i - 1)], [ty, d] = b.tr, k = d ? clamp((t - b.s) / d) : 1, sk = shake(t);
  const put = (u, c) => { const q = camAt(c, t); gl.uniform4f(u, q[0] + sk[0], q[1] + sk[1], q[2], q[3] + sk[2]); };
  put(U.ca, a); put(U.cb, b); gl.uniform2f(U.pa, ...par(t, a.s)); gl.uniform2f(U.pb, ...par(t, b.s));
  gl.uniform1f(U.mode, k < 1 ? MODE[ty] : 0); gl.uniform1f(U.k, k); gl.uniform1f(U.t, t);
  let h = 0; for (const [q, w] of HIT) if (t >= q) h = Math.max(h, Math.exp(-(t - q) * 8) * w); gl.uniform1f(U.hit, h);
  [texAt(a, t), texAt(b, t), dep[a.img], dep[b.img]].forEach((x, n) => { gl.activeTexture(gl.TEXTURE0 + n); gl.bindTexture(gl.TEXTURE_2D, x); });
  gl.viewport(0, 0, W, H); gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  // 표시 네모: 그림 속 좌표에 붙어 카메라를 따라간다
  const q = camAt(b, t), pb = par(t, b.s), an = q[3] + sk[2], f = .54 / Math.max(1, q[2] * .7);
  TRK.forEach(([el, u]) => { const x = ((u[0] + u[2]) / 2 + pb[0] * f - q[0] - sk[0]) * A * q[2], y = ((u[1] + u[3]) / 2 + pb[1] * f - q[1] - sk[1]) * q[2], w = (u[2] - u[0]) * q[2] * W, hh = (u[3] - u[1]) * q[2] * H;
    el.style.width = w + "px"; el.style.height = hh + "px"; el.style.transform = `translate(${((Math.cos(an) * x - Math.sin(an) * y) / A + .5) * W - w / 2}px,${(Math.sin(an) * x + Math.cos(an) * y + .5) * H - hh / 2}px)`; });
  // 먼지, 불이 나는 장면에서는 불씨
  em.clearRect(0, 0, W, H); const hot = b.ember ? clamp((t - b.s) / .5) : 0;
  for (let n = 0; n < 70; n++) { const z = .35 + rnd(n, 1) * 1.1, sp = (hot ? 95 : 16) * z, life = (H + 80) / sp, ph = ((t + rnd(n, 2) * life) % life) / life, x = rnd(n, 3) * W + Math.sin(t * (1 + rnd(n, 4)) + n) * 40 * z, y = H + 40 - ph * (H + 80); em.globalAlpha = (hot ? .85 * hot : .20) * Math.sin(ph * Math.PI) * (.6 + .4 * Math.sin(t * 9 + n)); em.fillStyle = hot ? (n % 3 ? "#ff9a3d" : "#ffd58a") : "#fff"; em.beginPath(); em.arc(x, y, (hot ? 3.4 : 2.2) * z, 0, 7); em.fill(); }
  em.globalAlpha = 1; gl.finish();
}
window.addEventListener("hf-seek", (e) => { const t = e.detail.time; const wait = ready ? frames(t) : load.then(() => frames(t)); if (wait) e.detail.waitUntil(wait.then(() => renderAt(t))); else renderAt(t); });
load.then(() => frames(0)).then(() => renderAt(0));

/* ───── 글자와 카드: 요소에 적힌 data-fx(동작)와 data-t(시각)대로 움직인다 ───── */
const tl = gsap.timeline({ paused: true });
const FX = {
  rise: (e, t) => tl.fromTo(e, { y: 90, opacity: 0 }, { y: 0, opacity: 1, duration: .42, ease: "expo.out" }, t),
  soft: (e, t) => tl.fromTo(e, { opacity: 0, filter: "blur(10px)" }, { opacity: 1, filter: "blur(0px)", duration: .26, ease: "power2.out" }, t),
  slam: (e, t) => tl.fromTo(e, { scale: 1.9, opacity: 0, filter: "blur(16px)" }, { scale: 1, opacity: 1, filter: "blur(0px)", duration: .2, ease: "power4.in" }, t - .2),
  tag: (e, t) => tl.fromTo(e, { clipPath: "inset(0 100% 0 0)" }, { clipPath: "inset(0 0% 0 0)", duration: .26, ease: "power3.out" }, t),
  frame: (e, t) => tl.fromTo(e, { scale: 1.7, opacity: 0 }, { scale: 1, opacity: 1, duration: .28, ease: "expo.out" }, t),
  pop: (e, t) => tl.fromTo(e, { scale: 0, opacity: 0 }, { scale: 1, opacity: 1, duration: .4, ease: "back.out(1.8)" }, t),
  stamp: (e, t) => tl.fromTo(e, { scale: 2.8, opacity: 0, rotation: -22 }, { scale: 1, opacity: 1, rotation: -7, duration: .17, ease: "power4.in" }, t - .17),
  grow: (e, t, d) => tl.fromTo(e, { scaleX: 0 }, { scaleX: 1, duration: +d.dur || .18, ease: d.dur ? "power2.inOut" : "power3.in" }, t),
  veil: (e, t) => tl.fromTo(e, { opacity: 0 }, { opacity: 1, duration: .3, ease: "power1.out" }, t),
  pulse: (e, t, d) => tl.fromTo(e, { opacity: 0 }, { opacity: 1, duration: .5, yoyo: true, repeat: +d.n, ease: "sine.inOut" }, t),
  count: (e, t, d) => { const n = { v: 0 }, dp = (d.v.split(".")[1] || "").length; tl.to(n, { v: +d.v, duration: .9, ease: "power2.out", onUpdate: () => { e.textContent = d.pre + n.v.toLocaleString("en-US", { minimumFractionDigits: dp, maximumFractionDigits: dp }) + d.post; } }, t); },
};
document.querySelectorAll("[data-fx]").forEach((e) => FX[e.dataset.fx](e, +e.dataset.t, e.dataset));
document.querySelectorAll("[data-out]").forEach((e) => tl.to(e, { opacity: 0, duration: .2, ease: "power2.in" }, +e.dataset.out - .22));
document.querySelectorAll("[data-drift]").forEach((e) => { const [a, z] = e.dataset.drift.split(",").map(Number); tl.fromTo(e, { scale: .97, transformOrigin: "50% 45%" }, { scale: 1.03, duration: z - a, ease: "none" }, a); });  // 카드도 멈춰 있지 않게 천천히 다가온다
document.querySelectorAll(".cap").forEach((c) => tl.fromTo(c.firstElementChild, { opacity: 0, scale: 1.1, filter: "blur(6px)" }, { opacity: 1, scale: 1, filter: "blur(0px)", duration: .12, ease: "power2.out" }, +c.dataset.start));
tl.to("#blk", { opacity: 1, duration: .7, ease: "power1.in" }, FILM.D - .72);
window.__timelines = window.__timelines || {};
window.__timelines["main"] = tl;
