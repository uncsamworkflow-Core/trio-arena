'use strict'
const tip = document.getElementById('tip')
function showTip(html, e) { tip.innerHTML = html; tip.hidden = false; const r = tip.getBoundingClientRect(); let x = e.clientX + 14, y = e.clientY + 14; if (x + r.width > innerWidth - 8) x = e.clientX - r.width - 14; if (y + r.height > innerHeight - 8) y = e.clientY - r.height - 14; tip.style.left = Math.max(4, x) + 'px'; tip.style.top = Math.max(4, y) + 'px' }
function hideTip() { tip.hidden = true }
function ticks(a, b, n) { const s = (b - a) / n, p = 10 ** Math.floor(Math.log10(s)), m = s / p, k = (m < 1.5 ? 1 : m < 3 ? 2 : m < 7 ? 5 : 10) * p, o = []; for (let v = Math.ceil(a / k) * k; v <= b + 1e-12; v += k) o.push(Math.abs(v) < 1e-12 ? 0 : v); return o }
const day = t => new Date(t * 1000).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' })
const stamp = t => new Date(t * 1000).toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', timeZone: 'UTC' })
const axisT = (a, b, n) => { const o = [], s = (b - a) / n; for (let i = 0; i <= n; i++) o.push(a + i * s); return o }

/* Lines in % over time. series: [{name, color, data: [[t, v]]}] */
function lineChart(el, series, h = 300) {
  series = series.filter(s => s.data && s.data.length); if (!series.length) { el.innerHTML = '<p class="empty">No values yet.</p>'; return }
  const W = Math.max(300, el.clientWidth), L = 48, R = 14, T = 10, B = 24, all = series.flatMap(s => s.data)
  let t0 = Infinity, t1 = -Infinity, lo = 0, hi = 0; for (const [t, v] of all) { t0 = Math.min(t0, t); t1 = Math.max(t1, t); lo = Math.min(lo, v); hi = Math.max(hi, v) } if (t1 === t0) t1 = t0 + 1; const pad = (hi - lo || 1) * .06; lo -= pad; hi += pad
  const X = t => L + (t - t0) / (t1 - t0) * (W - L - R), Y = v => T + (hi - v) / (hi - lo) * (h - T - B)
  let g = ''; for (const v of ticks(lo, hi, 5)) g += `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--line)" stroke-width="${v === 0 ? 1.6 : 1}"/><text x="${L - 6}" y="${Y(v) + 4}" text-anchor="end">${+v.toFixed(2)}%</text>`
  const n = W < 600 ? 3 : 6; axisT(t0, t1, n).forEach((t, i) => g += `<text x="${X(t)}" y="${h - 6}" text-anchor="${i === 0 ? 'start' : i === n ? 'end' : 'middle'}">${t1 - t0 < 3 * 86400 ? stamp(t) : day(t)}</text>`)
  for (const s of series) g += `<path fill="none" stroke="${s.color}" stroke-width="2" stroke-linejoin="round" d="${s.data.map(([t, v], i) => (i ? 'L' : 'M') + X(t).toFixed(1) + ' ' + Y(v).toFixed(1)).join('')}"/>`
  el.innerHTML = `<svg class="chart" viewBox="0 0 ${W} ${h}" height="${h}" role="img" aria-label="Net result in % over time">${g}<line class="x" y1="${T}" y2="${h - B}" stroke="var(--mut)" stroke-dasharray="3 3" visibility="hidden"/></svg>`
  const svg = el.firstChild, x = svg.querySelector('.x')
  svg.onpointermove = e => { const r = svg.getBoundingClientRect(), t = t0 + ((e.clientX - r.left) * W / r.width - L) / (W - L - R) * (t1 - t0); if (t < t0 || t > t1) return hideTip()
    x.setAttribute('x1', X(t)); x.setAttribute('x2', X(t)); x.setAttribute('visibility', 'visible')
    const rows = series.map(s => { let a = 0, b = s.data.length - 1; while (a < b) { const m = (a + b + 1) >> 1; s.data[m][0] <= t ? a = m : b = m - 1 } return [s, s.data[a][1]] }).sort((p, q) => q[1] - p[1])
    showTip(`<b>${stamp(t)} UTC</b><br>` + rows.map(([s, v]) => `<span style="display:flex;justify-content:space-between;gap:16px"><span><i style="display:inline-block;width:10px;height:3px;background:${s.color};margin-right:6px;vertical-align:middle"></i>${esc(s.name)}</span><b>${v > 0 ? '+' : ''}${v.toFixed(2)}%</b></span>`).join(''), e) }
  svg.onpointerleave = () => { hideTip(); x.setAttribute('visibility', 'hidden') }
}

