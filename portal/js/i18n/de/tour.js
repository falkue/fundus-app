// Bereich „tour“ (WP-T): Bedienelemente der „Was ist neu“-Tour (lib/tour.js). Die Schritte selbst stehen je Release in
// portal/whatsnew/<version>.json mit Sprachfeldern ({de, en, …}).
export default {
  'tour.action.later': 'Später',
  'tour.action.start': 'Tour starten (1 Min.)',
  'tour.action.done': 'Fertig',
  'tour.action.skip': 'Überspringen',
  'tour.pop.kicker': 'Neu in {ver}',
  'tour.pop.count': '{k} von {n}',
  'tour.welcome.title': 'Fundus {ver} ist da',
  // Deutsch seit 0.3.6 immer im Plural (byte-gleich, PLAN §1); erscheint nur ohne welcome.text im JSON
  'tour.welcome.text': { one: '{n} Neuerungen, in einer Minute gezeigt.', other: '{n} Neuerungen, in einer Minute gezeigt.' },
};
