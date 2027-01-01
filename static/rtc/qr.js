/* QR codes for SyncUp's web pages (Talk Web's linking, /share): version 2 (25×25, up to 32 bytes) or 4 (33×33, up to 78),
 * low error correction, byte mode. Written out here so the pages need no library: Reed–Solomon over GF(256), the fixed
 * patterns, the data in its zigzag, mask 0. */
window.SyncQR = (function () {
  "use strict";
  var KINDS = [{ size: 25, data: 34, ecc: 10, max: 32 }, { size: 33, data: 80, ecc: 20, max: 78 }];
  function mul(x, y) { var z = 0; for (var i = 7; i >= 0; i--) { z = (z << 1) ^ ((z >>> 7) * 0x11D); z ^= ((y >>> i) & 1) * x; } return z & 0xFF; }
  function divisor(deg) {
    var r = []; for (var i = 0; i < deg - 1; i++) r.push(0); r.push(1);
    var root = 1;
    for (i = 0; i < deg; i++) {
      for (var j = 0; j < r.length; j++) { r[j] = mul(r[j], root); if (j + 1 < r.length) r[j] ^= r[j + 1]; }
      root = mul(root, 2);
    }
    return r;
  }
  function remainder(data, div) {
    var r = div.map(function () { return 0; });
    data.forEach(function (b) {
      var f = b ^ r.shift(); r.push(0);
      div.forEach(function (c, i) { r[i] ^= mul(c, f); });
    });
    return r;
  }
  function encode(text) {
    var bytes = Array.prototype.slice.call(new TextEncoder().encode(text));
    var kind = KINDS.filter(function (q) { return bytes.length <= q.max; })[0];
    if (!kind) throw new Error("Too long for the QR.");
    var SIZE = kind.size, DATA = kind.data, ECC = kind.ecc, MID = SIZE - 7;
    var bits = [];
    function put(v, n) { for (var i = n - 1; i >= 0; i--) bits.push((v >>> i) & 1); }
    put(4, 4); put(bytes.length, 8); bytes.forEach(function (b) { put(b, 8); });
    put(0, Math.min(4, DATA * 8 - bits.length));
    while (bits.length % 8) bits.push(0);
    var data = [];
    for (var i = 0; i < bits.length; i += 8) { var v = 0; for (var j = 0; j < 8; j++) v = (v << 1) | bits[i + j]; data.push(v); }
    for (var pad = 0xEC; data.length < DATA; pad ^= 0xEC ^ 0x11) data.push(pad);
    var words = data.concat(remainder(data, divisor(ECC)));
    var m = [], fn = [];
    for (var y = 0; y < SIZE; y++) { m.push(new Array(SIZE).fill(false)); fn.push(new Array(SIZE).fill(false)); }
    function set(x, y, dark) { m[y][x] = dark; fn[y][x] = true; }
    for (i = 0; i < SIZE; i++) { set(6, i, i % 2 === 0); set(i, 6, i % 2 === 0); }  // timing
    [[3, 3], [SIZE - 4, 3], [3, SIZE - 4]].forEach(function (c) {  // finders (+ separators)
      for (var dy = -4; dy <= 4; dy++) for (var dx = -4; dx <= 4; dx++) {
        var d = Math.max(Math.abs(dx), Math.abs(dy)), x = c[0] + dx, yy = c[1] + dy;
        if (x >= 0 && x < SIZE && yy >= 0 && yy < SIZE) set(x, yy, d !== 2 && d !== 4);
      }
    });
    for (var ay = -2; ay <= 2; ay++) for (var ax = -2; ax <= 2; ax++) set(MID + ax, MID + ay, Math.max(Math.abs(ax), Math.abs(ay)) !== 1);  // alignment
    // Format: low error correction (01) and mask 0, BCH-protected, twice.
    var fmt = (1 << 3) | 0, rem = fmt;
    for (i = 0; i < 10; i++) rem = (rem << 1) ^ ((rem >>> 9) * 0x537);
    var f = ((fmt << 10) | rem) ^ 0x5412;
    function fb(i) { return ((f >>> i) & 1) !== 0; }
    for (i = 0; i <= 5; i++) set(8, i, fb(i));
    set(8, 7, fb(6)); set(8, 8, fb(7)); set(7, 8, fb(8));
    for (i = 9; i < 15; i++) set(14 - i, 8, fb(i));
    for (i = 0; i < 8; i++) set(SIZE - 1 - i, 8, fb(i));
    for (i = 8; i < 15; i++) set(8, SIZE - 15 + i, fb(i));
    set(8, SIZE - 8, true);  // the dark module
    var k = 0;
    for (var right = SIZE - 1; right >= 1; right -= 2) {
      if (right === 6) right = 5;
      for (var vert = 0; vert < SIZE; vert++) for (j = 0; j < 2; j++) {
        var x = right - j, upward = ((right + 1) & 2) === 0, yy = upward ? SIZE - 1 - vert : vert;
        if (!fn[yy][x] && k < words.length * 8) { m[yy][x] = ((words[k >>> 3] >>> (7 - (k & 7))) & 1) !== 0; k++; }
      }
    }
    for (y = 0; y < SIZE; y++) for (x = 0; x < SIZE; x++) if (!fn[y][x] && (x + y) % 2 === 0) m[y][x] = !m[y][x];
    return m;
  }
  function draw(canvas, text) {
    var m = encode(text), SIZE = m.length, quiet = 2, n = SIZE + quiet * 2, scale = 8;
    canvas.width = canvas.height = n * scale;
    var c = canvas.getContext("2d");
    c.fillStyle = "#fff"; c.fillRect(0, 0, canvas.width, canvas.height);
    c.fillStyle = "#000";
    for (var y = 0; y < SIZE; y++) for (var x = 0; x < SIZE; x++) if (m[y][x]) c.fillRect((x + quiet) * scale, (y + quiet) * scale, scale, scale);
  }
  return { draw: draw, encode: encode };
})();
