// Truth against what each estimator believed. Drag to orbit, scroll to zoom, space to pause,
// click or drag the timeline to seek.
//
// start() returns a handle: { seek(t), toggle(), playing(), onTime(callback), render(w, h, t) }.
// `embedded` keeps the page scrollable: zooming then needs Ctrl or Cmd, and keys need focus.

const BG = '#0d1a24', INK = '#f3efe4', DIM = '#8fa3ad', GRID = '#1d3340', GRID_MAJOR = '#2b4a5a';
const COLORS = ['#f2643a', '#1fa893', '#e8c14a', '#b99cff', '#7fb8ff'];
const LABELS = { loose_ekf: 'Standard EKF', monitored_ekf: 'Monitored EKF', dead_reckoning: 'Dead reckoning' };
const PHASES = { clean: 'GPS is honest', drift: 'GPS is lying', release: 'GPS is honest again' };
const SANS = '"Avenir Next", "Segoe UI", system-ui, sans-serif';
const MONO = '"SF Mono", Menlo, Consolas, monospace';

export function start(THREE, run, out, { embedded = false, paused = false } = {}) {
const n = run.truth.p.length, dt = run.dt, T = n * dt;
const spoofed = run.threat !== 'open_sky';
const drift = run.phases.find(p => p.name === 'drift');

// NED metres to three.js: x east, y up, z south.
const V = p => new THREE.Vector3(p[1], -p[2], -p[0]);
const NED = new THREE.Quaternion().setFromRotationMatrix(new THREE.Matrix4().set(
  0, 1, 0, 0, 0, 0, -1, 0, -1, 0, 0, 0, 0, 0, 0, 1));
const Q = q => NED.clone().multiply(new THREE.Quaternion(q[1], q[2], q[3], q[0]));

const tracks = [{ label: 'Truth', color: INK, p: run.truth.p.map(V), q: run.truth.q.map(Q) },
  ...run.estimators.map((e, i) => ({ ...e, label: e.label ?? LABELS[e.name] ?? e.name.split(':').pop(),
    color: COLORS[i % COLORS.length], p: e.p.map(V), q: e.q.map(Q) }))];
const truth = tracks[0], ests = tracks.slice(1);

const at = (arr, t) => {  // sample k is at (k + 1) * dt
  const x = Math.min(n - 1, Math.max(0, t / dt - 1)), k = Math.min(n - 2, Math.floor(x));
  return arr[k].clone()[arr[k].isQuaternion ? 'slerp' : 'lerp'](arr[k + 1], x - k);
};
const num = (arr, t) => arr[Math.min(n - 1, Math.max(0, Math.round(t / dt) - 1))];

const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(38, 1, 20, 60000);
const gl = new THREE.WebGLRenderer({ antialias: true });
const ctx = out.getContext('2d');
scene.background = new THREE.Color(BG);
scene.fog = new THREE.Fog(BG, 9000, 26000);
scene.add(new THREE.HemisphereLight('#ffffff', '#3a5566', 2.4));
const sun = new THREE.DirectionalLight('#ffffff', 1.6);
sun.position.set(1, 2, 1);
scene.add(sun);

// Ground: 1 km squares, a stronger line every 5 km.
{
  const size = 60000;
  scene.add(Object.assign(new THREE.GridHelper(size, size / 1000, GRID, GRID), {}));
  const major = new THREE.GridHelper(size, size / 5000, GRID_MAJOR, GRID_MAJOR);
  major.position.y = 2;
  scene.add(major);
  const home = new THREE.Mesh(new THREE.RingGeometry(90, 120, 48), new THREE.MeshBasicMaterial({ color: DIM }));
  home.rotation.x = -Math.PI / 2;
  home.position.y = 4;
  scene.add(home);
}

// Trails with constant pixel width, revealed up to the current time.
const res = { value: new THREE.Vector2(1, 1) }, now = { value: 0 };
function trail(points, color, width, opacity, order) {
  const pos = [], other = [], side = [], time = [], idx = [];
  points.forEach((p, k) => {
    const a = points[Math.max(0, k - 1)], b = points[Math.min(n - 1, k + 1)];
    for (const s of [-1, 1]) {
      pos.push(p.x, p.y, p.z);
      other.push(b.x - a.x, b.y - a.y, b.z - a.z);
      side.push(s);
      time.push((k + 1) * dt);
    }
    // Leave a gap where an estimate snaps back, so the jump does not look like flight.
    if (k && points[k].distanceTo(points[k - 1]) < 60) {
      const i = 2 * k;
      idx.push(i - 2, i - 1, i, i, i - 1, i + 1);
    }
  });
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  g.setAttribute('along', new THREE.Float32BufferAttribute(other, 3));
  g.setAttribute('side', new THREE.Float32BufferAttribute(side, 1));
  g.setAttribute('time', new THREE.Float32BufferAttribute(time, 1));
  g.setIndex(idx);
  const m = new THREE.ShaderMaterial({
    transparent: true, depthWrite: false, depthTest: false, side: THREE.DoubleSide,
    uniforms: { res, now, color: { value: new THREE.Color(color) }, width: { value: width }, opacity: { value: opacity } },
    vertexShader: `attribute vec3 along; attribute float side, time; uniform vec2 res; uniform float width;
      varying float vt;
      void main() {
        vec4 a = projectionMatrix * modelViewMatrix * vec4(position, 1.);
        vec4 b = projectionMatrix * modelViewMatrix * vec4(position + along * .01, 1.);
        vec2 d = (b.xy / b.w - a.xy / a.w) * res;
        d = length(d) > 1e-6 ? normalize(d) : vec2(1., 0.);
        a.xy += vec2(-d.y, d.x) * side * width / res * a.w;
        vt = time; gl_Position = a;
      }`,
    fragmentShader: `uniform vec3 color; uniform float now, opacity; varying float vt;
      void main() {
        if (vt > now) discard;
        gl_FragColor = vec4(color, opacity * mix(1., .35, smoothstep(30., 260., now - vt)));
        #include <colorspace_fragment>
      }` });
  const mesh = new THREE.Mesh(g, m);
  mesh.frustumCulled = false;
  mesh.renderOrder = order;
  scene.add(mesh);
}
trail(truth.p.map(p => new THREE.Vector3(p.x, 5, p.z)), '#000000', 3, 0.45, 1);
ests.forEach((e, i) => trail(e.p, e.color, 4.5, 1, 2 + i));
trail(truth.p, INK, 2.2, 1, 20);
if (run.route) routeLine(run.route.map(V));

// Where the same mission goes when nobody interferes.
function routeLine(points) {
  const g = new THREE.BufferGeometry().setFromPoints(points);
  const line = new THREE.Line(g, new THREE.LineDashedMaterial({ color: DIM, dashSize: 40, gapSize: 40, transparent: true, opacity: 0.7, fog: false }));
  line.computeLineDistances();
  line.frustumCulled = false;
  scene.add(line);
}

// Aircraft: nose along +x, right wing along +y, belly along +z, matching body axes.
function aircraft(color, solid) {
  const tri = (...v) => v.flat();
  const body = [[1.1, 0, 0], [-0.9, 0, -0.08], [0.1, 0.12, 0.05], [0.1, -0.12, 0.05]];
  const v = [
    ...tri(body[0], body[2], body[1]), ...tri(body[0], body[1], body[3]), ...tri(body[0], body[3], body[2]), ...tri(body[1], body[2], body[3]),
    ...tri([0.35, 0, 0], [-0.15, 1.35, -0.06], [-0.2, 0, 0]), ...tri([0.35, 0, 0], [-0.2, 0, 0], [-0.15, -1.35, -0.06]),
    ...tri([-0.6, 0, -0.05], [-0.95, 0.45, -0.08], [-0.9, 0, -0.05]), ...tri([-0.6, 0, -0.05], [-0.9, 0, -0.05], [-0.95, -0.45, -0.08]),
    ...tri([-0.55, 0, -0.05], [-0.95, 0, -0.05], [-1.0, 0, -0.5])];
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(v, 3));
  g.computeVertexNormals();
  const m = new THREE.Mesh(g, new THREE.MeshStandardMaterial({ color, fog: false, flatShading: true, side: THREE.DoubleSide,
    roughness: 0.7, depthTest: false, emissive: color, emissiveIntensity: solid ? 0.35 : 0.5 }));
  m.renderOrder = solid ? 40 : 30;
  scene.add(m);
  return m;
}
tracks.forEach((tr, i) => {
  tr.mesh = aircraft(tr.color, i === 0);
  const drop = new THREE.Line(new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(), new THREE.Vector3()]),
    new THREE.LineBasicMaterial({ color: tr.color, fog: false, transparent: true, opacity: 0.35 }));
  drop.frustumCulled = false;
  scene.add(tr.drop = drop);
});

