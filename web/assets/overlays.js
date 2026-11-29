/* MarketStats planning overlays: NSW land zoning, flood planning, bush fire prone land, heritage.
   Vector PMTiles built by etl/planning_build.py from NSW Planning Portal / NSW RFS open data (CC BY 4.0).
   Zoning is open to everyone; flood, bush fire and heritage need a free account (same gate as the rest of the map). */
(() => {
  const ATTR = '© State of NSW (DPHI) Planning Portal, CC BY 4.0 · © NSW RFS Bush Fire Prone Land, CC BY 4.0';
  const DISCLAIMER = 'Indicative only, not legal advice. Maps can be out of date or simplified. Before relying on it, get a Section 10.7 planning certificate from the council and check the <a href="https://www.planningportal.nsw.gov.au/spatialviewer/" target="_blank" rel="noopener">NSW Planning Portal</a>.';
  const BF = { 1: ['#e0261b', 'Vegetation Category 1'], 2: ['#fdae61', 'Vegetation Category 2'], 3: ['#f46d43', 'Vegetation Category 3 (grassland)'], 0: ['#fde047', 'Vegetation Buffer'] };
  const ZLEG = [['R', 'Residential', ['#FFCFFF', '#FFA6A3', '#FF776E', '#FF483B'], 'R1–R5'], ['E', 'Employment / business', ['#99CCFF', '#B4C6E7', '#8EA9DB'], 'E1–E3, B'],
    ['MU', 'Mixed use', ['#959DC2'], 'MU1'], ['IN', 'Industrial', ['#9999FF', '#9966FF', '#DDB8F5'], 'E4–E5, IN'], ['SP', 'Special purpose / infrastructure', ['#FFFFA1', '#FFFF70'], 'SP1–SP5'],
    ['RE', 'Recreation', ['#55FF00', '#D3FFBE'], 'RE1–RE2'], ['RU', 'Rural', ['#EDD8AD', '#E6CA97', '#D6A19C'], 'RU1–RU6'], ['C', 'Conservation', ['#E69900', '#F0AE3C', '#F7C568', '#FFDA96'], 'C1–C4'],
    ['W', 'Waterways', ['#D9FFF2', '#99FFDD'], 'W1–W4']];
  const DEFS = {
    zoning: { label: 'Land zoning', sub: 'LEP zones R, E, MU, IN, SP, RE, RU, C, W', minzoom: 10, free: true },
    flood: { label: 'Flood planning', sub: 'LEP flood planning area', minzoom: 9 },
    bushfire: { label: 'Bush fire prone land', sub: 'NSW RFS vegetation categories + buffer', minzoom: 9 },
    heritage: { label: 'Heritage', sub: 'LEP heritage items + conservation areas', minzoom: 12 },
  };
  const ORDER = ['zoning', 'heritage', 'bushfire', 'flood'];
  const member = () => !!(window.MSAuth && MSAuth.isMember());
  const allowed = (k) => DEFS[k].free || member();
  let st = { on: ['zoning'], op: 0.6, open: false };
  try { Object.assign(st, JSON.parse(localStorage.getItem('ms-overlays') || '{}')); } catch (e) {}
  const qp = new URLSearchParams(location.search).get('ov');
  if (qp != null) st.on = qp.split(',').filter((k) => DEFS[k]);
  if (new URLSearchParams(location.search).get('ovo')) st.op = Math.min(1, Math.max(0.15, +new URLSearchParams(location.search).get('ovo')));
  let map = null, host = null, baseOpacity = null;
  if (matchMedia('(max-width:760px)').matches && !sessionStorage.getItem('ms-ov-open')) st.open = false;
  const save = () => { try { localStorage.setItem('ms-overlays', JSON.stringify(st)); } catch (e) {} };
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
  const isDark = () => document.documentElement.dataset.theme === 'dark';
  const active = () => st.on.filter((k) => DEFS[k] && allowed(k));

  function beforeLabel() {
    const L = map.getStyle().layers, i = L.findIndex((l) => l.id === 'pc-line');
    return L.slice(i + 1).find((l) => l.type === 'symbol' && !l.id.startsWith('ov-'))?.id;
  }
  // layer styles per overlay: [suffix, type, minzoom, layout, paint]; fill layers are suffix 'fill' (queried for hover info)
  function specs(k, dark) {
    const lineC = dark ? 'rgba(255,255,255,.38)' : 'rgba(30,41,59,.38)';
    if (k === 'zoning') return [
      ['fill', 'fill', 10, {}, { 'fill-color': ['get', 'c'], 'fill-opacity': 0.6 }],
      ['line', 'line', 12, {}, { 'line-color': lineC, 'line-width': ['interpolate', ['linear'], ['zoom'], 12, 0.3, 16, 1.2] }],
      ['lbl', 'symbol', 14.5, { 'text-field': ['get', 'z'], 'text-font': ['Noto Sans Bold'], 'text-size': 11 },
        { 'text-color': '#1f2937', 'text-halo-color': 'rgba(255,255,255,.85)', 'text-halo-width': 1.2 }]];
    if (k === 'heritage') return [
      ['fill', 'fill', 12, {}, { 'fill-color': ['match', ['get', 'k'], 'area', '#8b5cf6', '#b45309'], 'fill-opacity': 0.4 }],
      ['line', 'line', 12, {}, { 'line-color': ['match', ['get', 'k'], 'area', dark ? '#c4b5fd' : '#6d28d9', dark ? '#fbbf24' : '#92400e'], 'line-width': 1.2, 'line-dasharray': [3, 2] }]];
    if (k === 'bushfire') return [
      ['fill', 'fill', 9, {}, { 'fill-color': ['match', ['get', 'cat'], 1, BF[1][0], 2, BF[2][0], 3, BF[3][0], 0, BF[0][0], '#f97316'], 'fill-opacity': 0.55 }],
      ['line', 'line', 12, {}, { 'line-color': dark ? 'rgba(254,215,170,.45)' : 'rgba(154,52,18,.45)', 'line-width': 0.6 }]];
    return [
      ['fill', 'fill', 9, {}, { 'fill-color': dark ? '#38bdf8' : '#1d4ed8', 'fill-opacity': 0.5 }],
      ['line', 'line', 11, {}, { 'line-color': dark ? '#7dd3fc' : '#1e3a8a', 'line-width': ['interpolate', ['linear'], ['zoom'], 11, 0.5, 16, 1.6] }]];
  }
  const OPF = { zoning: 1, flood: 0.85, bushfire: 0.9, heritage: 0.65 };
  let MANIFEST = null, ids = {};   // ids[k] = { all: [...layer ids], fill: [...fill layer ids] }
  const manifest = () => MANIFEST || (MANIFEST = fetch(new URL('data/planning.json', location.href.replace(/[^/]*$/, '')).href).then((r) => r.ok ? r.json() : null).catch(() => null));
  async function attach(m) {
    map = m; const P = await manifest(); if (map !== m || !P || !P.tiles) return;
    const base = location.href.replace(/[^/]*$/, ''), before = beforeLabel(), dark = isDark(); ids = {};
    for (const k of ORDER) {            // bottom to top: zoning, heritage, bush fire, flood
      const t = P.tiles[k]; ids[k] = { all: [], fill: [] }; if (!t) continue;
      t.parts.forEach((part, i) => {
        const src = `ov-${k}-${i}`;
        if (!map.getSource(src)) map.addSource(src, { type: 'vector', url: 'pmtiles://' + new URL('data/' + part.file, base).href, attribution: ATTR });
        for (const [suf, type, minzoom, layout, paint] of specs(k, dark)) {
          const id = `ov-${k}-${suf}-${i}`;
          map.addLayer({ id, type, source: src, 'source-layer': t.layer, minzoom, layout: { visibility: 'none', ...layout }, paint }, type === 'symbol' ? undefined : before);
          ids[k].all.push(id); if (suf === 'fill') ids[k].fill.push(id);
        }
      });
    }
    baseOpacity = map.getPaintProperty('pc-fill', 'fill-opacity');
    map.on('zoomend', hint);
    apply();
  }
  function setOpacity() {
    if (!map) return;
    for (const k of ORDER) for (const id of (ids[k] || {}).fill || []) map.setPaintProperty(id, 'fill-opacity', k === 'heritage' ? ['match', ['get', 'k'], 'area', st.op * 0.3, st.op * 0.9] : st.op * OPF[k]);
  }
  function apply() {
    if (!map || !ids.zoning) return;
    const on = active();
    for (const k of ORDER) for (const id of ids[k].all) map.setLayoutProperty(id, 'visibility', on.includes(k) ? 'visible' : 'none');
    setOpacity();
    // fade the postcode heatmap where a fill overlay is drawn so its colours read cleanly
    const minz = on.length ? Math.min(...on.map((k) => DEFS[k].minzoom)) : null;
    if (baseOpacity != null) map.setPaintProperty('pc-fill', 'fill-opacity', minz == null ? baseOpacity
      : ['interpolate', ['linear'], ['zoom'], minz - 0.5, baseOpacity, minz + 0.5, 0.1]);
    render(); hint();
  }
  function hint() {
    if (!map) return;
    let el = document.getElementById('ovHint');
    if (!el) { el = document.createElement('div'); el.id = 'ovHint'; el.className = 'ov-hint glass'; el.hidden = true; document.body.appendChild(el); }
    const z = map.getZoom(), far = active().filter((k) => z < DEFS[k].minzoom);
    el.hidden = !far.length;
    if (!far.length) return;
    el.innerHTML = `<button type="button" id="ovZoom"><span class="ov-ico">${ICON}</span>Zoom in to see ${far.map((k) => DEFS[k].label.toLowerCase()).join(', ')}<b>＋</b></button>`;
    el.querySelector('#ovZoom').onclick = () => map.easeTo({ zoom: Math.max(...far.map((k) => DEFS[k].minzoom)) + 0.6 });
  }
  function legend(k) {
    if (k === 'zoning') return `<div class="ov-lg">${ZLEG.map(([, n, cs, codes]) => `<div class="ov-lg-row"><span class="ov-sw multi">${cs.map((c) => `<i style="background:${c}"></i>`).join('')}</span>${n}<span class="faint">${codes}</span></div>`).join('')}<div class="caveat" style="margin-top:4px">Official NSW Planning Portal zone colours. Hover or tap for the exact zone and LEP.</div></div>`;
    if (k === 'bushfire') return `<div class="ov-lg">${[1, 2, 3, 0].map((c) => `<div class="ov-lg-row"><span class="ov-sw" style="background:${BF[c][0]}"></span>${BF[c][1]}</div>`).join('')}</div>`;
    if (k === 'flood') return `<div class="ov-lg"><div class="ov-lg-row"><span class="ov-sw" style="background:${isDark() ? '#38bdf8' : '#1d4ed8'}"></span>Flood planning area (LEP map)</div><div class="caveat" style="margin-top:4px">Only councils that publish a flood planning map in their LEP appear. Many councils apply flood controls by clause or DCP instead, so no shading ≠ no flood risk.</div></div>`;
    if (k === 'heritage') return `<div class="ov-lg"><div class="ov-lg-row"><span class="ov-sw" style="background:#b45309"></span>Heritage item</div><div class="ov-lg-row"><span class="ov-sw" style="background:#8b5cf6"></span>Heritage conservation area</div></div>`;
    return '';
  }
  function render() {
    if (!host) return;
    const on = active(), n = on.length;
    host.innerHTML = `<button type="button" class="ov-head" id="ovHead" aria-expanded="${st.open}"><span class="ov-ico">${ICON}</span>Planning layers${n ? `<span class="pill acc num">${n}</span>` : ''}<span class="spacer"></span><span class="chev">${st.open ? '▴' : '▾'}</span></button>
      <div class="ov-body" ${st.open ? '' : 'hidden'}>
        ${ORDER.slice().sort((a, b) => ['zoning', 'flood', 'bushfire', 'heritage'].indexOf(a) - ['zoning', 'flood', 'bushfire', 'heritage'].indexOf(b)).map((k) => {
          const d = DEFS[k], lock = !allowed(k), isOn = !lock && st.on.includes(k);
          return `<button type="button" class="ov-row${isOn ? ' on' : ''}${lock ? ' lockd' : ''}" data-ov="${k}" ${lock ? `data-auth="signup" data-reason="Create a free account to see ${d.label.toLowerCase()} overlays."` : ''} role="switch" aria-checked="${isOn}">
            <span class="ov-txt"><b>${d.label}${lock ? ' <span class="ov-free">Free account</span>' : d.free && !member() ? ' <span class="ov-free open">Free</span>' : ''}</b><span>${d.sub}</span></span><span class="sw-track"><span></span></span></button>`;
        }).join('')}
        <div class="ov-op" ${n ? '' : 'hidden'}><span>Opacity</span><input type="range" id="ovOp" min="15" max="100" value="${Math.round(st.op * 100)}" aria-label="Overlay opacity"><span class="num" id="ovOpV">${Math.round(st.op * 100)}%</span></div>
        ${on.map((k) => `<div class="ov-lg-wrap"><div class="ov-lg-title">${DEFS[k].label}</div>${legend(k)}</div>`).join('')}
        <div class="ov-disc">⚠ ${DISCLAIMER}</div>
      </div>`;
    host.querySelector('#ovHead').onclick = () => { st.open = !st.open; try { sessionStorage.setItem('ms-ov-open', st.open ? '1' : ''); } catch (e) {} save(); render(); hint(); };
    host.querySelectorAll('.ov-row:not(.lockd)').forEach((b) => b.onclick = () => {
      const k = b.dataset.ov; st.on = st.on.includes(k) ? st.on.filter((x) => x !== k) : [...st.on, k]; save(); apply(); window.MSOverlaysChanged && window.MSOverlaysChanged();
    });
    const r = host.querySelector('#ovOp'); if (r) r.oninput = () => { st.op = r.value / 100; host.querySelector('#ovOpV').textContent = r.value + '%'; save(); setOpacity(); };
  }
  const ICON = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><path d="M12 3 2 8l10 5 10-5-10-5Z"/><path d="m2 13 10 5 10-5"/><path d="m2 18 10 5 10-5" opacity=".5"/></svg>';

  // describe overlay features under a point (for the hover tip / tap popup)
  function describe(point) {
    if (!map) return [];
    const on = active(), layers = ['flood', 'bushfire', 'heritage', 'zoning'].filter((k) => on.includes(k) && ids[k]).flatMap((k) => ids[k].fill).filter((id) => map.getLayer(id));
    if (!layers.length) return [];
    const out = [], seen = new Set();
    for (const f of map.queryRenderedFeatures(point, { layers })) {
      const p = f.properties, id = f.layer.id.replace(/-fill-\d+$/, ''); let line;
      if (id === 'ov-zoning') line = `<span class="ov-sw" style="background:${esc(p.c)}"></span>Zone <b>${esc(p.z)}</b> ${esc(p.n)} <span class="faint">(${esc(p.epi)})</span>`;
      else if (id === 'ov-flood') line = `<span class="ov-sw" style="background:#1d4ed8"></span>${esc(p.n || 'Flood planning area')} <span class="faint">(${esc(p.epi)})</span>`;
      else if (id === 'ov-bushfire') line = `<span class="ov-sw" style="background:${(BF[p.cat] || ['#f97316'])[0]}"></span>Bush fire prone: ${esc(p.n)}`;
      else line = `<span class="ov-sw" style="background:${p.k === 'area' ? '#8b5cf6' : '#b45309'}"></span>${p.k === 'area' ? 'Heritage conservation area' : 'Heritage item'}${p.n ? ': ' + esc(p.n) : ''}${p.sig ? ` <span class="faint">(${esc(p.sig)})</span>` : ''}`;
      if (!seen.has(line)) { seen.add(line); out.push(line); }
    }
    return out.slice(0, 4);
  }
  function mount(el) { host = el; render(); }
  function refresh() { apply(); }
  const param = () => active().join(',');
  window.MSOverlays = { attach, mount, refresh, describe, param, DISCLAIMER, BF, active };
})();
