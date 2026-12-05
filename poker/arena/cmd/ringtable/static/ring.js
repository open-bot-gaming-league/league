/* ring.js: the six-seat table page. It asks the server for one hand at a time (API.md), plays it out with
   cardmotion.js, and asks for the next when the last has settled, so the page sets the pace. */
import { Motion, cardElement } from './cardmotion.js';

const $ = id => document.getElementById(id);
const SEATS = 6;
const SPEEDS = [0.5, 0.75, 1, 1.5, 2.5];
const BEAT = { card: 55, flip: 320, act: 620, street: 420, collect: 380, show: 1300, award: 700, between: 1500 };
// Where each chair sits, as fractions of the table area: chair 0 at the bottom, then clockwise.
const WIDE = [[.5, .9], [.1, .69], [.15, .16], [.5, .07], [.85, .16], [.9, .69]];
const TALL = [[.5, .93], [.13, .74], [.13, .3], [.5, .07], [.87, .3], [.87, .74]];
const CENTER = [.5, .47];

let info = null, st = null, tableId = null, paused = false, asking = false;
const G = {};                                   // layout in px, from layout()
const V = { stack: [], bet: [], pot: 0 };       // the chips as the page shows them mid-hand
let cards = [], bets = [], potSp = null;
const plates = [];

const bb = c => { const v = c / info.bigBlind; return (Number.isInteger(v) ? v : v.toFixed(v < 10 ? 2 : 1).replace(/\.?0+$/, '')) + ' bb'; };
const esc = s => String(s).replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch]);
const signed = c => (c > 0 ? '+' : c < 0 ? '\u2212' : '') + bb(Math.abs(c));

/* ---------- the server ---------- */
async function call(method, path, body) {
  const r = await fetch(path, { method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined });
  const j = await r.json().catch(() => ({ error: r.statusText }));
  if (!r.ok) { const e = new Error(j.error || r.statusText); e.status = r.status; throw e; }
  return j;
}
async function newTable() {
  const s = await call('POST', 'api/new', {});
  tableId = s.table; localStorage.setItem('ringtable', tableId);
  $('log').innerHTML = '';
  return s;
}

/* ---------- layout ---------- */
function layout() {
  const r = $('table').getBoundingClientRect();
  G.w = r.width; G.h = r.height;
  const spots = G.w >= G.h ? WIDE : TALL;
  G.seat = spots.map(([x, y]) => ({ x: x * G.w, y: y * G.h }));
  G.c = { x: CENTER[0] * G.w, y: CENTER[1] * G.h };
  G.cw = Math.max(26, Math.min(G.w * (G.w >= G.h ? 0.052 : 0.088), G.h * 0.105)); G.ch = G.cw * 1.4;
  const toward = (p, f) => ({ x: p.x + (G.c.x - p.x) * f, y: p.y + (G.c.y - p.y) * f });
  G.hole = G.seat.map(p => toward(p, G.w >= G.h ? .36 : .46));   // on a tall table, clear of the seat plates
  G.bet = G.seat.map(p => toward(p, .55));
  G.btn = G.seat.map(p => { const q = toward(p, .42); return { x: q.x + G.cw * .9, y: q.y }; });
  G.deck = { x: G.c.x, y: G.c.y - G.ch * 1.25 };
  G.pot = { x: G.c.x, y: G.c.y + G.ch * .95 };
  G.seat.forEach((p, i) => { plates[i].el.style.left = p.x + 'px'; plates[i].el.style.top = p.y + 'px'; });
  placeButton();
}
function slot(sp) {
  switch (sp.zone) {
    case 'deck': return { ...G.deck, r: 0, s: .7, z: 1 };
    case 'hole': { const p = G.hole[sp.who]; return { x: p.x + (sp.i - .5) * G.cw * .62, y: p.y, r: sp.i ? 5 : -5, s: .82, z: 5 + sp.i }; }
    case 'board': return { x: G.c.x + (sp.i - 2) * (G.cw + 6), y: G.c.y, r: 0, s: 1, z: 5 };
    case 'bet': return { ...G.bet[sp.who], r: 0, s: 1, z: 8 };
    case 'pot': return { ...G.pot, r: 0, s: 1, z: 7 };
    case 'seat': return { ...G.seat[sp.who], r: 0, s: .6, z: 9 };
  }
  return null;
}
let buttonAt = 0;
function placeButton() { const p = G.btn[buttonAt]; if (p) $('dealer').style.transform = `translate(${p.x - 11}px,${p.y - 11}px)`; }

