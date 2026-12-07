/**
 * Ansicht „Datensätze“ (#daten): Datenkatalog und Archiv der grossen Tabellen in Fundus (fundus/datasets.py).
 * Drei Reiter – Katalog (suchen, Facetten, Karten oder Tabelle), Abdeckung (Thema × Region, Zeiträume), Archiv
 * (Prüfsummen, Lebenszyklus, Referenzen, Speicher) – und der Steckbrief eines Datensatzes (#daten?d=<slug>).
 * Hash: #daten?tab=katalog|abdeckung|archiv, Filter und Suche ebenfalls im Hash (Links funktionieren).
 * Daten: GET /api/datasets/catalog, /api/datasets/<id>; Einzelheiten in daten-katalog.js, daten-abdeckung.js,
 * daten-archiv.js, daten-detail.js, gemeinsame Bausteine in daten-lib.js.
 */
// i18n: done
import { el, segmented } from '../lib/dom.js';
import { t } from '../lib/i18n.js';
import { hp, uploadDialog } from './daten-lib.js';
import * as katalog from './daten-katalog.js';
import * as abdeckung from './daten-abdeckung.js';
import * as archiv from './daten-archiv.js';
import * as detail from './daten-detail.js';

const TABS = [
  { value: 'katalog', label: t('daten.tabs.catalogue'), view: katalog, title: t('daten.tabs.catalogue_title'), accent: t('daten.tabs.catalogue_accent'),
    lede: t('daten.tabs.catalogue_lede') },
  { value: 'abdeckung', label: t('daten.tabs.coverage'), view: abdeckung, title: t('daten.tabs.coverage_title'), accent: t('daten.tabs.coverage_accent'),
    lede: t('daten.tabs.coverage_lede') },
  { value: 'archiv', label: t('daten.tabs.archive'), view: archiv, title: t('daten.tabs.archive_title'), accent: t('daten.tabs.archive_accent'),
    lede: t('daten.tabs.archive_lede') }];

export function render(root, ctx) {
  let alive = true;
  const isAlive = () => alive;
  const ref = hp().get('d');
  if (ref) {
    detail.render(root, ctx, ref, isAlive);
    return () => { alive = false; };
  }
  const tab = TABS.find((x) => x.value === hp().get('tab')) ?? TABS[0];
  const up = el('button.btn.btn--primary', { type: 'button' }, t('daten.upload.open'));
  up.addEventListener('click', () => uploadDialog(ctx, null, (r) => { location.hash = `#daten?d=${r.slug}`; }));
  const tabs = segmented(TABS.map(({ value, label }) => ({ value, label })), tab.value,
    (v) => { location.hash = v === 'katalog' ? '#daten' : `#daten?tab=${v}`; }, t('daten.tabs.aria'));
  tabs.el.classList.add('dk-tabs');
  // 0.3: Kopf eine Zeile (Titel, Reiter, Hochladen); der Einordnungssatz nur ausserhalb des Katalogs
  root.append(el('div.bl-head.dk-head', el('h1', { title: tab.lede }, t('daten.page.title')), tabs.el, el('span.bl-grow'), up));
  if (tab.value !== 'katalog') root.append(el('p.small.muted.dk-lede', tab.lede));
  root.closest('.main__inner')?.classList.add('main__inner--wide');
  const body = el('div.dk-body');
  root.append(body);
  tab.view.render(body, ctx, isAlive);
  return () => { alive = false; root.closest('.main__inner')?.classList.remove('main__inner--wide'); };
}
