/**
 * Hinweis mit „Rückgängig“ (review-kit).
 * undoToast(text, onUndo, ms = 5000, strings = {})
 *   – erscheint unten mittig, klickt man „Rückgängig“, läuft onUndo() und der Hinweis verschwindet.
 *   – strings: { undo } – Beschriftung des Knopfs (Standard „Rückgängig“; das Portal reicht t('kit.toast.undo') hinein).
 *   – nach ms Millisekunden verschwindet er auch ohne Klick.
 *   – Rückgabe: { dismiss() }
 */
// i18n: done (German defaults stay for Fundus Review; the portal passes kit.* strings)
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

export function undoToast(text, onUndo, ms = 5000, strings = {}) {
  const nodes = [];
  const root = el('div.rk-toast', { role: 'status', 'aria-live': 'polite' });
  const body = el('span.rk-toast__text', text);
  const kbd = el('kbd.rk-toast__kbd', null, '⌘Z');
  const undo = el('button.rk-toast__undo', { type: 'button' }, strings.undo ?? 'Rückgängig');   // i18n-ignore: kit default (callers pass strings, kit.*)
  root.append(body, kbd, undo);
  document.body.append(root);

  let done = false;
  const dismiss = () => {
    if (done) return;
    done = true;
    root.classList.add('rk-toast--out');
    setTimeout(() => root.remove(), 260);
  };
  undo.addEventListener('click', () => { dismiss(); onUndo?.(); });
  const timer = setTimeout(dismiss, ms);

  return { dismiss: () => { clearTimeout(timer); dismiss(); } };
}