/* ---------- sprites ---------- */
function cardFile(name) { return 'cards/' + name[0] + name[1].toUpperCase() + '.svg'; }
function newCard(name, zone, who, i) {
  const el = cardElement('card');
  el.style.width = G.cw + 'px'; el.style.height = G.ch + 'px';
  el.querySelector('.front').innerHTML = `<img alt="${name}" src="${cardFile(name)}">`;
  el.querySelector('.back').innerHTML = '<img alt="" src="cards/back.svg">';
  const sp = M.add(el, G.cw, G.ch, { at: { ...G.deck, s: .7 } });
  sp.zone = zone; sp.who = who; sp.i = i; sp.name = name;
  cards.push(sp);
  return sp;
}
function chipEl(amount, pot) {
  const el = document.createElement('div');
  el.className = 'chips' + (pot ? ' pot' : '');
  el.innerHTML = '<i></i><b></b>';
  el.querySelector('b').textContent = bb(amount);
  return el;
}
function setChips(sp, amount) { sp.amount = amount; sp.el.querySelector('b').textContent = bb(amount); }
function chipSprite(amount, from, zone, who, pot) {
  const el = chipEl(amount, pot);
  const sp = M.add(el, 70, 24, { at: { ...from, s: .5 } });
  sp.zone = zone; sp.who = who; sp.amount = amount;
  return sp;
}

/* ---------- seats ---------- */
function buildSeats() {
  for (let i = 0; i < SEATS; i++) {
    const el = document.createElement('div');
    el.className = 'seat';
    el.innerHTML = '<div class="name"><span class="n"></span><span class="tag"></span></div><div class="stack"></div><div class="said"></div>';
    $('seats').appendChild(el);
    plates.push({ el, n: el.querySelector('.n'), tag: el.querySelector('.tag'), stack: el.querySelector('.stack'), said: el.querySelector('.said') });
  }
}
function showStack(i) { plates[i].stack.textContent = bb(V.stack[i]); }
function say(i, text, cls) {
  plates.forEach(p => p.el.classList.remove('acting'));
  plates[i].said.textContent = text;
  if (cls) plates[i].el.classList.add(cls);
}
function seatPlates(s) {
  s.seats.forEach((x, i) => {
    plates[i].n.textContent = x.name;
    plates[i].tag.textContent = x.rebuys ? `rebuys ${x.rebuys}` : '';
    plates[i].el.title = `${x.name}: ${x.hands} hands since sitting down, ${signed(x.net)}`;
    plates[i].el.classList.remove('folded', 'won', 'acting');
    plates[i].said.textContent = '';
  });
}

/* ---------- one hand, as events ---------- */
function verb(e, name) {
  switch (e.kind) {
    case 'fold': return [`${name} folds`, 'Fold'];
    case 'check': return [`${name} checks`, 'Check'];
    case 'call': return [`${name} calls ${bb(e.cost)}` + (e.allIn ? ', all-in' : ''), 'Call ' + bb(e.cost) + (e.allIn ? ' (all-in)' : '')];
    default: {
      const w = e.kind === 'bet' ? 'bets' : 'raises to';
      return [`${name} ${w} ${bb(e.to)}` + (e.allIn ? ', all-in' : ''), (e.kind === 'bet' ? 'Bet ' : 'Raise to ') + bb(e.to) + (e.allIn ? ' (all-in)' : '')];
    }
  }
}
function bet(i, cost) {
  if (!cost) return;
  V.stack[i] -= cost; V.bet[i] += cost; showStack(i);
  if (!bets[i]) bets[i] = chipSprite(V.bet[i], G.seat[i], 'bet', i);
  else setChips(bets[i], V.bet[i]);
  M.go(bets[i]);
}
function collect() {
  let any = false;
  bets.forEach((sp, i) => {
    if (!sp) return;
    any = true;
    sp.zone = 'pot';
    M.go(sp, { arrive: s => { M.remove(s); } });
    V.pot += V.bet[i]; V.bet[i] = 0;
  });
  bets = [];
  if (!any) return 0;
  if (!potSp) potSp = chipSprite(V.pot, G.pot, 'pot', -1, true);
  setChips(potSp, V.pot); M.go(potSp);
  showPots(null);
  return BEAT.collect;
}
function boardTo(s, n, shown) {                 // board cards to n, flying from the deck and turning over
  for (let k = shown; k < n; k++) M.go(newCard(s.board[k], 'board', -1, k), { delay: (k - shown) * 90, up: true });
  return BEAT.street + 90 * (n - shown);
}
function showPots(s) {
  const el = $('pots');
  if (!s || s.pots.length < 2) { el.innerHTML = ''; return; }
  el.innerHTML = s.pots.map((p, k) => `<span class="pot${k ? ' side' : ''}">${k ? 'Side pot' + (s.pots.length > 2 ? ' ' + k : '') : 'Main pot'}<b>${bb(p.amount)}</b></span>`).join('');
}
function cardSpan(c) { const suit = { s: '\u2660', h: '\u2665', d: '\u2666', c: '\u2663' }[c[1]]; return `<span class="cardname ${{ h: 'r', d: 'd', c: 'c' }[c[1]] || ''}">${c[0] === 'T' ? '10' : c[0]}${suit}</span>`; }

