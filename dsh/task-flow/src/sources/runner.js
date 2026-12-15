import { spawn } from 'node:child_process';

export class SourceError extends Error {
  constructor(code, message = code, detail = {}) {
    super(message);
    this.code = code;
    this.detail = detail;
  }
}

export const MiB = 1 << 20;
const STDERR_MAX = 64 * 1024;
const ENV_KEYS = ['HOME', 'PATH', 'LANG', 'LC_ALL', 'TMPDIR', 'USER'];

export const childEnv = (env = process.env) => Object.fromEntries(ENV_KEYS.filter((key) => env[key] !== undefined).map((key) => [key, env[key]]));

export function runTrusted({ file, args, timeoutMs, maxOutputBytes = MiB, env = childEnv(), signal }) {
  signal?.throwIfAborted();
  return new Promise((resolve) => {
    const out = [];
    const err = [];
    let outBytes = 0;
    let errBytes = 0;
    let overflow = false;
    let timedOut = false;
    let spawnError;
    const child = spawn(file, args, { env, stdio: ['ignore', 'pipe', 'pipe'], shell: false });
    const abort = () => child.kill('SIGKILL');
    signal?.addEventListener('abort', abort, { once: true });
    const timer = setTimeout(() => { timedOut = true; abort(); }, timeoutMs);
    child.stdout.on('data', (chunk) => {
      outBytes += chunk.length;
      if (outBytes > maxOutputBytes) { overflow = true; child.kill('SIGKILL'); } else out.push(chunk);
    });
    child.stderr.on('data', (chunk) => {
      if (errBytes < STDERR_MAX) err.push(chunk.subarray(0, STDERR_MAX - errBytes));
      errBytes += chunk.length;
    });
    child.on('error', (error) => { spawnError = error; });
    child.on('close', (exitCode, childSignal) => {
      clearTimeout(timer);
      signal?.removeEventListener('abort', abort);
      resolve({ exitCode, signal: childSignal, timedOut, overflow, spawnError, stdout: Buffer.concat(out).toString('utf8'), stderr: Buffer.concat(err).toString('utf8') });
    });
  });
}

export function parseJson(text) {
  try { return JSON.parse(text); } catch { return undefined; }
}

export function assertRan(result, label) {
  if (result.spawnError) throw new SourceError('SPAWN_FAILED', label + ' 无法启动：' + result.spawnError.message);
  if (result.timedOut) throw new SourceError('TIMEOUT', label + ' 超时，整批丢弃');
  if (result.overflow) throw new SourceError('OUTPUT_LIMIT', label + ' 输出超过上限，整批丢弃');
}
