// Browser-style work: many different functions, objects, strings, regex, JSON, garbage collection,
// and code compiled while running. Runs in the training/benchmark Linux; prints "BENCH js-<name> <seconds>".
'use strict';
const S = Number(process.argv[2] || 1);
function T(name, f) {
  const t = process.hrtime.bigint(), r = f();
  console.log('BENCH js' + name + ' ' + (Number(process.hrtime.bigint() - t) / 1e9).toFixed(2));
  return r;
}
let seed = 1;
const rnd = () => (seed = (seed * 1103515245 + 12345) & 0x7fffffff) / 0x7fffffff;

// tree of small objects with virtual calls, like a page layout
T('dom', () => {
  class Node {
    constructor(p) { this.p = p; this.c = []; this.w = 0; this.h = 0; this.st = {}; }
    layout(w) { this.w = w; let h = 0; for (const x of this.c) h += x.layout(w - 2); return this.h = h + this.pad(); }
    pad() { return 1; }
  }
  class Div extends Node { pad() { return 2; } }
  class Span extends Node { layout(w) { super.layout(w); this.w = Math.min(w, this.t.length * 7); return this.h; } }
  class Img extends Node { layout() { this.w = 32; return this.h = 32; } }
  let n = 0;
  const mk = (p, d) => {
    const x = new [Div, Span, Img][(rnd() * 3) | 0](p);
    x.t = 'text' + n++;
    x.st['k' + (n % 13)] = n;
    if (d) for (let i = 0; i < 6; i++) x.c.push(mk(x, d - 1));
    return x;
  };
  let s = 0;
  for (let i = 0; i < 2 * S; i++) { const r = mk(null, 6); for (let j = 0; j < 4; j++) s += r.layout(1000 + j); }
  return s;
});

// parse, compile and run once: what a page load does most
T('compile', () => {
  let s = 0;
  for (let i = 0; i < 1000 * S; i++) {
    let src = '';
    for (let j = 0; j < 12; j++)
      src += `function f${j}(a,b){let o={x:a+${i},y:b*${j}};for(let k=0;k<3;k++){o.x+=k;if(o.x>${i * j})o.y^=k;else o.y+=o.x;}return o.x+o.y;}\n`;
    src += 'return ' + [...Array(12).keys()].map(j => `f${j}(a,${j})`).join('+');
    s += new Function('a', src)(i);
  }
  return s;
});

T('json', () => {
  const o = [];
  for (let i = 0; i < 6000; i++) o.push({ id: i, name: 'item ' + i, tags: ['a', 'b' + i], v: { p: i * 1.5, q: null, r: true } });
  let l = 0;
  for (let i = 0; i < 4 * S; i++) l += JSON.stringify(JSON.parse(JSON.stringify(o))).length;
  return l;
});

T('regex', () => {
  let h = '', c = 0;
  for (let i = 0; i < 4000; i++) h += `<div class="c${i} box" id=x${i}><a href="/p/${i}?q=${i * 7}">Link ${i}</a></div>\n`;
  for (let i = 0; i < 4 * S; i++) {
    for (const m of h.matchAll(/<(\w+)([^>]*)>/g)) c += m[2].split(/\s+/).length;
    c += h.replace(/href="([^"]*)"/g, (_, u) => u.toUpperCase()).length;
  }
  return c;
});

T('map', () => {
  let s = 0;
  for (let r = 0; r < 2 * S; r++) {
    const m = new Map(), o = Object.create(null);
    for (let i = 0; i < 60000; i++) { const k = 'k' + ((i * 7919) % 50021); m.set(k, (m.get(k) || 0) + 1); o[k] = i; }
    for (const [k, v] of m) s += v + o[k];
  }
  return s;
});

T('sort', () => {
  let s = 0;
  for (let r = 0; r < 2 * S; r++) {
    const a = [];
    for (let i = 0; i < 40000; i++) a.push({ k: rnd(), s: 'n' + ((rnd() * 1e6) | 0) });
    a.sort((x, y) => x.k - y.k);
    a.sort((x, y) => (x.s < y.s ? -1 : x.s > y.s ? 1 : 0));
    s += a[7].k;
  }
  return s;
});

T('float', () => {
  const n = 160 * 160, a = new Float64Array(n * 3).map(rnd);
  let s = 0;
  for (let r = 0; r < 10 * S; r++)
    for (let i = 0; i < n * 3; i += 3) {
      const x = a[i], y = a[i + 1], z = a[i + 2], d = Math.sqrt(x * x + y * y + z * z) + 1e-9;
      a[i] = x / d + 0.01; a[i + 1] = y / d; a[i + 2] = z * 0.99 + Math.sin(x);
      s += d;
    }
  return s;
});

T('pixels', () => {
  const n = 640 * 360 * 4, a = new Uint8ClampedArray(n), b = new Uint8ClampedArray(n).fill(77);
  for (let r = 0; r < 4 * S; r++)
    for (let i = 0; i < n; i += 4) {
      const al = b[i + 3];
      a[i] = (a[i] * (255 - al) + b[i] * al) >> 8;
      a[i + 1] = (a[i + 1] * (255 - al) + b[i + 1] * al) >> 8;
      a[i + 2] ^= r;
      a[i + 3] = 255;
    }
  return a[5];
});
