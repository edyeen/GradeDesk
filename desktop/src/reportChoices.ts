const key = 'gradedesk.report.printOptionCounts';

export function readChoicePreference() {
  try { return localStorage.getItem(key) !== 'false'; } catch { return true; }
}

export function saveChoicePreference(checked: boolean) {
  try { localStorage.setItem(key, String(checked)); } catch { /* 当前窗口仍可使用。 */ }
}