/* Candles with fills, stops and targets of one trade */
function tradeChart(el, d, h = 380) {
  const c = d.candles; if (!c.length) { el.innerHTML = '<p class="empty">No candles stored for this time.</p>'; return }
  const W = Math.max(300, el.clientWidth), L = 10, R = 74, T = 14, B = 24, step = c.length > 1 ? c[1][0] - c[0][0] : 3600
  const fills = d.events.filter(e => e.kind === 'open' || e.kind === 'close'), stops = [], last = d.open ? Math.floor(Date.now() / 1000) : d.trade.closed
  const live = {}; for (const e of d.events) { if (e.kind === 'open' && e.data.stop != null) live[e.data.tag] = [[e.t, +e.data.stop]]; if (e.kind === 'stop' && e.data.stop != null) (live[e.data.tag] = live[e.data.tag] || []).push([e.t, +e.data.stop]); if (e.kind === 'close' && live[e.data.tag]) live[e.data.tag].end = e.t }
  for (const k in live) stops.push(live[k])
  const tg = [...new Set(fills.filter(e => e.data.target != null).map(e => +e.data.target))]
  let lo = Math.min(...c.map(x => x[3])), hi = Math.max(...c.map(x => x[2])); const r0 = hi - lo; for (const v of [...stops.flat().map(x => x[1]), ...tg]) if (v > lo - r0 * .6 && v < hi + r0 * .6) { lo = Math.min(lo, v); hi = Math.max(hi, v) } const p = (hi - lo) * .05; lo -= p; hi += p
  const t0 = c[0][0], t1 = c[c.length - 1][0] + step, X = t => L + (Math.min(t1, Math.max(t0, t)) - t0) / (t1 - t0) * (W - L - R), Y = v => T + (hi - v) / (hi - lo) * (h - T - B), w = Math.max(1, (W - L - R) / c.length * .66)
  let g = ''; for (const v of ticks(lo, hi, 6)) g += `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--line)"/><text x="${W - R + 6}" y="${Y(v) + 4}">${px(v)}</text>`
  axisT(t0, t1, 4).forEach((t, i) => g += `<text x="${X(t)}" y="${h - 6}" text-anchor="${i === 0 ? 'start' : i === 4 ? 'end' : 'middle'}">${t1 - t0 < 6 * 86400 ? stamp(t) : day(t)}</text>`)
  for (const [t, o, H, l, k] of c) { const m = X(t + step / 2), up = k >= o, col = up ? 'var(--up)' : 'var(--down)'; g += `<line x1="${m}" x2="${m}" y1="${Y(H)}" y2="${Y(l)}" stroke="${col}" opacity=".7"/><rect x="${m - w / 2}" width="${w}" y="${Y(Math.max(o, k))}" height="${Math.max(1, Math.abs(Y(o) - Y(k)))}" fill="${col}" opacity=".7"/>` }
  for (const s of stops) { let q = ''; s.forEach(([t, v], i) => { q += (i ? `H${X(t)}V${Y(v)}` : `M${X(t)} ${Y(v)}`) }); q += `H${X(s.end || last)}`; g += `<path d="${q}" fill="none" stroke="var(--s2)" stroke-width="2"/>` }
  for (const v of tg) if (v > lo && v < hi) g += `<line x1="${X(d.trade.opened)}" x2="${X(last)}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--s7)" stroke-width="2" stroke-dasharray="5 4"/>`
  for (const e of fills) { const buy = (e.kind === 'open') === (d.trade.side > 0), x = X(e.t), y = Y(+e.data.price), s = buy ? 1 : -1; g += `<path d="M${x} ${y + 3 * s}l-6 ${10 * s}h12z" fill="var(--s1)" stroke="var(--card)" stroke-width="1.5"/>` }
  el.innerHTML = `<div class="legend"><span><i style="background:var(--s1)"></i>Fills (triangle up = bought)</span><span><i style="background:var(--s2)"></i>Stop</span>${tg.length ? '<span><i style="background:var(--s7)"></i>Target</span>' : ''}<span class="mut">${d.tf} candles, UTC</span></div><svg class="chart" viewBox="0 0 ${W} ${h}" height="${h}" role="img" aria-label="Price during the trade">${g}</svg>`
  const svg = el.lastChild
  svg.onpointermove = e => { const r = svg.getBoundingClientRect(), i = Math.floor(((e.clientX - r.left) * W / r.width - L) / (W - L - R) * c.length); if (i < 0 || i >= c.length) return hideTip(); const x = c[i]; showTip(`<b>${stamp(x[0])} UTC</b><br>open ${px(x[1])}<br>high ${px(x[2])}<br>low ${px(x[3])}<br>close ${px(x[4])}`, e) }
  svg.onpointerleave = hideTip
}
