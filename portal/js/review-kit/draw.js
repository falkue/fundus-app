/**
 * Zeichnen auf der Bühne (review-kit): Pointer Events, Werkzeuge, Pencil-Regel
 * (pointerType === 'pen' zeichnet immer, touch nur mit gewähltem Werkzeug – ohne Werkzeug scrollt die Bühne, touch-action: pan-y),
 * Stift-Skizze mit mehreren Strichen und schwebender Leiste (✓ Fertig · Verwerfen · ↶),
 * Textnadel (der Kurztext wird nur angezeigt – er kommt aus dem Notiztext des Callers).
 *
 * createDraw({ frame, img, strings, onShape(shape), onCancel() })
 *   → { setTool(t), tool, clear(), destroy(), finalize() }
 *
 *   frame:      der Rahmen der Folie (position: relative); wird um die SVG-Ebene ergänzt.
 *   img:        das Folienbild darin (optional; sonst frame für die Koordinaten).
 *   strings:    { done, discard, undo } – Beschriftung der schwebenden Leiste.
 *   onShape(shape):  Caller erhält eine fertige, geklemmte Form.
 *   onCancel():      die laufende Skizze wurde verworfen (keine Form).
 *   setTool(t):      'rect'|'ellipse'|'arrow'|'pen'|'text'|null ('pointer' = aus).
 *   tool:            der aktuelle Werkzeugname (Getter).
 *   clear():         den Entwurf stumm verwerfen (kein onShape/onCancel).
 *   finalize():      die laufende Skizze schließen und per onShape abgeben (No-Op ohne Skizze).
 *   destroy():       alle Listener und das DOM entfernen.
 *
 * Die Skizze sammelt Striche, bis „✓ Fertig“ gedrückt wird, das Textfeld fokussiert oder die Folie
 * gewechselt wird (finalize() bzw. setTool()). Undo ist die ↶-Leiste (letzter Strich).
 */
// i18n: done (German defaults stay for Fundus Review; the portal passes kit.* strings)
import { W, H, makeShape, bigEnough, clampShape, newSvg, shapeNode, svg } from './shapes.js';

export const TOOL_LIST = ['rect', 'ellipse', 'arrow', 'pen', 'text'];

/** Kurztext für die Textnadel (einzeilig, höchstens 60 Zeichen). */
export function shortText(t) {
  const s = String(t ?? '').trim().replace(/\s+/g, ' ');
  return s.length > 60 ? s.slice(0, 57).trimEnd() + '…' : s;
}

/** Zeichnen laut Zeigerart und Werkzeug? (Stift immer; Finger und Maus nur mit ausdrücklich gewähltem Werkzeug –
 *  ohne Werkzeug scrollt der Finger, mit Werkzeug zeichnet er, damit auch Gutachter ohne Stift markieren können.) */
export function shouldDraw(pointerType, tool) {
  if (pointerType === 'pen') return true;
  return !!tool && tool !== 'pointer';
}

