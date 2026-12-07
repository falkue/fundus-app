/**
 * Formatierer: 1’234, 2.05 TB, „vor 3 h“, Datum – in der Locale der aktiven Sprache (de-CH, en-GB; lib/i18n.js).
 * Alle Funktionen vertragen null/undefined und liefern dann „–“.
 * Wörter (Tag/Tage, vor/in) kommen aus common.time.* und fmt.*; relative Zeiten bewusst nicht über
 * Intl.RelativeTimeFormat, weil das den deutschen Wortlaut („vor 3 h“) ändern würde (PLAN §2.5, Entscheidung WP-I0).
 */
// i18n: done
import { locale, t } from './i18n.js';

const LOCALE = locale;
const nf0 = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 0 });
const nf1 = new Intl.NumberFormat(LOCALE, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const nf2 = new Intl.NumberFormat(LOCALE, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const dfDate = new Intl.DateTimeFormat(LOCALE, { day: '2-digit', month: '2-digit', year: 'numeric' });
const dfShort = new Intl.DateTimeFormat(LOCALE, { day: '2-digit', month: '2-digit' });
const dfTime = new Intl.DateTimeFormat(LOCALE, { hour: '2-digit', minute: '2-digit' });
const dfMonth = new Intl.DateTimeFormat(LOCALE, { month: 'short' });

export const DASH = '–';
const isNum = (v) => typeof v === 'number' && Number.isFinite(v);

export function int(v) { return isNum(v) ? nf0.format(v) : DASH; }
export function num1(v) { return isNum(v) ? nf1.format(v) : DASH; }
export function num2(v) { return isNum(v) ? nf2.format(v) : DASH; }
export function pct(v, digits = 0) { return isNum(v) ? `${(digits ? nf1 : nf0).format(v)} %` : DASH; }

/** Bytes → "2.05 TB" / "420 GB" / "77.6 MB" (dezimal, wie QNAP/df anzeigen). */
export function bytes(b, digits) {
  if (!isNum(b)) return DASH;
  const abs = Math.abs(b);
  const units = [[1e12, 'TB'], [1e9, 'GB'], [1e6, 'MB'], [1e3, 'kB']];
  for (const [f, u] of units) {
    if (abs >= f) {
      const v = b / f;
      const d = typeof digits === 'number' ? digits : (v >= 100 ? 0 : v >= 10 ? 1 : 2);
      return `${new Intl.NumberFormat(LOCALE, { minimumFractionDigits: d, maximumFractionDigits: d }).format(v)} ${u}`;
    }
  }
  return `${nf0.format(b)} B`;
}
/** Bytes in einer festen Einheit ohne Suffix (für Achsen). */
export function bytesIn(b, unit) {
  const f = { TB: 1e12, GB: 1e9, MB: 1e6 }[unit] ?? 1;
  return isNum(b) ? (b / f) : null;
}
export function pickByteUnit(maxBytes) {
  if (!isNum(maxBytes)) return 'GB';
  return maxBytes >= 2e12 ? 'TB' : maxBytes >= 2e9 ? 'GB' : 'MB';
}

export function parseDate(v) {
  if (!v) return null;
  const d = v instanceof Date ? v : new Date(v);
  return Number.isNaN(d.getTime()) ? null : d;
}
export function date(v) { const d = parseDate(v); return d ? dfDate.format(d) : DASH; }
export function dateShort(v) { const d = parseDate(v); return d ? dfShort.format(d) : DASH; }
export function dateTime(v) { const d = parseDate(v); return d ? `${dfDate.format(d)}, ${dfTime.format(d)}` : DASH; }
export function time(v) { const d = parseDate(v); return d ? dfTime.format(d) : DASH; }
export function month(v) { const d = parseDate(v); return d ? dfMonth.format(d) : DASH; }

/** Relative Zeit: "vor 50 min", "vor 3 h", "vor 2 Tagen", "in 25 min" (common.time.ago_* / in_*). */
export function ago(v, now = Date.now()) {
  const d = parseDate(v);
  if (!d) return DASH;
  const diffS = (now - d.getTime()) / 1000;
  const dir = diffS >= 0 ? 'ago' : 'in';
  const s = Math.abs(diffS);
  const say = (unit, n) => t(`common.time.${dir}_${unit}`, { n, count: n });
  if (s < 60) return say('seconds');
  if (s < 3600) return say('minutes', Math.round(s / 60));
  if (s < 48 * 3600) return say('hours', Math.round(s / 3600));
  if (s < 60 * 86400) return say('days', Math.round(s / 86400));
  if (s < 2 * 365 * 86400) return say('months', Math.round(s / (30.44 * 86400)));
  return say('years', Math.round(s / (365.25 * 86400)));
}
/**
 * Kurze relative Zeit für Listen: "vor 5 Min.", "vor 3 Std.", "vor 2 Tagen" (common.time.short_*); justNow: unter einer
 * Minute "gerade eben" statt "vor 0 Min.". Nimmt Zeiten mit oder ohne Zeitzone (SQLite "YYYY-MM-DD HH:MM:SS" gilt als UTC,
 * Team-Ereignisse haben +00:00). Gemeinsamer Ersatz für die ago()-Kopien in heute.js, selbstreview-start.js, lebenszyklus.js.
 */
export function agoShort(ts, { justNow = false, now = Date.now() } = {}) {
  if (!ts) return '';
  const s = String(ts);
  const ms = new Date(s.replace(' ', 'T') + (/[zZ+]/.test(s) || /[+-]\d{2}:?\d{2}$/.test(s.slice(10)) ? '' : 'Z')).getTime();
  if (!Number.isFinite(ms)) return '';
  const m = Math.max(0, Math.round((now - ms) / 60000));
  if (m < 1 && justNow) return t('common.time.just_now');
  if (m < 60) return t('common.time.short_minutes', { n: m, count: m });
  const h = Math.round(m / 60);
  if (h < 36) return t('common.time.short_hours', { n: h, count: h });
  const d = Math.round(h / 24);
  return t('common.time.short_days', { n: d, count: d });
}
/** Datum in der Locale der aktiven Sprache, Optionen wie toLocaleDateString (Ersatz für toLocaleDateString('de-CH', …)). */
export function dateLocal(v, opts) { const d = parseDate(v); return d ? d.toLocaleDateString(LOCALE, opts) : DASH; }
/** Uhrzeit in der Locale der aktiven Sprache (Ersatz für toLocaleTimeString('de-CH', …)). */
export function timeLocal(v, opts) { const d = parseDate(v); return d ? d.toLocaleTimeString(LOCALE, opts) : DASH; }
/** Zahl mit eigenen Intl-Optionen in der Locale der aktiven Sprache (Ersatz für new Intl.NumberFormat('de-CH', …)). */
export function number(v, opts) { return isNum(v) ? new Intl.NumberFormat(LOCALE, opts).format(v) : DASH; }
/** Alter in Stunden (null, wenn unbekannt). */
export function hoursSince(v, now = Date.now()) {
  const d = parseDate(v);
  return d ? (now - d.getTime()) / 3.6e6 : null;
}

/** Dauer aus Sekunden: "82 Tage", "3 h 12 min". */
export function duration(sec) {
  if (!isNum(sec)) return DASH;
  if (sec >= 2 * 86400) return t('fmt.duration.days', { n: nf0.format(Math.floor(sec / 86400)) });
  if (sec >= 86400) return t('fmt.duration.day_hours', { h: Math.floor((sec % 86400) / 3600) });
  if (sec >= 3600) return t('fmt.duration.hours_minutes', { h: Math.floor(sec / 3600), m: Math.floor((sec % 3600) / 60) });
  return t('fmt.duration.minutes', { m: Math.floor(sec / 60) });
}
/** Stunden als lesbare Dauer: 18.3 → "18 h", 150 → "6.3 Tage", 0.6 → "36 min". */
export function hours(h) {
  if (!isNum(h)) return DASH;
  if (h < 1) return t('fmt.hours.minutes', { n: Math.round(h * 60) });
  if (h < 48) return t('fmt.hours.hours', { n: nf1.format(h).replace(/\.0$/, '') });
  return t('fmt.hours.days', { n: nf1.format(h / 24).replace(/\.0$/, '') });
}
/** Tage: 955 → "955 Tage", -1237 → "seit 1’237 Tagen". */
export function days(d) {
  if (!isNum(d)) return DASH;
  if (d < 0) return t('fmt.days.since', { n: nf0.format(-d) });
  if (d === 0) return t('common.time.today');
  return t('fmt.days.in', { n: nf0.format(d) });
}
export function temp(c) { return isNum(c) ? `${nf0.format(c)} °C` : DASH; }
export function load(v) { return isNum(v) ? nf2.format(v) : DASH; }
export function or(v, fallback = DASH) { return v === null || v === undefined || v === '' ? fallback : String(v); }
