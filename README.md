# Orbitly

**Orbitly is a personal shift and meeting planner, with a built-in support desk run by [SupportGuard](https://github.com/darkito123/supportguard).** Both are built by the same author, and the live demo shows the whole product.

**Try it: [https://orbitly-14w9.onrender.com](https://orbitly-14w9.onrender.com)**, press **Try the demo**. No sign-in, invented data. The first visit can take about a minute, because the free host sleeps when idle.

## Why it exists

The author works a 7-week rotation: six normal weeks and one night week, Monday to Friday. He kept not knowing his next shift (once he found out about a night shift from a friend), never knew in time which meetings needed him in the office, and a package delivery window would land on top of a meeting. Orbitly is the app built so that he always knows where he needs to be, and when.

It is built for one real user first. It also exists for a second reason: it is the real product that SupportGuard supports, so real errors and real questions become real support tickets and knowledge base articles.

## Try it without signing in

Orbitly has a demo mode: a "Try the demo" button opens a throw-away account filled with invented meetings and day changes around today. The demo includes the whole support loop. Under Your data, **Report a problem**, open the **Support desk** to work the invented customers' tickets, or write a problem of your own and watch it arrive there. SupportGuard shows its decision (answer, hand to a person, or refuse), the manual sections it relied on, a draft reply and a handoff note. Send a reply, then read it as the customer under **Your reports**.

Every visitor is the owner of a demo desk that already holds ten tickets from invented customers (some SupportGuard answers, some it hands to a person, one it refuses), plus anything they report themselves. They only ever see their own desk. The demo has no Google or Microsoft sign-in, no Outlook and no screenshots, and it talks to its own SupportGuard with its own database, so nothing real can be entered or read there. Demo accounts and their tickets are deleted after a day. The drafts in the hosted demo are assembled from the manual; there is no language model on the free host.

The hosted demo runs from this repository: one container with Orbitly in demo mode and its own SupportGuard (the `Dockerfile` downloads it from its public repository), started by `deploy/start.sh` and described for Render in `render.yaml`. To run your own copy, create a free Web Service on [Render](https://render.com) from this repository, with the runtime set to Docker and the health check path `/health`.

On Windows (PowerShell), after the setup below:

```powershell
cd backend
.\start_demo.bat        # opens the demo at http://localhost:8010 (also starts its own SupportGuard on port 8011)
```

Or by hand: `ORBITLY_DEMO=1`, `ORBITLY_DB=demo.db`, then `uvicorn orbitly.main:app --port 8010`. For the support loop also run a SupportGuard of its own and point `SUPPORTGUARD_URL` and `SUPPORTGUARD_SECRET` at it (`support/start_supportguard_demo.bat` does that on port 8011). The demo uses its own database file and signs its cookies with a different key, so it can run next to the real app without touching it.

## What it looks like

Everything below comes from the demo: invented shifts, invented customers, nothing real.

<table>
<tr>
<td width="25%"><img src="docs/screenshots/orbitly-week.png" alt="The week view with the next shift, the shift ring and a clash between a delivery and a meeting"></td>
<td width="25%"><img src="docs/screenshots/orbitly-account.png" alt="The account sheet of the demo profile, with Report a problem and the support desk"></td>
<td width="25%"><img src="docs/screenshots/orbitly-report.png" alt="The Report a problem form"></td>
<td width="25%"><img src="docs/screenshots/orbitly-reply.png" alt="The answer to the report, as the person who reported it reads it"></td>
</tr>
<tr>
<td>The week: next shift, meetings, and what clashes with what.</td>
<td>The account sheet. In the demo you are the owner of a small support desk.</td>
<td>Reporting a problem. Only the title and the text leave the app.</td>
<td>The answer, as the person who reported it reads it.</td>
</tr>
</table>

The other side of a report is the support desk. [SupportGuard](https://github.com/darkito123/supportguard) reads each ticket, decides whether the manual answers it, and prepares the file a person works from: the decision and its reason, the manual sections it relied on, a draft where every sentence is checked against the manual, and a note for the next level when a person has to decide.

![The support desk: a ticket SupportGuard hands to a person, with the reason, the closest manual sections and a note for the next level](docs/screenshots/desk-escalate.png)

![The support desk: a ticket SupportGuard can answer, with a draft from the manual and the check of every statement against it](docs/screenshots/desk-answer.png)

## What it does

- **Next shift, always visible.** A ring draws the 7-week cycle with a dot for where the user is today, a countdown to the next shift (or to the end of the one in progress), and the week below it. The screen turns dark during the night week.
- **Day changes without touching the rotation.** Tap any day to add leave (vacation, sick, public holiday, other with a name of your own), a label (for public holidays worked, or "Office day"), a cancel, an extra shift or a swap. Every change has an Undo.
- **Meetings and life items on the same timeline.** A meeting can be marked "In the office" and "Optional". Items can repeat every 1 to 4 weeks, for a number of times or until a date. A series is edited as a whole, or one day of it is removed. A "Today" card answers "do I have a meeting today?" the moment the app opens.
- **Warnings that matter.** A delivery that overlaps a shift or a meeting, and a meeting that falls outside the shift hours (a 10:00 meeting during a night week). A meeting inside a shift is normal, so it is not flagged.
- **Clock changes.** A night shift that crosses one gets its real length (7.5 or 9.5 hours instead of 8.5).
- **Outlook meetings (times only).** An Outlook calendar can be connected. Orbitly asks Microsoft for read-only access and keeps only the start and end time of each meeting, never titles, people, places or notes. Disconnecting deletes the connection and every Outlook item. The refresh token is stored encrypted.
- **Your data is yours.** Download everything as JSON, download the calendar as CSV (cells starting with `=`, `+`, `-` or `@` are defused so a spreadsheet cannot run them), delete everything you entered, or delete your account.
- **A support part.** "Report a problem" sends a report to SupportGuard, which prepares a case file; the owner reads it and writes the answer. The answer shows up inside the app under "Your reports", and the conversation stays open. Nothing is sent back without the owner reading it first.

## Sign-in and privacy

Google (and Microsoft, when its keys are set) through OpenID Connect with PKCE, written by hand with PyJWT, no sign-in library. The session is a signed cookie (HttpOnly, SameSite=Lax, Secure when the address is https) that holds only the account number. Every data route returns 401 without a session, and each account sees only its own rows.

What Orbitly keeps per account: which service, that service's number for the person, the creation date, and, for Google, the display name and the photo address (https only) so it can show them back to the person. No email, no password. The photo itself is not copied; the browser loads it from Google. The browser also remembers the word `google` or `microsoft` on its own device so the button used last comes first; that word never goes to the server. Deleting the account deletes all of it.

The first account to sign in becomes the owner's and takes over anything saved before sign-in existed. After that, new accounts are closed unless `ORBITLY_ALLOW_SIGNUPS=1`.

## Run it yourself (Windows, PowerShell)

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m pytest            # the automated checks
uvicorn orbitly.main:app --reload
```

`start_orbitly.bat` does the same in one step: it installs the requirements, runs the tests and starts the server.

Open the app at <http://localhost:8000/>, not `127.0.0.1`: the sign-in services and the cookie both depend on the exact address. <http://localhost:8000/docs> is a page where you can try the API directly.

Settings go in `backend/.env` (ignored by git, never commit it):

```
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=
MICROSOFT_CLIENT_ID=
MICROSOFT_CLIENT_SECRET=
ORBITLY_BASE_URL=http://localhost:8000
ORBITLY_DEV_LOGIN=1
```

`ORBITLY_DEV_LOGIN=1` adds a "Test sign-in" button that only works when the app is served from `localhost`. The signing secret for the session cookie is created on first start in `backend/.orbitly_secret` (ignored by git). To test any moment, give `/next` a `now` such as `2026-12-09T00:19:00+01:00`.

## How it is built

- `backend/orbitly/`: FastAPI and SQLite. The rotation engine (`rotation.py`), meetings and repeats (`events.py`), sign-in (`oidc.py`, `auth.py`), Outlook (`outlook.py`), the connection to SupportGuard (`support.py`) and demo mode (`demo.py`).
- `web/`: the app itself, plain JavaScript, installable as a PWA, no framework. Fonts are bundled (DM Sans for text, Inter for times; open licences).
- `support/`: the knowledge base and notes for the support part.
- `backend/tests/`: automated tests for the rotation, repeats and clashes, the API, sign-in (with a fake provider and real signed tokens), Outlook, reports and demo mode.

## Known limits

- The rotation is global (set in `backend/orbitly/config.py`): everyone who signs in sees the author's. That is why new accounts are closed after the first one. A per-person rotation comes before any beta.
- Real Google and Microsoft sign-in works only on `localhost` so far: both services allow plain `http` only there. The hosted demo has an https address but no sign-in, so the app cannot yet be used for real on a phone.
- The reminder the evening before a shift is not built yet.
- Meetings and life items cannot cross midnight yet. Changing only one day of a repeating meeting is not built. Office days are a label on a day, not a repeating rule.
- Outlook is read-only and works with a personal Microsoft account; a work account needs its administrator's approval, and Orbitly does not go around that.

## Plan

Done: free https hosting for the public demo (Render).

1. Real sign-in on the hosted app, so it can be installed and used on a phone (the demo has no sign-in).
2. Web push for the reminder the evening before a shift.
3. A per-person rotation, then a small closed beta with a few real users, then decide what to add from what they say.
4. Later: Apple Calendar, public holidays by country, editing one day of a repeating meeting.
