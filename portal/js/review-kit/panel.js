/**
 * Anordnung der Notizbereich (Helfer für Portal und Fundus Review): unten angedockt oder als Seitenspalte.
 * Der Automatikmodus vergleicht die Foliengrössen in beiden Lagen (UX-CONCEPT §4.1) und nimmt die grössere;
 * bei Gleichstand gewinnt „unten“. Grenzen: unten 220 px bis 60 % der Höhe, Seite 400 px bis 50 % der Breite.
 * Doppelklick auf den Griff schaltet „Notizen gross“ (unten 60 % Höhe, Seite 50 % Breite).
 * Speicherung: localStorage['fundus-review-layout'] = { mode, side_w, dock_h, auto }.
 * visualViewport resize/scroll setzt --vvh auf dem Wurzelknoten; die Liste klappt ein (rk-notes--collapsed),
 * sobald die Tastatur mehr als 150 px belegt.
 *
 * createPanel({ root, stage, verdict, notes, field, strings, layout })
 *   → { mode, setMode('auto'|'dock'|'side'), destroy() }
 *
 *   root:    der Beleg für die Anordnung; bekommt rk-panel
 *   stage:   der Bühnenknoten (Folie darin)
 *   verdict: die Urteilsleiste (optional)
 *   notes:   der Notizbereich (Liste etc.)
 *   field:   das Textfeld (notefield)
 *   strings: { resize, handleDock, handleSide } – title des Griffes und sein aria-label je Anordnung
 *            („Notizbereich unten: {h} px ({pct} %)“, „Notizbereich Seite: {w} px ({pct} %)“)
 *   layout:  { strip, bar, verdictH, dockH, sideW, fieldMin } – Defaults wie in UX-CONCEPT §4.1.
 */
// i18n: done (German defaults stay for Fundus Review; the portal passes kit.* strings)

export const KEY = 'fundus-review-layout';
export const MIN_DOCK = 220;
export const MAX_DOCK_PCT = 0.6;
export const MIN_SIDE = 400;
export const MAX_SIDE_PCT = 0.5;

const DEFAULT_LAYOUT = { strip: 96, bar: 44, verdictH: 40, dockH: 300, sideW: 460, fieldMin: 130 };

/** Folienbreite in Lage „unten“ (rein). */
export function slideDock(W, H, o = {}) {
  const { strip = 96, bar = 44, verdictH = 40, dockH = 300 } = o;
  return Math.min(W - strip, Math.max(0, H - bar - verdictH - dockH) * 16 / 9);
}

/** Folienbreite in Lage „Seite“ (rein). */
export function slideSide(W, H, o = {}) {
  const { strip = 96, bar = 44, verdictH = 40, sideW = 460, fieldMin = 130 } = o;
  return Math.min(W - strip - sideW, Math.max(0, H - bar - verdictH - fieldMin) * 16 / 9);
}

/** Automatikmodus (rein): Lage mit der grösseren Folie; Gleichstand → unten. */
export function autoMode(W, H, o = {}) {
  return slideSide(W, H, o) > slideDock(W, H, o) ? 'side' : 'dock';
}

export function clampDock(h, H) { const max = Math.max(MIN_DOCK, H * MAX_DOCK_PCT); return Math.min(Math.max(h, MIN_DOCK), max); }
export function clampSide(w, W) { const max = Math.max(MIN_SIDE, W * MAX_SIDE_PCT); return Math.min(Math.max(w, MIN_SIDE), max); }

