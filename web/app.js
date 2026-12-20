/* Orbitly web app. Plain JavaScript, no build step.
   It talks to the backend: /rotation, /next, /shifts, /exceptions. */
(() => {
  'use strict';

  const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const LEAVE_LABELS = { vacation: 'Vacation', sick: 'Sick', public_holiday: 'Public holiday (off)', other: 'Other' };
  const KIND_NAMES = { normal: 'Normal', night: 'Night', custom: 'Custom', off: 'Off' };
  const WEEK_CHOICES = [['normal', 'Normal shifts'], ['night', 'Night shifts'], ['off', 'Off, no shifts']];

  const state = {
    rotation: null,
    tz: 'Europe/Amsterdam',
    weekStart: null,
    shifts: [],
    markers: [],
    exceptions: [],
    events: [],
    todayEvents: [],
    todayMarkers: [],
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
    if (response.status === 401 && !path.startsWith('/auth/')) {
      showSignIn();
      throw new Error('Sign in to continue.');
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

  // The ring is about time, so it matches the number in the middle: before a shift it fills as the shift gets
  // closer (empty at 24 h away, full when it starts); during a shift it fills as the shift runs.
  const RING_HORIZON_MS = 24 * 3600 * 1000;

  function ringFraction() {
    const shift = state.next && state.next.shift;
    if (!shift) return 0;
    const start = new Date(shift.start).getTime();
    const end = new Date(shift.end).getTime();
    const now = Date.now();
    if (now >= start && now < end) return (now - start) / (end - start);
    return 1 - Math.min(1, Math.max(0, (start - now) / RING_HORIZON_MS));
  }

  function buildRing() {
    const svg = $('ring-svg');
    svg.replaceChildren();
    svg.append(svgEl('circle', { class: 'track', cx: RING.c, cy: RING.c, r: RING.r + 22 }));
    svg.append(svgEl('circle', { class: 'lane', cx: RING.c, cy: RING.c, r: RING.r }));
    svg.append(svgEl('circle', {
      class: 'prog', id: 'prog', cx: RING.c, cy: RING.c, r: RING.r, pathLength: 1,
      'stroke-dasharray': '0 1', transform: `rotate(-90 ${RING.c} ${RING.c})`,
    }));
    svg.append(svgEl('circle', { class: 'planet-halo', id: 'halo', r: 17, cx: RING.c, cy: RING.r }));
    svg.append(svgEl('circle', { class: 'planet', id: 'planet', r: 9, cx: RING.c, cy: RING.r }));
    state.ringBuilt = true;
    updateRing(ringFraction());
  }

  function placePlanet(fraction) {
    const p = pointAt(fraction);
    for (const id of ['planet', 'halo']) {
      const node = $(id);
      if (node) { node.setAttribute('cx', p.x.toFixed(2)); node.setAttribute('cy', p.y.toFixed(2)); }
    }
  }

  function updateRing(fraction) {
    const prog = $('prog');
    if (!prog) return;
    const f = Math.min(1, Math.max(0, fraction));
    prog.setAttribute('stroke-dasharray', `${f.toFixed(4)} ${(1 - f).toFixed(4)}`);
    const kind = state.next && state.next.shift ? state.next.shift.kind : 'none';
    prog.setAttribute('class', `prog prog--${kind}`);
    placePlanet(f);
  }

  function movePlanet() {
    const target = ringFraction();
    const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (state.animated || reduce) { updateRing(target); state.animated = true; return; }
    state.animated = true;
    const start = performance.now();
    const duration = 1100;
    const step = (now) => {
      const t = Math.min(1, (now - start) / duration);
      updateRing(target * (1 - Math.pow(1 - t, 3)));
      if (t < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }

  // The 7-week rotation as a row of labelled weeks, with this week marked.
  function renderCycle() {
    const info = cycleInfo();
    const box = $('cycle');
    box.replaceChildren(
      el('span', { class: 'cycle__label', text: `Current week: ${info.weekIndex + 1} of ${info.n}` }),
      el('span', { class: 'cycle__row', role: 'img', 'aria-label': `Your schedule repeats every ${info.n} weeks. This is week ${info.weekIndex + 1}.` },
        ...state.rotation.week_pattern.map((kind, i) => el('span', {
          class: `cycle__pill cycle__pill--${kind === 'night' ? 'night' : kind === 'off' ? 'off' : 'normal'}${i === info.weekIndex ? ' cycle__pill--here' : ''}`,
          title: `Week ${i + 1}: ${kind}`, text: String(i + 1),
        }))),
      el('button', { type: 'button', class: 'link cycle__edit', text: 'Edit schedule', onclick: openSchedule }),
    );
  }

  // ---------- the hero: next shift ----------

  function renderHero() {
    renderCycle();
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

  function eventBadges(event) {
    return [
      event.needs_office ? el('span', { class: 'badge badge--office', text: 'In the office' }) : null,
      event.optional ? el('span', { class: 'badge', text: 'Optional' }) : null,
      event.repeat ? el('span', { class: 'badge', text: 'Repeats' }) : null,
      event.source === 'outlook' ? el('span', { class: 'badge', text: 'Outlook' }) : null,
      ...clashBadges(event),
    ];
  }

  function renderToday() {
    const list = $('today-list');
    list.replaceChildren();
    // Nothing planned today: the week list below already says "Free", so the card stays out of the way.
    const section = document.querySelector('.today');
    section.hidden = !state.todayMarkers.length && !state.todayEvents.length;
    if (section.hidden) return;
    if (state.todayMarkers.length) {
      list.append(el('li', { class: 'today__item' },
        el('div', { class: 'today__line' }, state.todayMarkers.map((m) => el('span', { class: 'badge badge--office', text: describeMarker(m) })))));
    }
    if (!state.todayEvents.length) {
      if (!state.todayMarkers.length) list.append(el('li', { class: 'today__empty', text: 'No meetings or plans today.' }));
      return;
    }
    state.todayEvents.forEach((event) => {
      list.append(el('li', { class: 'today__item' },
        el('div', { class: 'today__line' },
          el('span', { class: 'day__time', text: `${fmtTime(event.start)}–${fmtTime(event.end)}` }),
          el('span', { class: 'day__title', text: event.title }),
        ),
        el('div', { class: 'today__line' }, eventBadges(event)),
      ));
    });
  }

  async function loadToday() {
    const today = todayYmd();
    const [events, shifts] = await Promise.all([
      api(`/events?start=${today}&end=${today}`),
      api(`/shifts?start=${today}&end=${today}`),
    ]);
    state.todayEvents = events;
    state.todayMarkers = shifts.markers;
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

  // ISO week number of the week that starts on the given Monday.
  function isoWeek(monday) {
    const thursday = ymdMs(monday) + 3 * 86400000;
    const year = new Date(thursday).getUTCFullYear();
    return Math.floor((thursday - Date.UTC(year, 0, 1)) / 86400000 / 7) + 1;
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
    const offset = Math.round((ymdMs(first) - ymdMs(mondayOf(today))) / (7 * 86400000));
    const name = offset === 0 ? 'This week' : offset === 1 ? 'Next week' : offset === -1 ? 'Last week'
      : offset > 1 ? `In ${offset} weeks` : `${-offset} weeks ago`;
    title.replaceChildren(name, el('span', { class: 'week__sub', text: range }));
    // The middle button is the week number while you are on the current week, and the way back once you are not.
    const here = $('today');
    here.disabled = offset === 0;
    here.classList.toggle('week__now', offset === 0);
    here.textContent = offset === 0 ? `Week ${isoWeek(first)}` : 'Back to this week';
    here.setAttribute('aria-label', offset === 0 ? `This is week ${isoWeek(first)} of the year` : 'Back to this week');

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
          eventBadges(event),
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
      const spoken = `${fmtDay(ymd)}${isToday ? ', today' : ''}${ymd < today ? ', past' : ''}. Tap to change this day.`;
      const button = el('button', {
        type: 'button',
        class: `day${isToday ? ' day--today' : ''}${ymd < today ? ' day--past' : ''}`,
        'aria-label': spoken,
        onclick: () => openSheet(ymd),
      },
        el('span', { class: 'day__date' },
          el('span', { class: 'day__name' }, isToday ? el('span', { class: 'dot', 'aria-hidden': 'true' }) : null, DAYS[i]),
          el('span', { class: 'day__num', text: `${dayNumber(ymd)} ${monthName(ymd)}` }),
          isToday ? el('span', { class: 'day__today', text: 'Today' }) : null,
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

  function editException(exc) {
    state.sheetDay = exc.day;
    if (exc.kind === 'leave') showLeave(exc);
    else if (exc.kind === 'label') showLabel(exc);
    else showShiftForm(exc.kind, exc);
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
      const buttons = (label, edit, remove) => el('div', { class: 'change__btns' },
        edit ? el('button', { type: 'button', class: 'link', text: 'Edit', 'aria-label': `Edit: ${label}`, onclick: edit }) : null,
        el('button', { type: 'button', class: 'link', text: 'Remove', 'aria-label': `Remove: ${label}`, onclick: async () => {
          try { await remove(); } catch (error) { showProblem(error.message); }
        } }));
      changes.forEach((exc) => {
        const label = describeException(exc);
        items.push(el('li', { class: 'change' },
          el('span', { class: 'change__text', text: label }),
          buttons(label, exc.kind === 'cancel' ? null : () => editException(exc), () => removeChange(exc.id))));
      });
      dayEvents.forEach((event) => {
        const label = `${event.kind === 'meeting' ? 'Meeting' : 'Item'} ${fmtTime(event.start)}–${fmtTime(event.end)}: ${event.title}`;
        const extras = [event.needs_office ? 'In the office' : null, event.optional ? 'Optional' : null, event.repeat ? event.repeat.text : null].filter(Boolean).join(' · ');
        if (event.source === 'outlook') {
          items.push(el('li', { class: 'change' },
            el('span', { class: 'change__text' }, label, el('small', { text: 'From Outlook. Change it there.' }))));
          return;
        }
        items.push(el('li', { class: 'change' },
          el('span', { class: 'change__text' }, label, extras ? el('small', { text: extras }) : null),
          buttons(label, () => { state.sheetFrom = 'day'; showEventForm(event.kind, event); },
            () => (event.series_id ? showRemoveChoice(event) : removeEvent(event)))));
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
    add('Label', 'Office day, public holiday', () => showLabel());
    add('Add meeting', 'Time and where', () => { state.sheetFrom = 'day'; showEventForm('meeting'); });
    add('Add life item', 'Delivery, appointment', () => { state.sheetFrom = 'day'; showEventForm('life'); });
    body.append(actions);
  }

  function backButton(handler = showActions) {
    return el('button', { type: 'button', class: 'secondary', text: 'Back', onclick: handler });
  }

  // ----- meetings and life items -----

  function eventPayload(event) {
    const payload = { kind: event.kind, day: event.day, title: event.title, start: fmtTime(event.start), end: fmtTime(event.end) };
    if (event.kind === 'meeting') { payload.needs_office = event.needs_office; payload.optional = event.optional; }
    return payload;
  }

  async function removeEvent(event) {
    await api(`/events/${event.id}`, { method: 'DELETE' });
    closeSheet();
    await refreshAll();
    toast('Removed', async () => {
      await api('/events', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(eventPayload(event)) });
      await refreshAll();
      toast('Brought back');
    });
  }

  function showRemoveChoice(event) {
    setTitle('Remove repeating meeting');
    const body = sheetBody();
    body.replaceChildren();
    const error = el('p', { class: 'error', role: 'alert' });
    body.append(
      el('p', { class: 'sheet__sub', text: `${event.title} repeats. ${event.repeat ? event.repeat.text + '.' : ''}` }),
      el('div', { class: 'actions' },
        el('button', { type: 'button', class: 'action', onclick: async () => {
          try {
            await api(`/series/${event.series_id}/skips`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ day: event.day }) });
            closeSheet();
            await refreshAll();
            toast('Removed this one', async () => {
              await api(`/series/${event.series_id}/skips/${event.day}`, { method: 'DELETE' });
              await refreshAll();
              toast('Brought back');
            });
          } catch (problem) { error.textContent = problem.message; }
        } }, 'Only this one', el('small', { text: fmtDay(event.day) })),
        el('button', { type: 'button', class: 'action danger', onclick: async () => {
          try {
            await api(`/series/${event.series_id}`, { method: 'DELETE' });
            closeSheet();
            await refreshAll();
            toast('Removed every meeting in the series');
          } catch (problem) { error.textContent = problem.message; }
        } }, 'The whole series', el('small', { text: 'Cannot be undone' })),
      ),
      error, backButton());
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

  function showEventForm(kind, existing) {
    const meeting = kind === 'meeting';
    const editing = Boolean(existing);
    const isSeries = editing && Boolean(existing.series_id);
    const fallbackDay = state.sheetDay || todayYmd();
    setTitle(`${editing ? 'Edit' : 'Add'} ${meeting ? 'a meeting' : 'a life item'}`);
    const body = sheetBody();
    body.replaceChildren();
    const title = el('input', { type: 'text', id: 'ev-title', maxlength: '80', autocomplete: 'off',
      placeholder: meeting ? 'Meeting (optional)' : 'For example Package delivery',
      value: editing && !(meeting && existing.title === 'Meeting') ? existing.title : '' });
    const day = el('input', { type: 'date', id: 'ev-day', value: editing ? existing.day : fallbackDay });
    const start = el('input', { type: 'time', id: 'ev-start', value: editing ? fmtTime(existing.start) : (meeting ? '14:00' : '13:00') });
    const end = el('input', { type: 'time', id: 'ev-end', value: editing ? fmtTime(existing.end) : (meeting ? '15:00' : '17:00') });
    const office = el('input', { type: 'checkbox', id: 'ev-office', checked: editing && existing.needs_office });
    const optional = el('input', { type: 'checkbox', id: 'ev-optional', checked: editing && existing.optional });
    const error = el('p', { class: 'error', role: 'alert' });
    const submit = el('button', { type: 'submit', class: 'primary', text: editing ? 'Save changes' : (meeting ? 'Add meeting' : 'Add item') });

    // repeat controls: when adding, or when changing a whole series
    const canRepeat = !editing || isSeries;
    const every = el('select', { id: 'rp-every' },
      !isSeries ? el('option', { value: '0', text: 'Does not repeat' }) : null,
      el('option', { value: '1', text: 'Every week' }),
      el('option', { value: '2', text: 'Every 2 weeks' }),
      el('option', { value: '3', text: 'Every 3 weeks' }),
      el('option', { value: '4', text: 'Every 4 weeks' }));
    const stopsAfter = !editing || !existing.repeat || existing.repeat.until == null;
    const countInput = el('input', { type: 'number', id: 'rp-count', min: '2', max: '200', inputmode: 'numeric',
      value: String(editing && existing.repeat && existing.repeat.count ? existing.repeat.count : 10) });
    const untilInput = el('input', { type: 'date', id: 'rp-until',
      value: editing && existing.repeat && existing.repeat.until ? existing.repeat.until : addDays(day.value || fallbackDay, 70) });
    const chips = [2, 5, 10].map((n) => el('button', { type: 'button', class: 'ghost', text: `${n} times`, onclick: () => { countInput.value = String(n); stopMode('count'); } }));
    const modeCount = el('input', { type: 'radio', name: 'rp-mode', value: 'count', checked: stopsAfter });
    const modeUntil = el('input', { type: 'radio', name: 'rp-mode', value: 'until', checked: !stopsAfter });
    const stopMode = (mode) => { (mode === 'count' ? modeCount : modeUntil).checked = true; };
    countInput.addEventListener('focus', () => stopMode('count'));
    untilInput.addEventListener('focus', () => stopMode('until'));
    const repeatBox = el('fieldset', { class: 'field repeat', hidden: true },
      el('legend', { text: 'Stops' }),
      el('label', { class: 'choice' }, modeCount, el('span', {}, 'After ', countInput, ' meetings in total')),
      el('div', { class: 'chips' }, chips),
      el('label', { class: 'choice' }, modeUntil, el('span', {}, 'On this date ', untilInput)));
    const showRepeat = () => { repeatBox.hidden = every.value === '0'; };
    if (editing && existing.repeat) every.value = String(existing.repeat.every_weeks);
    showRepeat();
    every.addEventListener('change', showRepeat);

    const form = el('form', { novalidate: true },
      el('div', { class: 'field' }, el('label', { for: 'ev-title', text: meeting ? 'Title' : 'What is it' }), title),
      isSeries ? el('p', { class: 'note', text: `This changes every meeting in the series, starting from the first one. ${existing.repeat ? existing.repeat.text + '.' : ''}` })
        : el('div', { class: 'field' }, el('label', { for: 'ev-day', text: 'Day' }), day),
      el('div', { class: 'times' },
        el('div', { class: 'field' }, el('label', { for: 'ev-start', text: 'Starts' }), start),
        el('div', { class: 'field' }, el('label', { for: 'ev-end', text: 'Ends' }), end)),
      meeting ? el('label', { class: 'check', for: 'ev-office' }, office, 'In the office') : null,
      meeting ? el('label', { class: 'check', for: 'ev-optional' }, optional, 'Optional (I can skip it)') : null,
      canRepeat ? el('div', { class: 'field' }, el('label', { for: 'rp-every', text: 'Repeats' }), every) : null,
      canRepeat ? repeatBox : null,
      error, submit,
      backButton(editing || state.sheetFrom === 'day' ? showActions : showAddChoice));
    if (editing && state.sheetFrom === 'add') form.lastChild.onclick = showAddChoice;

    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      submit.disabled = true;
      const payload = { kind, day: day.value, title: title.value.trim(), start: start.value, end: end.value };
      if (meeting) { payload.needs_office = office.checked; payload.optional = optional.checked; }
      if (canRepeat && every.value !== '0') {
        payload.repeat = { every_weeks: Number(every.value) };
        if (form.querySelector('input[name="rp-mode"]:checked').value === 'count') payload.repeat.count = Number(countInput.value);
        else payload.repeat.until = untilInput.value;
      }
      const json = { 'Content-Type': 'application/json' };
      try {
        if (editing) {
          const url = isSeries ? `/series/${existing.series_id}` : `/events/${existing.id}`;
          await api(url, { method: 'PUT', headers: json, body: JSON.stringify(payload) });
          closeSheet();
          await refreshAll();
          toast(isSeries ? 'Series updated' : 'Saved');
        } else {
          const saved = await api('/events', { method: 'POST', headers: json, body: JSON.stringify(payload) });
          closeSheet();
          await refreshAll();
          const undoUrl = saved.series_id ? `/series/${saved.series_id}` : `/events/${saved.id}`;
          toast(saved.series_id ? 'Repeating meeting added' : (meeting ? 'Meeting added' : 'Item added'), async () => {
            await api(undoUrl, { method: 'DELETE' });
            await refreshAll();
            toast('Removed');
          });
        }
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
    if (state.demo) body.append(el('p', { class: 'sheet__sub', text: 'You are the demo owner, with a made-up profile.' }));
    body.append(el('p', { class: 'sheet__sub', text: 'Everything you entered is yours. Download it, or delete it.' }));
    body.append(el('div', { class: 'actions' },
      el('a', { class: 'action', href: '/export.json', download: 'orbitly-export.json' }, 'Download all', el('small', { text: 'JSON file' })),
      el('a', { class: 'action', href: '/export.csv', download: 'orbitly-calendar.csv' }, 'Download calendar', el('small', { text: 'CSV, next 12 months' })),
    ));
    body.append(el('button', { type: 'button', class: 'action danger', style: 'width:100%;margin-top:14px', onclick: showDeleteConfirm }, 'Delete my changes and items', el('small', { text: 'Your rotation stays' })));
    body.append(el('button', { type: 'button', class: 'action danger', style: 'width:100%;margin-top:10px', onclick: showAccountDelete }, 'Delete my account', el('small', { text: 'Everything, including the sign-in' })));
    body.append(el('div', { class: 'actions', style: 'margin-top:14px' },
      el('button', { type: 'button', class: 'action', onclick: showReportForm }, 'Report a problem', el('small', { text: 'Write to support' })),
      el('button', { type: 'button', class: 'action', onclick: showMyReports }, 'Your reports', el('small', { text: 'And the answers' })),
    ));
    if (state.isOwner) {
      body.append(el('a', { class: 'action', style: 'display:block;margin-top:10px', href: '/desk', target: '_blank', rel: 'noopener' }, state.demo ? 'Open the support desk' : 'Support desk', el('small', { text: state.demo ? 'Invented tickets' : 'Opens in its own page' })));
    }
    body.append(el('p', { class: 'note', text: `Account number: ${state.accountNumber}${state.demo ? ' (demo owner)' : state.isOwner ? ' (owner)' : ''}` }));
    if (!state.demo) {
      const outlookBox = el('div', { class: 'outlook-box' });
      body.append(outlookBox);
      renderOutlook(outlookBox);
    }
    body.append(el('button', { type: 'button', class: 'secondary', text: 'Sign out', onclick: () => { signOut().catch((problem) => showProblem(problem.message)); } }));
  }

  // ----- your schedule (the rotation) -----

  function openSchedule() {
    showSchedule();
    if (!sheet().open) sheet().showModal();
  }

  function showSchedule() {
    const current = state.rotation;
    setTitle('Your schedule');
    const body = sheetBody();
    body.replaceChildren();
    body.append(el('p', { class: 'sheet__sub', text: 'Your shifts repeat in a cycle of weeks. Set the cycle, the days you work and the shift times. Changes you made to single days stay.' }));

    const weeks = [...current.week_pattern];
    const weekList = el('div', { class: 'weeks' });
    const drawWeeks = () => {
      weekList.replaceChildren();
      weeks.forEach((kind, i) => {
        const select = el('select', { 'aria-label': `Week ${i + 1}`, onchange: (event) => { weeks[i] = event.target.value; } },
          WEEK_CHOICES.map(([value, label]) => el('option', { value, text: label, selected: value === kind })));
        weekList.append(el('div', { class: 'weeks__row' },
          el('span', { class: 'weeks__n', text: `Week ${i + 1}` }), select,
          el('button', { type: 'button', class: 'ghost icon', 'aria-label': `Remove week ${i + 1}`, disabled: weeks.length === 1,
            onclick: () => { weeks.splice(i, 1); drawWeeks(); } }, '\u00d7')));
      });
      addWeek.disabled = weeks.length >= 12;
    };
    const addWeek = el('button', { type: 'button', class: 'ghost', text: 'Add a week', onclick: () => { weeks.push('normal'); drawWeeks(); } });

    const anchor = el('input', { type: 'date', id: 'rot-anchor', value: current.anchor_monday });
    const snapNote = el('p', { class: 'note', text: 'Week 1 always starts on a Monday. Pick any day in that week.' });
    anchor.addEventListener('change', () => { if (anchor.value) anchor.value = mondayOf(anchor.value); });

    const days = DAYS.map((name, i) => el('label', { class: 'daypick' },
      el('input', { type: 'checkbox', name: 'workday', value: String(i), checked: current.workdays.includes(i) }), el('span', { text: name })));
    const time = (id, label, value) => el('div', { class: 'field' }, el('label', { for: id, text: label }), el('input', { type: 'time', id, value }));
    const normal = current.templates.normal;
    const night = current.templates.night;
    const times = el('div', { class: 'times' },
      time('rot-n-start', 'Normal shift starts', normal.start), time('rot-n-end', 'Normal shift ends', normal.end),
      time('rot-g-start', 'Night shift starts', night.start), time('rot-g-end', 'Night shift ends', night.end));

    const error = el('p', { class: 'error', role: 'alert' });
    const submit = el('button', { type: 'submit', class: 'primary', text: 'Save schedule' });
    const form = el('form', { novalidate: true },
      el('fieldset', { class: 'field' }, el('legend', { text: 'The cycle' }), weekList, addWeek),
      el('div', { class: 'field' }, el('label', { for: 'rot-anchor', text: 'Week 1 started on' }), anchor, snapNote),
      el('fieldset', { class: 'field' }, el('legend', { text: 'Days you work' }), el('div', { class: 'daypicks' }, days)),
      times,
      el('p', { class: 'note', text: 'This changes all your weeks, past ones too. Your leave, swaps, meetings and plans stay as they are.' }),
      error, submit);
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      error.textContent = '';
      const payload = {
        anchor_monday: anchor.value,
        week_pattern: weeks,
        workdays: [...form.querySelectorAll('input[name="workday"]:checked')].map((box) => Number(box.value)),
        templates: {
          normal: { start: $('rot-n-start').value, end: $('rot-n-end').value },
          night: { start: $('rot-g-start').value, end: $('rot-g-end').value },
        },
      };
      submit.disabled = true;
      try {
        state.rotation = await api('/rotation', { method: 'PUT', headers: JSON_HEADERS, body: JSON.stringify(payload) });
        closeSheet();
        await refreshAll();
        toast('Schedule saved');
      } catch (problem) {
        error.textContent = problem.message;
        submit.disabled = false;
      }
    });
    body.append(form);
    if (!current.is_default) {
      body.append(el('button', { type: 'button', class: 'secondary', text: 'Go back to the standard schedule', onclick: async () => {
        try {
          state.rotation = await api('/rotation', { method: 'DELETE' });
          closeSheet();
          await refreshAll();
          toast('Standard schedule restored');
        } catch (problem) { error.textContent = problem.message; }
      } }));
    }
    body.append(el('button', { type: 'button', class: 'secondary', text: 'Cancel', onclick: closeSheet }));
    drawWeeks();
  }

  // ----- report a problem -----

  const JSON_HEADERS = { 'Content-Type': 'application/json' };
  const when = (iso) => new Date(iso).toLocaleString('en-GB', { timeZone: 'Europe/Amsterdam', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  const chip = (view) => el('span', { class: `chip chip--${view.colour}`, text: view.label });

  // A screenshot is shrunk in the browser first (max 1400 px, JPEG): it is small, and it carries no location data.
  async function shrink(file) {
    const bitmap = await createImageBitmap(file);
    const scale = Math.min(1, 1400 / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const context = canvas.getContext('2d');
    context.fillStyle = '#fff';
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const url = canvas.toDataURL('image/jpeg', 0.82);
    return { data: url.slice(url.indexOf(',') + 1), preview: url };
  }

  // The "Add a screenshot" control: returns the node and a function that gives the chosen pictures.
  function screenshotPicker(error) {
    if (state.demo) return { node: el('p', { class: 'note', text: 'Screenshots are switched off in the demo.' }), images: () => [] };
    const chosen = [];
    const list = el('div', { class: 'shots' });
    const input = el('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp', multiple: true, hidden: true });
    const draw = () => {
      list.replaceChildren(...chosen.map((shot, index) => el('div', { class: 'shot' },
        el('img', { src: shot.preview, alt: `Screenshot ${index + 1}` }),
        el('button', { type: 'button', class: 'shot__x', 'aria-label': `Remove screenshot ${index + 1}`, text: '×', onclick: () => { chosen.splice(index, 1); draw(); } }))));
      add.hidden = chosen.length >= 3;
    };
    const add = el('button', { type: 'button', class: 'secondary shot__add', text: 'Add a screenshot', onclick: () => input.click() });
    input.addEventListener('change', async () => {
      error.textContent = '';
      for (const file of Array.from(input.files)) {
        if (chosen.length >= 3) { error.textContent = 'Up to 3 screenshots.'; break; }
        try { chosen.push(await shrink(file)); } catch { error.textContent = `${file.name} could not be read as an image.`; }
      }
      input.value = '';
      draw();
    });
    return { node: el('div', { class: 'field' }, list, add, input, el('p', { class: 'note', text: 'Only you and support can see screenshots. Hide anything private first.' })),
             images: () => chosen.map((shot) => ({ data: shot.data })) };
  }

  function showReportForm() {
    setTitle('Report a problem');
    const body = sheetBody();
    body.replaceChildren();
    const subject = el('input', { type: 'text', id: 'rp-subject', maxlength: '100', autocomplete: 'off' });
    const text = el('textarea', { id: 'rp-body', rows: '6', maxlength: '2000' });
    const error = el('p', { class: 'error', role: 'alert' });
    const shots = screenshotPicker(error);
    const submit = el('button', { type: 'submit', class: 'primary', text: 'Send report' });
    const form = el('form', { novalidate: true },
      el('p', { class: 'note', text: 'Tell us what happened and what you expected. We only send the title and the message, never your name, your email or your calendar. A person reads every report before anything is sent back.' }),
      el('div', { class: 'field' }, el('label', { for: 'rp-subject', text: 'Title' }), subject),
      el('div', { class: 'field' }, el('label', { for: 'rp-body', text: 'What happened' }), text),
      shots.node, error, submit, backButton(showData));
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      submit.disabled = true;
      error.textContent = '';
      try {
        const made = await api('/reports', { method: 'POST', headers: JSON_HEADERS, body: JSON.stringify({ subject: subject.value, body: text.value, images: shots.images() }) });
        toast(`Ticket ${made.ticket} sent`);
        showMyReports();
      } catch (problem) {
        error.textContent = problem.message;
        submit.disabled = false;
      }
    });
    body.append(form);
    subject.focus();
  }

  function threadView(messages) {
    return el('div', { class: 'thread' }, messages.map((m) => el('div', { class: `msg msg--${m.author}` },
      el('strong', { text: `${m.author === 'owner' ? 'Support' : 'You'} · ${when(m.created_at)}` }),
      el('p', { class: 'report__text', text: m.text }),
      m.images && m.images.length ? el('div', { class: 'shots' }, m.images.map((id) => el('a', { href: `/attachments/${id}`, target: '_blank', rel: 'noopener', class: 'shot' },
        el('img', { src: `/attachments/${id}`, alt: 'Screenshot' })))) : null)));
  }

  async function showMyReports() {
    setTitle('Your reports');
    const body = sheetBody();
    body.replaceChildren(el('p', { class: 'note', text: 'Loading...' }));
    let reports;
    try { reports = await api('/reports'); } catch (problem) { body.replaceChildren(el('p', { class: 'error', text: problem.message }), backButton(showData)); return; }
    body.replaceChildren();
    if (!reports.length) body.append(el('p', { class: 'note', text: 'No reports yet. If something looks wrong, use "Report a problem".' }));
    for (const report of reports) {
      body.append(el('button', { type: 'button', class: `action ticket-row ticket-row--${report.state.colour}`, style: 'width:100%;margin-top:8px', onclick: () => showMyReport(report.id) },
        el('span', { class: 'ticket-row__top' }, el('span', { class: 'ticket-row__code', text: report.ticket }), chip(report.state)),
        report.subject,
        el('small', { text: `Updated ${when(report.updated_at)}` })));
    }
    body.append(el('button', { type: 'button', class: 'primary', text: 'Report a problem', onclick: showReportForm }), backButton(showData));
  }

  async function showMyReport(id) {
    const body = sheetBody();
    let report;
    try { report = (await api('/reports')).find((r) => r.id === id); } catch (problem) { showProblem(problem.message); return; }
    if (!report) { showMyReports(); return; }
    setTitle(`Ticket ${report.ticket}`);
    body.replaceChildren(
      el('h3', { class: 'report__title', text: report.subject }),
      el('p', { class: 'note' }, chip(report.state)),
      threadView(report.messages));
    const solved = report.state.code === 'SOLVED';
    const text = el('textarea', { id: 'rp-more', rows: '4', maxlength: '2000' });
    const error = el('p', { class: 'error', role: 'alert' });
    const shots = screenshotPicker(error);
    const send = el('button', { type: 'button', class: 'primary', text: solved ? 'Reopen with a message' : 'Send', onclick: async () => {
      send.disabled = true;
      error.textContent = '';
      try {
        await api(`/reports/${id}/messages`, { method: 'POST', headers: JSON_HEADERS, body: JSON.stringify({ text: text.value, images: shots.images() }) });
        toast('Message sent');
        showMyReport(id);
      } catch (problem) { error.textContent = problem.message; send.disabled = false; }
    } });
    body.append(el('div', { class: 'field' }, el('label', { for: 'rp-more', text: 'Add more information' }), text), shots.node, error, send);
    if (!solved) {
      body.append(el('button', { type: 'button', class: 'action', style: 'width:100%;margin-top:8px', onclick: async () => {
        try { await api(`/reports/${id}/solve`, { method: 'POST' }); toast('Marked as solved'); showMyReport(id); } catch (problem) { showProblem(problem.message); }
      } }, 'This is solved', el('small', { text: 'Write again any time to reopen it' })));
    }
    body.append(backButton(showMyReports));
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

  async function saveChange(payload, doneMessage, errorBox, submit, editingId) {
    if (submit) submit.disabled = true;
    try {
      const json = { 'Content-Type': 'application/json' };
      if (editingId) {
        await api(`/exceptions/${editingId}`, { method: 'PUT', headers: json, body: JSON.stringify(payload) });
        closeSheet();
        await refreshAll();
        toast('Saved');
        return;
      }
      const saved = await api('/exceptions', { method: 'POST', headers: json, body: JSON.stringify(payload) });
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

  function showLeave(existing) {
    const ymd = state.sheetDay;
    setTitle(`${existing ? 'Edit leave' : 'Leave'} on ${fmtDay(ymd)}`);
    const body = sheetBody();
    body.replaceChildren();
    const nameInput = el('input', { type: 'text', id: 'leave-name', maxlength: '60', placeholder: 'For example Moving day', autocomplete: 'off', value: existing && existing.label ? existing.label : '' });
    const nameField = el('div', { class: 'field', hidden: !(existing && existing.reason === 'other') }, el('label', { for: 'leave-name', text: 'Name it' }), nameInput);
    const reasons = el('fieldset', { class: 'field' }, el('legend', { text: 'Reason' }),
      el('div', { class: 'choices' },
        choice('reason', 'vacation', 'Vacation', !existing || existing.reason === 'vacation'),
        choice('reason', 'sick', 'Sick', existing && existing.reason === 'sick'),
        choice('reason', 'public_holiday', 'Public holiday (off)', existing && existing.reason === 'public_holiday'),
        choice('reason', 'other', 'Other', existing && existing.reason === 'other'),
      ));
    const error = el('p', { class: 'error', role: 'alert' });
    const submit = el('button', { type: 'submit', class: 'primary', text: existing ? 'Save changes' : 'Add leave' });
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
      saveChange(payload, 'Leave added', error, submit, existing && existing.id);
    });
    body.append(form);
  }

  function showShiftForm(kind, existing) {
    const ymd = state.sheetDay;
    const templates = state.rotation.templates;
    const swap = kind === 'swap';
    setTitle(`${existing ? 'Edit' : ''} ${swap ? 'swap' : 'extra shift'} on ${fmtDay(ymd)}`.trim().replace(/^./, (c) => c.toUpperCase()));
    const body = sheetBody();
    body.replaceChildren();
    const presets = Object.entries(templates).map(([name, t], index) =>
      choice('preset', name, `${KIND_NAMES[name] || name} ${t.start}–${t.end}`, existing ? existing.preset === name : index === 0));
    const isCustom = Boolean(existing && !existing.preset);
    presets.push(choice('preset', 'custom', 'Custom times', isCustom));
    const start = el('input', { type: 'time', id: 'shift-start', value: existing && existing.start ? existing.start : '09:00' });
    const end = el('input', { type: 'time', id: 'shift-end', value: existing && existing.end ? existing.end : '17:00' });
    const times = el('div', { class: 'times', hidden: !isCustom },
      el('div', { class: 'field' }, el('label', { for: 'shift-start', text: 'Starts' }), start),
      el('div', { class: 'field' }, el('label', { for: 'shift-end', text: 'Ends' }), end));
    const error = el('p', { class: 'error', role: 'alert' });
    const submit = el('button', { type: 'submit', class: 'primary', text: existing ? 'Save changes' : (swap ? 'Swap shift' : 'Add extra shift') });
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
      saveChange(payload, swap ? 'Shift swapped' : 'Extra shift added', error, submit, existing && existing.id);
    });
    body.append(form);
  }

  function showLabel(existing) {
    const ymd = state.sheetDay;
    setTitle(`${existing ? 'Edit label' : 'Label'} on ${fmtDay(ymd)}`);
    const body = sheetBody();
    body.replaceChildren();
    const input = el('input', { type: 'text', id: 'label-text', maxlength: '60', placeholder: 'For example Public holiday', autocomplete: 'off', value: existing && existing.label ? existing.label : '' });
    const quick = el('div', { class: 'chips' }, ['Office day', 'Public holiday'].map((text) =>
      el('button', { type: 'button', class: 'ghost', text, onclick: () => { input.value = text; input.focus(); } })));
    const error = el('p', { class: 'error', role: 'alert' });
    const submit = el('button', { type: 'submit', class: 'primary', text: existing ? 'Save changes' : 'Add label' });
    const form = el('form', { novalidate: true },
      el('div', { class: 'field' }, el('label', { for: 'label-text', text: 'Label (your shift stays)' }), input, quick),
      error, submit, backButton());
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      saveChange({ day: ymd, kind: 'label', label: input.value.trim() }, 'Label added', error, submit, existing && existing.id);
    });
    body.append(form);
  }

  // ---------- sign-in ----------

  const PROVIDERS = ['google', 'microsoft'];
  const LAST_KEY = 'orbitly_last_login';
  const SIGNIN_MESSAGES = {
    cancelled: 'Sign-in was cancelled.',
    expired: 'The sign-in took too long. Try again.',
    bad_state: 'The sign-in could not be verified. Try again.',
    bad_token: 'The sign-in could not be verified. Try again.',
    closed: 'This Orbitly is private for now, so new accounts are closed.',
    provider_unreachable: 'Could not reach the sign-in service. Try again.',
    provider_refused: 'The sign-in service refused the request. Try again.',
    no_calendar: 'Microsoft did not allow calendar access, so Outlook was not connected.',
    demo_full: 'The demo is busy right now. Try again in a little while.',
  };

  // The browser remembers one word (google or microsoft) so the button you used last comes first.
  // It never goes to the server.
  function lastUsed() {
    try { const value = localStorage.getItem(LAST_KEY); return PROVIDERS.includes(value) ? value : null; } catch { return null; }
  }
  function rememberLastUsed(provider) {
    try { if (PROVIDERS.includes(provider)) localStorage.setItem(LAST_KEY, provider); } catch { /* storage blocked: no hint, nothing breaks */ }
  }

  function readSignInResult() {
    const params = new URLSearchParams(location.search);
    const signedIn = params.get('signed_in');
    const failed = params.get('signin_error');
    if (signedIn) rememberLastUsed(signedIn);
    if (signedIn || failed) history.replaceState(null, '', location.pathname);
    return failed ? (SIGNIN_MESSAGES[failed] || 'The sign-in did not work. Try again.') : '';
  }

  // After "Connect Outlook" the address carries ?outlook=connected or ?outlook_error=code.
  function readOutlookResult() {
    const params = new URLSearchParams(location.search);
    const done = params.get('outlook');
    const failed = params.get('outlook_error');
    if (done || failed) history.replaceState(null, '', location.pathname);
    if (done) return 'Outlook connected';
    if (failed) return SIGNIN_MESSAGES[failed] || 'Outlook could not be connected. Try again.';
    return '';
  }

  // Outlook meetings: times only. Runs quietly when the app opens; the server skips it if it ran in the last 5 minutes.
  async function syncOutlook(force) {
    try {
      const result = await api(`/outlook/sync${force ? '?force=true' : ''}`, { method: 'POST' });
      if (result.ok && !result.skipped) await refreshAll();
      return result;
    } catch {
      return null;
    }
  }

  function renderOutlook(box) {
    api('/outlook/status').then((status) => {
      if (!status.available) return;
      box.replaceChildren();
      box.append(el('h3', { class: 'sheet__sub', text: 'Outlook calendar' }));
      if (!status.connected) {
        box.append(
          el('p', { class: 'note', text: 'Shows your Outlook meetings next to your shifts, with clash warnings. Orbitly asks Microsoft for read-only access and only keeps the start and end time of each meeting. It never asks for titles, people, places or notes. You can disconnect at any time, which deletes the connection and every Outlook item.' }),
          el('a', { class: 'action', href: '/outlook/connect' }, 'Connect Outlook', el('small', { text: 'You sign in at Microsoft, not here' })));
        return;
      }
      const when = status.last_sync ? `Last updated ${new Date(status.last_sync).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' })}.` : 'Not updated yet.';
      box.append(el('p', { class: 'note', text: status.needs_reconnect ? 'The connection needs to be renewed. Connect again to keep your meetings updated.' : `Connected. ${when} Meetings in Outlook are read-only here.` }));
      if (status.needs_reconnect) {
        box.append(el('a', { class: 'action', href: '/outlook/connect' }, 'Connect again', el('small', { text: 'You sign in at Microsoft' })));
      } else {
        box.append(el('button', { type: 'button', class: 'action', onclick: async () => {
          const result = await syncOutlook(true);
          closeSheet();
          toast(result && result.ok ? 'Outlook updated' : 'Could not update Outlook. Try again later.');
        } }, 'Update now', el('small', { text: 'Fetch your meetings again' })));
      }
      box.append(el('button', { type: 'button', class: 'action danger', style: 'width:100%;margin-top:10px', onclick: async () => {
        try {
          await api('/outlook', { method: 'DELETE' });
          closeSheet();
          await refreshAll();
          toast('Outlook disconnected and its meetings removed');
        } catch (problem) { showProblem(problem.message); }
      } }, 'Disconnect Outlook', el('small', { text: 'Removes the connection and all Outlook items' })));
    }).catch(() => {});
  }

  function showSignIn(me, message) {
    document.body.classList.add('signed-out');
    $('signin').hidden = false;
    const error = $('signin-error');
    error.textContent = message || '';
    error.hidden = !message;
    const box = $('signin-buttons');
    box.replaceChildren();
    const providers = ((me && me.providers) || []).slice();
    const last = lastUsed();
    providers.sort((a, b) => (b.id === last) - (a.id === last));
    if (me && me.demo) {
      box.append(el('a', { class: 'signin__button', href: '/auth/demo/login' },
        'Try the demo', el('small', { text: 'Invented data, no sign-in' })));
      document.querySelector('.signin__note').textContent = 'This is a demo with invented shifts and meetings. Nothing you enter is real, and the demo account is deleted after a day.';
    }
    providers.forEach((provider) => box.append(el('a', { class: 'signin__button', href: `/auth/${provider.id}/login` },
      `Continue with ${provider.name}`,
      provider.id === last ? el('span', { class: 'pill', text: 'Last used' }) : null)));
    if (me && me.dev) {
      box.append(el('a', { class: 'signin__button signin__button--test', href: '/auth/dev/login' },
        'Test sign-in', el('small', { text: 'This computer only' })));
    }
    if (!providers.length && !(me && (me.dev || me.demo))) {
      box.append(el('p', { class: 'note', text: 'Sign-in is not set up yet. Add the Google or Microsoft keys to backend/.env and restart the server.' }));
    }
  }

  // The name and photo come from the sign-in and are only shown back to you. If there are none
  // (an older sign-in), the chip is left out and Sign out stays under "Your data".
  function showProfile(profile) {
    const name = profile && profile.name;
    const picture = profile && profile.picture;
    if (!name && !picture) return;
    const photo = $('me-photo');
    photo.replaceChildren();
    if (picture) {
      const image = el('img', { src: picture, alt: '', referrerpolicy: 'no-referrer' });
      image.addEventListener('error', () => { photo.replaceChildren(document.createTextNode(initials(name))); });
      photo.append(image);
    } else {
      photo.textContent = initials(name);
    }
    $('me-name').textContent = name || '';
    $('me').setAttribute('aria-label', name ? `Account of ${name}` : 'Your account');
    $('me').hidden = false;
    $('me').addEventListener('click', openData);
  }

  function initials(name) {
    const parts = String(name || '').trim().split(/\s+/).filter(Boolean);
    return ((parts[0] || '?')[0] + (parts.length > 1 ? parts[parts.length - 1][0] : '')).toUpperCase();
  }

  async function forgetThisDevice() {
    try {
      if ('caches' in window) await Promise.all((await caches.keys()).map((key) => caches.delete(key)));
    } catch { /* nothing to clear */ }
  }

  async function signOut() {
    await api('/auth/logout', { method: 'POST' });
    await forgetThisDevice();
    location.reload();
  }

  function showAccountDelete() {
    setTitle('Delete your account?');
    const body = sheetBody();
    body.replaceChildren();
    const error = el('p', { class: 'error', role: 'alert' });
    const confirm = el('button', { type: 'button', class: 'primary', text: 'Delete my account', onclick: async () => {
      confirm.disabled = true;
      try {
        await api('/auth/account', { method: 'DELETE' });
        await forgetThisDevice();
        location.reload();
      } catch (problem) {
        error.textContent = problem.message;
        confirm.disabled = false;
      }
    } });
    body.append(
      el('p', { class: 'note', text: 'This deletes your account and everything in it: leave, swaps, extra shifts, labels, meetings and life items. You can sign in again later, but you start from nothing. It cannot be undone.' }),
      error, confirm, backButton(showData),
    );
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
    if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});
    const message = readSignInResult();
    const outlookMessage = readOutlookResult();
    let me = null;
    try {
      me = await api('/auth/me');
    } catch (error) {
      showSignIn(null, error.message);
      return;
    }
    if (!me.signed_in) {
      showSignIn(me, message);
      return;
    }
    state.isOwner = !!me.is_owner;
    state.demo = !!me.demo;
    state.accountNumber = me.account_number;
    if (state.demo) {
      // The demo owner can reach the support desk from here as well as from Your data.
      document.querySelector('.foot').append(el('a', { class: 'link', href: '/desk', target: '_blank', rel: 'noopener', style: 'display:block;margin-top:8px', text: 'Support desk' }));
      document.querySelector('.foot').append(el('p', { class: 'note', text: 'Demo: everything here is invented and deleted after a day. As the owner you also see a demo support desk, with invented customers\' tickets and how SupportGuard handles them.' }));
    }
    showProfile(me.profile);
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
      if (outlookMessage) toast(outlookMessage);
      syncOutlook(false);
      setInterval(() => { renderHero(); updateRing(ringFraction()); }, 30000);
      setInterval(() => { loadNext().catch(() => {}); }, 300000);
      document.addEventListener('visibilitychange', () => { if (!document.hidden) { refreshAll().catch(() => {}); syncOutlook(false); } });
    } catch (error) {
      $('hero-label').textContent = 'Orbitly';
      $('hero-count').textContent = 'Offline';
      showProblem(error.message);
    }
  }

  init();
})();