function script(s) {
  const ev = [];
  const name = i => s.seats[i].name;
  ev.push(() => {                                // clear the last hand, seat this one
    for (const sp of cards) M.remove(sp);
    for (const sp of bets) if (sp) M.remove(sp);
    if (potSp) M.remove(potSp);
    cards = []; bets = []; potSp = null; V.pot = 0;
    showPots(null);
    seatPlates(s);
    s.seats.forEach((x, i) => { V.stack[i] = x.start; V.bet[i] = 0; showStack(i); });
    buttonAt = s.button; placeButton();
    $('hand-number').textContent = s.hand;
    return 350;
  });
  ev.push(() => { for (const b of s.blinds) { bet(b.seat, b.amount); say(b.seat, (b === s.blinds[0] ? 'Small blind ' : 'Big blind ') + bb(b.amount)); } plates.forEach(p => p.el.classList.remove('acting')); return 420; });
  for (let r = 0; r < 2; r++) for (let k = 1; k <= SEATS; k++) {
    const i = (s.button + k) % SEATS;
    ev.push(() => { const sp = newCard(s.seats[i].cards[r], 'hole', i, r); M.go(sp); return BEAT.card; });
  }
  ev.push(() => { cards.filter(c => c.zone === 'hole').forEach((c, k) => M.go(c, { up: true, delay: k * 25 })); return BEAT.flip; });
  let round = 0, shown = 0;
  const boards = [0, 3, 4, 5];
  for (const e of s.events) {
    if (e.round > round) {
      const to = boards[e.round], from = shown;
      ev.push(() => collect());
      ev.push(() => { plates.forEach((p, i) => { if (!p.el.classList.contains('folded')) p.said.textContent = ''; }); return boardTo(s, to, from); });
      round = e.round; shown = to;
    }
    ev.push(() => {
      const [line, short] = verb(e, name(e.seat));
      say(e.seat, short, 'acting');
      bet(e.seat, e.cost);
      if (e.kind === 'fold') {
        plates[e.seat].el.classList.add('folded');
        cards.filter(c => c.zone === 'hole' && c.who === e.seat).forEach(c => c.el.classList.add('dead'));
      }
      return BEAT.act;
    });
  }
  ev.push(() => collect());
  if (s.board.length > shown) { const from = shown; ev.push(() => boardTo(s, s.board.length, from)); }
  if (s.returned) ev.push(() => {
    const r = s.returned;
    V.pot -= r.amount; setChips(potSp, V.pot);
    const sp = chipSprite(r.amount, G.pot, 'seat', r.seat);
    M.go(sp, { arrive: x => { M.remove(x); V.stack[r.seat] += r.amount; showStack(r.seat); } });
    say(r.seat, bb(r.amount) + ' uncalled, back');
    return BEAT.collect;
  });
  if (s.showdown) ev.push(() => {
    s.seats.forEach((x, i) => { if (x.holds) say(i, x.holds); });
    plates.forEach(p => p.el.classList.remove('acting'));
    showPots(s);
    return BEAT.show;
  });
  ev.push(() => {                                // the pots go to the winners
    const ret = s.returned ? s.returned : { seat: -1, amount: 0 };
    s.seats.forEach((x, i) => {
      const got = x.won - (i === ret.seat ? ret.amount : 0);
      if (got <= 0) return;
      const sp = chipSprite(got, G.pot, 'seat', i, true);
      M.go(sp, { arrive: y => { M.remove(y); V.stack[i] = x.stack; showStack(i); } });
      plates[i].el.classList.add('won');
      plates[i].said.textContent = 'Wins ' + bb(got) + (x.holds ? ' with ' + x.holds : '');
    });
    if (potSp) { M.remove(potSp); potSp = null; }
    return BEAT.award;
  });
  ev.push(() => { finish(s); return BEAT.between; });
  return ev;
}