function el(spec, attrs, ...kids) {
  if (attrs && (attrs instanceof Node || typeof attrs === 'string' || Array.isArray(attrs))) { kids.unshift(attrs); attrs = null; }
  const [tag, ...cls] = spec.split('.');
  const node = document.createElement(tag || 'div');
  cls.forEach((c) => node.classList.add(c));
  for (const [k, v] of Object.entries(attrs ?? {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'on') Object.entries(v).forEach(([e, f]) => node.addEventListener(e, f));
    else if (k === 'style') Object.assign(node.style, v);
    else node.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids.flat(Infinity)) if (c !== null && c !== undefined && c !== false) node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return node;
}

function load() {
  try {
    const d = JSON.parse(localStorage.getItem(KEY) ?? 'null');
    if (d && typeof d === 'object') {
      return {
        auto: typeof d.auto === 'boolean' ? d.auto : true,
        mode: d.mode === 'side' ? 'side' : 'dock',
        side_w: Number(d.side_w) || 460,
        dock_h: Number(d.dock_h) || 300,
      };
    }
  } catch { /* kaputter Speicher */ }
  return { auto: true, mode: 'dock', side_w: 460, dock_h: 300 };
}

/** Platzhalter {name} in einem Text der strings-Option füllen. */
const fill = (s, vars) => String(s).replace(/\{(\w+)\}/g, (m, k) => (k in vars ? String(vars[k]) : m));

export function createPanel({ root, stage, verdict, notes, field, strings = {}, layout = {} }) {
  if (!root || !stage || !notes || !field) throw new Error('createPanel: root, stage, notes, field required');
  const L = { ...DEFAULT_LAYOUT, ...layout };

  root.classList.add('rk-panel');
  stage.classList.add('rk-stage');
  notes.classList.add('rk-notes');
  verdict?.classList.add('rk-verdict');

  const dock = el('div.rk-dock');
  const left = el('div.rk-left');
  const col = el('div.rk-col');
  const handle = el('div.rk-handle', {
    role: 'separator',
    'aria-orientation': 'horizontal',
    title: strings.resize ?? 'Griff ziehen – Doppelklick für „Notizen gross“',   // i18n-ignore: kit default (callers pass strings, kit.*)
  }, el('span.rk-grip', null, el('i'), el('i'), el('i')));

  const children = (...nodes) => nodes.filter((n) => n != null);

  let state = load();
  let gross = false;
  let destroyed = false;
  let W = 0, H = 0;
  let collapsed = false;
  let resolved = state.auto ? 'dock' : state.mode;

  const measure = () => {
    const w = root.clientWidth, h = root.clientHeight;
    if (w && h) { W = w; H = h; }
  };

  const computeGross = () => {
    const h = gross ? Math.round(H * MAX_DOCK_PCT) : clampDock(state.dock_h, H);
    const w = gross ? Math.round(W * MAX_SIDE_PCT) : clampSide(state.side_w, W);
    return { h, w };
  };

  const apply = () => {
    if (destroyed) return;
    measure();
    if (state.auto) resolved = autoMode(W, H, L); else resolved = state.mode;
    const { h, w } = computeGross();
    root.style.setProperty('--dock-h', `${h}px`);
    root.style.setProperty('--side-w', `${w}px`);
    root.classList.toggle('rk-panel--dock', resolved === 'dock');
    root.classList.toggle('rk-panel--side', resolved === 'side');
    root.classList.toggle('rk-gross', gross);

    // Knoten nur umhängen, wenn sich die Anordnung ändert: ein umgehängter Griff verliert sonst den Doppelklick
    // (zwischen den beiden Klicks läuft apply() nach dem pointerup)
    const same = (parent, nodes) => parent.children.length === nodes.length && nodes.every((n, i) => parent.children[i] === n);
    if (resolved === 'dock') {
      if (!same(dock, [notes, field])) dock.replaceChildren(notes, field);
      if (!same(root, children(stage, verdict, handle, dock))) root.replaceChildren(...children(stage, verdict, handle, dock));
      handle.setAttribute('aria-orientation', 'horizontal');
      handle.setAttribute('aria-label', fill(strings.handleDock ?? 'Notizbereich unten: {h} px ({pct} %)', { h, pct: Math.round(h / Math.max(1, H) * 100) }));   // i18n-ignore: kit default (callers pass strings, kit.*)
      field.style.setProperty('--field-hmax', `${Math.round(h * 0.5)}px`);
    } else {
      if (!same(left, children(stage, verdict, field))) left.replaceChildren(...children(stage, verdict, field));
      if (!same(col, [notes])) col.replaceChildren(notes);
      if (!same(root, [left, handle, col])) root.replaceChildren(left, handle, col);
      handle.setAttribute('aria-orientation', 'vertical');
      handle.setAttribute('aria-label', fill(strings.handleSide ?? 'Notizbereich Seite: {w} px ({pct} %)', { w, pct: Math.round(w / Math.max(1, W) * 100) }));   // i18n-ignore: kit default (callers pass strings, kit.*)
      field.style.setProperty('--field-hmax', `${Math.round(left.clientHeight * 0.5)}px`);
    }
  };

  const recompute = () => apply();

  const save = () => {
    try { localStorage.setItem(KEY, JSON.stringify({ auto: state.auto, mode: state.mode, side_w: state.side_w, dock_h: state.dock_h })); }
    catch { /* Speicher nicht verfügbar */ }
  };

  const setMode = (m) => {
    if (m === 'auto') state.auto = true;
    else { state.auto = false; state.mode = m === 'side' ? 'side' : 'dock'; }
    save();
    apply();
  };

  // Griff: Ziehen ändert die Höhe (dock) bzw. Breite (Seite)
  let drag = null;
  handle.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    const { h, w } = computeGross();
    drag = { start: resolved === 'dock' ? e.clientY : e.clientX, size: resolved === 'dock' ? h : w };
    handle.setPointerCapture?.(e.pointerId);
    document.body.classList.add('rk-dragging');
  });
  handle.addEventListener('pointermove', (e) => {
    if (!drag) return;
    if (resolved === 'dock') state.dock_h = clampDock(drag.size + (drag.start - e.clientY), H);
    else state.side_w = clampSide(drag.size + (e.clientX - drag.start), W);
    apply();
  });
  const endDrag = () => {
    if (!drag) return;
    drag = null;
    document.body.classList.remove('rk-dragging');
    save();
    apply();
  };
  handle.addEventListener('pointerup', endDrag);
  handle.addEventListener('pointercancel', endDrag);
  handle.addEventListener('dblclick', () => { gross = !gross; apply(); });
  handle.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowUp' || e.key === 'ArrowRight') { e.preventDefault(); adjust(10); }
    else if (e.key === 'ArrowDown' || e.key === 'ArrowLeft') { e.preventDefault(); adjust(-10); }
  });

  function adjust(d) {
    if (resolved === 'dock') state.dock_h = clampDock(state.dock_h + d, H);
    else state.side_w = clampSide(state.side_w + d, W);
    gross = false;
    apply();
    save();
  }

  // Tastatur/Sichtbare Bühne: --vvh setzen und Liste einklappen
  const onViewport = () => {
    const vh = window.visualViewport?.height ?? window.innerHeight;
    root.style.setProperty('--vvh', `${vh}px`);
    const kb = window.innerHeight - vh;
    collapsed = kb > 150;
    root.classList.toggle('rk-keyboard', collapsed);
    notes.classList.toggle('rk-notes--collapsed', collapsed);
  };
  window.visualViewport?.addEventListener('resize', onViewport);
  window.visualViewport?.addEventListener('scroll', onViewport);
  window.addEventListener('resize', recompute);
  window.addEventListener('orientationchange', recompute);

  root.append(...children(stage, verdict, handle, dock, left, col)); // handle/dock/left/col leer – apply() legt alles neu an
  apply();
  onViewport();

  const out = {
    get mode() { return resolved; },
    get gross() { return gross; },
    setMode,
    destroy() {
      destroyed = true;
      handle.remove();
      root.replaceChildren(...children(stage, verdict, notes, field));
      notes.classList.remove('rk-notes', 'rk-notes--collapsed');
      stage.classList.remove('rk-stage');
      verdict?.classList.remove('rk-verdict');
      root.classList.remove('rk-panel', 'rk-panel--dock', 'rk-panel--side', 'rk-gross', 'rk-keyboard');
      root.style.removeProperty('--dock-h');
      root.style.removeProperty('--side-w');
      root.style.removeProperty('--vvh');
      window.visualViewport?.removeEventListener('resize', onViewport);
      window.visualViewport?.removeEventListener('scroll', onViewport);
      window.removeEventListener('resize', recompute);
      window.removeEventListener('orientationchange', recompute);
    },
  };

  return out;
}
