// Gemeinsamer Wortschatz aller Bereiche (WP-I0; PLAN §2.3). Pakete verwenden diese Schlüssel, wenn der Text byte-gleich
// ist, und legen hier nichts an. Plural-Objekte wählen über Intl.PluralRules (vars.count, sonst vars.n).
export default {
  // Aktionen
  'common.action.save': 'Speichern',
  'common.action.cancel': 'Abbrechen',
  'common.action.close': 'Schliessen',
  'common.action.delete': 'Löschen',
  'common.action.edit': 'Bearbeiten',
  'common.action.copy': 'Kopieren',
  'common.action.open': 'Öffnen',
  'common.action.back': 'Zurück',
  'common.action.next': 'Weiter',
  'common.action.retry': 'Erneut versuchen',
  'common.action.undo': 'Rückgängig',
  'common.action.search': 'Suchen',
  'common.action.filter': 'Filtern',
  'common.action.more': 'Mehr',
  'common.action.yes': 'Ja',
  'common.action.no': 'Nein',
  'common.action.rename': 'Umbenennen …',
  'common.action.restore': 'Wiederherstellen',
  'common.action.reload': 'Neu laden',

  // Mengen
  'common.count.slides': { one: '{n} Folie', other: '{n} Folien' },
  'common.count.projects': { one: '{n} Projekt', other: '{n} Projekte' },
  'common.count.sets': { one: '{n} Foliensatz', other: '{n} Foliensätze' },
  'common.count.versions': { one: '{n} Version', other: '{n} Versionen' },
  'common.count.datasets': { one: '{n} Datensatz', other: '{n} Datensätze' },
  'common.count.items': { one: '{n} Punkt', other: '{n} Punkte' },
  'common.count.days': { one: '{n} Tag', other: '{n} Tage' },
  'common.count.hours': { one: '{n} Stunde', other: '{n} Stunden' },
  'common.count.minutes': { one: '{n} Minute', other: '{n} Minuten' },
  'common.count.files': { one: '{n} Datei', other: '{n} Dateien' },
  'common.count.rows': { one: '{n} Zeile', other: '{n} Zeilen' },
  'common.count.columns': { one: '{n} Spalte', other: '{n} Spalten' },
  'common.count.notes': { one: '{n} Notiz', other: '{n} Notizen' },
  'common.count.sources': { one: '{n} Quelle', other: '{n} Quellen' },

  // Prüfstand einer Folie (reviews.STAGE_LABEL)
  'common.stage.not_needed': 'keine Quellen nötig',
  'common.stage.no_sources': 'Quellen fehlen',
  'common.stage.unchecked': 'ungeprüft',
  'common.stage.changed': 'seit Prüfung geändert',
  'common.stage.open': 'offene Punkte',
  'common.stage.incorporated': 'eingearbeitet',
  'common.stage.checked': 'geprüft',
  'common.stage.confirmed': 'bestätigt',
  'common.stage.verified': 'verifiziert',
  // Prüfstand als Symbol (views/stage-icons.js, Schlüssel STAGE_KEYS)
  'common.stage_icon.conf': 'Verwendbar – von einer Person bestätigt',
  'common.stage_icon.ok': 'Verwendbar – geprüft',
  'common.stage_icon.old': 'Geändert – geprüfte Fassung liegt bereit',
  'common.stage_icon.open': 'Offene Fehler',
  'common.stage_icon.dec': 'Wartet auf deine Entscheidung',
  'common.stage_icon.un': 'Noch ungeprüft',
  'common.stage_icon.nosrc': 'Zahlen ohne Quelle',
  'common.stage_icon.na': 'Braucht keine Prüfung',

  // Status eines Feedback-Punkts (wie die Review-App, s_*)
  'common.status.open': 'offen',
  'common.status.in_progress': 'in Arbeit',
  'common.status.incorporated': 'eingearbeitet',
  'common.status.answered': 'beantwortet',
  'common.status.declined': 'zurückgewiesen',
  'common.status.decision': 'in Klärung',
  'common.status.recorded': 'erfasst',
  // status line of the sidebar (ctx.setStatus) and connection badges
  'common.conn.connected': 'verbunden',
  'common.conn.connected_with': 'verbunden · {what}',
  'common.conn.not_connected': 'nicht verbunden',

  // Urteile im Selbst-Review (Tasten 1/2/3)
  'common.verdict.keep': 'Passt',
  'common.verdict.revise': 'Überarbeiten',
  'common.verdict.cut': 'Streichen',

  // Gewicht einer Notiz
  'common.weight.error': 'Fehler',
  'common.weight.suggestion': 'Anregung',

  // Sichtbarkeit
  'common.visibility.internal': 'intern',
  'common.visibility.public': 'öffentlich',

  // Arten von Belegen (Fundus-Arten observation, fact …)
  'common.kind.observation': 'Zahl',
  'common.kind.fact': 'Fakt',
  'common.kind.quote': 'Zitat',
  'common.kind.study': 'Studie',
  'common.kind.practice': 'Praxis',
  'common.kind.forecast': 'Prognose',

  // Zeit (fmt.ago, fmt.agoShort; Wortlaut wie vor 0.3.8)
  'common.time.ago_seconds': 'vor weniger als 1 min',
  'common.time.ago_minutes': 'vor {n} min',
  'common.time.ago_hours': 'vor {n} h',
  'common.time.ago_days': { one: 'vor {n} Tag', other: 'vor {n} Tagen' },
  'common.time.ago_months': { one: 'vor {n} Monat', other: 'vor {n} Monaten' },
  'common.time.ago_years': { one: 'vor {n} Jahr', other: 'vor {n} Jahren' },
  'common.time.in_seconds': 'in weniger als 1 min',
  'common.time.in_minutes': 'in {n} min',
  'common.time.in_hours': 'in {n} h',
  'common.time.in_days': { one: 'in {n} Tag', other: 'in {n} Tagen' },
  'common.time.in_months': { one: 'in {n} Monat', other: 'in {n} Monaten' },
  'common.time.in_years': { one: 'in {n} Jahr', other: 'in {n} Jahren' },
  'common.time.short_minutes': 'vor {n} Min.',
  'common.time.short_hours': 'vor {n} Std.',
  'common.time.short_days': { one: 'vor {n} Tag', other: 'vor {n} Tagen' },
  'common.time.just_now': 'gerade eben',
  'common.time.today': 'heute',
  'common.time.yesterday': 'gestern',
  'common.time.today_at': 'heute {time}',
  'common.time.yesterday_at': 'gestern {time}',

  // Fehlerrahmen: {msg} ist die Meldung des Servers
  'common.error.not_loadable': 'Nicht ladbar: {msg}',
  'common.error.not_saved': 'Nicht gespeichert: {msg}',
  'common.error.not_deleted': 'Nicht gelöscht: {msg}',
  'common.error.not_restored': 'Nicht wiederhergestellt: {msg}',
  'common.error.not_renamed': 'Nicht umbenannt: {msg}',
  'common.error.failed': 'Fehler: {msg}',

  // Sortierung (lib/sort.js)
  'common.sort.name_asc': 'A–Z',
  'common.sort.name_desc': 'Z–A',
  'common.sort.created_desc': 'Neueste zuerst',
  'common.sort.created_asc': 'Älteste zuerst',

  // Bausteine aus lib/dom.js
  'common.confirm.title': 'Sicher?',
  'common.chart.chart': 'Grafik',
  'common.chart.table': 'Tabelle',
  'common.chart.mode': 'Darstellung',
  'common.label.choice': 'Auswahl',
  'common.empty.no_data': 'Keine Daten',
  'common.fullscreen.title': 'Vollbild (Taste F)',
  'common.fullscreen.enter': 'Vollbild',
  'common.fullscreen.exit': 'Verkleinern',
};
