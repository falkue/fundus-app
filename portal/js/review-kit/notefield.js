/**
 * Klebendes Textfeld für Notizen (review-kit): mitwachsend (min. 5 Zeilen, max. 50 % des Notizbereichs),
 * 14 px / 1,5, Lesebreite max. 78ch, Kopf (Neue Notiz | Notiz N bearbeiten, Markierungs-Chip, Fehler/Anregung),
 * Fuss (Zeichenzahl, Entwurfsstand, ⌘↵, Speichern).
 *
 * Entwurf alle 2 s in localStorage['fundus-review-draft:<key>'].
 * ⌘↵ speichert, ⌘⇧↵ speichert und geht weiter, Esc verlässt nur das Feld.
 *
 * createNoteField({ strings, draftKey, onSave({ text, weight, saveAndNext }), onCancel })
 *   → { root, edit(note | null), attach(shape | null), focus(), value }
 *
 *   note:     { number?, text, weight?, shape? } — bearbeiten; null = neue Notiz.
 *   shape:    eine Form (zu der die Markierung gehört) — blendet die Markierungs-Chip ein.
 *   strings:  { newNote, editNote, error, suggestion, save, chars, count ('{n} Zeichen', statt „n + chars“), draft, draftSaved,
 *               draftSaving, chip: {tool: label} }
 */
// i18n: done (German defaults stay for Fundus Review; the portal passes kit.* strings)

export const MAX_LEN = 4000;
export const DEFAULT_STRINGS = {
  newNote: 'Neue Notiz',   // i18n-ignore: kit default (callers pass strings, kit.*)
  editNote: 'Notiz {n} bearbeiten',   // i18n-ignore: kit default (callers pass strings, kit.*)
  error: 'Fehler',   // i18n-ignore: kit default (callers pass strings, kit.*)
  suggestion: 'Anregung',   // i18n-ignore: kit default (callers pass strings, kit.*)
  save: 'Speichern',   // i18n-ignore: kit default (callers pass strings, kit.*)
  chars: 'Zeichen',   // i18n-ignore: kit default (callers pass strings, kit.*)
  draftSaving: 'Entwurf wird gespeichert…',   // i18n-ignore: kit default (callers pass strings, kit.*)
  draftSaved: 'Entwurf gesichert {time}',   // i18n-ignore: kit default (callers pass strings, kit.*)
  draft: 'Entwurf gespeichert',   // i18n-ignore: kit default (callers pass strings, kit.*)
  chip: { rect: 'Rahmen', ellipse: 'Kreis', arrow: 'Pfeil', pen: 'Stift', text: 'Text' },   // i18n-ignore: kit default (callers pass strings, kit.*)
};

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

function key(draftKey) { return `fundus-review-draft:${draftKey}`; }

function timeStr(d) {
  return d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
}

