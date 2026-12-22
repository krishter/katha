// POST /api/signup: a pilot sign-up from the home page form (name + email).
//
//   1. If the cohort already has COHORT_CAP people, the sign-up goes to the waitlist group instead
//      (which sends the "thank you for your interest" email) and the page is told it's full (409).
//   2. Otherwise the person is created in Sender in two groups:
//        SENDER_COHORT_GROUP_ID  this cohort's list ("Katha Pilot - Cohort 2"); its size is the cap count
//        SENDER_PILOT_GROUP_ID   "Katha Pilot - Live", whose automation sends the pilot welcome email
//   3. Then the name and email go to the Gmail note script (tools/gmail-note/Code.gs), which sends a
//      short personal note from Katha's Gmail a few minutes later. A failure there never fails the sign-up.
//
// Env (Vercel project "katha"):
//   SENDER_API_TOKEN, SENDER_WAITLIST_GROUP_ID (shared with /api/interest)
//   SENDER_COHORT_GROUP_ID, SENDER_PILOT_GROUP_ID, COHORT_CAP (default 10)
//   GMAIL_NOTE_URL, GMAIL_NOTE_SECRET  (optional: without them no Gmail note is queued)
//
// Names and emails are never logged.

import { addToWaitlist } from './interest.js';

const SENDER = 'https://api.sender.net/v2';
const ALLOWED_ORIGINS = new Set(['https://katha.life', 'https://www.katha.life']);
const EMAIL = /^[^\s@]{1,64}@[^\s@]+\.[^\s@]{2,}$/;
const DEFAULT_CAP = 10;

// katha.life, or the deployment's own host, so a Vercel preview can be tested end to end.
function allowedOrigin(request) {
  const origin = request.headers.get('origin') || '';
  if (ALLOWED_ORIGINS.has(origin)) return true;
  try {
    return origin !== '' && origin === new URL(request.url).origin;
  } catch {
    return false;
  }
}

export async function readSignup(request) {
  const type = request.headers.get('content-type') || '';
  let body = {};
  try {
    if (type.includes('application/json')) {
      body = (await request.json()) || {};
    } else {
      body = Object.fromEntries(await request.formData());
    }
  } catch {
    body = {};
  }
  const str = (v) => (typeof v === 'string' ? v : '');
  return {
    name: str(body.name).replace(/\s+/g, ' ').trim(),
    email: str(body.email).trim().toLowerCase(),
    honeypot: str(body._gotcha).trim(),
  };
}

function headers(token) {
  return { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', Accept: 'application/json' };
}

// How many people are already in the cohort group. Returns null if Sender can't say.
export async function cohortSize(groupId, token, fetchImpl) {
  const res = await fetchImpl(`${SENDER}/groups/${encodeURIComponent(groupId)}`, { method: 'GET', headers: headers(token) });
  if (!res.ok) return null;
  const json = await res.json().catch(() => null);
  const g = json?.data ?? json;
  const n = g?.recipient_count ?? g?.subscriber_count ?? g?.active_subscribers;
  return Number.isFinite(Number(n)) ? Number(n) : null;
}

// Creates the subscriber with their first name in both groups. If Sender refuses the create (they
// already exist, say), adds them to each group instead. Either way the welcome automation runs.
export async function addToCohort({ name, email }, { token, groupIds, fetchImpl }) {
  const firstname = name.split(' ')[0];
  const created = await fetchImpl(`${SENDER}/subscribers`, {
    method: 'POST',
    headers: headers(token),
    body: JSON.stringify({ email, firstname, groups: groupIds, trigger_automation: true }),
  });
  if (created.ok) return { ok: true, via: 'create', status: created.status };
  if (created.status === 401 || created.status === 429 || created.status >= 500) {
    return { ok: false, via: 'create', status: created.status };
  }
  for (const groupId of groupIds) {
    const added = await fetchImpl(`${SENDER}/subscribers/groups/${encodeURIComponent(groupId)}`, {
      method: 'POST',
      headers: headers(token),
      body: JSON.stringify({ subscribers: [email], trigger_automation: true }),
    });
    if (!added.ok) return { ok: false, via: 'group', status: added.status };
  }
  return { ok: true, via: 'group', status: 200 };
}

// Hands the sign-up to the Gmail note script. Apps Script runs doPost, then redirects to a page that
// holds its answer; following the redirect lets us log when the script refuses (a secret mismatch,
// say). Only the status word is logged, never the name or email.
export async function queueGmailNote({ name, email }, { url, secret, fetchImpl }) {
  if (!url || !secret) {
    console.error('signup: Gmail note not configured (GMAIL_NOTE_URL or GMAIL_NOTE_SECRET missing)');
    return false;
  }
  try {
    const res = await fetchImpl(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ secret, name, email }),
    });
    const answer = await res.json().catch(() => null);
    if (answer?.status === 'queued') return true;
    console.error(`signup: Gmail note not queued: HTTP ${res.status}, status ${answer?.status ?? 'unreadable'}`);
    return false;
  } catch (err) {
    console.error(`signup: Gmail note call failed: ${err?.name || 'error'}`);
    return false;
  }
}

export async function handle(request, env = process.env, fetchImpl = fetch) {
  if (request.method !== 'POST') return new Response(null, { status: 405, headers: { Allow: 'POST' } });
  if (!allowedOrigin(request)) return new Response(null, { status: 403 });

  const { name, email, honeypot } = await readSignup(request);
  if (honeypot) return new Response(null, { status: 204 }); // a bot filled the hidden field
  if (!name || name.length > 100) return Response.json({ error: 'invalid_name' }, { status: 400 });
  if (email.length > 254 || !EMAIL.test(email)) return Response.json({ error: 'invalid_email' }, { status: 400 });

  const token = env.SENDER_API_TOKEN;
  const cohortGroup = env.SENDER_COHORT_GROUP_ID;
  const pilotGroup = env.SENDER_PILOT_GROUP_ID;
  const waitlistGroup = env.SENDER_WAITLIST_GROUP_ID;
  const cap = Number(env.COHORT_CAP) > 0 ? Number(env.COHORT_CAP) : DEFAULT_CAP;
  if (!token || !cohortGroup || !pilotGroup) {
    console.error('signup: Sender is not configured');
    return new Response(null, { status: 503 });
  }

  try {
    const size = await cohortSize(cohortGroup, token, fetchImpl);
    if (size === null) {
      console.error('signup: could not read the cohort size');
      return new Response(null, { status: 502 });
    }
    if (size >= cap) {
      if (waitlistGroup) {
        await addToWaitlist(email, { token, groupId: waitlistGroup, fetchImpl }).catch(() => {});
      }
      return Response.json({ error: 'full' }, { status: 409 });
    }

    const result = await addToCohort({ name, email }, { token, groupIds: [cohortGroup, pilotGroup], fetchImpl });
    if (!result.ok) {
      console.error(`signup: Sender ${result.via} returned ${result.status}`);
      return new Response(null, { status: 502 });
    }
    await queueGmailNote({ name, email }, { url: env.GMAIL_NOTE_URL, secret: env.GMAIL_NOTE_SECRET, fetchImpl });
    return new Response(null, { status: 204 });
  } catch (err) {
    console.error(`signup: Sender call failed: ${err?.name || 'error'}`);
    return new Response(null, { status: 502 });
  }
}

export default { fetch: (request) => handle(request) };
