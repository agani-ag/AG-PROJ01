/* The live background of a call screen (user, 1 Jan 2027): one look for Talk, another for SyncUp Support, so it's clear
 * at a glance who's calling. The app draws the same two pictures (AG-PROJ04 calls/CallSky.kt) — keep them alike.
 *
 *   talk     an evening sky: violet, pink and a little sunset, silk threads that move like a voice, drifting sparks
 *   support  a calm blue: a quiet net of lights with messages running along it, and slow rings around the picture
 *
 * CallSky(canvas, kind) → {lively(on), around(el), stop()}. 30 pictures a second, none while the page is hidden; a still
 * picture for people who asked their system for less motion. */
window.CallSky = function (canvas, kind) {
  "use strict";
  const g = canvas.getContext("2d"), TAU = Math.PI * 2;
  const still = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
  let t = 20, last = 0, energy = 1, want = 1, timer = 0, over = false, who = null;

  // colour, strength, size, where (0–1), how far and how fast it drifts
  const LOOK = {
    talk: {
      base: ["#2b1a63", "#1b1145", "#0e0826"],
      blobs: [
        [139, 92, 246, .62, .62, .12, .12, .12, .05, .17, .13],
        [236, 72, 153, .46, .52, .96, .34, .11, .09, .13, .19],
        [79, 70, 229, .60, .66, .06, .84, .12, .07, .11, .16],
        [251, 146, 60, .30, .44, .88, .96, .14, .06, .16, .12],
      ],
    },
    support: {
      base: ["#0d2a66", "#0a1a42", "#060d24"],
      blobs: [
        [59, 130, 246, .55, .62, .90, .08, .10, .06, .13, .11],
        [37, 99, 235, .50, .56, .02, .46, .10, .09, .11, .15],
        [67, 56, 202, .52, .66, .78, 1.0, .12, .06, .14, .12],
      ],
    },
  }[kind];

  const frac = (v) => v - Math.floor(v);
  const rgba = (r, gr, b, a) => `rgba(${r},${gr},${b},${a})`;

  function paint() {
    const box = canvas.getBoundingClientRect(), d = Math.min(window.devicePixelRatio || 1, 1.5);
    const w = Math.round(box.width), h = Math.round(box.height);
    if (!w || !h) return;
    if (canvas.width !== Math.round(w * d) || canvas.height !== Math.round(h * d)) { canvas.width = Math.round(w * d); canvas.height = Math.round(h * d); }
    g.setTransform(d, 0, 0, d, 0, 0);
    const base = g.createLinearGradient(0, 0, 0, h);
    LOOK.base.forEach((c, i) => base.addColorStop(i / 2, c));
    g.fillStyle = base;
    g.fillRect(0, 0, w, h);
    const size = Math.max(w, h);
    for (const [r, gr, b, a, s, x, y, ax, ay, fx, fy] of LOOK.blobs) {
      const R = size * s * (1 + .06 * Math.sin(t * .31 + x * 9));
      const cx = w * (x + ax * Math.sin(t * fx * TAU * .5 + y * 7)), cy = h * (y + ay * Math.cos(t * fy * TAU * .5 + x * 5));
      const f = g.createRadialGradient(cx, cy, 0, cx, cy, R);
      f.addColorStop(0, rgba(r, gr, b, a));
      f.addColorStop(.35, rgba(r, gr, b, a * .55));
      f.addColorStop(.7, rgba(r, gr, b, a * .14));
      f.addColorStop(1, rgba(r, gr, b, 0));
      g.fillStyle = f;
      g.fillRect(cx - R, cy - R, R * 2, R * 2);
    }
    (kind === "talk" ? silk : net)(w, h);
  }

  function silk(w, h) {
    // Below the name, whatever the window's shape.
    const N = 11, tall = Math.min(h * .075, 74) * energy, words = who && who.isConnected && who.parentElement.getBoundingClientRect();
    const mid = Math.min(h * .82, Math.max(h * .635, words ? words.bottom - canvas.getBoundingClientRect().top + tall * .9 : 0));
    const c = g.createLinearGradient(0, 0, w, 0);
    c.addColorStop(0, "rgba(167,139,250,0)"); c.addColorStop(.25, "rgba(196,181,253,.55)"); c.addColorStop(.6, "rgba(244,114,182,.6)"); c.addColorStop(1, "rgba(251,146,60,0)");
    g.strokeStyle = c;
    for (let i = 0; i < N; i++) {
      const k = i / (N - 1);
      g.globalAlpha = .25 + .55 * Math.sin(Math.PI * k);
      g.lineWidth = i === (N >> 1) ? 1.8 : 1.1;
      g.beginPath();
      for (let j = 0; j <= 56; j++) {
        const x = j / 56, hold = Math.pow(Math.sin(Math.PI * x), .9);
        const y = mid + hold * tall * ((k - .5) * .5 + Math.sin(x * 7.4 + t * .9 + k * 1.5) * .62 + Math.sin(x * 12.6 - t * 1.25 + k * 2.4) * .3);
        j ? g.lineTo(x * w, y) : g.moveTo(x * w, y);
      }
      g.stroke();
    }
    g.globalAlpha = 1;
    for (let i = 0; i < 18; i++) {
      const a = frac(i * .618034 + .13), b = frac(i * .754878 + .41), v = .008 + .012 * frac(i * .37);
      const y = frac(b - t * v), x = a + .025 * Math.sin(t * .4 + i);
      const glow = (.25 + .75 * Math.pow(.5 + .5 * Math.sin(t * (.7 + a) + i * 2.1), 2)) * Math.sin(Math.PI * y);
      dot(x * w, y * h, 1 + 1.6 * b, i % 3 ? [221, 214, 254] : [251, 207, 232], glow * .8);
    }
  }

  function dot(x, y, r, c, a) {
    for (const [far, k] of [[4.6, .07], [2.6, .13]]) { g.fillStyle = rgba(c[0], c[1], c[2], a * k); g.beginPath(); g.arc(x, y, r * far, 0, TAU); g.fill(); }
    g.fillStyle = rgba(c[0], c[1], c[2], a);
    g.beginPath(); g.arc(x, y, r, 0, TAU); g.fill();
  }

  function net(w, h) {
    // Slow rings around the picture of who it is.
    const a = who && who.isConnected && who.getBoundingClientRect(), c = canvas.getBoundingClientRect();
    const cx = a ? a.left + a.width / 2 - c.left : w / 2, cy = a ? a.top + a.height / 2 - c.top : h * .3, far = Math.max(w, h) * .62;
    // Behind the picture and the name the lights are faint, so the words stay easy to read.
    const clear = (x, y) => .18 + .82 * Math.min(1, Math.max(0, (Math.hypot(x - cx, (y - cy - 60) * .8) - 90) / 130));
    for (let i = 0; i < 4; i++) {
      const k = frac(t / 14 + i / 4);
      g.strokeStyle = rgba(147, 197, 253, .20 * energy * Math.pow(1 - k, 1.6));
      g.lineWidth = 1.3;
      g.beginPath(); g.arc(cx, cy, 60 + k * far, 0, TAU); g.stroke();
    }
    const N = 24, near = Math.sqrt(w * h / N) * 1.25, p = [];
    for (let i = 0; i < N; i++) {
      const a = frac(i * .754878 + .2), b = (i + .5) / N;
      p.push([w * (a + .05 * Math.sin(t * .23 + i * 1.9)), h * (b + .035 * Math.cos(t * .19 + i * 2.7))]);
    }
    g.lineWidth = 1;
    for (let i = 0; i < N; i++) for (let j = i + 1; j < N; j++) {
      const dx = p[i][0] - p[j][0], dy = p[i][1] - p[j][1], l = Math.hypot(dx, dy);
      if (l >= near) continue;
      const a = (1 - l / near) * clear((p[i][0] + p[j][0]) / 2, (p[i][1] + p[j][1]) / 2);
      g.strokeStyle = rgba(147, 197, 253, a * .34);
      g.beginPath(); g.moveTo(p[i][0], p[i][1]); g.lineTo(p[j][0], p[j][1]); g.stroke();
      // A message on its way, on some of the lines.
      if ((i * 7 + j * 3) % 5 === 0) {
        const k = frac(t * .16 + i * .37);
        dot(p[i][0] - dx * k, p[i][1] - dy * k, 1.5, [219, 234, 254], Math.sin(Math.PI * k) * Math.min(1, a * 2.2) * .9);
      }
    }
    for (let i = 0; i < N; i++) dot(p[i][0], p[i][1], 1.5 + frac(i * .37) * 1.3, [191, 219, 254], (.42 + .3 * Math.sin(t * .8 + i * 1.7)) * clear(p[i][0], p[i][1]));
  }

  function step(now) {
    if (over) return;
    timer = requestAnimationFrame(step);
    if (now - last < 31) return;
    const by = Math.min(.1, (now - last) / 1000);
    last = now;
    energy += (want - energy) * Math.min(1, by * 1.5);
    t += by * (.55 + .45 * energy);
    paint();
  }
  const again = () => paint();
  if (still) { requestAnimationFrame(paint); window.addEventListener("resize", again); }
  else timer = requestAnimationFrame(step);
  return {
    /** Ringing: a little more going on; talking: calmer. */
    lively(on) { want = on ? 1.25 : .8; },
    /** The picture of who it is: the rings start there, and the silk stays below the words under it. */
    around(el) { who = el; },
    stop() { over = true; cancelAnimationFrame(timer); window.removeEventListener("resize", again); },
  };
};
