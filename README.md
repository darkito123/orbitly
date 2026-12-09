# Orbitly

I work a 7-week rotation: six normal weeks and one night week, Monday to Friday. I kept not knowing my next shift (once I found out about a night shift from a friend), and I never knew in time which meetings needed me in the office. Orbitly is the app I am building so I always know where I need to be, and when.

It is built for one real user first (me), and it exists for a second reason: it is the real product that [SupportGuard](https://github.com/darkito123/supportguard) supports, so real errors and real questions become real support tickets and knowledge base articles.

## Where it is today (step 1)

A working backend and a phone-friendly web app that know my rotation and answer "what is my next shift?". No accounts yet, no calendar connections yet.

What works:

- The home screen: a ring that draws my 7-week cycle with a dot for where I am today, a countdown to my next shift (or to the end of the one I am in), and my week below it. The screen turns dark during the night week and light during normal weeks.
- Tap any day to add leave, an extra shift, a swap, a cancel or a label. Every change has an Undo.
- Meetings and life items (deliveries, appointments) on the same timeline. A meeting can be marked "In the office" and "Optional". Meetings can repeat: every 1 to 4 weeks, for a number of times (like 2, 5 or 10) or until a date. I can change every meeting in a series at once, or remove just one. Everything I add can be edited, not only removed. A "Today" card answers "do I have a meeting today?" the moment I open the app.
- Warnings that matter to me: a delivery that overlaps my shift or a meeting, and a meeting that falls outside my shift hours (a 10:00 meeting during a night week). A meeting inside my shift is normal, so it is not flagged.
- My data is mine: download everything as JSON, download the calendar as CSV, or delete everything I entered (my rotation stays). CSV cells that start with `=`, `+`, `-` or `@` are defused so a spreadsheet cannot run them as formulas.
- My rotation: 08:00-16:30 on normal weeks, 22:30-07:00 on the night week (the Friday night ends on Saturday morning), anchored on the night week of 7 December 2026.
- Changes to a single day without touching the rotation: leave (vacation, sick, public holiday, other with your own name), a label (for public holidays that I work, or "Office day" for the days I am in the office), cancel, extra shift, swap. Every change can be undone.
- Clock changes: a night shift that crosses one gets its real length (7.5 or 9.5 hours instead of 8.5). It does not affect my own pattern, but the engine handles it.

## Try it (Windows, PowerShell)

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m pytest            # the checks
uvicorn orbitly.main:app --reload
```

Then open <http://127.0.0.1:8000/> for the app. To use it on a phone on the same Wi-Fi, start the server with `--host 0.0.0.0` and open `http://<your PC's address>:8000/` on the phone (Windows will ask to allow it through the firewall). Installing it as an app on the phone needs a secure address (https), which comes with hosting.

<http://127.0.0.1:8000/docs> is a page where you can try the API directly:

- `GET /next` — my next shift (or the one I am in right now).
- `GET /shifts` — shifts for a range of days.
- `POST /exceptions` — add a day change. Examples are pre-filled in the page.
- `DELETE /exceptions/{id}` — undo it.
- `GET /events`, `POST /events`, `PUT /events/{id}`, `DELETE /events/{id}` — meetings and life items, with their clashes. Add `repeat` to a meeting to make it repeat.
- `PUT /series/{id}`, `DELETE /series/{id}`, `POST /series/{id}/skips` — change or remove a repeating meeting, or just one of its days.
- `PUT /exceptions/{id}` — change a day change.
- `GET /export.json`, `GET /export.csv`, `DELETE /data` — export and delete.

To test any moment, give `/next` a `now` such as `2026-12-09T00:19:00+01:00`.

## Known limits (step 1)

- One user, no sign-in. The rotation is set in `backend/orbitly/config.py`.
- No calendar connections yet: Outlook comes after the core works.
- Notifications (the reminder the evening before) are not built yet.
- Meetings and life items are added by hand and cannot cross midnight yet. A repeating meeting can be changed as a whole; changing only one day of it is not built yet. Office days are a label on a day, not a repeating rule.

## Plan

1. Core: rotation, day changes, "what is next", timeline, export, phone-friendly web app, reminder the evening before.
2. Outlook sync (times only: start, end and whether a meeting is online, never titles or attendees).
3. A closed beta with a few real users, then decide what to add from what they tell me.

## Privacy

Calendar data will be stored as times only. No meeting titles, no attendees, no locations, no customer data. Account and data deletion and export are part of the plan, not an afterthought.