export function createNoteField({ strings = {}, draftKey = 'default', onSave = () => {}, onCancel = () => {} }) {
  const S = { ...DEFAULT_STRINGS, ...strings, chip: { ...DEFAULT_STRINGS.chip, ...(strings.chip ?? {}) } };

  const root = el('div.rk-field');

  const label = el('span.rk-field__label', S.newNote);
  const chip = el('span.rk-field__chip', { hidden: true });
  const grow = el('span.rk-field__grow');
  const errBtn = el('button.rk-field__weight', { type: 'button', 'aria-pressed': 'true' }, S.error);
  const sugBtn = el('button.rk-field__weight', { type: 'button', 'aria-pressed': 'false' }, S.suggestion);
  const seg = el('span.rk-field__seg', errBtn, sugBtn);
  const title = el('div.rk-field__head', label, chip, grow, seg);

  const ta = el('textarea.rk-field__ta', {
    rows: 5,
    maxlength: MAX_LEN,
    'aria-label': S.newNote,
    'spellcheck': 'true',
  });

  const meta = el('span.rk-field__meta');
  const hint = el('span.rk-field__hint', el('kbd', null, '⌘'), el('kbd', null, '↵'));
  const saveBtn = el('button.rk-field__save', { type: 'button' }, S.save);
  const foot = el('div.rk-field__foot', meta, el('span.rk-field__grow'), hint, saveBtn);

  root.append(title, ta, foot);

  let editing = false;      // bearbeiten einer bestehenden Notiz
  let editNumber = null;    // Nummer der zu bearbeitenden Notiz
  let text = '';
  let weight = 'error';
  let shape = null;
  let draftTimer = null;
  let draftSavedAt = null;
  let destroyed = false;
  updateWeightButtons();   // Fehler ist vorgewählt – gleich sichtbar machen

  // ---- Statusanzeige --------------------------------------------------------------------------
  const count = (n) => (S.count ? S.count.replace('{n}', String(n)) : `${n} ${S.chars}`);
  function updateMeta(showDraft = true) {
    const parts = [count(text.length)];
    if (showDraft) parts.push(draftSavedAt ? S.draftSaved.replace('{time}', draftSavedAt) : S.draftSaving);
    meta.textContent = parts.join(' · ');
  }

  function setText(t) {
    text = t;
    if (ta.value !== t) ta.value = t;
    syncHeight();
    updateMeta();
  }

  function syncHeight() {
    ta.style.height = 'auto';
    const max = parseFloat(getComputedStyle(root).getPropertyValue('--field-hmax')) || 0;
    const floor = parseFloat(getComputedStyle(ta).getPropertyValue('min-height')) || 0;
    const want = Math.max(ta.scrollHeight, floor);
    ta.style.height = `${max ? Math.min(want, max) : want}px`;
  }

  // ---- Entwurf --------------------------------------------------------------------------------
  function readDraft() {
    try {
      const d = JSON.parse(localStorage.getItem(key(draftKey)) ?? 'null');
      if (d && typeof d === 'object') return { text: String(d.text ?? ''), weight: d.weight };
    } catch { /* kaputter Entwurf */ }
    return null;
  }

  function writeDraft() {
    if (destroyed) return;
    if (!text.trim()) { clearDraft(); return; }
    try {
      localStorage.setItem(key(draftKey), JSON.stringify({ text, weight }));
      draftSavedAt = timeStr(new Date());
    } catch { /* Speicher nicht verfügbar */ }
    updateMeta();
  }

  function clearDraft() {
    try { localStorage.removeItem(key(draftKey)); } catch { /* ignorieren */ }
    draftSavedAt = null;
  }

  function scheduleDraft() {
    clearTimeout(draftTimer);
    draftTimer = setTimeout(writeDraft, 2000);
  }

  function loadDraft() {
    const d = readDraft();
    if (d && d.text.trim()) {
      weight = d.weight === 'suggestion' ? 'suggestion' : 'error';
      setText(d.text);
      updateWeightButtons();
    }
  }

  // ---- Kopf ------------------------------------------------------------------------------------
  function updateWeightButtons() {
    errBtn.setAttribute('aria-pressed', String(weight === 'error'));
    sugBtn.setAttribute('aria-pressed', String(weight === 'suggestion'));
    errBtn.classList.toggle('rk-field__weight--on', weight === 'error');
    sugBtn.classList.toggle('rk-field__weight--on', weight === 'suggestion');
  }

  function updateHead() {
    if (editing && editNumber != null) label.textContent = S.editNote.replace('{n}', String(editNumber));
    else label.textContent = S.newNote;
    chip.hidden = !shape;
    if (shape) chip.textContent = S.chip[shape.tool] ?? shape.tool;
    ta.setAttribute('aria-label', editing ? S.editNote.replace('{n}', String(editNumber ?? '')) : S.newNote);
    updateWeightButtons();
  }

  function updateChip() {
    chip.hidden = !shape;
    if (shape) chip.textContent = S.chip[shape.tool] ?? shape.tool;
  }

  // ---- Speichern --------------------------------------------------------------------------------
  function save(saveAndNext = false) {
    if (destroyed) return;
    const value = ta.value.trim();
    if (!value) { ta.focus(); return; }
    const w = weight;
    clearTimeout(draftTimer);
    clearDraft();
    text = value;
    updateMeta(false);
    onSave({ text: value, weight: w, saveAndNext });
  }

  // ---- Ereignisse --------------------------------------------------------------------------------
  errBtn.addEventListener('click', () => { weight = 'error'; updateWeightButtons(); scheduleDraft(); });
  sugBtn.addEventListener('click', () => { weight = 'suggestion'; updateWeightButtons(); scheduleDraft(); });

  ta.addEventListener('input', () => {
    text = ta.value;
    syncHeight();
    updateMeta();
    scheduleDraft();
  });

  ta.addEventListener('focus', () => {
    if (!editing) loadDraft();
    syncHeight();
  });

  ta.addEventListener('keydown', (e) => {
    const mod = e.metaKey || e.ctrlKey;
    if (mod && e.key === 'Enter') {
      e.preventDefault();
      save(e.shiftKey === true);
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      ta.blur();
      onCancel();
    }
  });

  saveBtn.addEventListener('click', () => save(false));

  window.addEventListener('resize', syncHeight);

  // ---- Schnittstelle -----------------------------------------------------------------------------
  const out = {
    root,
    get value() { return ta.value; },
    edit(note) {
      if (note) {
        editing = true;
        editNumber = note.number ?? null;
        weight = note.weight === 'suggestion' ? 'suggestion' : 'error';
        setText(String(note.text ?? ''));
        if (note.shape) shape = note.shape;
      } else {
        editing = false;
        editNumber = null;
        weight = 'error';
        shape = null;
        setText('');
      }
      clearDraft();
      updateHead();
      updateChip();
      scheduleDraft();
    },
    attach(s) {
      shape = s ?? null;
      updateHead();
      updateChip();
    },
    focus() { ta.focus(); },
    destroy() {
      destroyed = true;
      clearTimeout(draftTimer);
      window.removeEventListener('resize', syncHeight);
      root.remove();
    },
  };
  return out;
}
