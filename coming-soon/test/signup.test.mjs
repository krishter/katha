// node --test coming-soon/test/*.test.mjs   (Node 22+; .vercelignore keeps this folder off the site)
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { handle } from '../api/signup.js';

const env = {
  SENDER_API_TOKEN: 'test-token',
  SENDER_COHORT_GROUP_ID: 'c2',
  SENDER_PILOT_GROUP_ID: 'live',
  SENDER_WAITLIST_GROUP_ID: 'wait',
  COHORT_CAP: '10',
  GMAIL_NOTE_URL: 'https://script.google.com/macros/s/abc/exec',
  GMAIL_NOTE_SECRET: 's3cret',
};

function req(body, { origin = 'https://katha.life', json = true, url = 'https://katha.life/api/signup' } = {}) {
  const headers = { origin };
  let payload;
  if (json) {
    headers['content-type'] = 'application/json';
    payload = JSON.stringify(body);
  } else {
    payload = new FormData();
    for (const [k, v] of Object.entries(body)) payload.set(k, v);
  }
  return new Request(url, { method: 'POST', headers, body: payload });
}

// Answers each call in turn: a number is a status with an empty body, an object is a 200 JSON body.
function fake(...answers) {
  const calls = [];
  const fetchImpl = async (url, init) => {
    calls.push({ url, init, body: init.body ? JSON.parse(init.body) : null });
    const a = answers[calls.length - 1] ?? 500;
    if (a === 'queued' || a === 'forbidden') return Response.json({ status: a });
    if (typeof a === 'object') return Response.json(a);
    return new Response('{}', { status: a });
  };
  return { calls, fetchImpl };
}

const group = (n) => ({ data: { id: 'c2', recipient_count: n } });

test('a sign-up with room is added to the cohort and pilot groups, then the Gmail note is queued', async () => {
  const s = fake(group(3), 201, 'queued');
  const res = await handle(req({ name: '  Asha   Rao ', email: ' Asha@Example.com ' }), env, s.fetchImpl);
  assert.equal(res.status, 204);
  assert.equal(s.calls[0].url, 'https://api.sender.net/v2/groups/c2');
  assert.equal(s.calls[1].url, 'https://api.sender.net/v2/subscribers');
  assert.deepEqual(s.calls[1].body, {
    email: 'asha@example.com', firstname: 'Asha', groups: ['c2', 'live'], trigger_automation: true,
  });
  assert.equal(s.calls[2].url, env.GMAIL_NOTE_URL);
  assert.deepEqual(s.calls[2].body, { secret: 's3cret', name: 'Asha Rao', email: 'asha@example.com' });
});

test('a full cohort sends the person to the waitlist and says so', async () => {
  const s = fake(group(10), 201);
  const res = await handle(req({ name: 'Asha', email: 'asha@example.com' }), env, s.fetchImpl);
  assert.equal(res.status, 409);
  assert.deepEqual(await res.json(), { error: 'full' });
  assert.equal(s.calls.length, 2);
  assert.deepEqual(s.calls[1].body, { email: 'asha@example.com', groups: ['wait'], trigger_automation: true });
});

test('the cap defaults to 10 when COHORT_CAP is missing', async () => {
  const s = fake(group(10), 201);
  const res = await handle(req({ name: 'Asha', email: 'asha@example.com' }), { ...env, COHORT_CAP: '' }, s.fetchImpl);
  assert.equal(res.status, 409);
});

test('an existing subscriber is added to both groups instead', async () => {
  const s = fake(group(0), 422, 200, 200, 'queued');
  const res = await handle(req({ name: 'Asha', email: 'asha@example.com' }), env, s.fetchImpl);
  assert.equal(res.status, 204);
  assert.equal(s.calls[2].url, 'https://api.sender.net/v2/subscribers/groups/c2');
  assert.equal(s.calls[3].url, 'https://api.sender.net/v2/subscribers/groups/live');
  assert.deepEqual(s.calls[3].body, { subscribers: ['asha@example.com'], trigger_automation: true });
});