function finish(s) {
  s.seats.forEach((x, i) => { V.stack[i] = x.stack; showStack(i); });
  showScore(s);
  addLog(s);
}
function showScore(s) {
  const rows = s.seats.map(x => ({ ...x, per: x.hands ? 100 * x.net / info.bigBlind / x.hands : 0 })).sort((a, b) => b.net - a.net);
  $('score').querySelector('tbody').innerHTML = rows.map(x => {
    const c = x.net > 0 ? 'pos' : x.net < 0 ? 'neg' : '';
    return `<tr><td>${esc(x.name)}</td><td>${x.hands}</td><td class="${c}">${signed(x.net).replace(' bb', '')}</td><td class="${c}">${x.hands ? x.per.toFixed(0) : '\u2013'}</td></tr>`;
  }).join('');
}
function addLog(s) {
  if (!s.hand) return;
  const ret = s.returned ? s.returned : { seat: -1, amount: 0 };
  const wins = s.seats.map((x, i) => ({ x, got: x.won - (i === ret.seat ? ret.amount : 0) })).filter(w => w.got > 0)
    .map(w => `<b>${esc(w.x.name)}</b> wins ${bb(w.got)}` + (w.x.holds ? ` with ${w.x.holds} (${w.x.cards.map(cardSpan).join('')})` : ''));
  const li = document.createElement('li');
  li.value = s.hand;
  li.innerHTML = wins.join('; ') + (s.board.length ? ' \u00b7 ' + s.board.map(cardSpan).join('') : '');
  const log = $('log');
  log.prepend(li);
  while (log.children.length > 60) log.lastChild.remove();
}

/* ---------- the loop ---------- */
async function ask() {
  if (paused || asking || !st || st.done || M.busy) return;
  asking = true;
  try {
    const s = await call('POST', 'api/next', { table: tableId, hand: st.hand });
    st = s;
    M.enqueue(...script(s));
  } catch (e) {
    if (e.status === 409) st = await call('GET', 'api/state?table=' + tableId);      // another page moved it on
    else if (e.status === 404) st = await newTable();
    else { console.error(e); paused = true; showPaused(); }
  } finally { asking = false; }
  if (st && st.done) { $('hand-label').textContent = `Table ended after ${st.hand} hands`; }
}
function showPaused() { $('pause').textContent = paused ? 'Play' : 'Pause'; document.body.classList.toggle('paused', paused); }
function togglePause() { paused = !paused; showPaused(); if (!paused) ask(); }

let M;
async function boot() {
  buildSeats();
  M = new Motion($('table'), slot);
  M.rm = matchMedia('(prefers-reduced-motion: reduce)').matches;
  layout();
  new ResizeObserver(() => { layout(); M.snapAll(); }).observe($('table'));
  M.start();
  M.onIdle = () => { if (!paused) setTimeout(ask, 0); };
  info = await call('GET', 'api/info');
  tableId = localStorage.getItem('ringtable');
  if (tableId) {
    try { st = await call('GET', 'api/state?table=' + tableId); } catch (e) { if (e.status !== 404) throw e; }
  }
  if (!st) st = await newTable();
  seatPlates(st);
  st.seats.forEach((x, i) => { V.stack[i] = x.stack; showStack(i); });
  showScore(st);
  $('pause').onclick = togglePause;
  $('new').onclick = async () => { M.skip(); st = await newTable(); seatPlates(st); st.seats.forEach((x, i) => { V.stack[i] = x.stack; showStack(i); }); showScore(st); ask(); };
  const sp = $('speed');
  sp.oninput = () => { M.speed = SPEEDS[sp.value]; $('speed-label').textContent = SPEEDS[sp.value] + '\u00d7'; };
  sp.oninput();
  addEventListener('keydown', e => { if (e.key === ' ' && e.target === document.body) { e.preventDefault(); togglePause(); } });
  ask();
}
boot().catch(e => { console.error(e); $('hand-label').textContent = 'The table is not answering: ' + e.message; });
