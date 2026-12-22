# Gmail note for pilot sign-ups

When someone signs up on katha.life, Sender sends the pilot welcome email from contact@107labs.io, which
often lands in Spam. This script sends a short personal note from **katha.life@gmail.com** 5 to 15 minutes
later, so there is always one email they will see. It is the note Krish used to send by hand.

## How it fits together

1. The form on katha.life posts the name and email to `/api/signup` (`coming-soon/api/signup.js`).
2. `/api/signup` checks the cohort has room (`COHORT_CAP`, default 10), then adds the person in Sender
   to **Katha Pilot - Cohort 2** and **Katha Pilot - Live**. Joining Live fires the welcome email.
3. `/api/signup` posts the name and email to this script. `doPost` writes a row in the **Signups** sheet.
4. Every 10 minutes `sendPending` sends the note to rows at least 5 minutes old, once per address, and
   stamps the row with the time it was sent.

## One-time setup (about 10 minutes)

Do all of this signed in as **katha.life@gmail.com**.

1. Create a Google Sheet, for example "Katha pilot sign-ups".
2. In the sheet, open **Extensions > Apps Script**. Replace the contents of `Code.gs` with this folder's `Code.gs`. Save.
3. **Project Settings > Script properties > Add script property**: `NOTE_SECRET` = a long random string
   (for example, the output of `openssl rand -hex 24`). Keep it for step 7.
4. Pick `setup` in the function menu and click **Run**. Approve the permissions (Gmail, Sheets, triggers).
   Google shows "Google hasn't verified this app" for your own script: choose Advanced > Go to project.
5. Optional: run `sendTestToMe` to see the note in the katha.life@gmail.com inbox.
6. **Deploy > New deployment > Web app**. Execute as: **Me**. Who has access: **Anyone**. Deploy, and copy
   the web app URL (ends in `/exec`).
7. In Vercel, project **katha**, Settings > Environment Variables (Production), add:

   | Name | Value |
   |---|---|
   | `SENDER_COHORT_GROUP_ID` | `aKR5Jn` (Katha Pilot - Cohort 2) |
   | `SENDER_PILOT_GROUP_ID` | `e5rZPK` (Katha Pilot - Live) |
   | `COHORT_CAP` | `10` |
   | `GMAIL_NOTE_URL` | the web app URL from step 6 |
   | `GMAIL_NOTE_SECRET` | the `NOTE_SECRET` from step 3 |

   `SENDER_API_TOKEN` and `SENDER_WAITLIST_GROUP_ID` are already set for `/api/interest`.
8. Redeploy so the new variables are picked up.

"Anyone" access only means the URL can be called without a Google sign-in. A request without the secret
is refused and nothing is written.

## Changing things

- The wording is in `noteText_` in `Code.gs`. Edit it in the Apps Script editor, then
  **Deploy > Manage deployments > Edit > New version** (the 10-minute trigger always runs the saved code,
  but the web app only changes with a new version).
- The cap is `COHORT_CAP` in Vercel. The count is the number of people in the Cohort 2 group in Sender, so
  a test sign-up uses a place: remove it from the group afterwards.
- Limits: a gmail.com account can send to 100 people a day from Apps Script, and triggers can run 90
  minutes a day in total. A row that misses the quota is sent on a later run.
