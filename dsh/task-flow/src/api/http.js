import { isIP } from 'node:net';

export function writeJson(res, status, body) {
  res.writeHead(status, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' });
  res.end(JSON.stringify(body));
}

export async function readJson(req, limit = 64 * 1024) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > limit) throw new Error('body-too-large');
    chunks.push(chunk);
  }
  return chunks.length === 0 ? {} : JSON.parse(Buffer.concat(chunks).toString('utf8'));
}

function isLoopback(address) {
  if (typeof address !== 'string') return false;
  const plain = address.startsWith('::ffff:') ? address.slice(7) : address;
  return plain === '::1' || (isIP(plain) === 4 && plain.startsWith('127.'));
}

export function sameOrigin(req) {
  const host = req.headers.host;
  const origin = req.headers.origin;
  if (req.headers['sec-fetch-site'] === 'cross-site') return false;
  if (typeof origin === 'string') {
    try { return new URL(origin).host === host; } catch { return false; }
  }
  return req.headers['sec-fetch-site'] === 'same-origin';
}

export function trusted(req, connection) {
  if (connection) {
    try {
      if (typeof connection.admit === 'function') {
        const admission = connection.admit(req);
        if (admission.rejection === undefined && admission.peer !== undefined) return sameOrigin(req) || !req.headers.origin;
      }
    } catch {}
  }
  return isLoopback(req.socket?.remoteAddress) && sameOrigin(req);
}
