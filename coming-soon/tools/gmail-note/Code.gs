/**
 * Katha pilot: the personal Gmail note that goes with the Sender welcome email.
 *
 * Lives in a Google Sheet owned by katha.life@gmail.com (Extensions > Apps Script) and sends from
 * that account, so the note lands like a personal email even when the Sender email goes to Spam.
 *
 *   1. /api/signup on katha.life POSTs {secret, name, email} here (doPost). The row goes in the
 *      "Signups" sheet. Nothing is sent yet.
 *   2. sendPending runs every 10 minutes and sends the note to rows at least DELAY_MINUTES old,
 *      once per email address, then stamps the row.
 *
 * Setup is in README.md beside this file. Script property NOTE_SECRET must match the Vercel env
 * var GMAIL_NOTE_SECRET.
 */

var SHEET = 'Signups';
var DELAY_MINUTES = 5;
var SETUP_URL = 'https://app.katha.life/family/onboarding';
var SUBJECT = 'Your Katha pilot welcome email';

function doPost(e) {
  var body = {};
  try {
    body = JSON.parse(e.postData.contents);
  } catch (err) {
    return reply_('bad_request');
  }
  var secret = PropertiesService.getScriptProperties().getProperty('NOTE_SECRET');
  if (!secret || body.secret !== secret) return reply_('forbidden');

  var name = String(body.name || '').replace(/\s+/g, ' ').trim().slice(0, 100);
  var email = String(body.email || '').trim().toLowerCase();
  if (!name || !/^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/.test(email)) return reply_('bad_request');

  var lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    sheet_().appendRow([new Date(), name, email, '']);
  } finally {
    lock.releaseLock();
  }
  return reply_('queued');
}

function sendPending() {
  var lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) return;
  try {
    var sheet = sheet_();
    var rows = sheet.getDataRange().getValues();
    var cutoff = Date.now() - DELAY_MINUTES * 60 * 1000;
    var alreadySent = {};
    for (var i = 1; i < rows.length; i++) {
      if (rows[i][3]) alreadySent[rows[i][2]] = true;
    }
    for (var r = 1; r < rows.length; r++) {
      var at = rows[r][0], name = rows[r][1], email = rows[r][2], sent = rows[r][3];
      if (sent || !email || new Date(at).getTime() > cutoff) continue;
      if (alreadySent[email]) {
        sheet.getRange(r + 1, 4).setValue('skipped: already sent');
        continue;
      }
      if (MailApp.getRemainingDailyQuota() < 1) return; // try again on the next run
      GmailApp.sendEmail(email, SUBJECT, noteText_(name), { name: 'Krish from Katha' });
      sheet.getRange(r + 1, 4).setValue(new Date());
      alreadySent[email] = true;
    }
  } finally {
    lock.releaseLock();
  }
}

function noteText_(name) {
  var first = String(name).split(' ')[0];
  return [
    'Hi ' + first + ',',
    '',
    "I've just sent you a welcome email for the Katha pilot, and I'm writing this one to make sure it doesn't get missed.",
    '',
    "If you can't find it, please check your Spam or Promotions folder. It came from contact@107labs.io. Marking it as \"Not spam\" or moving it to your inbox will help you get Katha's later messages too.",
    '',
    "Getting started takes about 5 minutes, and you do it on your parent's behalf:",
    '',
    '1. Onboard here: ' + SETUP_URL,
    "2. Add your parent's WhatsApp number and preferred language",
    '3. Let them know a voice message from Katha is on its way',
    '',
    'After that, Katha chats with them on WhatsApp in their own language, and the pilot runs for 30 days with unlimited conversations.',
    '',
    "If anything was unclear, or a step didn't work, just reply here and I'll sort it out. This is an early pilot, so a few rough edges are expected, and your feedback is what helps me fix them.",
    '',
    'Thanks,',
    'Krish',
    'Founder, Katha',
    'katha.life',
  ].join('\n');
}

/** Run once by hand: creates the Signups sheet and the 10-minute trigger. */
function setup() {
  sheet_();
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === 'sendPending') ScriptApp.deleteTrigger(t);
  });
  ScriptApp.newTrigger('sendPending').timeBased().everyMinutes(10).create();
}

/** Run by hand to see the note in your own inbox. */
function sendTestToMe() {
  GmailApp.sendEmail(Session.getActiveUser().getEmail(), '[Test] ' + SUBJECT, noteText_('Krish'), { name: 'Krish from Katha' });
}

function sheet_() {
  var book = SpreadsheetApp.getActiveSpreadsheet();
  var sheet = book.getSheetByName(SHEET);
  if (!sheet) {
    sheet = book.insertSheet(SHEET);
    sheet.appendRow(['Signed up', 'Name', 'Email', 'Gmail note sent']);
    sheet.setFrozenRows(1);
  }
  return sheet;
}

function reply_(status) {
  return ContentService.createTextOutput(JSON.stringify({ status: status })).setMimeType(ContentService.MimeType.JSON);
}
