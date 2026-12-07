// Fixture for the guard lexer (WP-T): a regex literal inside ${…} must not derail the lexer.
// i18n: done
export const a = (x) => `${x.replace(/[{}'"`]/g, '')} ok`;
export const b = 'Neue Folie';
export const c = (n, s) => `${n / 2} px ${s.split(/'/)[0]}`;
