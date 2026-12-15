# Orbitly support: knowledge base for SupportGuard

`kb/` is the real Orbitly manual, written from what the app does today and from its real error messages. SupportGuard reads it as an imported knowledge base. It replaces the invented manual that ships with SupportGuard.

Files:

- `kb/manual.md`: the sections (IDs `KB-101` and up). Each section is one question, answer first.
- `kb/metadata.json`: owner, audience, sensitivity and review date for each section.
- `kb/profile.json`: the product name SupportGuard uses in greetings and declines.
- `kb/synonyms.json`: words people use for what the manual calls something else ("refresh" for "sync"). Add a group when a real ticket was held back only because of a different word. See SupportGuard's `docs/synonyms.md`.
- `examples/tickets.json`: twelve made-up tickets, with where the author expected each to go.

Try it (Windows PowerShell, from the SupportGuard folder):

```powershell
$env:SUPPORTGUARD_KB_DIR = "C:\Users\roadt\Desktop\dev\orbitly\support\kb"
python scripts/lint_kb.py
python scripts/try_kb.py C:\Users\roadt\Desktop\dev\orbitly\support\examples\tickets.json --full
```

Rule: when the app changes, change the section in the same commit and move its `last_reviewed` date. A section past its review date fails the linter.

Result on 14 Dec 2026 (smoke test, not a measurement):

- Linter: 0 errors, 0 warnings.
- 22 made-up tickets, written the way people write. First run: 6 expected routes. After eight natural customer words were added to the manual: 11. After three SupportGuard changes (below): 19 of 22.
- The three changes were made after seeing these tickets, so 19 of 22 is tuned on them and is an upper bound. SupportGuard's own 34 examples and two held-out sets did not change (31 of 34, 0 hallucinations).
- SupportGuard changes: (1) everyday words (days, family, contractions typed without an apostrophe) no longer count as topics the manual lacks; (2) `profile.json` can list `in_scope_words`, so a ticket about a courier is not refused as off-topic by a product that tracks deliveries; (3) "compared to my phone" is no longer read as a question about competitors.
- Still held back or misrouted: a ticket naming a place the manual cannot know (a trip to Thailand), a meeting that goes past midnight (the word "handover" is unknown), a page that does not load, and a feature request that was refused and not sent to a person.

## Report a problem (live link)

Orbitly's "Report a problem" sends each report to SupportGuard, which drafts an answer from `kb/manual.md`.
Nothing reaches the person until the owner reads the draft in Orbitly's **Support inbox** and presses **Send reply**.

Setup (once), in `backend\.env` (write the file yourself; never paste secrets in chat or commit it):

```
SUPPORTGUARD_URL=http://localhost:8001
SUPPORTGUARD_SECRET=any-long-random-text
ORBITLY_OWNER_USER=1
```

`ORBITLY_OWNER_USER` is your account number; if you leave it out, the first account ever created is the owner.
Then double-click `support\start_supportguard.bat` (second black window), and restart Orbitly.
If SupportGuard is off, reports are still saved; open the report in the inbox and press "Send to SupportGuard again".

What leaves Orbitly: the title, the message, and an anonymous number (a hash of your account number with Orbitly's
secret). No name, email, photo or calendar data.

## Tickets, conversations and the language model

- Every report is a ticket with a number (#1, #2, ...). Under "Your reports" a person opens a ticket to read the
  conversation and add more information at any time, also after an answer. Each addition is sent to
  SupportGuard again, together with everything said so far, and the inbox shows "more from the customer".
- The owner can send as many replies as needed.
- SupportGuard is called in the background, so the form never waits for a slow model.
- To let a local language model write the replies, pull it once (`ollama pull qwen3.8:27b`) and add this line to
  `backend\.env`:

  ```
  SUPPORTGUARD_MODEL=ollama:qwen3.8:27b
  ```

  Restart `start_supportguard.bat`. The window then says which model is used. The model can only write from the
  manual sections, its text is checked sentence by sentence, and if Ollama is off or the check fails, SupportGuard
  falls back to the plain draft (see SupportGuard's `docs/model_stage.md`).

## The support desk: drafts, quick replies and re-drafting

- **Drafts.** SupportGuard can offer more than one reply: a reply from the manual, a tailored request for details written by the language model, and a standard request. All of them appear as buttons above the reply box; pick one and edit it. Nothing reaches the customer until you press Send.
- **Note for the next level.** When a person has to act, SupportGuard also writes an internal note with a suggested ticket (priority, category, what is still needed). It sits below the case file with a Copy note button and is never sent to the customer.
- **Quick replies.** Six ready-made replies (need more details, try Update now, Outlook only, we are looking into it, fixed, closing). They are text in `web/desk.js` (`QUICK`): edit them there.
- **Re-draft with LLM / Check again.** Both send the whole conversation to SupportGuard again with its current manual, synonyms and code, which is what you need after changing any of them. Re-draft can carry a wording request ("shorter", "ask which account type") that only steers the language model; the reply still has to pass SupportGuard's grounding check, and the request never changes the route.
- Follow-ups from the customer share one conversation (`orbitly-report-7~r2`), so SupportGuard no longer counts a person's own follow-ups as repeat contacts.
