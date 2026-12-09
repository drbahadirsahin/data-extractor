// Dates as people type them ("14.03.2025") and as REDCap stores them ("2025-03-14").
// No imports, so tests can load this file on its own.

const pad = (n) => String(n).padStart(2, "0");

export const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;
export const MONTHS = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"];
export const WEEKDAYS = ["Pt", "Sa", "Ça", "Pe", "Cu", "Ct", "Pz"];

/** The ISO date for a real calendar day, or null (31.02, month 13, year 25...). */
export function isoDate(y, m, d) {
  if (y < 1800 || y > 2200 || m < 1 || m > 12 || d < 1) return null;
  const days = new Date(Date.UTC(y, m, 0)).getUTCDate();
  return d > days ? null : `${y}-${pad(m)}-${pad(d)}`;
}

/**
 * What a typed date means: "" for an empty field, the ISO date, or null when the text is
 * not a whole date yet. Takes 14.03.2025, 14/3/2025, 14-03-2025, 14 03 2025, 14032025 and
 * 2025-03-14. Two-digit years are refused: 14.03.50 could be 1950 or 2050.
 */
export function parseDate(text) {
  const s = String(text ?? "").trim();
  if (!s) return "";
  let m = s.match(/^(\d{1,2})[.\/\- ](\d{1,2})[.\/\- ](\d{4})$/);
  if (m) return isoDate(+m[3], +m[2], +m[1]);
  m = s.match(/^(\d{2})(\d{2})(\d{4})$/);
  if (m) return isoDate(+m[3], +m[2], +m[1]);
  m = s.match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);
  if (m) return isoDate(+m[1], +m[2], +m[3]);
  return null;
}

/** "2025-03-14" as "14.03.2025"; anything else as it is. */
export const showDate = (value) => {
  const s = String(value ?? "");
  return ISO_DATE.test(s) ? `${s.slice(8, 10)}.${s.slice(5, 7)}.${s.slice(0, 4)}` : s;
};

/** "HH:MM" (or "HH:MM:SS" with seconds), "" for an empty field, null when not a time. */
export function parseTime(text, seconds = false) {
  const s = String(text ?? "").trim();
  if (!s) return "";
  const m = s.match(/^(\d{1,2})[:.]?(\d{2})(?:[:.]?(\d{2}))?$/);
  if (!m) return null;
  const h = +m[1], mi = +m[2], se = m[3] == null ? 0 : +m[3];
  if (h > 23 || mi > 59 || se > 59) return null;
  return seconds ? `${pad(h)}:${pad(mi)}:${pad(se)}` : `${pad(h)}:${pad(mi)}`;
}

/**
 * While typing at the end of the field: put the separator in after day and month ("14" ->
 * "14.", "14.03" -> "14.03.") or hours and minutes, and drop one typed right after it.
 */
export function autoSeparate(text, kind = "date", seconds = false) {
  const sep = kind === "date" ? "." : ":";
  if (/[.\/\-: ][.\/\-: ]$/.test(text)) return text.slice(0, -1);
  if (kind === "date") return /^\d{2}$/.test(text) || /^\d{1,2}\.\d{2}$/.test(text) ? text + sep : text;
  return /^\d{2}$/.test(text) || (seconds && /^\d{1,2}:\d{2}$/.test(text)) ? text + sep : text;
}

/** The 6 weeks shown for a month, Monday first, with the days of the months around it. */
export function monthGrid(y, m) {
  const first = new Date(Date.UTC(y, m - 1, 1));
  const start = Date.UTC(y, m - 1, 1 - ((first.getUTCDay() + 6) % 7));
  return Array.from({ length: 42 }, (_, i) => {
    const day = new Date(start + i * 86400000);
    return { iso: day.toISOString().slice(0, 10), day: day.getUTCDate(), inMonth: day.getUTCMonth() === m - 1 };
  });
}

export function todayIso() {
  const t = new Date();
  return `${t.getFullYear()}-${pad(t.getMonth() + 1)}-${pad(t.getDate())}`;
}

/** The month a calendar opens on: the date's own, else this month. */
export function monthOf(iso) {
  const s = ISO_DATE.test(iso || "") ? iso : todayIso();
  return { y: +s.slice(0, 4), m: +s.slice(5, 7) };
}