// What the estimator claims: truth should be inside this ellipse 95% of the time.
for (const e of ests) {
  const mat = o => new THREE.MeshBasicMaterial({ color: e.color, fog: false, transparent: true, opacity: o, depthTest: false, depthWrite: false, side: THREE.DoubleSide });
  e.disc = new THREE.Group();
  e.disc.add(new THREE.Mesh(new THREE.CircleGeometry(1, 72), mat(0.13)), new THREE.Mesh(new THREE.RingGeometry(0.985, 1, 96), mat(0.8)));
  e.disc.children.forEach(c => { c.renderOrder = 1; });
  scene.add(e.disc);
}
function ellipse([nn, ne, ee]) {  // 95% semi-axes and heading of the major axis
  const m = (nn + ee) / 2, d = Math.hypot((nn - ee) / 2, ne);
  return { a: Math.sqrt(5.991 * (m + d)), b: Math.sqrt(5.991 * Math.max(m - d, 0)), h: 0.5 * Math.atan2(2 * ne, nn - ee) };
}

// Camera path: keep every aircraft and the last minute of flight in frame, smoothed ahead of time.
const path = truth.p.map((_, k) => {
  const box = new THREE.Box3();
  for (const tr of tracks) box.expandByPoint(tr.p[k]);
  const c = box.getCenter(new THREE.Vector3()), gap = box.getSize(new THREE.Vector3()).length();
  const tail = truth.p[Math.max(0, k - 300)];
  c.lerp(tail, 0.2);
  return [c.x, c.y, c.z, Math.max(700, gap * 1.0, c.distanceTo(tail) * 0.6)];
});
{ // Moving average, three times. Past either end the path carries on in a straight line, so the
  // camera does not lag as the flight finishes.
  const w = 50, get = (src, k) => {
    const e = k < 0 ? 0 : n - 1, inner = k < 0 ? 1 : n - 2;
    return k >= 0 && k < n ? src[k] : src[e].map((x, i) => i === 3 ? x : x + (x - src[inner][i]) * Math.abs(k - e));
  };
  for (let pass = 0; pass < 3; pass++) {
    const src = path.map(r => r.slice()), sum = [0, 0, 0, 0];
    for (let k = -w; k <= w; k++) get(src, k).forEach((x, i) => { sum[i] += x; });
    for (let k = 0; k < n; k++) {
      path[k] = sum.map(x => x / (2 * w + 1));
      const add = get(src, k + w + 1), drop = get(src, k - w);
      for (let i = 0; i < 4; i++) sum[i] += add[i] - drop[i];
    }
  }
}
const view = { yaw: 0, pitch: 0, zoom: 1 };
function aim(t) {
  const x = Math.min(n - 1.001, Math.max(0, t / dt - 1)), k = Math.floor(x), f = x - k;
  const [cx, cy, cz, r] = path[k].map((a, i) => a + (path[k + 1][i] - a) * f);
  const yaw = 0.5 + 0.0018 * t + view.yaw, pitch = Math.min(1.5, Math.max(0.08, 0.8 + view.pitch));
  const d = r * 2.75 * Math.max(1, 1.5 / camera.aspect) * view.zoom;
  camera.position.set(cx + d * Math.cos(pitch) * Math.sin(yaw), cy + d * Math.sin(pitch), cz + d * Math.cos(pitch) * Math.cos(yaw));
  camera.lookAt(cx, cy, cz);
  camera.updateMatrixWorld();
}