function el(spec, attrs, ...kids) {
  if (attrs && (attrs instanceof Node || typeof attrs === 'string' || Array.isArray(attrs))) {
    kids.unshift(attrs); attrs = null;
  }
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

export function createDraw({ frame, img, strings = {}, onShape = () => {}, onCancel = () => {} }) {
  if (!frame) throw new Error('createDraw: frame required');

  const layer = newSvg();
  layer.classList.add('rk-layer');
  frame.append(layer);

  let tool = null;
  let drawing = false;       // one-shot Drag (Rahmen/Kreis/Pfeil) aktiv
  let start = null;          // Startpunkt des aktuellen Drags
  let path = [];             // Punkte des aktuellen Drags
  let last = null;           // letzter Punkt des aktuellen Drags
  let strokeActive = false;  // aktueller Stift-Strich
  let currentStroke = null;  // Punkte des laufenden Stift-Strichs
  let strokes = [];          // laufende Skizze (zusammengefasste Striche)
  let bar = null;            // schwebende Leiste (Stift)
  let destroyed = false;

  const at = (e) => {
    const r = (img ?? frame).getBoundingClientRect();
    return {
      x: Math.min(1, Math.max(0, (e.clientX - r.left) / (r.width || 1))),
      y: Math.min(1, Math.max(0, (e.clientY - r.top) / (r.height || 1))),
    };
  };

  /** Effektives Werkzeug: der Stift zeichnet immer (Stift, wenn nichts gewählt); Finger und Maus nur mit gewähltem Werkzeug. */
  const effTool = (pointerType) => {
    if (pointerType === 'pen') return tool === 'pointer' || tool == null ? 'pen' : tool;
    return tool === 'pointer' ? null : tool;
  };

  function hideBar() {
    if (bar) { bar.remove(); bar = null; }
  }

  function render() {
    layer.replaceChildren();
    if (tool === 'pen' || strokes.length || currentStroke || strokeActive) {
      for (const st of strokes) {
        const pts = [];
        for (let i = 0; i + 1 < st.length; i += 2) pts.push(`${st[i] * W},${st[i + 1] * H}`);
        layer.append(svg('polyline', { class: 'rk-draft', fill: 'none', 'stroke-linecap': 'round', 'stroke-linejoin': 'round', points: pts.join(' ') }));
      }
      if (currentStroke && currentStroke.length >= 2) {
        const pts = [];
        for (let i = 0; i + 1 < currentStroke.length; i += 2) pts.push(`${currentStroke[i] * W},${currentStroke[i + 1] * H}`);
        layer.append(svg('polyline', { class: 'rk-draft rk-draft--active', fill: 'none', 'stroke-linecap': 'round', 'stroke-linejoin': 'round', points: pts.join(' ') }));
      }
    }
    if (drawing && start) {
      const shape = makeShape(tool, start, last ?? start, path);
      layer.append(shapeNode(shape, 'rk-draft rk-draft--shape'));
    }
  }

  function ensureBar() {
    if (bar) return;
    bar = el('div.rk-sk-bar', { role: 'group', 'aria-label': strings.bar ?? 'Skizze' });   // i18n-ignore: kit default (callers pass strings, kit.*)
    const done = el('button.rk-sk-btn.rk-sk-btn--done', { type: 'button', title: strings.doneTitle ?? (strings.done ?? 'Fertig') }, `✓ ${strings.done ?? 'Fertig'}`);   // i18n-ignore: kit default (callers pass strings, kit.*)
    const discard = el('button.rk-sk-btn.rk-sk-btn--discard', { type: 'button', title: strings.discard ?? 'Verwerfen' }, strings.discard ?? 'Verwerfen');   // i18n-ignore: kit default (callers pass strings, kit.*)
    const undo = el('button.rk-sk-btn.rk-sk-btn--undo', { type: 'button', title: strings.undo ?? 'Letzten Strich zurück' }, '↶');   // i18n-ignore: kit default (callers pass strings, kit.*)
    done.addEventListener('click', () => finalize());
    discard.addEventListener('click', () => { onCancel(); clearSketch(); });
    undo.addEventListener('click', undoStroke);
    bar.append(done, discard, undo);
    bar.addEventListener('pointerdown', (e) => e.stopPropagation());
    bar.addEventListener('click', (e) => e.stopPropagation());
    frame.append(bar);
  }

  function undoStroke() {
    strokes.pop();
    if (!strokes.length && !currentStroke) hideBar();
    render();
  }

  function clearSketch() {
    strokes = [];
    currentStroke = null;
    strokeActive = false;
    hideBar();
    render();
  }

  function flushCurrentStroke() {
    if (strokeActive && currentStroke) {
      if (currentStroke.length >= 4) strokes.push(currentStroke);
      strokeActive = false;
      currentStroke = null;
    }
  }

  function finalize() {
    if (destroyed) return;
    if (strokeActive) flushCurrentStroke();
    if (!strokes.length) { clearSketch(); return; }
    const cleaned = strokes.map((st) => st.slice());
    clearSketch();
    const shape = clampShape({ tool: 'pen', strokes: cleaned });
    if (shape && shape.strokes?.length) onShape(shape);
  }

  function setTool(t) {
    if (t == null || t === 'pointer') t = null;
    if (tool === 'pen' && t !== 'pen' && (strokes.length || strokeActive || currentStroke)) finalize();
    tool = t;
    frame.setAttribute('data-tool', tool ?? 'pointer');
    frame.classList.toggle('rk-frame--draw', !!tool);
    if (tool !== 'pen') clearSketch();
  }

  function onPointerDown(e) {
    if (destroyed) return;
    const eff = effTool(e.pointerType);
    if (!eff) return;
    e.preventDefault();
    try { frame.setPointerCapture?.(e.pointerId); } catch { /* ältere Browser */ }
    const p = at(e);
    last = p;
    if (eff === 'text') {
      onShape(clampShape({ tool: 'text', x: p.x, y: p.y }));
      return;
    }
    if (eff === 'pen') {
      strokeActive = true;
      currentStroke = [p.x, p.y];
      ensureBar();
      render();
      return;
    }
    drawing = true;
    start = p;
    path = [p];
    render();
  }

  function onPointerMove(e) {
    if (destroyed) return;
    const eff = effTool(e.pointerType);
    if (!eff) return;
    const p = at(e);
    last = p;
    if (eff === 'pen') {
      if (!strokeActive) return;
      currentStroke.push(p.x, p.y);
      render();
      return;
    }
    if (!drawing) return;
    path.push(p);
    render();
  }

  function onPointerUp(e) {
    if (destroyed) return;
    const eff = effTool(e.pointerType);
    if (eff === 'pen') {
      flushCurrentStroke();
      render();
      if (!strokes.length) hideBar();
      return;
    }
    if (!drawing) return;
    drawing = false;
    const shape = makeShape(eff, start, { x: last.x, y: last.y }, path);
    start = null; path = [];
    if (shape && bigEnough(shape)) onShape(clampShape(shape));
    render();
  }

  function onPointerCancel(e) {
    if (destroyed) return;
    if (strokeActive) { strokeActive = false; currentStroke = null; render(); }
    drawing = false; start = null; path = []; render();
  }

  frame.addEventListener('pointerdown', onPointerDown);
  frame.addEventListener('pointermove', onPointerMove);
  frame.addEventListener('pointerup', onPointerUp);
  frame.addEventListener('pointercancel', onPointerCancel);

  const out = {
    get tool() { return tool; },
    setTool,
    clear() {
      strokes = []; currentStroke = null; strokeActive = false;
      drawing = false; start = null; path = [];
      hideBar(); render();
    },
    destroy() {
      destroyed = true;
      frame.removeEventListener('pointerdown', onPointerDown);
      frame.removeEventListener('pointermove', onPointerMove);
      frame.removeEventListener('pointerup', onPointerUp);
      frame.removeEventListener('pointercancel', onPointerCancel);
      layer.remove();
      hideBar();
    },
    finalize,
  };
  return out;
}
