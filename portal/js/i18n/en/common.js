// Shared vocabulary of all areas (WP-I0; PLAN §2.3). British English, glossary in ../glossary.json.
export default {
  // Actions
  'common.action.save': 'Save',
  'common.action.cancel': 'Cancel',
  'common.action.close': 'Close',
  'common.action.delete': 'Delete',
  'common.action.edit': 'Edit',
  'common.action.copy': 'Copy',
  'common.action.open': 'Open',
  'common.action.back': 'Back',
  'common.action.next': 'Next',
  'common.action.retry': 'Try again',
  'common.action.undo': 'Undo',
  'common.action.search': 'Search',
  'common.action.filter': 'Filter',
  'common.action.more': 'More',
  'common.action.yes': 'Yes',
  'common.action.no': 'No',
  'common.action.rename': 'Rename …',
  'common.action.restore': 'Restore',
  'common.action.reload': 'Reload',

  // Counts
  'common.count.slides': { one: '{n} slide', other: '{n} slides' },
  'common.count.projects': { one: '{n} project', other: '{n} projects' },
  'common.count.sets': { one: '{n} slide set', other: '{n} slide sets' },
  'common.count.versions': { one: '{n} version', other: '{n} versions' },
  'common.count.datasets': { one: '{n} dataset', other: '{n} datasets' },
  'common.count.items': { one: '{n} item', other: '{n} items' },
  'common.count.days': { one: '{n} day', other: '{n} days' },
  'common.count.hours': { one: '{n} hour', other: '{n} hours' },
  'common.count.minutes': { one: '{n} minute', other: '{n} minutes' },
  'common.count.files': { one: '{n} file', other: '{n} files' },
  'common.count.rows': { one: '{n} row', other: '{n} rows' },
  'common.count.columns': { one: '{n} column', other: '{n} columns' },
  'common.count.notes': { one: '{n} note', other: '{n} notes' },
  'common.count.sources': { one: '{n} source', other: '{n} sources' },

  // Verification stage of a slide
  'common.stage.not_needed': 'no sources needed',
  'common.stage.no_sources': 'sources missing',
  'common.stage.unchecked': 'unchecked',
  'common.stage.changed': 'changed since review',
  'common.stage.open': 'open items',
  'common.stage.incorporated': 'incorporated',
  'common.stage.checked': 'checked',
  'common.stage.confirmed': 'confirmed',
  'common.stage.verified': 'verified',
  'common.stage_icon.conf': 'Ready to use – confirmed by a person',
  'common.stage_icon.ok': 'Ready to use – checked',
  'common.stage_icon.old': 'Changed – checked version available',
  'common.stage_icon.open': 'Open errors',
  'common.stage_icon.dec': 'Waiting for your decision',
  'common.stage_icon.un': 'Not yet checked',
  'common.stage_icon.nosrc': 'Numbers without a source',
  'common.stage_icon.na': 'Needs no review',

  // Status of a feedback item (as in the review app)
  'common.status.open': 'open',
  'common.status.in_progress': 'in progress',
  'common.status.incorporated': 'incorporated',
  'common.status.answered': 'answered',
  'common.status.declined': 'declined',
  'common.status.decision': 'under discussion',
  'common.status.recorded': 'recorded',
  // status line of the sidebar (ctx.setStatus) and connection badges
  'common.conn.connected': 'connected',
  'common.conn.connected_with': 'connected · {what}',
  'common.conn.not_connected': 'not connected',

  // Self-review verdicts (keys 1/2/3)
  'common.verdict.keep': 'Keep',
  'common.verdict.revise': 'Revise',
  'common.verdict.cut': 'Cut',

  // Weight of a note
  'common.weight.error': 'Error',
  'common.weight.suggestion': 'Suggestion',

  // Visibility
  'common.visibility.internal': 'internal',
  'common.visibility.public': 'public',

  // Kinds of evidence items
  'common.kind.observation': 'Figure',
  'common.kind.fact': 'Fact',
  'common.kind.quote': 'Quote',
  'common.kind.study': 'Study',
  'common.kind.practice': 'Practice',
  'common.kind.forecast': 'Forecast',

  // Time
  'common.time.ago_seconds': 'less than 1 min ago',
  'common.time.ago_minutes': '{n} min ago',
  'common.time.ago_hours': '{n} h ago',
  'common.time.ago_days': { one: '{n} day ago', other: '{n} days ago' },
  'common.time.ago_months': { one: '{n} month ago', other: '{n} months ago' },
  'common.time.ago_years': { one: '{n} year ago', other: '{n} years ago' },
  'common.time.in_seconds': 'in less than 1 min',
  'common.time.in_minutes': 'in {n} min',
  'common.time.in_hours': 'in {n} h',
  'common.time.in_days': { one: 'in {n} day', other: 'in {n} days' },
  'common.time.in_months': { one: 'in {n} month', other: 'in {n} months' },
  'common.time.in_years': { one: 'in {n} year', other: 'in {n} years' },
  'common.time.short_minutes': '{n} min ago',
  'common.time.short_hours': '{n} h ago',
  'common.time.short_days': { one: '{n} day ago', other: '{n} days ago' },
  'common.time.just_now': 'just now',
  'common.time.today': 'today',
  'common.time.yesterday': 'yesterday',
  'common.time.today_at': 'today {time}',
  'common.time.yesterday_at': 'yesterday {time}',

  // Error frames: {msg} is the server's message
  'common.error.not_loadable': 'Could not load: {msg}',
  'common.error.not_saved': 'Not saved: {msg}',
  'common.error.not_deleted': 'Not deleted: {msg}',
  'common.error.not_restored': 'Not restored: {msg}',
  'common.error.not_renamed': 'Not renamed: {msg}',
  'common.error.failed': 'Error: {msg}',

  // Sorting
  'common.sort.name_asc': 'A–Z',
  'common.sort.name_desc': 'Z–A',
  'common.sort.created_desc': 'Newest first',
  'common.sort.created_asc': 'Oldest first',

  // Building blocks of lib/dom.js
  'common.confirm.title': 'Are you sure?',
  'common.chart.chart': 'Chart',
  'common.chart.table': 'Table',
  'common.chart.mode': 'View',
  'common.label.choice': 'Choice',
  'common.empty.no_data': 'No data',
  'common.fullscreen.title': 'Full screen (key F)',
  'common.fullscreen.enter': 'Full screen',
  'common.fullscreen.exit': 'Exit full screen',
};