let W = 0, H = 0, dpr = 1;
function resize(w, h, ratio) {
  W = w; H = h; dpr = ratio;
  out.width = w * ratio; out.height = h * ratio;
  gl.setPixelRatio(ratio);
  gl.setSize(w, h, false);
  camera.aspect = w / h;
  camera.updateProjectionMatrix();
  res.value.set(w, h);
}

const stamp = t => `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, '0')}`;
const metres = x => x >= 1000 ? `${(x / 1000).toFixed(2)} km` : x < 10 ? `${x.toFixed(1)} m` : `${Math.round(x)} m`;
const screen = p => { const s = p.clone().project(camera); return [(s.x + 1) / 2 * W, (1 - s.y) / 2 * H]; };
const bar = () => ({ x: 24, w: W - 48, y: H - 26 });

function draw(t) {
  now.value = t;
  aim(t);
  for (const tr of tracks) {
    const p = at(tr.p, t);
    tr.here = p;
    tr.mesh.position.copy(p);
    tr.mesh.quaternion.copy(at(tr.q, t));
    tr.mesh.scale.setScalar(camera.position.distanceTo(p) * 0.021);
    const a = tr.drop.geometry.attributes.position;
    a.setXYZ(0, p.x, p.y, p.z);
    a.setXYZ(1, p.x, 0, p.z);
    a.needsUpdate = true;
  }
  for (const e of ests) {
    const { a, b, h } = ellipse(num(e.cov, t));
    e.claim = a;
    e.disc.position.copy(e.here);
    // Circle x to north (-z), y to east (x), then stretch and turn by heading.
    e.disc.matrixAutoUpdate = false;
    e.disc.matrix.makeBasis(new THREE.Vector3(Math.sin(h) * a, 0, -Math.cos(h) * a),
      new THREE.Vector3(Math.cos(h) * b, 0, Math.sin(h) * b), new THREE.Vector3(0, 1, 0)).setPosition(e.here);
  }
  gl.render(scene, camera);

  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.drawImage(gl.domElement, 0, 0, W, H);
  hud(t);
}

