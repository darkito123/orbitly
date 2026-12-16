(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const JSON_HEADERS = { 'Content-Type': 'application/json' };
  const ROUTES = { answer: 'AUTO-ANSWER', escalate: 'NEEDS HUMAN', refuse: 'OUT OF SCOPE' };
  const FILTERS = [
    { id: 'todo', label: 'To do', test: (t) => ['NEW', 'OPEN', 'REOPENED', 'TRIAGE_ERROR'].includes(t.state.code) },
    { id: 'pending', label: 'Pending', test: (t) => t.state.code === 'PENDING' },
    { id: 'solved', label: 'Solved', test: (t) => t.state.code === 'SOLVED' },
    { id: 'all', label: 'All', test: () => true },
  ];

  // Ready-made replies for the things that come up again and again. They are only text for the box below: edit them,
  // nothing is sent until you press Send. Every statement in them is true of Orbitly today (see the manual).
  const QUICK = [
    { label: 'Need more details', text: 'Hello,\n\nThanks for the report. To look into this, could you tell us what you did just before it happened, and what Orbitly showed on the screen?\n\nOrbitly Support' },
    { label: 'Try Update now', text: 'Hello,\n\nPlease open Your data and press Update now, then tell us whether the meeting appears. If Orbitly says the Outlook connection needs to be renewed, press Connect again.\n\nOrbitly Support' },
    { label: 'Outlook only', text: 'Hello,\n\nOutlook is the only calendar Orbitly can read today. Google Calendar was left out on purpose and Apple Calendar may come later. You can always add meetings by hand.\n\nOrbitly Support' },
    { label: 'We are looking into it', text: 'Hello,\n\nThanks, we have your report and are looking into it. We will write here as soon as we know more.\n\nOrbitly Support' },
    { label: 'Fixed, please check', text: 'Hello,\n\nWe fixed this. Please reload Orbitly and tell us whether it still happens.\n\nOrbitly Support' },
    { label: 'Closing', text: 'Hello,\n\nWe are closing this ticket. If it happens again, add a message here and the ticket opens again.\n\nOrbitly Support' },
  ];

  // One-click wording requests. They only fill the instruction box (which you can edit); the request is added to the
  // brief, so any assistant (or the local model) sees it.
  const TWEAKS = ['Ask only for the time it happened', 'Do not ask for a screenshot', 'Shorter', 'Friendlier', 'Ask which account type', 'Plain numbered steps'];

  // ----- the check of a reply -----
  // The reply may come from any assistant. This compares each statement with the manual and shows which ones the manual
  // does not support. It is advice for you, never a block: you decide what is sent.
  const STOP = new Set('the and for are was were with that this you your our not can will would could should have has had from but all any its it is be to of in on at by an as or if so we us do does did than then them they their there here what when which who how why please thanks thank hello kind regards just also may might one two get got let see use used using want like need needs able still more most very'.split(' '));
  const stem = (w) => w.replace(/(ing|ed|es|s)$/, '');
  function words(text) {
    return new Set((text.toLowerCase().match(/[a-z0-9]+/g) || []).filter((w) => w.length >= 3 || /\d/.test(w)).filter((w) => !STOP.has(w)).map(stem));
  }
  const PROMISE = /\b(we will|we'll|within \d+|guarantee|by tomorrow|by monday|next week|refund|for free|always|never)\b/i;
  const SKIP = /^(hello|hi|dear|kind regards|best regards|regards|thank you for (getting in touch|your|letting)|thanks for (the|your|getting|contacting)|here is what our manual says|please let us know if|orbitly support|we hope this helps|if anything is unclear|once we have)/i;
  function checkReply(text, manual) {
    const sections = manual.map((m) => ({ id: m.id, title: m.title, words: words(m.title + ' ' + m.text) }));
    const found = [];
    const parts = text.replace(/\n+/g, '\n').split('\n').flatMap((line) => line.split(/(?<=[.!?])\s+/)).map((x) => x.replace(/^[-*\d.)\s]+/, '').trim()).filter(Boolean);
    for (const sentence of parts) {
      if (SKIP.test(sentence) || /\?$/.test(sentence) || sentence.split(/\s+/).length < 4) continue;
      const need = words(sentence);
      if (!need.size) continue;
      let best = { id: '', title: '', share: 0 };
      for (const sec of sections) {
        let hit = 0;
        for (const w of need) if (sec.words.has(w)) hit += 1;
        const share = hit / need.size;
        if (share > best.share) best = { id: sec.id, title: sec.title, share };
      }
      const level = best.share >= 0.6 ? 'ok' : best.share >= 0.4 ? 'partly' : 'no';
      found.push({ sentence, level, id: best.id, title: best.title, share: best.share, promise: PROMISE.test(sentence) });
    }
    return found;
  }
  const levelText = { ok: 'In the manual', partly: 'Partly in the manual', no: 'Not in the manual' };

  const view = { tickets: [], filter: 'todo', query: '', current: null, engine: false, seen: null, manual: null };
  let refreshTimer = null;
  let draft = { id: null, text: '', edited: false, undo: null, note: '', notice: '' };   // what is typed in the reply box survives a refresh

  function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (value == null || value === false) continue;
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = value;
      else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? '' : value);
    }
    for (const child of children.flat()) if (child != null && child !== false) node.append(child.nodeType ? child : document.createTextNode(child));
    return node;
  }

  async function api(path, options) {
    const response = await fetch(path, options);
    if (response.status === 204) return null;
    let data = null;
    try { data = await response.json(); } catch { /* no body */ }
    if (!response.ok) {
      const error = new Error((data && typeof data.detail === 'string') ? data.detail : `Request failed (${response.status})`);
      error.status = response.status;
      throw error;
    }
    return data;
  }

  const when = (iso) => new Date(iso).toLocaleString('en-GB', { timeZone: 'Europe/Amsterdam', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  function age(iso) {
    const minutes = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
    if (minutes < 60) return `${minutes}m`;
    if (minutes < 60 * 48) return `${Math.round(minutes / 60)}h`;
    return `${Math.round(minutes / 1440)}d`;
  }
  const hoursSince = (iso) => (Date.now() - new Date(iso).getTime()) / 3600000;
  const stamp = (state) => el('span', { class: `stamp s-${state.code}`, text: state.label });

  // ----- queue -----

  function sortTickets(list) {
    // Tickets waiting for us first, longest wait first; then everything else, newest activity first.
    return [...list].sort((a, b) => {
      if (a.waiting_since && b.waiting_since) return a.waiting_since < b.waiting_since ? -1 : 1;
      if (a.waiting_since) return -1;
      if (b.waiting_since) return 1;
      return a.updated_at < b.updated_at ? 1 : -1;
    });
  }

  function matches(ticket) {
    const q = view.query.trim().toLowerCase();
    if (!q) return true;
    return `${ticket.ticket} ${ticket.subject} ${ticket.number} ${ticket.reason || ''} ${ticket.state.label}`.toLowerCase().includes(q);
  }

  function drawStats() {
    const count = (code) => view.tickets.filter((t) => t.state.code === code).length;
    const waiting = view.tickets.filter((t) => t.waiting_since);
    const oldest = waiting.length ? age(waiting.map((t) => t.waiting_since).sort()[0]) : 'none';
    $('stats').replaceChildren(
      el('span', {}, el('b', { text: count('OPEN') + count('REOPENED') }), ' need a reply'),
      el('span', {}, el('b', { text: count('NEW') }), ' in triage'),
      el('span', {}, el('b', { text: count('PENDING') }), ' pending'),
      el('span', {}, 'oldest wait ', el('b', { text: oldest })));
    const engine = $('engine');
    engine.textContent = view.engine ? 'SUPPORTGUARD ON' : 'SUPPORTGUARD OFF';
    engine.className = `engine ${view.engine ? 'engine--on' : 'engine--off'}`;
  }

  function drawTabs() {
    $('tabs').replaceChildren(...FILTERS.map((f) => el('button', {
      type: 'button', class: 'tab', role: 'tab', 'aria-selected': String(view.filter === f.id),
      onclick: () => { view.filter = f.id; draw(); },
    }, f.label, el('b', { text: view.tickets.filter(f.test).length }))));
  }

  function drawRows() {
    const filter = FILTERS.find((f) => f.id === view.filter);
    const rows = sortTickets(view.tickets.filter((t) => filter.test(t) && matches(t)));
    $('rows').replaceChildren(...(rows.length ? rows.map((t) => el('li', {}, el('button', {
      type: 'button', class: 'row', style: `--c: var(--${({ NEW: 'new', OPEN: 'open', REOPENED: 'reopened', PENDING: 'pending', SOLVED: 'solved', TRIAGE_ERROR: 'error' })[t.state.code]})`,
      'aria-current': String(view.current === t.id), onclick: () => openTicket(t.id),
    },
      el('div', { class: 'row__top' }, el('span', { class: 'code', text: t.ticket }), stamp(t.state),
        t.route ? el('span', { class: 'tag', text: ROUTES[t.route] || t.route }) : null),
      el('div', { class: 'row__subject', text: t.subject }),
      el('div', { class: 'row__meta' },
        t.waiting_since ? el('span', { class: hoursSince(t.waiting_since) > 24 ? 'late' : '', text: `waiting ${age(t.waiting_since)}` }) : el('span', { text: `updated ${age(t.updated_at)} ago` }),
        t.follow_ups ? el('span', { text: `+${t.follow_ups} from customer` }) : null,
        t.images ? el('span', { text: `${t.images} screenshot${t.images > 1 ? 's' : ''}` }) : null,
        el('span', { text: t.number }))))) : [el('li', {}, el('p', { class: 'empty', style: 'padding:14px', text: 'No tickets here.' }))]));
  }

  function draw() { drawStats(); drawTabs(); drawRows(); }

  async function loadQueue() {
    const data = await api('/support/inbox');
    view.tickets = data.reports;
    view.engine = data.engine_configured;
    draw();
    // the open ticket changed (a new customer message, a case file): show it, without losing what is typed
    const open = view.tickets.find((t) => t.id === view.current);
    if (open && view.seen && open.updated_at !== view.seen) openTicket(open.id);
  }

  // ----- one ticket -----

  async function openTicket(id) {
    view.current = id;
    drawRows();
    let ticket;
    try { ticket = await api(`/support/reports/${id}`); } catch (error) { $('ticket').replaceChildren(el('p', { class: 'empty', text: error.message })); return; }
    drawTicket(ticket);
  }

  function threadPanel(ticket) {
    return el('div', { class: 'panel' }, el('h2', { class: 'panel__title', text: 'Conversation' }),
      ...ticket.messages.map((m) => el('div', { class: `msg msg--${m.author}` },
        el('div', { class: 'msg__who', text: `${m.author === 'owner' ? 'SUPPORT' : 'CUSTOMER ' + ticket.number} · ${when(m.created_at)}` }),
        el('p', { class: 'msg__text', text: m.text }),
        m.images && m.images.length ? el('div', { class: 'shots' }, m.images.map((i) => el('a', { href: `/attachments/${i}`, target: '_blank', rel: 'noopener' }, el('img', { src: `/attachments/${i}`, alt: 'Screenshot from the customer' })))) : null)));
  }

  function modelText(model, ticket) {
    if (!model) return 'Not asked for this ticket (SupportGuard had no model, or the route did not need one)';
    const what = model.role === 'rescue' ? 'Rescue attempt' : 'Reply';
    const result = { accepted: 'accepted, the reply passed the grounding check', flagged: 'flagged the ticket as suspicious', fell_back: 'not used' }[model.status] || model.status;
    return `${what}: ${result}. ${model.detail || ''}${model.problems && model.problems.length ? ' ' + model.problems.join(' ') : ''}`;
  }

  function checkBar(ticket) {
    const run = async () => {
      try {
        const updated = await api(`/support/reports/${ticket.id}/retry`, { method: 'POST', headers: JSON_HEADERS, body: '{}' });
        await loadQueue();
        drawTicket(updated);
      } catch (error) { $('ticket').prepend(el('p', { class: 'warn', role: 'alert', text: error.message })); }
    };
    return el('div', { class: 'redraft' },
      el('button', { type: 'button', class: 'btn', disabled: ticket.checking, text: 'Check again', onclick: run }),
      el('p', { class: 'hint', text: 'Sends the whole conversation to SupportGuard again, with its current manual, synonyms and code. To change the wording of the reply, use the draft buttons above the reply box.' }));
  }

  function casePanel(ticket) {
    const c = ticket.case || {};
    const body = el('div', { class: 'panel__body case' });
    if (ticket.checking) body.append(el('p', { class: 'banner', text: ticket.checked ? 'SupportGuard is checking this again. What is below is from the previous check and will be replaced.' : 'SupportGuard is checking this ticket. With a local model this can take a few minutes.' }));
    if (!ticket.checked) {
      if (!ticket.checking) body.append(el('p', { text: ticket.send_error ? `SupportGuard could not check this ticket: ${ticket.send_error}` : 'This ticket has not been checked yet.' }));
    } else {
      body.append(el('dl', {},
        el('dt', { text: 'Route' }), el('dd', { text: ROUTES[c.route] || c.route }),
        c.reason ? el('dt', { text: 'Reason code' }) : null, c.reason ? el('dd', { class: 'code', text: c.reason }) : null,
        c.headline ? el('dt', { text: 'Summary' }) : null, c.headline ? el('dd', { text: c.headline }) : null,
        c.citations && c.citations.length ? el('dt', { text: 'Cites' }) : null, c.citations && c.citations.length ? el('dd', { class: 'code', text: c.citations.join(', ') }) : null,
        el('dt', { text: 'Language model' }), el('dd', { text: modelText(c.model, ticket) }),
        c.drafts && c.drafts.length ? el('dt', { text: 'Drafts' }) : null, c.drafts && c.drafts.length ? el('dd', { text: `${c.drafts.length} for the customer (pick one above the reply box)${c.handoff ? ', and a note for the next level (below)' : ''}` }) : null,
        c.check_ok === false ? el('dt', { text: 'Check' }) : null, c.check_ok === false ? el('dd', { class: 'warn', text: `Citation check failed: ${(c.check_problems || []).join(' ')}` }) : null));
      for (const s of c.sections || []) body.append(el('details', {}, el('summary', { text: `${s.id} ${s.title}` }), el('p', { text: s.text })));
      for (const line of c.brief || []) body.append(el('p', { class: 'hint', text: line }));
      if (c.next_step) body.append(el('p', { class: 'hint', text: `Next step: ${c.next_step}` }));
    }
    body.append(checkBar(ticket));
    return el('div', { class: 'panel' }, el('h2', { class: 'panel__title', text: 'SupportGuard case file' }), body);
  }

  async function copyText(text, button) {
    try { await navigator.clipboard.writeText(text); button.textContent = 'Copied'; } catch {
      const area = el('textarea'); area.value = text; document.body.append(area); area.select();
      try { document.execCommand('copy'); button.textContent = 'Copied'; } catch { button.textContent = 'Select and copy by hand'; }
      area.remove();
    }
    setTimeout(() => { button.textContent = 'Copy note'; }, 2000);
  }

  function handoffPanel(ticket) {
    const h = ticket.case && ticket.case.handoff;
    if (!h) return null;
    const t = h.ticket || {};
    const copy = el('button', { type: 'button', class: 'btn', text: 'Copy note', onclick: () => copyText(h.note, copy) });
    return el('div', { class: 'panel' }, el('h2', { class: 'panel__title', text: 'Note for the next level (never sent to the customer)' }),
      el('div', { class: 'panel__body case' },
        el('dl', {},
          t.title ? el('dt', { text: 'Suggested ticket' }) : null, t.title ? el('dd', { text: t.title }) : null,
          t.priority ? el('dt', { text: 'Priority' }) : null, t.priority ? el('dd', { text: `${t.priority} (a suggestion)` }) : null,
          t.category ? el('dt', { text: 'Category' }) : null, t.category ? el('dd', { text: t.category }) : null,
          h.needed && h.needed.length ? el('dt', { text: 'Still needed' }) : null, h.needed && h.needed.length ? el('dd', { text: h.needed.join(' / ') }) : null),
        el('pre', { class: 'note-text', text: h.note }),
        el('div', { class: 'actions' }, copy)));
  }

  function drawTicket(ticket) {
    const c = ticket.case || {};
    const solved = ticket.state.code === 'SOLVED';
    if (draft.id !== ticket.id) draft = { id: ticket.id, text: '', edited: false, undo: null, note: '', notice: '' };
    // Until you type something yourself, the box shows SupportGuard's suggestion (it may arrive after the ticket opens).
    if (!draft.edited) draft.text = ticket.state.code === 'PENDING' || solved ? '' : (c.suggested_reply || '');
    view.seen = ticket.updated_at;
    const reply = el('textarea', { id: 'reply', 'aria-label': 'Reply the customer will see' });
    reply.value = draft.text;
    // draft.undo is what the box held before a draft, a quick reply or a re-draft replaced it, so that is never lost
    const undo = el('button', { type: 'button', class: 'linkish', hidden: draft.undo === null, text: 'Undo', onclick: () => { reply.value = draft.undo; draft.text = draft.undo; draft.edited = true; draft.undo = null; undo.hidden = true; mark(); runCheck(); } });
    const chips = [];
    const mark = () => chips.forEach(({ node, text }) => node.setAttribute('aria-pressed', String(reply.value.trim() === text.trim())));
    const put = (text) => {
      if (reply.value.trim() && reply.value.trim() !== text.trim()) { draft.undo = reply.value; undo.hidden = false; } else { draft.undo = null; undo.hidden = true; }
      reply.value = text; draft.text = text; draft.edited = true; mark(); reply.focus(); runCheck();
    };
    const chip = (label, text) => {
      const node = el('button', { type: 'button', class: 'chip', title: text, onclick: () => put(text) }, label);
      chips.push({ node, text });
      return node;
    };
    reply.addEventListener('input', () => { draft.text = reply.value; draft.edited = true; draft.undo = null; undo.hidden = true; mark(); });
    const drafts = c.drafts || [];
    const error = el('p', { class: 'warn', role: 'alert' });
    const note = el('input', { type: 'text', class: 'note', maxlength: '300', placeholder: 'Optional request for the draft. For example: instead of a screenshot, ask only for the time', 'aria-label': 'What the draft should change' });
    note.value = draft.note;
    note.addEventListener('input', () => { draft.note = note.value; });
    const status = el('p', { class: 'hint', role: 'status', text: draft.notice || 'The brief holds the whole conversation, the whole manual, the first check and the style. Paste any assistant\'s answer into the box below: it is checked against the manual.' });
    const setStatus = (text, kind) => { draft.notice = text; status.textContent = text; status.className = kind || 'hint'; };
    const copyBrief = el('button', { type: 'button', class: 'btn btn--primary', text: 'Copy brief for any AI', title: 'Copies the text to paste into Copilot, Gemini, Claude, GPT or another assistant' });
    copyBrief.addEventListener('click', async () => {
      error.textContent = '';
      try {
        const data = await api(`/support/reports/${ticket.id}/brief?note=${encodeURIComponent(note.value)}`);
        try { await navigator.clipboard.writeText(data.text); setStatus(`Brief copied (${data.text.split(/\s+/).length} words). Paste it into the assistant, then paste its reply into the box below.`, 'ok'); }
        catch { reply.value = data.text; draft.text = data.text; setStatus('Your browser blocked copying, so the brief is in the box below. Select it, copy it, then replace it with the reply.', 'warn'); }
      } catch (problem) { error.textContent = problem.message; }
    });
    const drafting = el('button', { type: 'button', class: 'btn', text: 'Draft with local model', title: 'Sends the same brief to the model on this computer. Nothing leaves it.' });
    drafting.addEventListener('click', async () => {
      error.textContent = '';
      drafting.disabled = true; drafting.textContent = 'Drafting...';
      setStatus('The local model is writing. This can take a minute or more.', 'banner');
      try {
        const data = await api(`/support/reports/${ticket.id}/draft`, { method: 'POST', headers: JSON_HEADERS, body: JSON.stringify({ note: note.value }) });
        if (view.current === ticket.id) {
          if (reply.value.trim() && reply.value.trim() !== data.text.trim()) { draft.undo = reply.value; undo.hidden = false; }
          reply.value = data.text; draft.text = data.text; draft.edited = true; mark(); runCheck();
          setStatus(data.note ? `Note from the model: ${data.note}` : 'New draft in the box (Undo brings your text back). Check it below before you send.', 'ok');
        }
      } catch (problem) { setStatus('', 'hint'); error.textContent = problem.message; }
      drafting.disabled = false; drafting.textContent = 'Draft with local model';
    });
    note.addEventListener('keydown', (event) => { if (event.key === 'Enter') { event.preventDefault(); drafting.click(); } });
    const tweak = (text) => el('button', { type: 'button', class: 'chip', onclick: () => {
      if (!note.value.toLowerCase().includes(text.toLowerCase())) note.value = note.value.trim() ? `${note.value.trim().replace(/[.;]+$/, '')}; ${text.toLowerCase()}` : text;
      draft.note = note.value; note.focus();
    } }, text);
    const draftRow = el('div', { class: 'redraft redraft--composer' },
      note,
      copyBrief, drafting,
      el('div', { class: 'chips redraft__tweaks' }, el('span', { class: 'chips__label', text: 'Requests' }), TWEAKS.map(tweak)),
      status);
    const checkBox = el('div', { class: 'check', role: 'status', 'aria-live': 'polite' });
    let checkTimer = null;
    async function runCheck() {
      clearTimeout(checkTimer);
      const text = reply.value.trim();
      if (!text) { checkBox.replaceChildren(); return; }
      if (!view.manual) { try { view.manual = (await api('/support/manual')).sections; } catch { view.manual = []; } }
      if (!view.manual.length) { checkBox.replaceChildren(el('p', { class: 'hint', text: 'The manual could not be loaded, so the reply cannot be checked.' })); return; }
      const found = checkReply(reply.value, view.manual);
      const weak = found.filter((f) => f.level !== 'ok' || f.promise);
      checkBox.replaceChildren(
        el('p', { class: weak.length ? 'banner' : 'hint', text: found.length ? `Check against the manual: ${found.length - found.filter((f) => f.level === 'no').length} of ${found.length} statements are found there${weak.length ? `; look at the ${weak.length} marked below.` : '.'} This is a word match, so you decide.` : 'Nothing to check yet: the reply has no statements, only greetings and questions.' }),
        el('ul', { class: 'check__list' }, found.map((f) => el('li', { class: `check__item check__item--${f.level}` },
          el('span', { class: 'check__tag', text: f.promise && f.level === 'ok' ? 'A promise: is it true?' : `${levelText[f.level]}${f.level !== 'no' ? ` (${f.id})` : ''}${f.promise ? ' · a promise' : ''}` }),
          ' ', f.sentence, f.level !== 'no' && f.level === 'partly' ? el('span', { class: 'check__where', text: ` Closest: ${f.id} ${f.title}` }) : null))));
    }
    reply.addEventListener('input', () => { clearTimeout(checkTimer); checkTimer = setTimeout(runCheck, 400); });
    const send = (solve) => async () => {
      error.textContent = '';
      try {
        const updated = await api(`/support/reports/${ticket.id}/reply`, { method: 'POST', headers: JSON_HEADERS, body: JSON.stringify({ text: reply.value, solve }) });
        draft = { id: null, text: '', edited: false, undo: null, note: '', notice: '' };
        await loadQueue();
        drawTicket(updated);
      } catch (problem) { error.textContent = problem.message; }
    };
    let armed = false;
    const del = el('button', { type: 'button', class: 'btn btn--danger', text: 'Delete ticket', onclick: async () => {
      if (!armed) { armed = true; del.textContent = 'Click again to delete for good'; del.classList.add('armed'); setTimeout(() => { armed = false; del.textContent = 'Delete ticket'; del.classList.remove('armed'); }, 4000); return; }
      await api(`/support/reports/${ticket.id}`, { method: 'DELETE' });
      view.current = null;
      draft = { id: null, text: '', edited: false, undo: null, note: '', notice: '' };
      $('ticket').replaceChildren(el('p', { class: 'empty', text: 'Ticket deleted.' }));
      await loadQueue();
    } });
    $('ticket').replaceChildren(
      el('div', { class: 't-head' }, el('span', { class: 'code', text: ticket.ticket }), el('h1', { text: ticket.subject }), stamp(ticket.state)),
      el('div', { class: 't-meta', text: `${ticket.number} · opened ${when(ticket.created_at)}${ticket.waiting_since ? ` · customer waiting ${age(ticket.waiting_since)}` : ''}` }),
      el('div', { class: 'actions' },
        solved ? el('button', { type: 'button', class: 'btn', text: 'Reopen', onclick: () => act(`/support/reports/${ticket.id}/reopen`) })
          : el('button', { type: 'button', class: 'btn', text: 'Mark solved', onclick: () => act(`/support/reports/${ticket.id}/solve`) }),
        del),
      threadPanel(ticket),
      casePanel(ticket),
      handoffPanel(ticket) || "",
      el('div', { class: 'panel composer' }, el('h2', { class: 'panel__title', text: solved ? 'Reply (this reopens the ticket)' : 'Reply to the customer' }),
        el('div', { class: 'panel__body' },
          drafts.length ? el('div', { class: 'chips' }, el('span', { class: 'chips__label', text: 'Drafts' }), drafts.map((d) => chip(d.label, d.text))) : null,
          el('div', { class: 'chips' }, el('span', { class: 'chips__label', text: 'Quick replies' }), QUICK.map((q) => chip(q.label, q.text)), undo),
          draftRow,
          reply,
          checkBox,
          el('p', { class: 'hint', text: 'The box starts with SupportGuard\'s first draft. Pick another draft or a quick reply, draft with an assistant, or write your own: nothing reaches the customer until you send it.' }),
          error,
          el('div', { class: 'actions' },
            el('button', { type: 'button', class: 'btn btn--primary', text: 'Send reply', onclick: send(false) }),
            el('button', { type: 'button', class: 'btn', text: 'Send reply and solve', onclick: send(true) })))));
    mark();
    runCheck();
    // A ticket still being checked refreshes itself until the case file arrives.
    clearTimeout(refreshTimer);
    if (ticket.checking || (!ticket.checked && !ticket.send_error)) refreshTimer = setTimeout(() => { if (view.current === ticket.id) openTicket(ticket.id); }, 4000);
  }

  async function act(path) {
    try {
      const updated = await api(path, { method: 'POST' });
      await loadQueue();
      drawTicket(updated);
    } catch (error) { $('ticket').prepend(el('p', { class: 'warn', role: 'alert', text: error.message })); }
  }

  // ----- start -----

  function gate(message, linkText) {
    $('desk').hidden = true;
    const box = $('gate');
    box.hidden = false;
    box.replaceChildren(message, ' ', el('a', { href: '/', text: linkText }));
  }

  async function start() {
    try { await loadQueue(); } catch (error) {
      if (error.status === 401) {
        // On the public demo there is no sign-in: offer to start a demo visit and come straight back to the desk.
        let demo = false;
        try { demo = !!(await (await fetch('/auth/me')).json()).demo; } catch { /* treat as not a demo */ }
        if (demo) {
          $('desk').hidden = true;
          const box = $('gate');
          box.hidden = false;
          box.replaceChildren('This is the demo support desk. Start a demo visit to see the invented customers\u2019 tickets. ', el('a', { href: '/auth/demo/login?to=/desk', text: 'Start the demo' }));
        } else gate('Sign in to Orbitly first.', 'Go to Orbitly');
      }
      else if (error.status === 404) gate('Nothing to see here.', 'Back to Orbitly');
      else gate(`The desk could not load: ${error.message}.`, 'Back to Orbitly');
      return;
    }
    $('desk').hidden = false;
    $('search').addEventListener('input', (event) => { view.query = event.target.value; drawRows(); });
    // New reports appear by themselves; the page asks quietly while it is visible.
    setInterval(() => { if (!document.hidden) loadQueue().catch(() => {}); }, 15000);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) loadQueue().catch(() => {}); });
    const first = sortTickets(view.tickets.filter(FILTERS[0].test))[0];
    if (first) openTicket(first.id);
  }

  start();
})();
