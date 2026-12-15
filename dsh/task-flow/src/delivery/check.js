import { spawn } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { createWriteStream } from 'node:fs';
import { mkdir, rename } from 'node:fs/promises';
import { dirname } from 'node:path';
import { childEnv } from '../sources/runner.js';

const TAIL_MAX = 2048;

// 检查命令输出整段写日志（临时文件再改名），库里只留路径、字节数、sha256 与末尾
export async function runCheck({ command, cwd, logPath, timeoutMs = 600000, env = {}, signal }) {
  signal?.throwIfAborted();
  await mkdir(dirname(logPath), { recursive: true });
  signal?.throwIfAborted();
  const temp = logPath + '.tmp-' + randomUUID();
  const out = createWriteStream(temp, { flags: 'wx', mode: 0o600 });
  const hash = createHash('sha256');
  let bytes = 0;
  let tail = Buffer.alloc(0);
  const startedAt = new Date();
  const result = await new Promise((resolve) => {
    let timedOut = false;
    let spawnError;
    const child = spawn('bash', ['-c', command], { cwd, env: { ...childEnv(), ...env }, stdio: ['ignore', 'pipe', 'pipe'], detached: true });
    const abort = () => {
      if (child.pid) {
        try { process.kill(-child.pid, 'SIGKILL'); } catch { child.kill('SIGKILL'); }
      }
    };
    signal?.addEventListener('abort', abort, { once: true });
    const timer = setTimeout(() => { timedOut = true; abort(); }, timeoutMs);
    const onData = (chunk) => {
      bytes += chunk.length;
      hash.update(chunk);
      out.write(chunk);
      tail = Buffer.concat([tail, chunk]).subarray(-TAIL_MAX);
    };
    child.stdout.on('data', onData);
    child.stderr.on('data', onData);
    child.on('error', (error) => { spawnError = error; });
    child.on('close', (exitCode) => {
      clearTimeout(timer);
      signal?.removeEventListener('abort', abort);
      resolve({ exitCode: timedOut || spawnError ? null : exitCode, timedOut, spawnError });
    });
  });
  await new Promise((resolve, reject) => out.end((error) => (error ? reject(error) : resolve())));
  await rename(temp, logPath);
  return {
    exitCode: result.exitCode, timedOut: result.timedOut, spawnError: result.spawnError?.message ?? null,
    log: { path: logPath, bytes, sha256: hash.digest('hex') }, tail: tail.toString('utf8'), startedAt, endedAt: new Date(),
  };
}
