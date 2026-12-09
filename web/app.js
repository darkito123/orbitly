/* Orbitly web app. Plain JavaScript, no build step.
   It talks to the backend: /rotation, /next, /shifts, /exceptions. */
(() => {
  'use strict';

  const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const LEAVE_LABELS = { vacation: 'Vacation', sick: 'Sick', public_holiday: 'Public holiday (off)', other: 'Other' };
  const KIND_NAMES = { normal: 'Normal', night: 'Night', custom: 'Custom' };

  const state = {
    rotation: null,
    tz: 'Europe/Amsterdam',
    weekStart: null,
    shifts: [],
    markers: [],
    exceptions: [],
    events: [],
    todayEvents: [],
    next: null,
    sheetDay: null,
    sheetFrom: 'day',
    themePref: 'auto',
    ringBuilt: false,
    animated: false,
  };

  const $ = (id) => document.getElementById(id);

  // ---------- small helpers ----------

  function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (value === false || value == null) continue;
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = value;
      else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else if (value === true) node.setAttribute(key, '');
      else node.setAttribute(key, value);
    }
    for (const child of children.flat()) {
      if (child == null || child === false) continue;
      node.append(child.nodeType ? child : document.createTextNode(child));
    }
    return node;
  }

  async function api(path, options) {
    let response;
    try {
      response = await fetch(path, options);
    } catch {
      throw new Error("Can't reach the Orbitly server. Start it and reload the page.");
    }
    if (response.status === 204) return null;
    let data = null;
    try { data = await response.json(); } catch { /* no body */ }
    if (!response.ok) {
      const detail = data && data.detail;
      throw new Error(typeof detail === 'string' ? detail : `The server said no (${response.status}).`);
    }
    return data;
  }

  // dates are handled as "YYYY-MM-DD" strings in the rotation's time zone
  const ymdFormat = () => new Intl.DateTimeFormat('en-CA', { timeZone: state.tz, year: 'numeric', month: '2-digit', day: '2-digit' });
  const timeFormat = () => new Intl.DateTimeFormat('en-GB', { timeZone: state.tz, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
  const todayYmd = () => ymdFormat().format(new Date());
  const ymdMs = (ymd) => { const [y, m, d] = ymd.split('-').map(Number); return Date.UTC(y, m - 1, d); };
  const msYmd = (ms) => new Date(ms).toISOString().slice(0, 10);
  const addDays = (ymd, n) => msYmd(ymdMs(ymd) + n * 86400000);
  const weekdayIndex = (ymd) => (new Date(ymdMs(ymd)).getUTCDay() + 6) % 7; // Monday = 0
  const mondayOf = (ymd) => addDays(ymd, -weekdayIndex(ymd));
  const dayNumber = (ymd) => Number(ymd.slice(8, 10));
  const monthName = (ymd) => MONTHS[Number(ymd.slice(5, 7)) - 1];
  const fmtDay = (ymd) => `${DAYS[weekdayIndex(ymd)]} ${dayNumber(ymd)} ${monthName(ymd)}`;
  const fmtTime = (iso) => timeFormat().format(new Date(iso));
  const minutesOfDay = (hhmm) => { const [h, m] = hhmm.split(':').map(Number); return h * 60 + m; };
  const mod = (a, n) => ((a % n) + n) % n;

  function fmtSpan(ms) {
    const total = Math.max(0, Math.floor(ms / 60000));
    const d = Math.floor(total / 1440);
    const h = Math.floor((total % 1440) / 60);
    const m = total % 60;
    if (d) return `${d} d ${h} h`;
    if (h) return `${h} h ${m} min`;
    return `${m} min`;
  }

  // ---------- where am I in the cycle ----------

  function cycleInfo() {
    const rotation = state.rotation;
    const n = rotation.week_pattern.length;
    const now = new Date();
    const today = todayYmd();
    const days = Math.round((ymdMs(today) - ymdMs(rotation.anchor_monday)) / 86400000);
    const weekIndex = mod(Math.floor(days / 7), n);
    const dayInWeek = mod(days, 7);
    const [hh, mm] = timeFormat().format(now).split(':').map(Number);
    const fraction = (weekIndex + (dayInWeek + (hh * 60 + mm) / 1440) / 7) / n;
    return { n, weekIndex, kind: rotation.week_pattern[weekIndex], fraction };
  }

  // ---------- theme ----------

  function applyTheme() {
    let theme = state.themePref;
    if (theme === 'auto') theme = state.rotation && cycleInfo().kind === 'night' ? 'night' : 'day';
    document.documentElement.dataset.theme = theme;
    const color = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim();
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta && color) meta.setAttribute('content', color);
    const names = { auto: 'Auto', day: 'Day', night: 'Night' };
    const button = $('theme');
    button.textContent = names[state.themePref];
    button.setAttribute('aria-label', `Theme: ${state.themePref === 'auto' ? 'automatic, follows your week' : state.themePref}. Tap to change.`);
  }

  function loadThemePref() {
    try {
      const saved = localStorage.getItem('orbitly-theme');
      if (saved === 'day' || saved === 'night' || saved === 'auto') state.themePref = saved;
    } catch { /* storage unavailable */ }
  }

  function cycleTheme() {
    const order = ['auto', 'day', 'night'];
    state.themePref = order[(order.indexOf(state.themePref) + 1) % order.length];
    try { localStorage.setItem('orbitly-theme', state.themePref); } catch { /* ignore */ }
    applyTheme();
  }

  // ---------- the orbit ring ----------

  const RING = { c: 160, r: 136 };
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const svgEl = (tag, attrs) => {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    return node;
  };
  const pointAt = (fraction) => {
    const angle = fraction * 2 * Math.PI - Math.PI / 2;
    return { x: RING.c + RING.r * Math.cos(angle), y: RING.c + RING.r * Math.sin(angle) };
  };

  function buildRing() {
    const svg = $('ring-svg');
    svg.replaceChildren();
    const { n, weekIndex } = cycleInfo();
    const gap = 0.006;
    svg.append(svgEl('circle', { class: 'track', cx: RING.c, cy: RING.c, r: RING.r + 22 }));
    state.rotation.week_pattern.forEach((kind, i) => {
      const a = pointAt(i / n + gap);
      const b = pointAt((i + 1) / n - gap);
      const large = 1 / n - 2 * gap > 0.5 ? 1 : 0;
      const d = `M ${a.x.toFixed(2)} ${a.y.toFixed(2)} A ${RING.r} ${RING.r} 0 ${large} 1 ${b.x.toFixed(2)} ${b.y.toFixed(2)}`;
      const cls = `seg seg--${kind === 'night' ? 'night' : 'normal'}${i === weekIndex ? ' seg--here' : ''}`;
      const path = svgEl('path', { class: cls, d });
      const title = svgEl('title', {});
      title.textContent = `Week ${i + 1} of ${n}: ${kind}`;
      path.append(title);
      svg.append(path);
    });
    svg.append(svgEl('circle', { class: 'planet-halo', id: 'halo', r: 17, cx: RING.c, cy: RING.r }));
    svg.append(svgEl('circle', { class: 'planet', id: 'planet', r: 9, cx: RING.c, cy: RING.r }));
    state.ringBuilt = true;
  }

  function placePlanet(fraction) {
    const p = pointAt(fraction);
    for (const id of ['planet', 'halo']) {
      const node = $(id);
      if (node) { node.setAttribute('cx', p.x.toFixed(2)); node.setAttribute('cy', p.y.toFixed(2)); }
    }
  }

  function movePlanet() {
    const target = cycleInfo().fraction;
    const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (state.animated || reduce) { placePlanet(target); state.animated = true; return; }
    state.animated = true;
    const from = target - 0.07;
    const start = performance.now();
    const duration = 1300;
    const step = (now) => {
      const t = Math.min(1, (now - start) / duration);
      const eased = 1 - Math.pow(1 - t, 3);
      placePlanet(from + (target - from) * eased);
      if (t < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }

  // ---------- the hero: next shift ----------

  function renderHero() {
    const info = cycleInfo();
    $('cycle').textContent = `Week ${info.weekIndex + 1} of ${info.n}, ${info.kind} week`;
    const data = state.next;
    if (!data) return;
    const shift = data.shift;
    if (!shift) {
      $('hero-label').textContent = 'Next shift';
      $('hero-count').textContent = 'None';
      $('hero-what').textContent = 'Nothing planned';
      $('hero-what').removeAttribute('data-kind');
      $('hero-when').textContent = 'in the next 120 days';
      return;
    }
    const start = new Date(shift.start);
    const end = new Date(shift.end);
    const inProgress = Date.now() >= start.getTime() && Date.now() < end.getTime();
    const kindName = KIND_NAMES[shift.kind] || shift.kind;
    $('hero-label').textContent = inProgress ? 'Ends in' : 'Next shift in';
    $('hero-count').textContent = fmtSpan((inProgress ? end : start).getTime() - Date.now());
    $('hero-what').textContent = `${kindName} shift`;
    $('hero-what').dataset.kind = shift.kind;
    $('hero-when').textContent = `${fmtDay(shift.day)}, ${fmtTime(shift.start)}–${fmtTime(shift.end)}`;
  }

  async function loadNext() {
    state.next = await api('/next');
    renderHero();
  }

  // ---------- today card ----------

  function clashBadges(event) {
    const seen = new Set();
    const badges = [];
    for (const clash of event.clashes || []) {
      const text = clash.with === 'off-shift' ? 'Outside your shift' : `Clashes with ${clash.label}`;
      if (!seen.has(text)) { seen.add(text); badges.push(el('span', { class: 'badge badge--clash', text })); }
    }
    return badges;
  }

  function renderToday() {
    const list = $('today-list');
    list.replaceChildren();
    if (!state.todayEvents.length) {
      list.append(el('li', { class: 'today__empty', text: 'No meetings or plans today.' }));
      return;
    }
    state.todayEvents.forEach((event) => {
      list.append(el('li', { class: 'today__item' },
        el('div', { class: 'today__line' },
          el('span', { class: 'day__time', text: `${fmtTime(event.start)}–${fmtTime(event.end)}` }),
          el('span', { class: 'day__title', text: event.title }),
          event.needs_office ? el('span', { class: 'badge badge--office', text: 'In the office' }) : null,
        ),
        clashBadges(event).length ? el('div', { class: 'today__line' }, clashBadges(event)) : null,
      ));
    });
  }

  async function loadToday() {
    const today = todayYmd();
    state.todayEvents = await api(`/events?start=${today}&end=${today}`);
    renderToday();
  }

  // ---------- the week ----------

  function describeMarker(marker) {
    if (marker.marker === 'leave') {
      if (marker.reason === 'other') return marker.label || 'Leave';
      return LEAVE_LABELS[marker.reason] || 'Leave';
    }
    if (marker.marker === 'cancel') return 'Shift cancelled';
    return marker.label || 'Label';
  }

  function sourceBadge(shift) {
    if (shift.source === 'extra') return 'Extra shift';
    if (shift.source === 'swap') return 'Swapped';
    return null;
  }

  function barFor(shift) {
    const startMin = minutesOfDay(fmtTime(shift.start));
    const endMin = minutesOfDay(fmtTime(shift.end));
    const spill = endMin <= startMin;
    const stop = spill ? 1440 : endMin;
    const seg = el('span', {
      class: `bar__seg${spill ? ' bar__seg--spill' : ''}`,
      'data-kind': shift.kind,
      style: `left:${(startMin / 1440) * 100}%;width:${((stop - startMin) / 1440) * 100}%`,
    });
    return el('div', { class: 'bar', 'aria-hidden': 'true' }, seg);
  }

  function renderWeek() {
    const list = $('days');
    list.replaceChildren();
    const today = todayYmd();
    const first = state.weekStart;
    const last = addDays(first, 6);
    const range = monthName(first) === monthName(last)
      ? `${dayNumber(first)}–${dayNumber(last)} ${monthName(last)}`
      : `${dayNumber(first)} ${monthName(first)}–${dayNumber(last)} ${monthName(last)}`;
    const title = $('week-title');
    title.replaceChildren(range);
    if (first === mondayOf(today)) title.append(el('span', { class: 'week__sub', text: 'This week' }));

    for (let i = 0; i < 7; i += 1) {
      const ymd = addDays(first, i);
      const shifts = state.shifts.filter((s) => s.day === ymd);
      const markers = state.markers.filter((m) => m.day === ymd);
      const events = state.events.filter((e) => e.day === ymd);
      const body = el('div', { class: 'day__body' });

      shifts.forEach((shift) => {
        const badge = sourceBadge(shift);
        body.append(el('div', { class: 'day__line' },
          el('span', { class: 'day__kind', 'data-kind': shift.kind, text: KIND_NAMES[shift.kind] || shift.kind }),
          el('span', { class: 'day__time', text: `${fmtTime(shift.start)}–${fmtTime(shift.end)}` }),
          badge ? el('span', { class: 'badge', text: badge }) : null,
          shift.label ? el('span', { class: 'day__note', text: shift.label }) : null,
        ));
        body.append(barFor(shift));
      });
      events.forEach((event) => {
        body.append(el('div', { class: 'day__line day__line--event' },
          el('span', { class: 'day__time', text: `${fmtTime(event.start)}–${fmtTime(event.end)}` }),
          el('span', { class: 'day__title', text: event.title }),
          event.needs_office ? el('span', { class: 'badge badge--office', text: 'In the office' }) : null,
          clashBadges(event),
        ));
      });
      markers.forEach((marker) => {
        body.append(el('div', { class: 'day__line' },
          el('span', { class: 'badge', text: describeMarker(marker) }),
        ));
      });
      if (!shifts.length && !markers.length && !events.length) {
        body.append(el('div', { class: 'day__line' }, el('span', { class: 'day__free', text: 'Free' })));
      }

      const isToday = ymd === today;
      const spoken = `${fmtDay(ymd)}${isToday ? ', today' : ''}. Tap to change this day.`;
      const button = el('button', {
        type: 'button',
        class: `day${isToday ? ' day--today' : ''}${ymd < today ? ' day--past' : ''}`,
        'aria-label': spoken,
        onclick: () => openSheet(ymd),
      },
        el('span', { class: 'day__date' },
          el('span', { class: 'day__name' }, isToday ? el('span', { class: 'dot', 'aria-hidden': 'true' }) : null, DAYS[i]),
          el('span', { class: 'day__num', text: `${dayNumber(ymd)} ${monthName(ymd)}` }),
        ),
        body,
      );
      list.append(el('li', {}, button));
    }
  }

  async function loadWeek() {
    const start = state.weekStart;
    const end = addDays(start, 6);
    const [shifts, exceptions, events] = await Promise.all([
      api(`/shifts?start=${start}&end=${end}`),
      api(`/exceptions?start=${start}&end=${end}`),
      api(`/events?start=${start}&end=${end}`),
    ]);
    state.shifts = shifts.shifts;
    state.markers = shifts.markers;
    state.exceptions = exceptions;
    state.events = events;
    renderWeek();
  }

  // ---------- toast with undo ----------

  let toastTimer = null;
  function toast(message, undo) {
    const box = $('toast');
    box.replaceChildren(el('span', { text: message }));
    if (undo) {
      box.append(el('button', { type: 'button', text: 'Undo', onclick: async () => {
        hideToast();
        try { await undo(); } catch (error) { showProblem(error.message); }
      } }));
    }
    box.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(hideToast, undo ? 9000 : 3500);
  }
  function hideToast() { $('toast').hidden = true; }

  function showProblem(message) {
    const box = $('problem');
    box.textContent = message || '';
    box.hidden = !message;
  }

  // ---------- the tap-a-day sheet ----------

  const sheet = () => $('sheet');
  const sheetBody = () => $('sheet-body');

  function dayRotationShift(ymd) {
    return state.shifts.find((s) => s.day === ymd && s.source === 'rotation');
  }

  function openSheet(ymd) {
    state.sheetDay = ymd;
    showActions();
    if (!sheet().open) sheet().showModal();
  }

  function closeSheet() { if (sheet().open) sheet().close(); }

  function setTitle(text) { $('sheet-title').textContent = text; }

  async function removeChange(id) {
    await api(`/exceptions/${id}`, { method: 'DELETE' });
    await refreshAll();
    if (sheet().open) showActions();
    toast('Change removed');
  }

  function describeException(exc) {
    if (exc.kind === 'leave') return exc.reason === 'other' ? (exc.label || 'Leave') : (LEAVE_LABELS[exc.reason] || 'Leave');
    if (exc.kind === 'label') return `Label: ${exc.label}`;
    if (exc.kind === 'cancel') return 'Shift cancelled';
    const what = exc.preset ? (KIND_NAMES[exc.preset] || exc.preset) : `${exc.start}–${exc.end}`;
    return exc.kind === 'extra' ? `Extra shift: ${what}` : `Swapped to: ${what}`;
  }

  function showActions() {
    const ymd = state.sheetDay;
    setTitle(fmtDay(ymd));
    const body = sheetBody();
    body.replaceChildren();

    const shifts = state.shifts.filter((s) => s.day === ymd);
    const summary = shifts.length
      ? shifts.map((s) => `${KIND_NAMES[s.kind] || s.kind} ${fmtTime(s.start)}–${fmtTime(s.end)}`).join(' and ')
      : 'No shift this day.';
    body.append(el('p', { class: 'sheet__sub', text: summary }));

    const changes = state.exceptions.filter((e) => e.day === ymd);
    const dayEvents = state.events.filter((e) => e.day === ymd);
    if (changes.length || dayEvents.length) {
      const items = [];
      changes.forEach((exc) => items.push(el('li', { class: 'change' },
        el('span', { text: describeException(exc) }),
        el('button', { type: 'button', class: 'link', text: 'Remove', 'aria-label': `Remove: ${describeException(exc)}`, onclick: async () => {
          try { await removeChange(exc.id); } catch (error) { showProblem(error.message); }
        } }),
      )));
      dayEvents.forEach((event) => {
        const text = `${event.kind === 'meeting' ? 'Meeting' : 'Item'} ${fmtTime(event.start)}–${fmtTime(event.end)}: ${event.title}`;
        items.push(el('li', { class: 'change' },
          el('span', { text }),
          el('button', { type: 'button', class: 'link', text: 'Remove', 'aria-label': `Remove: ${text}`, onclick: async () => {
            try { await removeEvent(event.id); } catch (error) { showProblem(error.message); }
          } }),
        ));
      });
      body.append(el('ul', { class: 'changes' }, items));
    }

    const hasRotation = Boolean(dayRotationShift(ymd));
    const actions = el('div', { class: 'actions' });
    const add = (label, hint, handler) => actions.append(el('button', { type: 'button', class: 'action', onclick: handler }, label, el('small', { text: hint })));
    if (hasRotation) add('Leave', 'Vacation, sick, holiday', () => showLeave());
    add('Extra shift', 'Add a shift', () => showShiftForm('extra'));
    if (hasRotation) add('Swap shift', 'Change this shift', () => showShiftForm('swap'));
    if (hasRotation) add('Cancel shift', 'Remove this shift', () => saveChange({ day: ymd, kind: 'cancel' }, 'Shift cancelled'));
    add('Label', 'For example public holiday', () => showLabel());
    add('Add meeting', 'Time and where', () => { state.sheetFrom = 'day'; showEventForm('meeting'); });
    add('Add life item', 'Delivery, appointment', () => { state.sheetFrom = 'day'; showEventForm('life'); });
    body.append(actions);
  }

  function backButton(handler = showActions) {
    return el('button', { type: 'button', class: 'secondary', text: 'Back', onclick: handler });
  }

  // ----- meetings and life items -----

  async function removeEvent(id) {
    await api(`/events/${id}`, { method: 'DELETE' });
    await refreshAll();
    if (sheet().open) showActions();
    toast('Removed');
  }

  function openAdd() {
    state.sheetDay = todayYmd();
    state.sheetFrom = 'add';
    showAddChoice();
    if (!sheet().open) sheet().showModal();
  }

  function showAddChoice() {
    setTitle('Add to your timeline');
    const body = sheetBody();
    body.replaceChildren();
    body.append(el('p', { class: 'sheet__sub', text: 'Meetings and life items show up next to your shifts, and clashes are marked.' }));
    body.append(el('div', { class: 'actions' },
      el('button', { type: 'button', class: 'action', onclick: () => showEventForm('meeting') }, 'Meeting', el('small', { text: 'With an in-the-office mark' })),
      el('button', { type: 'button', class: 'action', onclick: () => showEventForm('life') }, 'Life item', el('small', { text: 'Delivery, appointment' })),
    ));
  }

  function showEventForm(kind) {
    const meeting = kind === 'meeting';
    const fallbackDay = state.sheetDay || todayYmd();
    setTitle(meeting ? 'Add a meeting' : 'Add a life item');
    const body = sheetBody();
    body.replaceChildren();
    const title = el('input', { type: 'text', id: 'ev-title', maxlength: '80', autocomplete: 'off',
      placeholder: meeting ? 'Meeting (optional)' : 'For example Package delivery' });
    const day = el('input', { type: 'date', id: 'ev-day', value: fallbackDay });
    const start = el('input', { type: 'time', id: 'ev-start', value: meeting ? '14:00' : '13:00' });
    const end = el('input', { type: 'time', id: 'ev-end', value: meeting ? '15:00' : '17:00' });
    const office = el('input', { type: 'checkbox', id: 'ev-office' });
    const error = el('p', { class: 'error', role: 'alert' });
    const submit = el('button', { type: 'submit', class: 'primary', text: meeting ? 'Add meeting' : 'Add item' });
    const form = el('form', { novalidate: true },
      el('div', { class: 'field' }, el('label', { for: 'ev-title', text: meeting ? 'Title' : 'What is it' }), title),
      el('div', { class: 'field' }, el('label', { for: 'ev-day', text: 'Day' }), day),
      el('div', { class: 'times' },
        el('div', { class: 'field' }, el('label', { for: 'ev-start', text: 'Starts' }), start),
        el('div', { class: 'field' }, el('label', { for: 'ev-end', text: 'Ends' }), end)),
      meeting ? el('label', { class: 'check', for: 'ev-office' }, office, 'In the office') : null,
      error, submit,
      backButton(state.sheetFrom === 'add' ? showAddChoice : showActions));
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      submit.disabled = true;
      const payload = { kind, day: day.value, title: title.value.trim(), start: start.value, end: end.value };
      if (meeting) payload.needs_office = office.checked;
      try {
        const saved = await api('/events', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
        closeSheet();
        await refreshAll();
        toast(meeting ? 'Meeting added' : 'Item added', async () => {
          await api(`/events/${saved.id}`, { method: 'DELETE' });
          await refreshAll();
          toast('Removed');
        });
      } catch (problem) {
        error.textContent = problem.message;
        submit.disabled = false;
      }
    });
    body.append(form);
  }

  // ----- your data -----

  function openData() {
    showData();
    if (!sheet().open) sheet().showModal();
  }

  function showData() {
    setTitle('Your data');
    const body = sheetBody();
    body.replaceChildren();
    body.append(el('p', { class: 'sheet__sub', text: 'Everything you entered is yours. Download it, or delete it.' }));
    body.append(el('div', { class: 'actions' },
      el('a', { class: 'action', href: '/export.json', download: 'orbitly-export.json' }, 'Download all', el('small', { text: 'JSON file' })),
      el('a', { class: 'action', href: '/export.csv', download: 'orbitly-calendar.csv' }, 'Download calendar', el('small', { text: 'CSV, next 12 months' })),
    ));
    body.append(el('button', { type: 'button', class: 'action danger', style: 'width:100%;margin-top:14px', onclick: showDeleteConfirm }, 'Delete my changes and items', el('small', { text: 'Your rotation stays' })));
  }

  function showDeleteConfirm() {
    setTitle('Delete your data?');
    const body = sheetBody();
    body.replaceChildren();
    const error = el('p', { class: 'error', role: 'alert' });
    const confirm = el('button', { type: 'button', class: 'primary', text: 'Delete everything', onclick: async () => {
      confirm.disabled = true;
      try {
        const result = await api('/data', { method: 'DELETE' });
        closeSheet();
        await refreshAll();
        toast(`Deleted ${result.day_changes} day changes and ${result.events} items`);
      } catch (problem) {
        error.textContent = problem.message;
        confirm.disabled = false;
      }
    } });
    body.append(
      el('p', { class: 'note', text: 'This removes all your leave, swaps, extra shifts, labels, meetings and life items. Your rotation stays. It cannot be undone.' }),
      error, confirm, backButton(showData),
    );
  }

  async function saveChange(payload, doneMessage, errorBox, submit) {
    if (submit) submit.disabled = true;
    try {
      const saved = await api('/exceptions', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
      closeSheet();
      await refreshAll();
      toast(doneMessage, async () => {
        await api(`/exceptions/${saved.id}`, { method: 'DELETE' });
        await refreshAll();
        toast('Change removed');
      });
    } catch (error) {
      if (errorBox) errorBox.textContent = error.message; else showProblem(error.message);
      if (submit) submit.disabled = false;
    }
  }

  function choice(name, value, label, checked) {
    return el('label', { class: 'choice' },
      el('input', { type: 'radio', name, value, checked: checked || false }),
      el('span', { text: label }),
    );
  }

  function showLeave() {
    const ymd = state.sheetDay;
    setTitle(`Leave on ${fmtDay(ymd)}`);
    const body = sheetBody();
    body.replaceChildren();
    const nameInput = el('input', { type: 'text', id: 'leave-name', maxlength: '60', placeholder: 'For example Moving day', autocomplete: 'off' });
    const nameField = el('div', { class: 'field', hidden: true }, el('label', { for: 'leave-name', text: 'Name it' }), nameInput);
    const reasons = el('fieldset', { class: 'field' }, el('legend', { text: 'Reason' }),
      el('div', { class: 'choices' },
        choice('reason', 'vacation', 'Vacation', true),
        choice('reason', 'sick', 'Sick'),
        choice('reason', 'public_holiday', 'Public holiday (off)'),
        choice('reason', 'other', 'Other'),
      ));
    const error = el('p', { class: 'error', role: 'alert' });
    const submit = el('button', { type: 'submit', class: 'primary', text: 'Add leave' });
    const form = el('form', { novalidate: true }, reasons, nameField, error, submit, backButton());
    form.addEventListener('change', () => {
      const reason = form.querySelector('input[name="reason"]:checked').value;
      nameField.hidden = reason !== 'other';
      if (reason === 'other') nameInput.focus();
    });
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      const reason = form.querySelector('input[name="reason"]:checked').value;
      const payload = { day: ymd, kind: 'leave', reason };
      if (reason === 'other') payload.label = nameInput.value.trim();
      saveChange(payload, 'Leave added', error, submit);
    });
    body.append(form);
  }

  function showShiftForm(kind) {
    const ymd = state.sheetDay;
    const templates = state.rotation.templates;
    const swap = kind === 'swap';
    setTitle(`${swap ? 'Swap shift' : 'Extra shift'} on ${fmtDay(ymd)}`);
    const body = sheetBody();
    body.replaceChildren();
    const presets = Object.entries(templates).map(([name, t], index) =>
      choice('preset', name, `${KIND_NAMES[name] || name} ${t.start}–${t.end}`, index === 0));
    presets.push(choice('preset', 'custom', 'Custom times'));
    const start = el('input', { type: 'time', id: 'shift-start', value: '09:00' });
    const end = el('input', { type: 'time', id: 'shift-end', value: '17:00' });
    const times = el('div', { class: 'times', hidden: true },
      el('div', { class: 'field' }, el('label', { for: 'shift-start', text: 'Starts' }), start),
      el('div', { class: 'field' }, el('label', { for: 'shift-end', text: 'Ends' }), end));
    const error = el('p', { class: 'error', role: 'alert' });
    const submit = el('button', { type: 'submit', class: 'primary', text: swap ? 'Swap shift' : 'Add extra shift' });
    const form = el('form', { novalidate: true },
      el('fieldset', { class: 'field' }, el('legend', { text: 'Which shift' }), el('div', { class: 'choices' }, presets)),
      times, error, submit, backButton());
    form.addEventListener('change', () => {
      times.hidden = form.querySelector('input[name="preset"]:checked').value !== 'custom';
    });
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      const picked = form.querySelector('input[name="preset"]:checked').value;
      const payload = { day: ymd, kind };
      if (picked === 'custom') { payload.start = start.value; payload.end = end.value; } else { payload.preset = picked; }
      saveChange(payload, swap ? 'Shift swapped' : 'Extra shift added', error, submit);
    });
    body.append(form);
  }

  function showLabel() {
    const ymd = state.sheetDay;
    setTitle(`Label on ${fmtDay(ymd)}`);
    const body = sheetBody();
    body.replaceChildren();
    const input = el('input', { type: 'text', id: 'label-text', maxlength: '60', placeholder: 'For example Public holiday', autocomplete: 'off' });
    const quick = el('button', { type: 'button', class: 'ghost', text: 'Public holiday', onclick: () => { input.value = 'Public holiday'; input.focus(); } });
    const error = el('p', { class: 'error', role: 'alert' });
    const submit = el('button', { type: 'submit', class: 'primary', text: 'Add label' });
    const form = el('form', { novalidate: true },
      el('div', { class: 'field' }, el('label', { for: 'label-text', text: 'Label (your shift stays)' }), input, quick),
      error, submit, backButton());
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      saveChange({ day: ymd, kind: 'label', label: input.value.trim() }, 'Label added', error, submit);
    });
    body.append(form);
  }

  // ---------- starting up ----------

  async function refreshAll() {
    await Promise.all([loadWeek(), loadNext(), loadToday()]);
    applyTheme();
    if (state.ringBuilt) buildRing();
    movePlanet();
  }

  async function init() {
    loadThemePref();
    applyTheme();
    $('theme').addEventListener('click', cycleTheme);
    $('add').addEventListener('click', openAdd);
    $('data-open').addEventListener('click', openData);
    $('sheet-close').addEventListener('click', closeSheet);
    sheet().addEventListener('click', (event) => { if (event.target === sheet()) closeSheet(); });
    try {
      state.rotation = await api('/rotation');
      state.tz = state.rotation.timezone;
      state.weekStart = mondayOf(todayYmd());
      $('prev').addEventListener('click', () => { state.weekStart = addDays(state.weekStart, -7); loadWeek().catch((e) => showProblem(e.message)); });
      $('next').addEventListener('click', () => { state.weekStart = addDays(state.weekStart, 7); loadWeek().catch((e) => showProblem(e.message)); });
      $('today').addEventListener('click', () => { state.weekStart = mondayOf(todayYmd()); loadWeek().catch((e) => showProblem(e.message)); });
      buildRing();
      await refreshAll();
      showProblem('');
      setInterval(renderHero, 30000);
      setInterval(() => { loadNext().catch(() => {}); }, 300000);
      document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshAll().catch(() => {}); });
    } catch (error) {
      $('hero-label').textContent = 'Orbitly';
      $('hero-count').textContent = 'Offline';
      showProblem(error.message);
    }
    if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});
  }

  init();
})();