test('a Sender failure is a 502 and no Gmail note is queued', async () => {
  const s = fake(group(0), 503);
  const res = await handle(req({ name: 'Asha', email: 'asha@example.com' }), env, s.fetchImpl);
  assert.equal(res.status, 502);
  assert.equal(s.calls.length, 2);
});

test('an unreadable cohort size is a 502, not an open door', async () => {
  const s = fake(500);
  const res = await handle(req({ name: 'Asha', email: 'asha@example.com' }), env, s.fetchImpl);
  assert.equal(res.status, 502);
  assert.equal(s.calls.length, 1);
});

test('a failing Gmail note does not fail the sign-up', async () => {
  const s = fake(group(0), 201);
  const throwing = async (url, init) => {
    if (url === env.GMAIL_NOTE_URL) throw new TypeError('network');
    return s.fetchImpl(url, init);
  };
  const res = await handle(req({ name: 'Asha', email: 'asha@example.com' }), env, throwing);
  assert.equal(res.status, 204);
});

test('without the Gmail note settings the sign-up still works', async () => {
  const s = fake(group(0), 201);
  const res = await handle(req({ name: 'Asha', email: 'asha@example.com' }), { ...env, GMAIL_NOTE_URL: '' }, s.fetchImpl);
  assert.equal(res.status, 204);
  assert.equal(s.calls.length, 2);
});

test('name and email are both required', async () => {
  const s = fake();
  assert.equal((await handle(req({ name: ' ', email: 'asha@example.com' }), env, s.fetchImpl)).status, 400);
  assert.equal((await handle(req({ name: 'Asha', email: 'not-an-email' }), env, s.fetchImpl)).status, 400);
  assert.equal(s.calls.length, 0);
});

test('form-encoded bodies work too', async () => {
  const s = fake(group(0), 201, 'queued');
  const res = await handle(req({ name: 'Asha', email: 'asha@example.com' }, { json: false }), env, s.fetchImpl);
  assert.equal(res.status, 204);
});

test('filled honeypot is accepted silently and never reaches Sender', async () => {
  const s = fake();
  const res = await handle(req({ name: 'Asha', email: 'asha@example.com', _gotcha: 'x' }), env, s.fetchImpl);
  assert.equal(res.status, 204);
  assert.equal(s.calls.length, 0);
});

test('requests from other sites are refused', async () => {
  const s = fake();
  const res = await handle(req({ name: 'Asha', email: 'asha@example.com' }, { origin: 'https://evil.example' }), env, s.fetchImpl);
  assert.equal(res.status, 403);
  assert.equal(s.calls.length, 0);
});

test('missing Sender settings are a 503', async () => {
  const s = fake();
  const res = await handle(req({ name: 'Asha', email: 'asha@example.com' }), { ...env, SENDER_COHORT_GROUP_ID: '' }, s.fetchImpl);
  assert.equal(res.status, 503);
});

test('a Vercel preview may call its own /api/signup', async () => {
  const s = fake(group(0), 201, 'queued');
  const preview = 'https://katha-git-feature-x.vercel.app';
  const res = await handle(req({ name: 'Asha', email: 'asha@example.com' }, { origin: preview, url: `${preview}/api/signup` }), env, s.fetchImpl);
  assert.equal(res.status, 204);
  const other = await handle(req({ name: 'Asha', email: 'asha@example.com' }, { origin: preview }), env, fake().fetchImpl);
  assert.equal(other.status, 403);
});

test('a refused Gmail note is logged without failing the sign-up', async () => {
  const s = fake(group(0), 201, 'forbidden');
  const logged = [];
  const orig = console.error;
  console.error = (m) => logged.push(m);
  try {
    const res = await handle(req({ name: 'Asha', email: 'asha@example.com' }), env, s.fetchImpl);
    assert.equal(res.status, 204);
  } finally {
    console.error = orig;
  }
  assert.deepEqual(logged, ['signup: Gmail note not queued: HTTP 200, status forbidden']);
  assert.ok(!logged.join(' ').includes('asha'));
});
