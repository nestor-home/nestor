/** Dates and times in the active locale (Intl), in the browser's timezone. */
import { activeLocale, tr } from "@/i18n/runtime";

const format = (options: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat(activeLocale(), options);

/** `14:05:12`: the clock of a log line, always 24 h so columns line up. */
export function clock(iso: string): string {
  return format({ hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }).format(new Date(iso));
}

/** `14:05` */
export function hourMinute(iso: string): string {
  return format({ hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(new Date(iso));
}

/** `today 14:05`, `yesterday 09:12`, `28 Oct 09:12`, `28 Oct 2025 09:12`. */
export function moment(iso: string, now: Date = new Date()): string {
  const at = new Date(iso);
  const time = hourMinute(iso);
  if (sameDay(at, now)) return tr("time-today", { time });
  if (sameDay(at, yesterdayOf(now))) return tr("time-yesterday", { time });
  const day = format({
    day: "numeric",
    month: "short",
    ...(at.getFullYear() === now.getFullYear() ? {} : { year: "numeric" }),
  }).format(at);
  return tr("time-day", { day, time });
}

/** When a thread picks up again: `today 19:26`, `yesterday 09:12`, `Tuesday 09:12` within the week, else `moment`. */
export function stamp(iso: string, now: Date = new Date()): string {
  const days = daysBefore(iso, now);
  if (days < 2 || days > 6) return moment(iso, now);
  return tr("time-day", { day: format({ weekday: "long" }).format(new Date(iso)), time: hourMinute(iso) });
}

/** The heading of a day in the journal: `today`, `yesterday`, `Tuesday 28 October`. */
export function dayLabel(iso: string, now: Date = new Date()): string {
  const at = new Date(iso);
  if (sameDay(at, now)) return tr("day-today");
  if (sameDay(at, yesterdayOf(now))) return tr("day-yesterday");
  return format({
    weekday: "long",
    day: "numeric",
    month: "long",
    ...(at.getFullYear() === now.getFullYear() ? {} : { year: "numeric" }),
  }).format(at);
}

/** `Tuesday 28 October`: the date that heads a day. */
export function longDate(at: Date): string {
  return format({ weekday: "long", day: "numeric", month: "long" }).format(at);
}

/** The day of what comes next, short enough for a column: `today`, else `Tue 28 Oct`. */
export function agendaDay(iso: string, now: Date = new Date()): string {
  const at = new Date(iso);
  if (sameDay(at, now)) return tr("day-today");
  return format({ weekday: "short", day: "numeric", month: "short" }).format(at);
}

/** `3 Nov 2026`: a calendar day (`YYYY-MM-DD`), as written, whatever the timezone. */
export function calendarDay(day: string): string {
  return format({ day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }).format(
    new Date(`${day}T00:00:00Z`),
  );
}

/** `4 min 05 s` until `end` (an instant, or milliseconds since the epoch), never negative. */
export function remaining(end: string | number, now: Date = new Date()): string {
  const seconds = Math.max(0, Math.round((new Date(end).getTime() - now.getTime()) / 1000));
  return tr("remaining", { minutes: Math.floor(seconds / 60), seconds: String(seconds % 60).padStart(2, "0") });
}

/** How many calendar days `iso` is before `now`, in local time: 0 today, 1 yesterday (a DST day counts as one). */
export function daysBefore(iso: string, now: Date = new Date()): number {
  const day = (d: Date) => Date.UTC(d.getFullYear(), d.getMonth(), d.getDate());
  return Math.round((day(now) - day(new Date(iso))) / 86_400_000);
}

function yesterdayOf(now: Date): Date {
  const d = new Date(now);
  d.setDate(now.getDate() - 1);
  return d;
}

function sameDay(a: Date, b: Date): boolean {
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
}

/** Midnight today, local time, as ISO. */
export function startOfToday(): string {
  const d = new Date();
  d.setHours(0, 0, 0, 0);
  return d.toISOString();
}