function text(s, x, y, font, color, align = 'left') {
  ctx.font = font;
  ctx.textAlign = align;
  ctx.lineJoin = 'round';
  ctx.strokeStyle = BG;
  ctx.lineWidth = 4;
  ctx.strokeText(s, x, y);
  ctx.fillStyle = color;
  ctx.fillText(s, x, y);
}

function hud(t) {
  const phase = run.phases.find(p => t <= p.end) ?? run.phases.at(-1);
  const lying = spoofed && phase.name === 'drift';
  text(spoofed ? PHASES[phase.name] ?? phase.name : 'GPS is honest', 24, 44, `600 26px ${SANS}`, lying ? COLORS[0] : INK);

  if (run.unsafe != null && t >= run.unsafe && t < (run.safeAgain ?? T)) {
    text(`Unsafe since ${stamp(run.unsafe)}`, 24, 68, `500 15px ${SANS}`, INK);
  }

  // The gap between belief and truth, labelled where it happens.
  for (const e of ests) {
    const miss = num(e.miss, t);
    if (miss < 40) continue;
    const [x0, y0] = screen(truth.here), [x1, y1] = screen(e.here);
    ctx.setLineDash([3, 5]);
    ctx.strokeStyle = e.color;
    ctx.lineWidth = 1.5;
    ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x1, y1); ctx.stroke();
    ctx.setLineDash([]);
  }

  // One line per estimator: what it claims, and how wrong it is.
  const narrow = W < 560, right = W - 24, y0 = narrow ? 76 : 32;
  const c1 = right - 96, c0 = c1 - 84;
  text('claims', c1, y0, `12px ${SANS}`, DIM, 'right');
  text('is off by', right, y0, `12px ${SANS}`, DIM, 'right');
  ests.forEach((e, i) => {
    const y = y0 + 22 + i * 22, miss = num(e.miss, t), wrong = miss > e.claim * 1.6 && miss > 10;
    text(e.label, c0, y, `600 14px ${SANS}`, INK, 'right');
    const w = ctx.measureText(e.label).width;
    ctx.fillStyle = e.color;
    ctx.fillRect(c0 - w - 26, y - 6, 16, 4);
    text('±' + metres(e.claim), c1, y, `14px ${MONO}`, INK, 'right');
    text(metres(miss), right, y, `${wrong ? 700 : 400} 14px ${MONO}`, wrong ? e.color : INK, 'right');
  });
  // Put the label on the side away from the estimates.
  const [tx, ty] = screen(truth.here), away = ests.reduce((s, e) => s + screen(e.here)[0] - tx, 0) > 0 ? -1 : 1;
  text('Truth', tx + 22 * away, ty - 14, `600 13px ${SANS}`, INK, away > 0 ? 'left' : 'right');

  const b = bar();
  ctx.fillStyle = GRID_MAJOR;
  ctx.fillRect(b.x, b.y, b.w, 4);
  if (spoofed && drift) {
    ctx.fillStyle = '#8a3f2a';
    ctx.fillRect(b.x + b.w * drift.start / T, b.y, b.w * (drift.end - drift.start) / T, 4);
  }
  ctx.fillStyle = INK;
  ctx.fillRect(b.x + b.w * t / T - 1.5, b.y - 5, 3, 14);
  text(stamp(t), 24, H - 40, `13px ${MONO}`, DIM);
  text(run.caption ?? `${run.threat}  seed ${run.seed}`, right, H - 40, `13px ${MONO}`, DIM, 'right');
}

