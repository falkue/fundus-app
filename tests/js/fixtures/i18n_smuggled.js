/**
 * Fixture for the i18n guard (tests/test_portal_i18n.py): a converted file with smuggled German texts. Never imported.
 */
// i18n: done
import { t } from '../../../portal/js/lib/i18n.js';

export const ok = t('nav.view.heute');
export const smuggled = 'Neue Folie';
export const noReason = 'Folie gelöscht';   // i18n-ignore
export const reasoned = 'Serverwert offen';   // i18n-ignore: server value
export const locale = (a, b) => a.localeCompare(b, 'de');
export const choose = (lang) => (lang === 'en' ? 1 : 2);
export const missing = t('fixture.missing.key');
export const shadow = (q) => { const t = q.trim(); return t; };
// ---- cut
export const later = 'Nach dem Schnitt';
