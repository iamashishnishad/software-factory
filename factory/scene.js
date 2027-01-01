"use strict";
// The agents at work in 3D. Every folder is a real ticket, and someone looks busy only when
// Claude really works on that step. The names and faces are ours: each of them is Claude.
// Plain WebGL2 with no library, because the page may load nothing from outside.
// It is decoration for the ticket list: without WebGL2 the page works the same.
function makeScene(onPick) {
  const el = document.createElement("div"), canvas = document.createElement("canvas"), tip = document.createElement("div");
  el.className = "scene"; tip.className = "tip"; tip.hidden = true;
  el.setAttribute("aria-hidden", "true"); // the same facts are in the list and the steps
  el.append(canvas, tip);
  const gl = canvas.getContext("webgl2", {antialias: true, alpha: true});
  if (!gl) return null;

  // ---- matrices, column by column
  const mul = (a, b) => { const o = new Float32Array(16); for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++) for (let k = 0; k < 4; k++) o[c * 4 + r] += a[k * 4 + r] * b[c * 4 + k]; return o; };
  const move = (x, y, z) => new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, y, z, 1]);
  const turn = (axis, a) => { const c = Math.cos(a), s = Math.sin(a); return new Float32Array(axis === "x" ? [1, 0, 0, 0, 0, c, s, 0, 0, -s, c, 0, 0, 0, 0, 1] : axis === "y" ? [c, 0, -s, 0, 0, 1, 0, 0, s, 0, c, 0, 0, 0, 0, 1] : [c, s, 0, 0, -s, c, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]); };
  const chain = (...ms) => ms.reduce(mul);
  const sub = (a, b) => a.map((v, i) => v - b[i]), dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const unit = a => { const l = Math.hypot(...a); return a.map(v => v / l); };
  const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
  function look(eye, at) { const z = unit(sub(eye, at)), x = unit(cross([0, 1, 0], z)), y = cross(z, x); return new Float32Array([x[0], y[0], z[0], 0, x[1], y[1], z[1], 0, x[2], y[2], z[2], 0, -dot(x, eye), -dot(y, eye), -dot(z, eye), 1]); }
  const lens = (fov, aspect, n, f) => { const t = 1 / Math.tan(fov / 2); return new Float32Array([t / aspect, 0, 0, 0, 0, t, 0, 0, 0, 0, (f + n) / (n - f), -1, 0, 0, 2 * f * n / (n - f), 0]); };
  const box2d = (w, h, n, f) => new Float32Array([1 / w, 0, 0, 0, 0, 1 / h, 0, 0, 0, 0, -2 / (f - n), 0, 0, 0, -(f + n) / (f - n), 1]);

  // ---- shaders
  function program(vs, fs) {
    const p = gl.createProgram();
    for (const [type, src] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) { const s = gl.createShader(type); gl.shaderSource(s, "#version 300 es\nprecision highp float;\n" + src); gl.compileShader(s); gl.attachShader(p, s); }
    gl.bindAttribLocation(p, 0, "pos"); gl.bindAttribLocation(p, 1, "nor"); gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) return null;
    const at = {}; for (let i = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS) - 1; i >= 0; i--) { const n = gl.getActiveUniform(p, i).name; at[n] = gl.getUniformLocation(p, n); }
    return {p, at};
  }
  const paint = program(`in vec3 pos, nor; uniform mat4 model, view, sun; out vec3 n, w; out vec4 s;
    void main() { vec4 q = model * vec4(pos, 1.); w = q.xyz; n = mat3(model) * nor; s = sun * q; gl_Position = view * q; }`,
  `in vec3 n, w; in vec4 s; uniform vec3 color, eye, toSun; uniform float glow, dark, ground; uniform highp sampler2DShadow depth; out vec4 o;
    void main() {
      vec3 q = s.xyz / s.w * .5 + .5, N = normalize(n), V = normalize(eye - w); float lit = 0.;
      for (int x = -2; x <= 2; x++) for (int y = -2; y <= 2; y++) lit += texture(depth, vec3(q.xy + vec2(x, y) * .0009, q.z - .0018));
      lit = any(greaterThan(abs(q.xy - .5), vec2(.49))) ? 1. : lit / 25.;
      if (ground > .5) { float fade = 1. - smoothstep(9., 19., length(w.xz * vec2(.8, 1.7))); o = vec4(0., 0., 0., (1. - lit) * mix(.2, .6, dark) * fade); return; }
      vec3 c = pow(color, vec3(2.2));
      float face = max(dot(N, toSun), 0.) * lit, sky = .5 + .5 * N.y;
      vec3 light = mix(vec3(.3, .32, .37), vec3(.62, .65, .7), sky) * mix(1., .62, dark) + vec3(1., .96, .9) * face * mix(.85, 1.05, dark);
      float shine = pow(max(dot(N, normalize(toSun + V)), 0.), 48.) * lit * .22, rim = pow(1. - max(dot(N, V), 0.), 3.) * mix(.05, .16, dark);
      vec3 v = c * (light + glow); v /= max(1., max(v.r, max(v.g, v.b))); // too bright: keep the colour, not turn it pale
      o = vec4(pow(v + shine + rim * vec3(.7, .8, 1.), vec3(1. / 2.2)), 1.);
    }`);
  const shade = program(`in vec3 pos; uniform mat4 model, sun; void main() { gl_Position = sun * model * vec4(pos, 1.); }`, `void main() {}`);
  if (!paint || !shade) return null;
  const SIZE = 2048, map = gl.createTexture(), fb = gl.createFramebuffer();
  gl.bindTexture(gl.TEXTURE_2D, map); gl.texStorage2D(gl.TEXTURE_2D, 1, gl.DEPTH_COMPONENT24, SIZE, SIZE);
  for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE], [gl.TEXTURE_COMPARE_MODE, gl.COMPARE_REF_TO_TEXTURE], [gl.TEXTURE_COMPARE_FUNC, gl.LEQUAL]]) gl.texParameteri(gl.TEXTURE_2D, k, v);
  gl.bindFramebuffer(gl.FRAMEBUFFER, fb); gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.TEXTURE_2D, map, 0); gl.drawBuffers([gl.NONE]);

  // ---- shapes, made once for each size
  const shapes = new Map();
  function upload(key, pos, nor, idx) {
    const vao = gl.createVertexArray(); gl.bindVertexArray(vao);
    [pos, nor].forEach((data, i) => { gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer()); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(data), gl.STATIC_DRAW); gl.enableVertexAttribArray(i); gl.vertexAttribPointer(i, 3, gl.FLOAT, false, 0, 0); });
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, gl.createBuffer()); gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, new Uint16Array(idx), gl.STATIC_DRAW);
    const shape = {vao, count: idx.length}; shapes.set(key, shape); return shape;
  }
  function block(w, h, d, r) { // a box with round edges
    const key = [w, h, d, r].join(); if (shapes.has(key)) return shapes.get(key);
    const half = [w / 2, h / 2, d / 2], pos = [], nor = [], idx = [], S = 4;
    const line = a => [...Array(S + 1).keys()].map(k => -half[a] + r * k / S).concat([...Array(S + 1).keys()].map(k => half[a] - r + r * k / S));
    for (let a = 0; a < 3; a++) for (const side of [-1, 1]) {
      const u = (a + 1) % 3, v = (a + 2) % 3, us = line(u), vs = line(v), from = pos.length / 3;
      for (const y of vs) for (const x of us) {
        const q = []; q[a] = side * half[a]; q[u] = x; q[v] = y;
        const core = q.map((t, i) => Math.max(r - half[i], Math.min(half[i] - r, t))), n = unit(sub(q, core));
        pos.push(...core.map((t, i) => t + n[i] * r)); nor.push(...n);
      }
      const W = us.length;
      for (let y = 0; y < W - 1; y++) for (let x = 0; x < W - 1; x++) { const i = from + y * W + x, t = [i, i + 1, i + W, i + 1, i + W + 1, i + W]; idx.push(...(side > 0 ? t : t.reverse())); }
    }
    return upload(key, pos, nor, idx);
  }
  function drum(r, h) { // a cylinder standing up
    const key = "c" + [r, h].join(); if (shapes.has(key)) return shapes.get(key);
    const pos = [], nor = [], idx = [], N = 32;
    for (let i = 0; i <= N; i++) { const c = Math.cos(i / N * 2 * Math.PI), s = Math.sin(i / N * 2 * Math.PI); pos.push(c * r, -h / 2, s * r, c * r, h / 2, s * r); nor.push(c, 0, s, c, 0, s); if (i < N) { const k = i * 2; idx.push(k, k + 1, k + 2, k + 1, k + 3, k + 2); } }
    for (const y of [-1, 1]) { const mid = pos.length / 3; pos.push(0, y * h / 2, 0); nor.push(0, y, 0); for (let i = 0; i <= N; i++) { pos.push(Math.cos(i / N * 2 * Math.PI) * r, y * h / 2, Math.sin(i / N * 2 * Math.PI) * r); nor.push(0, y, 0); if (i < N) idx.push(...(y > 0 ? [mid, mid + i + 2, mid + i + 1] : [mid, mid + i + 1, mid + i + 2])); } }
    return upload(key, pos, nor, idx);
  }
  function ball(a, b, c) { // a round shape: heads, hair, joints, leaves
    const key = "b" + [a, b, c].join(); if (shapes.has(key)) return shapes.get(key);
    const pos = [], nor = [], idx = [], U = 24, V = 16;
    for (let v = 0; v <= V; v++) for (let u = 0; u <= U; u++) { const t = v / V * Math.PI, f = u / U * 2 * Math.PI, n = [Math.sin(t) * Math.cos(f), Math.cos(t), Math.sin(t) * Math.sin(f)]; pos.push(n[0] * a, n[1] * b, n[2] * c); nor.push(...unit([n[0] / a, n[1] / b, n[2] / c])); }
    for (let v = 0; v < V; v++) for (let u = 0; u < U; u++) { const i = v * (U + 1) + u; idx.push(i, i + 1, i + U + 1, i + 1, i + U + 2, i + U + 1); }
    return upload(key, pos, nor, idx);
  }

  // ---- the studio
  const LIGHT = {floor: "#eceef1", rug: "#dfe3ea", desk: "#ffffff", metal: "#b9bec8", chair: "#3b3f48", dark: "#24272d", screen: "#171a20", code: "#8fa3c7", pot: "#ffffff"};
  const DARK = {floor: "#24272e", rug: "#2e323b", desk: "#c9cdd6", metal: "#5d636f", chair: "#4b515d", dark: "#15171b", screen: "#0c0e12", code: "#5d77ab", pot: "#8d93a0"};
  const TONE = {run: "#2f6bff", you: "#ffc91a", ok: "#1fa463", bad: "#e0412f", halt: "#8b9099", idle: "#a9aeb8"};
  // One look for each agent, in the order the page lists them: where they sit, and what they wear.
  const LOOKS = [
    {at: [-6.5, -1.2, .35], way: [[-5.25, -1.5], [-4.1, .55]], skin: "#b07a50", hair: "#1d1715", shirt: "#e8833a", legs: "#2f3a4f", band: "#e6b422", bun: true},
    {at: [-1.1, -2.35, .3], skin: "#d9a27c", hair: "#33241b", shirt: "#b3362c", legs: "#3a3d45", beard: true, crest: "#d8402f"},
    {at: [1.45, -2.35, -.22], skin: "#f0c9a8", hair: "#16151a", shirt: "#f4f1ec", legs: "#7b2f3d", long: true, band: "#d8402f"},
    {at: [.15, .8, .22], skin: "#efc3a4", hair: "#d8a650", shirt: "#3d6f8e", legs: "#40352c", beard: true, big: true, bun: true},
    {at: [2.8, .8, -.3], skin: "#f3cdb4", hair: "#b8431f", shirt: "#2f7d5b", legs: "#2c3140", long: true},
    {at: [5.5, -1.2, -.35], way: [[4.2, -1.5], [4.2, 2.45], [-2, 2.45], [-2.9, .55]], skin: "#e9bd97", hair: "#1a1719", shirt: "#7656c9", legs: "#2b2d38", bun: true, band: "#37b58a"}];
  const YOU = [-3.5, 1.75], ZONES = [[-6.3, 1.35], YOU, [.8, -.5], YOU, [5.5, 1.35], [7.9, -.5]], SEE = .22;
  const rgb = hex => [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255), colors = {}, still = matchMedia("(prefers-reduced-motion:reduce)");
  let list = [], tickets = new Map(), focus = null, time = 0, last = 0, frame = 0, until = 0, seen = true, view = null, camX = null, camW = null;
  let crew = [];
  const people = LOOKS.map((look, i) => ({look, i, x: look.at[0], z: look.at[1], yaw: look.at[2], sit: 1, stop: 0, phase: 0, lean: 0, nod: 0, glance: 0, left: [-.15, .9, .5], right: [.15, .9, .5], path: [look.at, ...(look.way || [])]}));
  const mouse = {x: 0, y: 0, sx: 0, sy: 0};
  const add = (shape, at, color, glow) => list.push({shape, at, color: colors[color] ||= rgb(color), glow: glow || 0});
  const spot = (m, p) => [0, 1, 2].map(r => m[r] * p[0] + m[4 + r] * p[1] + m[8 + r] * p[2] + m[12 + r]);
  const aimed = (m, p) => [0, 1, 2].map(r => m[r] * p[0] + m[4 + r] * p[1] + m[8 + r] * p[2]);
  const plus = (a, b, k) => a.map((v, i) => v + b[i] * k), mix = (a, b, k) => a + (b - a) * k;

  function bar(p, q, r, color) { // a round limb between two points
    const d = sub(q, p), long = Math.hypot(...d) || .001, y = d.map(v => v / long), x = unit(cross(Math.abs(y[1]) > .9 ? [0, 0, 1] : [0, 1, 0], y)), z = cross(x, y), m = plus(p, d, .5);
    add(drum(r, 1), new Float32Array([...x, 0, ...d, 0, ...z, 0, ...m, 1]), color);
    add(ball(r, r, r), move(...p), color); add(ball(r, r, r), move(...q), color);
  }
  function limb(from, to, size, pole) { // where the elbow or knee goes
    let d = sub(to, from), far = Math.hypot(...d) || .001; const way = d.map(v => v / far);
    if (far > size * 1.99) { far = size * 1.99; to = plus(from, way, far); }
    const out = unit(plus(pole, way, -dot(pole, way)));
    return [plus(plus(from, way, far / 2), out, Math.sqrt(Math.max(0, size * size - far * far / 4))), to];
  }

  // What someone does with their hands right now. Everyone has an own rhythm, so they never move together.
  function manner(p, job, walking) {
    const t = time + p.i * 5.3, beat = t % 17, tone = job.tone, top = p.sit > .5 ? 1.46 : 1.8, chest = p.sit > .5 ? 1.12 : 1.44;
    const swing = Math.sin(p.phase) * .26;
    if (walking && !job.bring) return {left: [-.3, .86, -swing], right: [.3, .86, swing], nod: 0, glance: 0, lean: .06};
    if (job.bring) {
      const hello = !walking && p.stop === p.path.length - 1 && t % 7 < 2.2;
      return {left: [hello ? -.05 : -.17, chest - .1, .36], right: hello ? [.44 + Math.sin(t * 11) * .07, top + .16, .12] : [.17, chest - .1, .36], nod: -.04, glance: Math.sin(t * .6) * .1, lean: .02, paper: true};
    }
    if (tone === "you") return {left: [-.2, .9, .42], right: [.34 + Math.sin(t * 5) * .03, top + .36, .06], nod: -.12, glance: -p.look.at[2], lean: 0}; // a hand up: may I?
    if (tone === "run" && job.reading) { // leaning in, scrolling, head moving along the lines
      const point = beat > 8 && beat < 12;
      return {left: point ? [-.2, .9, .42] : [-.06, top - .2, .28], right: point ? [.1 + Math.sin(t * 1.6) * .1, 1.08 + Math.sin(t * 1.1) * .03, .66] : [.16, .89 + Math.max(0, Math.sin(t * 5)) * .02, .5 + Math.sin(t * 2.5) * .035], nod: .2 + Math.sin(t * .7) * .07, glance: Math.sin(t * 1.9) * .17, lean: .17};
    }
    if (tone === "run") {
      if (beat > 9 && beat < 11.2) return {left: [-.22, .9, .42], right: [.07, top - .2, .26], nod: .1, glance: .16, lean: .03}; // thinking
      if (beat > 13.5 && beat < 15.2) return {left: [-.15, .9, .48], right: [.05, top - .09, .3], nod: -.14, glance: 0, lean: -.05, mug: true};
      const tap = k => Math.max(0, Math.sin(t * 15 + k)) * .035, pointing = beat > 5 && beat < 6.6;
      return {left: [-.14 + Math.sin(t * 3.1) * .03, .9 + tap(0), .5], right: pointing ? [.42 + Math.sin(t * 4) * .03, .89, .5] : [.14 + Math.sin(t * 2.7) * .03, .9 + tap(2.4), .5], nod: .17 + Math.sin(t * 1.3) * .03, glance: beat > 7 && beat < 8.6 ? (p.look.at[2] > 0 ? .75 : -.75) : Math.sin(t * .9) * .1, lean: .08};
    }
    if (beat > 11 && beat < 13.4) return {left: [-.2, top + .42, -.04], right: [.2, top + .42, -.04], nod: -.22, glance: 0, lean: -.16}; // a good stretch
    if (beat > 4 && beat < 6) return {left: [-.17, .74, .3], right: [.05, top - .09, .3], nod: -.12, glance: 0, lean: -.1, mug: true};
    return {left: [-.14, .98, .36], right: [.14, .98, .36], nod: .26, glance: Math.sin(t * .4) * .14, lean: -.09, paper: true}; // free: reading
  }
  function act(p, dt) { // move one person a little closer to what they should be doing
    const job = crew[p.i] || {}, goal = job.bring ? p.path.length - 1 : 0, ease = k => 1 - Math.exp(-dt * k);
    let left = dt * 2.1 * (p.sit < .35 || p.stop ? 1 : 0), walking = false, want;
    if (still.matches) left = 99;
    while (true) {
      const [x, z] = p.path[p.stop], dx = x - p.x, dz = z - p.z, far = Math.hypot(dx, dz);
      if (far > .01) { const step = Math.min(left, far); walking = true; want = Math.atan2(dx, dz); p.x += dx / far * step; p.z += dz / far * step; p.phase += step * 4.6; left -= step; if (step < far - .001) break; }
      if (p.stop === goal) break;
      if (!left) { walking = p.stop > 0; break; }
      p.stop += Math.sign(goal - p.stop);
    }
    if (still.matches) walking = false;
    if (!walking) want = goal ? -SEE : p.look.at[2];
    p.sit += ((goal || p.stop || walking ? 0 : 1) - p.sit) * ease(7);
    p.yaw += Math.atan2(Math.sin(want - p.yaw), Math.cos(want - p.yaw)) * ease(8);
    const m = manner(p, job, walking), k = ease(9);
    for (const hand of ["left", "right"]) p[hand] = p[hand].map((v, i) => mix(v, m[hand][i], k));
    p.nod = mix(p.nod, m.nod, ease(5)); p.glance = mix(p.glance, m.glance, ease(5)); p.lean = mix(p.lean, m.lean, ease(4));
    p.walking = walking; p.mug = m.mug; p.paper = m.paper; p.tone = job.tone;
  }
  function person(p, c) {
    const k = p.look, t = time + p.i * 2.1, stand = 1 - p.sit, size = k.big ? 1.12 : 1;
    const hip = mix(.6, .9, stand) + (p.walking ? Math.abs(Math.cos(p.phase)) * .035 : 0);
    const body = chain(move(p.x, .09, p.z), turn("y", p.yaw)), chest = chain(body, move(0, hip, 0), turn("x", p.lean));
    add(block(.44 * size, .62, .29 * size, .135), mul(chest, move(0, .31 + Math.sin(t * 1.7) * .006, 0)), k.shirt);
    add(block(.38 * size, .2, .28 * size, .09), mul(chest, move(0, .02, 0)), k.legs);
    for (const s of [-1, 1]) {
      const from = spot(body, [s * .115, hip, 0]), ph = p.phase + (s > 0 ? Math.PI : 0);
      const foot = spot(body, p.walking ? [s * .11, .08 + Math.max(0, Math.cos(ph)) * .13, Math.sin(ph) * .33] : [s * mix(.15, .12, stand), .08, mix(.4, .03, stand)]);
      const [knee, ankle] = limb(from, foot, .45, aimed(body, [s * .1, .25, 1]));
      bar(from, knee, .092, k.legs); bar(knee, ankle, .075, k.legs);
      add(block(.14, .1, .28, .045), chain(move(...ankle), turn("y", p.yaw), move(0, -.03, .06)), "#f4f5f7");
      const joint = spot(chest, [s * .235 * size, .52, 0]), [elbow, wrist] = limb(joint, spot(body, s < 0 ? p.left : p.right), .36, aimed(body, [s * .55, -1, -.35]));
      bar(joint, elbow, .083, k.shirt); bar(elbow, plus(elbow, sub(wrist, elbow), .45), .07, k.shirt); bar(elbow, wrist, .052, k.skin);
      add(ball(.072, .066, .082), chain(move(...wrist), turn("y", p.yaw)), k.skin);
      if (s > 0 && p.mug) { add(drum(.065, .15), move(wrist[0], wrist[1] + .03, wrist[2]), "#ffffff"); add(drum(.055, .02), move(wrist[0], wrist[1] + .1, wrist[2]), "#5b3a24"); }
    }
    if (p.paper) { const mid = p.left.map((v, i) => i ? v : 0); add(block(.36, .46, .025, .01), chain(body, move(mid[0], mid[1] + .1, mid[2] + .06), turn("x", stand > .5 ? -.12 : .7)), stand > .5 ? "#ffffff" : c.dark); if (stand > .5) for (const [y, w] of [[.13, .24], [.05, .2], [-.03, .24]]) add(block(w, .025, .01, .004), chain(body, move(0, mid[1] + .1 + y, mid[2] + .08 - y * .12), turn("x", -.12)), y > .1 ? TONE.you : c.metal); }
    // ---- the head
    bar(spot(chest, [0, .58, 0]), spot(chest, [0, .72, .01]), .075, k.skin);
    const head = chain(chest, move(0, .87, .02), turn("y", p.glance), turn("x", p.nod - p.lean)), on = (shape, x, y, z, color) => add(shape, mul(head, move(x, y, z)), color);
    on(ball(.225, .255, .228), 0, 0, 0, k.skin);
    for (const s of [-1, 1]) {
      on(ball(.035, .055, .04), s * .222, -.01, 0, k.skin);
      on(t % 3.7 > 3.58 ? block(.06, .01, .02, .004) : ball(.027, .037, .018), s * .082, .015, .212, "#1b1b20");
      on(block(.078, .017, .02, .008), s * .082, .088, .208, k.hair);
    }
    on(ball(.024, .032, .03), 0, -.045, .226, k.skin);
    if (k.beard) { on(ball(k.big ? .185 : .17, k.big ? .17 : .12, .13), 0, k.big ? -.17 : -.145, .1, k.hair); on(block(.13, .026, .03, .012), 0, -.088, .215, k.hair); }
    else on(block(.075, .014, .016, .006), 0, -.118, .194, "#a14f45");
    on(ball(.245, .235, .238), 0, .065, -.047, k.hair);
    if (k.long) { on(ball(.235, .32, .13), 0, -.16, -.14, k.hair); for (const s of [-1, 1]) on(ball(.05, .21, .09), s * .215, -.11, -.02, k.hair); }
    if (k.bun) on(ball(.095, .095, .095), 0, k.big ? .1 : .31, k.big ? -.3 : -.1, k.hair);
    if (k.band) on(drum(.247, .045), 0, .125, -.03, k.band);
    if (k.crest) for (let i = 0; i < 6; i++) on(block(.06, .17, .1, .028), 0, .3 - Math.abs(i - 2) * .025, .12 - i * .075, k.crest);
  }
  function desk(p, c) {
    const [x, z, yaw] = p.look.at, m = chain(move(x, .09, z), turn("y", yaw)), put = (shape, a, b, d, color, glow) => add(shape, mul(m, move(a, b, d)), color, glow), busy = p.tone === "run";
    put(block(1.75, .07, .8, .03), 0, .82, .72, c.desk);
    for (const s of [-1, 1]) { put(block(.07, .8, .07, .02), s * .78, .4, 1.02, c.metal); put(block(.07, .8, .07, .02), s * .78, .4, .42, c.metal); }
    put(block(.5, .09, .48, .04), 0, .49, -.02, c.chair); put(block(.46, .56, .08, .04), 0, .9, -.3, c.chair); put(drum(.04, .42), 0, .26, -.04, c.metal); put(drum(.26, .05), 0, .03, -.04, c.chair);
    put(block(.54, .025, .36, .01), 0, .87, .64, c.metal);
    const lid = chain(m, move(0, .875, .82), turn("x", .24));
    add(block(.54, .36, .022, .01), mul(lid, move(0, .18, 0)), c.metal); add(block(.5, .32, .01, .004), mul(lid, move(0, .18, -.012)), busy ? "#cfe0ff" : c.screen, busy ? .6 : 0);
    add(block(.1, .1, .012, .005), mul(lid, move(0, .18, .012)), TONE[p.tone] || c.dark, p.tone ? .5 : 0);
    if (!p.mug) put(drum(.065, .14), .52, .93, .56, "#ffffff");
    put(block(.26, .04, .34, .01), -.58, .875, .7, p.look.shirt); put(block(.25, .03, .33, .01), -.57, .91, .71, "#f7f7f5");
  }
  function plant(x, z, s, c) {
    add(drum(.2 * s, .36 * s), move(x, .09 + .18 * s, z), c.pot);
    for (let i = 0; i < 7; i++) { const a = i * 2.4, r = (i ? .17 : 0) * s; add(ball(.13 * s, .3 * s, .13 * s), chain(move(x + Math.cos(a) * r, .09 + (.62 + i % 3 * .12) * s, z + Math.sin(a) * r), turn("z", -Math.cos(a) * .45), turn("x", Math.sin(a) * .45)), i % 2 ? "#2f8f5b" : "#3fa86c"); }
  }
  function table(x, z, w, d, h, c, color) { add(block(w, .07, d, .03), move(x, h, z), color || c.desk); for (const a of [-1, 1]) for (const b of [-1, 1]) add(block(.06, h - .1, .06, .02), move(x + a * (w / 2 - .1), .09 + (h - .1) / 2, z + b * (d / 2 - .1)), c.metal); }
  function build(c) {
    list = [];
    add(block(18, .18, 7.4, .09), move(.75, 0, -.5), c.floor);
    add(block(3.1, .02, 3.3, .01), move(-6.4, .1, -.6), c.rug); add(block(5.5, .02, 6, .01), move(.8, .1, -.55), c.rug); add(block(3.1, .02, 3.3, .01), move(5.5, .1, -.6), c.rug);
    const waits = jobs.some(j => j.step === 1 || j.step === 3);
    add(drum(1.35, .02), move(-3.5, .1, .8), waits ? TONE.you : c.rug, waits ? .1 : 0); add(drum(1.24, .022), move(-3.5, .101, .8), c.floor); // your place
    table(YOU[0], YOU[1], 1.5, .6, .62, c); table(...ZONES[0], 1, .6, .5, c); table(...ZONES[2], .8, .6, .5, c); table(...ZONES[4], 1, .6, .5, c); table(...ZONES[5], 1.5, 1.3, .4, c);
    // a board with notes, and a wall screen that fills with lines only while code is written
    add(block(2.3, 1.35, .07, .03), move(-3.5, 1.5, -3.2), c.desk); for (const s of [-1, 1]) add(block(.07, 2, .07, .02), move(-3.5 + s * 1.05, 1.05, -3.27), c.metal);
    ["#ffd75e", "#9cc3ff", "#a8e0bd", "#ffb3a6", "#ffd75e", "#c9b8ff", "#9cc3ff"].forEach((n, i) => add(block(.34, .3, .02, .005), chain(move(-4.3 + i % 4 * .52, 1.82 - Math.floor(i / 4) * .46, -3.15), turn("z", Math.sin(i * 9) * .07)), n));
    const coding = people.slice(1, 5).some(p => p.tone === "run");
    add(block(3.3, 1.5, .1, .05), move(.8, 1.75, -3.75), c.screen); for (const s of [-1, 1]) add(block(.08, 1.2, .08, .03), move(.8 + s * 1.2, .6, -3.78), c.metal);
    for (let i = 0; i < 8; i++) { const w = .5 + Math.abs(Math.sin(i * 12.9)) * 1.5, in_ = [0, .2, .4, .4, .2, .2, .4, 0][i], grow = coding ? Math.max(.06, Math.min(1, (time * .9 % 11) - i)) : 1; if (!coding || time * .9 % 11 > i) add(block(.1, .06, .02, .005), chain(move(-.65 + in_ + w * grow / 2, 2.3 - i * .155, -3.69), new Float32Array([w * grow / .1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1])), coding ? ["#6ea8ff", "#ffcf4a", "#63d39a"][i % 3] : c.code, coding ? .4 : 0); }
    plant(-7.8, -3, 1.3, c); plant(3.9, -3.4, 1.15, c); plant(7.6, -3, 1.4, c); plant(-1.75, 2.5, .7, c);
    for (const p of people) { desk(p, c); person(p, c); }
    for (const t of tickets.values()) { // each folder is a ticket
      const pose = chain(move(t.x, t.y, t.z), turn("y", t.turn)), tone = TONE[t.job.tone] || TONE.idle;
      add(block(.58, .13, .42, .03), pose, tone, t.job.tone === "you" || t.job.tone === "run" ? .2 : 0); add(block(.5, .02, .34, .008), mul(pose, move(0, .068, 0)), "#ffffff");
    }
  }
  const moving = () => people.some(p => p.walking) || [...tickets.values()].some(t => Math.abs(t.to[0] - t.x) + Math.abs(t.to[1] - t.y) + Math.abs(t.to[2] - t.z) > .02);
  function place(jobs) { // where each ticket lies
    const used = {}, keep = new Set();
    for (const j of jobs) {
      const off = j.tone === "bad" || j.tone === "halt", done = j.step === 5, [x, z] = ZONES[j.step], key = off ? "off" + j.step : x + "," + z, n = used[key] = (used[key] ?? -1) + 1;
      if (n >= (done ? 16 : 4)) continue;
      const to = off ? [j.step === 2 ? 1.45 : x, .17 + n * .15, j.step === 2 ? 2.2 : z + .75] : done ? [x - .36 + n % 2 * .72, .51 + Math.floor(n / 4) * .15, z - .28 + Math.floor(n % 4 / 2) * .56] : j.step === 1 || j.step === 3 ? [x - .36 + n % 2 * .72, .73 + Math.floor(n / 2) * .15, z] : [x, .61 + n * .15, z];
      keep.add(j.id);
      const old = tickets.get(j.id);
      if (old) { old.to = to; old.job = j; } else tickets.set(j.id, {x: to[0], y: tickets.fresh ? to[1] + 2 : to[1], z: to[2], to, job: j, turn: (parseInt(j.id.slice(-2), 16) % 9 - 4) * .05 || 0});
    }
    for (const id of tickets.keys()) if (!keep.has(id)) tickets.delete(id);
    tickets.fresh = true; // from now on, a new ticket drops in from above
  }

  // ---- drawing
  const toSun = unit([-.5, 1, .6]);
  function screen(p) { const q = [0, 1, 3].map(r => view[r] * p[0] + view[4 + r] * p[1] + view[8 + r] * p[2] + view[12 + r]); return [(q[0] / q[2] * .5 + .5) * canvas.clientWidth, (.5 - q[1] / q[2] * .5) * canvas.clientHeight]; }
  let jobs = [];
  function draw(now) {
    frame = 0;
    const wide = canvas.clientWidth, high = canvas.clientHeight;
    if (!wide || !high || !seen) return;
    const lively = now < until || moving() || crew.some(a => a.tone === "run");
    if (!still.matches && !lively && now - last < 30) return ask(); // half speed while nobody works, to save battery
    const dt = still.matches ? 10 : Math.min(.05, (now - last) / 1000 || 0); last = now;
    if (!still.matches) time += dt;
    const ease = k => 1 - Math.exp(-dt * k), dark = document.documentElement.dataset.theme === "dark";
    for (const t of tickets.values()) { const e = ease(3); t.x += (t.to[0] - t.x) * e; t.y += (t.to[1] - t.y) * e; t.z += (t.to[2] - t.z) * e; }
    people.forEach(p => act(p, dt));
    mouse.sx += (mouse.x - mouse.sx) * ease(5); mouse.sy += (mouse.y - mouse.sy) * ease(5);
    const dpr = Math.min(devicePixelRatio || 1, 2), W = Math.round(wide * dpr), H = Math.round(high * dpr);
    if (canvas.width !== W || canvas.height !== H) { canvas.width = W; canvas.height = H; }
    // One ticket, or a narrow screen, looks at the place that matters most.
    const near = focus != null || wide < 620, main = focus ?? (jobs.find(j => j.tone === "you") || jobs.find(j => j.tone === "run") || jobs[0])?.step ?? 2;
    const wantX = !near ? .65 : main === 2 && crew[5]?.tone ? 4.6 : ZONES[main][0] + (main === 5 ? -1.2 : main === 0 && wide >= 620 ? 1.6 : 0), wantW = near ? (wide < 620 ? 2.5 : 4.4) : 9.1;
    camX = camX == null ? wantX : camX + (wantX - camX) * ease(3); camW = camW == null ? wantW : camW + (wantW - camW) * ease(3);
    const fov = .42, aspect = wide / high, far = Math.max(camW / (Math.tan(fov / 2) * aspect), (near ? 2.2 : 2.7) / Math.tan(fov / 2));
    const yaw = -SEE + mouse.sx * .16, pitch = .46 - mouse.sy * .08, aim = [camX, near ? 1.35 : .95, near ? -.3 : -.5];
    const eye = [aim[0] + Math.sin(yaw) * Math.cos(pitch) * far, aim[1] + Math.sin(pitch) * far, aim[2] + Math.cos(yaw) * Math.cos(pitch) * far];
    view = mul(lens(fov, aspect, 1, far + 40), look(eye, aim));
    const sun = mul(box2d(11.5, 7, 1, 60), look([toSun[0] * 30 + .7, toSun[1] * 30, toSun[2] * 30], [.7, 0, 0]));
    build(dark ? DARK : LIGHT);

    gl.enable(gl.DEPTH_TEST); gl.disable(gl.BLEND);
    gl.bindFramebuffer(gl.FRAMEBUFFER, fb); gl.viewport(0, 0, SIZE, SIZE); gl.clear(gl.DEPTH_BUFFER_BIT);
    gl.useProgram(shade.p); gl.uniformMatrix4fv(shade.at.sun, false, sun);
    for (const o of list) { gl.uniformMatrix4fv(shade.at.model, false, o.at); gl.bindVertexArray(o.shape.vao); gl.drawElements(gl.TRIANGLES, o.shape.count, gl.UNSIGNED_SHORT, 0); }
    gl.bindFramebuffer(gl.FRAMEBUFFER, null); gl.viewport(0, 0, W, H); gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    const u = paint.at; gl.useProgram(paint.p);
    gl.uniformMatrix4fv(u.view, false, view); gl.uniformMatrix4fv(u.sun, false, sun); gl.uniform3fv(u.eye, eye); gl.uniform3fv(u.toSun, toSun); gl.uniform1f(u.dark, dark ? 1 : 0); gl.uniform1i(u.depth, 0); gl.uniform1f(u.ground, 0);
    const show = o => { gl.uniformMatrix4fv(u.model, false, o.at); gl.uniform3fv(u.color, o.color); gl.uniform1f(u.glow, o.glow); gl.bindVertexArray(o.shape.vao); gl.drawElements(gl.TRIANGLES, o.shape.count, gl.UNSIGNED_SHORT, 0); };
    list.forEach(show);
    gl.enable(gl.BLEND); gl.blendFuncSeparate(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA, gl.ONE, gl.ONE_MINUS_SRC_ALPHA); gl.uniform1f(u.ground, 1);
    show({shape: block(60, .02, 40, .01), at: move(0, -.01, 0), color: [0, 0, 0], glow: 0});
    labels(); follow();
    if (!still.matches) ask(); // stops when the picture is out of sight
  }
  const ask = () => { frame ||= requestAnimationFrame(draw); };
  function wake() { until = performance.now() + 1800; ask(); }
  const tags = LOOKS.map(() => { const n = document.createElement("div"), name = document.createElement("b"), doing = document.createElement("span"); n.className = "tag"; n.append(name, doing); el.append(n); return {n, name, doing}; });
  const desk4you = document.createElement("div"); desk4you.className = "spot"; el.append(desk4you);
  function labels() { // a name above each head
    const put = [], wide = canvas.clientWidth, order = people.map(p => p).sort((a, b) => !!crew[b.i]?.tone - !!crew[a.i]?.tone);
    for (const p of order) {
      const {n} = tags[p.i]; n.classList.toggle("small", focus == null && wide >= 620 && wide < 960); // names only, where there is little room
      const [x0, y0] = screen([p.x, mix(1.95, 2.3, 1 - p.sit) + (p.look.crest ? .1 : 0), p.z]), w = n.offsetWidth / 2 + 3, h = n.offsetHeight + 3;
      let y = y0; const x = x0 < 12 || x0 > wide - 12 ? x0 : Math.max(w + 6, Math.min(wide - w - 6, x0)); // near an edge, slide in
      for (let pass = 0; pass < 3; pass++) for (const q of put) if (Math.abs(x - q.x) < w + q.w && y - h < q.y && y > q.y - q.h) y = q.y - q.h;
      if (y > h - 30) y = Math.max(y, h + 6); // keep it inside at the top
      n.style.visibility = x < w + 4 || x > wide - w - 4 || y - h < 2 || y > canvas.clientHeight ? "hidden" : ""; // not "hidden", which would lose its size
      if (!n.style.visibility) { put.push({x, y, w, h}); n.style.transform = `translate(${x.toFixed(1)}px,${y.toFixed(1)}px) translate(-50%,-100%)`; }
    }
    const [x, y] = screen([YOU[0], .1, YOU[1] + .75]); desk4you.hidden = focus != null || x < 50 || x > wide - 50 || y > canvas.clientHeight - 26;
    desk4you.style.transform = `translate(${x.toFixed(1)}px,${y.toFixed(1)}px) translate(-50%,0)`;
  }
  let over = null; // the ticket whose name is showing
  function point(id) { over = id; canvas.style.cursor = id ? "pointer" : ""; follow(); }
  function follow() { // the view moves a little with the mouse, so the name stays with its block
    const t = tickets.get(over); tip.hidden = !t; if (!t) return;
    const [x, y] = screen([t.x, t.y, t.z]); tip.textContent = t.job.title;
    const half = tip.offsetWidth / 2 + 8, mid = Math.max(half, Math.min(canvas.clientWidth - half, x));
    tip.style.transform = `translate(${mid}px,${y - 14}px) translate(-50%,-100%)`;
  }
  const hit = ev => { // the ticket under the pointer
    if (!view) return null;
    const r = canvas.getBoundingClientRect(); let best = null, near = 1e9;
    const test = (job, at, size) => { const [x, y] = screen(at), [edge] = screen([at[0] + size, at[1], at[2]]), d = Math.hypot(x - ev.clientX + r.left, y - ev.clientY + r.top), s = Math.max(14, Math.abs(edge - x)); if (d < s && d / s < near) { near = d / s; best = {t: {job}}; } };
    for (const t of tickets.values()) test(t.job, [t.x, t.y, t.z], .38);
    for (const p of people) { const t = tickets.get(crew[p.i]?.job); if (t) test(t.job, [p.x, 1.35, p.z], .6); } // an agent leads to their ticket
    return best;
  };
  canvas.onpointermove = ev => {
    const r = canvas.getBoundingClientRect(), h = focus == null && hit(ev);
    mouse.x = (ev.clientX - r.left) / r.width * 2 - 1; mouse.y = (ev.clientY - r.top) / r.height * 2 - 1;
    point(h ? h.t.job.id : null);
    wake();
  };
  canvas.onpointerleave = () => { mouse.x = mouse.y = 0; point(null); wake(); };
  canvas.onclick = ev => { if (focus != null) return; const id = hit(ev)?.t.job.id || (tickets.has(over) && over); if (id) { point(null); onPick(id); } };
  canvas.addEventListener("webglcontextlost", () => el.remove()); // the list still shows everything
  new ResizeObserver(wake).observe(canvas);
  new IntersectionObserver(([e]) => { seen = e.isIntersecting; if (seen) wake(); }).observe(canvas);
  document.addEventListener("visibilitychange", () => { last = performance.now(); wake(); });

  return {
    el, wake,
    // all: tickets as {id, title, step 0 to 5, tone}; team: one {name, tone, doing, job, bring} for each
    // of LOOKS; mine: how many tickets wait for the user; only: the step to look at, or null for all
    show(slot, all, team, mine, only) {
      if (el.parentNode !== slot) { slot.append(el); camX = camW = null; tickets.clear(); tickets.fresh = false; }
      const key = JSON.stringify([all, team, mine, only]);
      if (key === this.key && tickets.fresh) return;
      this.key = key; jobs = all; focus = only; crew = team; place(all);
      tags.forEach(({n, name, doing}, i) => { name.textContent = team[i].name; doing.textContent = team[i].doing || ""; n.className = "tag " + (team[i].tone || ""); });
      desk4you.textContent = mine ? "Your desk  " + mine : "Your desk"; desk4you.classList.toggle("you", !!mine);
      wake();
    },
  };
}
