/**
 * Tastenmodell (review-kit): J/→ nächste, K/← vorige u. a. Callbacks.
 * Tasten werden unabhängig vom Fokus ignoriert, wenn der Fokus in input/textarea/select liegt
 * oder altKey/ctrlKey gedrückt ist. Meta (⌘) ist erlaubt – ⌘Z läuft über den App-Zustand.
 * Kein Esc zum Verlassen, kein ⌘E, keine [/] – siehe UX-CONCEPT §3.2.
 *
 * keyAction(event, { map, except }) → Tabellenschlüssel oder null (reine Funktion)
 * bindKeys(map, { except }) → unbind
 *   map:    { 'j': fn, 'ArrowRight': fn, 'meta+z': fn, '1': fn, … }   – unverschoben 'j' passt nur auf den Klartasten-Zuschlag
 *   except: keine Funktion nötig – Ausnahme-Callback (e) => bool, optional
 *   Rückgabe: die Abmeldefunktion
 */
// i18n: done

/**
 * Reine Entscheidung (ohne DOM-Bindung, testbar): welcher Eintrag der Tabelle passt auf das Tastenereignis?
 * keyAction(event, { map, except }) → der Tabellenschlüssel ('j', 'meta+z', 'ArrowRight' …) oder null.
 */
export function keyAction(e, { map = {}, except } = {}) {
  const t = e?.target;
  if (t?.closest && t.closest('input, textarea, select, [contenteditable]')) return null;
  if (e.altKey || e.ctrlKey) return null;
  if (typeof except === 'function' && except(e)) return null;
  const mods = [];
  if (e.metaKey) mods.push('meta');
  if (e.shiftKey) mods.push('shift');
  const key = typeof e.key === 'string' && e.key.length === 1 ? e.key.toLowerCase() : e.key;
  const combo = mods.length ? `${mods.join('+')}+${key}` : key;
  return Object.prototype.hasOwnProperty.call(map, combo) && typeof map[combo] === 'function' ? combo : null;
}

export function bindKeys(map, { except } = {}) {
  const onKeydown = (e) => {
    const combo = keyAction(e, { map, except });
    if (!combo) return;
    e.preventDefault();
    map[combo](e);
  };
  window.addEventListener('keydown', onKeydown);
  return () => window.removeEventListener('keydown', onKeydown);
}