let t = dt, playing = !paused && !matchMedia('(prefers-reduced-motion: reduce)').matches, last = 0, grab = null;
const listeners = [];
if (drift) t = playing ? (embedded ? Math.max(dt, drift.start - 15) : dt) : drift.end;
const seek = x => { t = Math.min(T, Math.max(dt, x)); };
const toggle = () => { playing = !playing; if (playing && t >= T) t = dt; };

function play() {
  const fit = () => {
    const r = out.getBoundingClientRect();
    if (r.width && r.height) resize(r.width, r.height, Math.min(2, devicePixelRatio));
  };
  new ResizeObserver(fit).observe(out);
  const local = e => { const r = out.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  const scrub = x => { const b = bar(); seek((x - b.x) / b.w * T); };
  out.addEventListener('pointerdown', e => {
    const [x, y] = local(e);
    out.setPointerCapture(e.pointerId);
    grab = { x, y, bar: y > H - 44 };
    if (grab.bar) scrub(x);
  });
  out.addEventListener('pointermove', e => {
    if (!grab) return;
    const [x, y] = local(e);
    if (grab.bar) return scrub(x);
    view.yaw -= (x - grab.x) * 0.005;
    view.pitch += (y - grab.y) * 0.005;
    grab.x = x; grab.y = y;
  });
  for (const end of ['pointerup', 'pointercancel']) out.addEventListener(end, () => { grab = null; });
  out.addEventListener('wheel', e => {
    if (embedded && !e.ctrlKey && !e.metaKey) return;
    e.preventDefault();
    view.zoom = Math.min(5, Math.max(0.15, view.zoom * Math.exp(e.deltaY * 0.001)));
  }, { passive: false });
  (embedded ? out : window).addEventListener('keydown', e => {
    if (e.key === ' ') { toggle(); e.preventDefault(); }
    if (e.key === 'ArrowRight') seek(t + 5);
    if (e.key === 'ArrowLeft') seek(t - 5);
  });
  out.setAttribute('aria-label', `Flight replay, ${run.caption ?? run.threat}. At the end of the spoofing: ` +
    ests.map(e => `${e.label} is off by ${metres(num(e.miss, drift.end))}`).join(', '));
  fit();
  requestAnimationFrame(function tick(ms) {
    if (playing && !grab?.bar) t = Math.min(T, t + Math.min(0.1, (ms - last) / 1000) * 25);
    if (t >= T) playing = false;
    last = ms;
    if (W) draw(t);
    listeners.forEach(f => f(t, playing));
    requestAnimationFrame(tick);
  });
}

return {
  play, seek, toggle, playing: () => playing, onTime: f => listeners.push(f), duration: T, drift,
  render: (w, h, at) => { if (W !== w || H !== h) resize(w, h, 1); draw(at); },
};
}
