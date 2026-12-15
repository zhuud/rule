const FIELDS = [
  { name: 'minute', min: 0, max: 59 },
  { name: 'hour', min: 0, max: 23 },
  { name: 'dayOfMonth', min: 1, max: 31 },
  { name: 'month', min: 1, max: 12 },
  { name: 'dayOfWeek', min: 0, max: 7 },
];

export class CronError extends Error {}

function parseField(text, { name, min, max }) {
  const values = new Set();
  for (const part of text.split(',')) {
    const match = /^(\*|(\d+)(?:-(\d+))?)(?:\/(\d+))?$/.exec(part);
    if (!match) throw new CronError('invalid cron ' + name + ': ' + part);
    const step = match[4] === undefined ? 1 : Number(match[4]);
    const from = match[1] === '*' ? min : Number(match[2]);
    const to = match[1] === '*' ? max : match[3] === undefined ? (match[4] === undefined ? from : max) : Number(match[3]);
    if (step < 1 || from < min || to > max || from > to) throw new CronError('cron ' + name + ' out of range: ' + part);
    for (let value = from; value <= to; value += step) values.add(name === 'dayOfWeek' && value === 7 ? 0 : value);
  }
  return { values, any: text === '*' };
}

export function parseCron(expression) {
  const parts = String(expression ?? '').trim().split(/\s+/);
  if (parts.length !== 5) throw new CronError('cron needs five fields: minute hour day-of-month month day-of-week');
  const [minute, hour, dayOfMonth, month, dayOfWeek] = parts.map((part, index) => parseField(part, FIELDS[index]));
  return { minute, hour, dayOfMonth, month, dayOfWeek };
}

export function assertTimeZone(timeZone) {
  try {
    new Intl.DateTimeFormat('en-US', { timeZone }).format(0);
    return timeZone;
  } catch {
    throw new CronError('unknown time zone: ' + timeZone);
  }
}

const formatters = new Map();
function wallClock(ms, timeZone) {
  let format = formatters.get(timeZone);
  if (!format) {
    format = new Intl.DateTimeFormat('en-US', { timeZone, hourCycle: 'h23', year: 'numeric', month: 'numeric', day: 'numeric', hour: 'numeric', minute: 'numeric', second: 'numeric' });
    formatters.set(timeZone, format);
  }
  const parts = Object.fromEntries(format.formatToParts(ms).filter((part) => part.type !== 'literal').map((part) => [part.type, Number(part.value)]));
  return parts;
}

export function zonedToUtc({ year, month, day, hour, minute }, timeZone) {
  const naive = Date.UTC(year, month - 1, day, hour, minute);
  let guess = naive;
  for (let i = 0; i < 3; i += 1) {
    const wall = wallClock(guess, timeZone);
    const offset = Date.UTC(wall.year, wall.month - 1, wall.day, wall.hour, wall.minute, wall.second) - guess;
    guess = naive - offset;
  }
  const check = wallClock(guess, timeZone);
  return check.hour === hour && check.minute === minute && check.day === day ? guess : undefined;
}

export function localDayStart(ms, timeZone) {
  const wall = wallClock(ms, timeZone);
  return zonedToUtc({ year: wall.year, month: wall.month, day: wall.day, hour: 0, minute: 0 }, timeZone)
    ?? zonedToUtc({ year: wall.year, month: wall.month, day: wall.day, hour: 1, minute: 0 }, timeZone);
}

export function nextCron(expression, timeZone, after) {
  const cron = typeof expression === 'string' ? parseCron(expression) : expression;
  const afterMs = after instanceof Date ? after.getTime() : after;
  const start = wallClock(afterMs, timeZone);
  const hours = [...cron.hour.values].sort((a, b) => a - b);
  const minutes = [...cron.minute.values].sort((a, b) => a - b);
  for (let offset = 0; offset < 366 * 5; offset += 1) {
    const date = new Date(Date.UTC(start.year, start.month - 1, start.day + offset));
    const day = { year: date.getUTCFullYear(), month: date.getUTCMonth() + 1, day: date.getUTCDate(), weekday: date.getUTCDay() };
    if (!cron.month.values.has(day.month)) continue;
    const domHit = cron.dayOfMonth.values.has(day.day);
    const dowHit = cron.dayOfWeek.values.has(day.weekday);
    const dayHit = cron.dayOfMonth.any || cron.dayOfWeek.any ? domHit && dowHit : domHit || dowHit;
    if (!dayHit) continue;
    for (const hour of hours) {
      for (const minute of minutes) {
        const ms = zonedToUtc({ ...day, hour, minute }, timeZone);
        if (ms !== undefined && ms > afterMs) return new Date(ms);
      }
    }
  }
  return null;
}
