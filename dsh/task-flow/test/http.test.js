import assert from 'node:assert/strict';
import { test } from 'node:test';
import { sameOrigin, trusted } from '../src/api/http.js';
import { apply } from '../src/api/plugin.js';

const req = (headers, remoteAddress = '127.0.0.1') => ({ headers, socket: { remoteAddress } });

test('same-origin loopback requests are trusted', () => {
  assert.equal(trusted(req({ host: '127.0.0.1:1', origin: 'http://127.0.0.1:1' })), true);
  assert.equal(trusted(req({ host: '127.0.0.1:1', 'sec-fetch-site': 'same-origin' })), true);
});

test('cross-origin, bare, and remote requests are refused', () => {
  assert.equal(trusted(req({ host: '127.0.0.1:1', origin: 'http://evil.test' })), false);
  assert.equal(trusted(req({ host: '127.0.0.1:1' })), false);
  assert.equal(trusted(req({ host: '127.0.0.1:1', origin: 'http://127.0.0.1:1' }, '10.0.0.2')), false);
  assert.equal(sameOrigin(req({ host: 'a', origin: 'http://a', 'sec-fetch-site': 'cross-site' })), false);
});

for (const host of ['legacy', 'scoped', 'standalone']) {
  test('health route uses the ' + host + ' host admission path', async (t) => {
    const routes = new Map();
    const cleanup = [];
    const effect = (mount) => cleanup.push(mount());
    t.after(async () => { for (const dispose of cleanup.reverse()) await dispose(); });
    const desktop = { ...req({ host: '127.0.0.1:1' }), method: 'GET' };
    const browser = { ...desktop, headers: { ...desktop.headers, 'sec-fetch-site': 'same-origin' } };
    const foreign = { ...desktop, headers: { ...desktop.headers, origin: 'http://evil.test' } };
    const anonymous = { ...desktop };
    const ctx = {
      effect,
      inject(deps, mount) {
        if (host === 'standalone' || deps.includes('tools')) return;
        const withAuth = deps.includes('connection.authentication');
        if (withAuth && host === 'legacy') return;
        const connection = { admit(request) {
          if (host === 'scoped' && !withAuth) throw new Error('authentication must be injected');
          return request === desktop ? { peer: {} } : { rejection: 401 };
        } };
        mount({ effect, get: (key) => key === 'connection' ? connection : undefined });
      },
      webServer: { register(route) { routes.set(route.path, route); return () => routes.delete(route.path); } },
    };
    apply(ctx, { pgPasswordFile: '/dev/null' });
    const status = async (request) => {
      let code;
      await routes.get('/api/task-flow/v1/health').handler(request, { writeHead(value) { code = value; }, end() {} });
      return code;
    };
    assert.equal(await status(desktop), host === 'standalone' ? 403 : 200);
    assert.equal(await status(browser), 200);
    assert.equal(await status(foreign), 403);
    assert.equal(await status(anonymous), 403);
  });
}
