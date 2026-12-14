/* ring.js: the six-seat table page. It asks the server for one hand at a time (API.md), plays it out with
   cardmotion.js, and asks for the next when the last has settled, so the page sets the pace.

   Asleep. Nobody should spend bandwidth on a table nobody is at: the page stops asking and puts up a pause
   screen (Resume) when its tab is hidden (Page Visibility), or when there has been no user input for 30
   minutes at a table only watched, 5 at a table the person plays (#idle=<seconds> in the URL sets both, for
   tests). The page makes every new state itself, so only input counts as someone being there. It stays
   asleep when the tab comes back, until Resume, which asks for the next hand. A hand already on its way
   when the page falls asleep still plays out. */
import { Motion, cardElement } from './cardmotion.js';
import { exact, onGrid, stops } from './sizing.js';
import { WAYS_CSS, landingOf, recordingOf, replaySource, waysHTML } from './replay.js';

const $ = id => document.getElementById(id);
const SEATS = 6;
const SPEEDS = [0.5, 0.75, 1, 1.5, 2.5];
const BEAT = { card: 55, flip: 320, act: 620, street: 420, collect: 380, show: 1300, award: 700, between: 1500 };
// Where each chair sits, as fractions of the table area: chair 0 at the bottom, then clockwise.
const WIDE = [[.5, .9], [.1, .69], [.15, .16], [.5, .07], [.85, .16], [.9, .69]];
const TALL = [[.5, .93], [.13, .74], [.13, .3], [.5, .07], [.87, .3], [.87, .74]];
// Playing on a wide screen, the moves sit at the table's lower right (ring.css: #dock): chairs 1 and 5 move up,
// clear of them, with room for a chair's AI line (Change Player) on their plates.
const DOCKED = [[.5, .9], [.1, .51], [.15, .16], [.5, .07], [.85, .16], [.9, .51]];
const CENTER = [.5, .47];

let info = null, st = null, tableId = null, paused = false, asking = false;
const IDLE_SET = Number((location.hash.match(/idle=(\d+(?:\.\d+)?)/) || [])[1]) || 0;   // seconds, from #idle=
const G = {};                                   // layout in px, from layout()
const V = { stack: [], bet: [], pot: 0 };       // the chips as the page shows them mid-hand
let cards = [], bets = [], potSp = null;
const plates = [];

const bb = c => { const v = c / info.bigBlind; return (Number.isInteger(v) ? v : v.toFixed(v < 10 ? 2 : 1).replace(/\.?0+$/, '')) + ' bb'; };
const esc = s => String(s).replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch]);
const signed = c => (c > 0 ? '+' : c < 0 ? '\u2212' : '') + bb(Math.abs(c));

/* ---------- the server ---------- */
// On the replay page, ?replay=<file>: one of the site's recordings, played back here with no server
// (replay.js); only watched, and never remembered as this browser's table.
const REPLAY = recordingOf(location);
const replayed = REPLAY != null ? replaySource(REPLAY) : null;
document.body.classList.toggle('replay', REPLAY != null);
document.body.classList.toggle('framed', window.top !== window);
// Framed by the landing page (?landing): the table fills the frame, with the ways into the league under the bottom seat.
const LANDING = landingOf(location);
document.body.classList.toggle('landing', LANDING);
async function call(method, path, body) {
  if (replayed) return replayed(method, path, body);
  const r = await fetch(path, { method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined });
  let j;
  try { j = await r.json(); } catch {
    // An answer cut off or not JSON. A refusal still has its status; a success that cannot be read is no
    // answer at all (a page leaving cuts its requests off after their headers), never a state to show.
    if (r.ok) { const e = new Error('the table\u2019s answer could not be read'); e.status = 0; throw e; }
    j = { error: r.statusText };
  }
  if (!r.ok) {
    if (r.status === 401 && j.signIn) signIn(j.signIn);
    const e = new Error(j.error || r.statusText); e.status = r.status; throw e;
  }
  return j;
}
// Behind the league's sign-in: sign in, then come back to this very link (its ?table= included).
function signIn(url) {
  const u = new URL(url, location.href);
  u.searchParams.set('next', location.pathname + location.search + location.hash);
  location.assign(u.href);
}
// The table this page shows, remembered here and in the address: the address is a link to it.
function useTable(id) {
  tableId = id;
  if (replayed) return;
  localStorage.setItem('ringtable', id);
  const u = new URL(location.href);
  u.searchParams.delete('keep');
  u.searchParams.set('table', id);
  history.replaceState(null, '', u.href);
}
const stateOf = id => call('GET', 'api/state?table=' + encodeURIComponent(id));

/* ---------- layout ---------- */
function layout() {
  const r = $('table').getBoundingClientRect();
  G.w = r.width; G.h = r.height;
  G.docked = docked();
  const spots = G.w < G.h ? TALL : G.docked ? DOCKED : WIDE;
  G.seat = spots.map(([x, y]) => ({ x: x * G.w, y: y * G.h }));
  if (LANDING) landingSeats();
  G.c = { x: CENTER[0] * G.w, y: CENTER[1] * G.h };
  G.cw = Math.max(26, Math.min(G.w * (G.w >= G.h ? 0.052 : 0.088), G.h * 0.105)); G.ch = G.cw * 1.4;
  const toward = (p, f) => ({ x: p.x + (G.c.x - p.x) * f, y: p.y + (G.c.y - p.y) * f });
  G.hole = G.seat.map(p => toward(p, G.w >= G.h ? .36 : .46));   // on a tall table, clear of the seat plates
  G.bet = G.seat.map(p => toward(p, .55));
  G.btn = G.seat.map(p => { const q = toward(p, .42); return { x: q.x + G.cw * .9, y: q.y }; });
  if (LANDING) {   // a short frame: the bottom seat's cards just above its plate, its bet above them
    G.hole[0].y = Math.min(G.hole[0].y, G.top0 - G.ch * .41 - 4);
    G.bet[0].y = Math.min(G.bet[0].y, G.hole[0].y - G.ch * .41 - 16);
    G.btn[0].y = Math.min(G.btn[0].y, G.hole[0].y);
  }
  G.deck = { x: G.c.x, y: G.c.y - G.ch * 1.25 };
  G.pot = { x: G.c.x, y: G.c.y + G.ch * .95 };
  G.seat.forEach((p, i) => { plates[i].el.style.left = p.x + 'px'; plates[i].el.style.top = p.y + 'px'; });
  placeButton();
}
// On the landing page the bottom seat sits just above the ways (#ways), and every plate stays whole inside a
// table that may be shorter than the page's own (the frame's height is the landing page's budget).
function landingSeats() {
  const ph = plates[0].el.offsetHeight || 56, pw = plates[0].el.offsetWidth || 150, ways = $('ways').offsetHeight;
  G.seat[0].y = G.h - 10 - ways - 8 - ph / 2;
  G.top0 = G.seat[0].y - ph / 2;   // the bottom plate's top: its cards and bet stay above it (layout)
  G.seat.forEach((p, i) => {   // each plate by its own size (names differ); a plate resizing lays the table out again
    const w = plates[i].el.offsetWidth || pw, h = plates[i].el.offsetHeight || ph;
    p.x = Math.min(Math.max(p.x, w / 2 + 4), G.w - w / 2 - 4);
    p.y = Math.min(Math.max(p.y, h / 2 + 4), G.seat[0].y);
  });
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
// A card's name, as the table sends it: '2'-'9', T, J, Q, K or A, then s, h, d or c. Anything else is shown as
// no card, never put into the page's markup.
const CARD = /^[2-9TJQKA][shdc]$/;
function cardFile(name) { return 'cards/' + name[0] + name[1].toUpperCase() + '.svg'; }
function newCard(name, zone, who, i) {           // name '': a card the person cannot see, face down until it shows
  const el = cardElement('card');
  el.style.width = G.cw + 'px'; el.style.height = G.ch + 'px';
  el.querySelector('.back').innerHTML = '<img alt="" src="cards/back.svg">';
  const sp = M.add(el, G.cw, G.ch, { at: { ...G.deck, s: .7 } });
  setFace(sp, name);
  sp.zone = zone; sp.who = who; sp.i = i;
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
    el.innerHTML = '<div class="name"><span class="n"></span><span class="tag"></span></div><div class="stack"></div><div class="said"></div><div class="ai"></div>';
    $('seats').appendChild(el);
    plates.push({ el, n: el.querySelector('.n'), tag: el.querySelector('.tag'), stack: el.querySelector('.stack'), said: el.querySelector('.said'),
      ai: el.querySelector('.ai') });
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
    plates[i].el.classList.toggle('you', i === s.you && !s.stood);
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
function cardSpan(c) { if (!CARD.test(c)) return esc(c); const suit = { s: '\u2660', h: '\u2665', d: '\u2666', c: '\u2663' }[c[1]]; return `<span class="cardname ${{ h: 'r', d: 'd', c: 'c' }[c[1]] || ''}">${c[0] === 'T' ? '10' : c[0]}${suit}</span>`; }

// What the page has queued of the hand in play, so that a state of the same hand adds only what is new: at a
// table with a person, the hand comes a decision at a time.
const shown = { hand: 0, n: 0, round: 0, board: 0, ended: false };
const playing = () => st && st.you != null;

function setFace(sp, name) {
  sp.name = name;
  sp.el.querySelector('.front').innerHTML = CARD.test(name) ? `<img alt="${name}" src="${cardFile(name)}">` : '';
}
function clearHand() {
  for (const sp of cards) M.remove(sp);
  for (const sp of bets) if (sp) M.remove(sp);
  if (potSp) M.remove(potSp);
  cards = []; bets = []; potSp = null; V.pot = 0;
  showPots(null);
}
function startHand(s) {                         // clear the last hand, seat this one, post the blinds, deal
  const ev = [];
  ev.push(() => {
    clearHand();
    seatPlates(s);
    s.seats.forEach((x, i) => { V.stack[i] = x.start; V.bet[i] = 0; showStack(i); });
    buttonAt = s.button; placeButton();
    showHand(s.hand);
    return 350;
  });
  ev.push(() => { for (const b of s.blinds) { bet(b.seat, b.amount); say(b.seat, (b === s.blinds[0] ? 'Small blind ' : 'Big blind ') + bb(b.amount)); } plates.forEach(p => p.el.classList.remove('acting')); return 420; });
  for (let r = 0; r < 2; r++) for (let k = 1; k <= SEATS; k++) {
    const i = (s.button + k) % SEATS;
    ev.push(() => { const sp = newCard(s.seats[i].cards[r] || '', 'hole', i, r); M.go(sp); return BEAT.card; });
  }
  ev.push(() => { cards.filter(c => c.zone === 'hole' && c.name).forEach((c, k) => M.go(c, { up: true, delay: k * 25 })); return BEAT.flip; });
  return ev;
}
function street(s, to) {                        // the bets to the pot, then the board to `to` cards
  const from = shown.board;
  shown.board = to;
  return [() => collect(), () => { plates.forEach(p => { if (!p.el.classList.contains('folded')) p.said.textContent = ''; }); return boardTo(s, to, from); }];
}
function action(s, e) {
  return () => {
    const [, short] = verb(e, s.seats[e.seat].name);
    say(e.seat, short, 'acting');
    bet(e.seat, e.cost);
    if (e.kind === 'fold') {
      plates[e.seat].el.classList.add('folded');
      cards.filter(c => c.zone === 'hole' && c.who === e.seat).forEach(c => c.el.classList.add('dead'));
    }
    return BEAT.act;
  };
}
function endHand(s) {                            // the last bets in, the rest of the board, the showdown, the pots paid
  const ev = [() => collect()];
  if (s.board.length > shown.board) { const from = shown.board; shown.board = s.board.length; ev.push(() => boardTo(s, s.board.length, from)); }
  if (s.returned) ev.push(() => {
    const r = s.returned;
    V.pot -= r.amount; setChips(potSp, V.pot);
    const sp = chipSprite(r.amount, G.pot, 'seat', r.seat);
    M.go(sp, { arrive: x => { M.remove(x); V.stack[r.seat] += r.amount; showStack(r.seat); } });
    say(r.seat, bb(r.amount) + ' uncalled, back');
    return BEAT.collect;
  });
  if (s.showdown) ev.push(() => {
    let k = 0;
    for (const c of cards) {                     // the cards the person could not see until now
      if (c.zone !== 'hole' || c.name || !s.seats[c.who].cards.length) continue;
      setFace(c, s.seats[c.who].cards[c.i]);
      M.go(c, { up: true, delay: 40 * k++ });
    }
    s.seats.forEach((x, i) => { if (x.holds) say(i, x.holds); });
    plates.forEach(p => p.el.classList.remove('acting'));
    showPots(s);
    return BEAT.show;
  });
  ev.push(() => {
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

// queue plays out what s adds to what the page has shown: a new hand from its deal, the events since the last
// state of this hand, and the end once it is over. A hand in play stops at the person's decision.
function queue(s) {
  if (!s.hand) return;
  const ev = [];
  if (s.hand !== shown.hand) {
    ev.push(...startHand(s));
    Object.assign(shown, { hand: s.hand, n: 0, round: 0, board: 0, ended: false });
  } else {
    // A name can change within a hand: "You" becomes "You & <agent>" once an agent sharing the chair acts.
    ev.push(() => { s.seats.forEach((x, i) => { plates[i].n.textContent = x.name; }); return 0; });
  }
  const boards = [0, 3, 4, 5];
  for (const e of s.events.slice(shown.n)) {
    if (e.round > shown.round) { ev.push(...street(s, boards[e.round])); shown.round = e.round; }
    ev.push(action(s, e));
  }
  shown.n = s.events.length;
  if (!s.over) {
    if (s.round > shown.round) { ev.push(...street(s, s.board.length)); shown.round = s.round; }
    ev.push(() => { plates.forEach(p => p.el.classList.remove('acting')); plates[s.toAct].el.classList.add('acting'); return 0; });
  } else if (!shown.ended) {
    ev.push(...endHand(s));
    shown.ended = true;                          // a later state of this hand adds nothing
  }
  M.enqueue(...ev);
}

function finish(s) {
  s.seats.forEach((x, i) => { V.stack[i] = x.stack; showStack(i); });
  showScore(s);
  addLog(s);
}
function showScore(s) {
  $('since').textContent = s.reset != null ? `Since hand ${s.reset + 1}` : 'Since they sat down';
  $('reset').hidden = !s.owner || replayed != null;
  const rows = s.seats.map(x => ({ ...x, per: x.hands ? 100 * x.net / info.bigBlind / x.hands : 0 })).sort((a, b) => b.net - a.net);
  $('score').querySelector('tbody').innerHTML = rows.map(x => {
    const c = x.net > 0 ? 'pos' : x.net < 0 ? 'neg' : '';
    return `<tr><td>${esc(x.name)}</td><td>${esc(x.hands)}</td><td class="${c}">${signed(x.net).replace(' bb', '')}</td><td class="${c}">${x.hands ? x.per.toFixed(0) : '\u2013'}</td></tr>`;
  }).join('');
}
// The log as the server keeps it (api/state's log, oldest first: hands and notes), shown on a table's load, so it
// survives a reload; from then on the page adds each hand as it plays it, and a note for a seat that stops.
const noted = new Set();
function logLine(l) {
  const li = document.createElement('li');
  li.value = l.hand;
  if (l.note) { li.className = 'stopped'; li.textContent = l.note; noted.add(l.note); return li; }
  const wins = (l.wins || []).map(w => `<b>${esc(w.name)}</b> wins ${bb(w.got)}` + (w.holds ? ` with ${esc(w.holds)} (${(w.cards || []).map(cardSpan).join('')})` : ''));
  li.innerHTML = wins.join('; ') + (l.board && l.board.length ? ' \u00b7 ' + l.board.map(cardSpan).join('') : '');
  return li;
}
function showLog(lines) {
  const log = $('log');
  log.replaceChildren(...lines.map(logLine).reverse());
}
function addNotes(s) {
  for (const x of s.seats) {
    const text = x.fault && `${x.name} stopped: ${x.fault}`;
    if (!text || noted.has(text)) continue;
    $('log').prepend(logLine({ hand: s.hand, note: text }));
  }
}
function addLog(s) {
  addNotes(s);
  if (!s.hand) return;
  const ret = s.returned ? s.returned : { seat: -1, amount: 0 };
  const wins = s.seats.map((x, i) => ({ x, got: x.won - (i === ret.seat ? ret.amount : 0) })).filter(w => w.got > 0)
    .map(w => `<b>${esc(w.x.name)}</b> wins ${bb(w.got)}` + (w.x.holds ? ` with ${esc(w.x.holds)} (${w.x.cards.map(cardSpan).join('')})` : ''));
  const li = document.createElement('li');
  li.value = s.hand;
  li.innerHTML = wins.join('; ') + (s.board.length ? ' \u00b7 ' + s.board.map(cardSpan).join('') : '');
  const log = $('log');
  log.prepend(li);
  while (log.children.length > 60) log.lastChild.remove();
}

/* ---------- the loop ---------- */
// When the queue is idle: at a hand in play, the person's turn (the dock); else the next hand, unless paused.
let switching = false;                            // a new table is being opened: nothing moves the old one on
function idle() {
  if (switching) return;
  ui();
  if (!paused && st && st.over) setTimeout(ask, 0);
}
async function send(path, body) {                // a request that moves the table on; its state is queued
  if (asking || asleep) return;                   // asleep, nothing moves the table: not a key, a click or a focused button
  asking = true; ui();
  let other = null;                               // the table to go on at, if this one has gone
  try {
    const s = await call('POST', path, { table: tableId, ...body });
    if (s.asleep) { asking = false; sleep('Nobody has touched this page for a while.'); return; }   // the server's idle rule
    take(s);
  } catch (e) {
    if (e.status === 409) take(await stateOf(tableId));   // another page moved it on
    else if (e.status === 404) other = (owned() && await mine()) || await newTable(playing());
    else { console.error(e); paused = true; showPaused(); $('turn').textContent = e.message; }
  } finally { asking = false; }
  if (other) adopt(other); else ui();
}
function take(s) {
  st = s;
  showMode(s);
  waitedAt = Date.now() - 1000 * (s.waited || 0);
  showAIs(s); showHelp(s);
  queue(s);
  if (s.done) $('hand-label').textContent = `Table ended after ${s.hand} hands`;
}
function showHand(n) { $('hand-label').innerHTML = `Hand <b id="hand-number">${esc(n || '\u2013')}</b>`; }
// At a table with a person, the page also looks for moves made elsewhere: the user's agent plays the same
// seat, and AIs given chairs play theirs. While a hand is in play (the person's decision, or an AI's), or
// it is paused between hands, it asks for the table's state every POLL ms and plays out anything new,
// which counts as activity: a page whose user's agent, or AIs, are playing does not fall asleep. Asleep, it
// asks nothing. If the table is gone, it follows the user's current one.
const POLL = 2000;
async function poll() {
  if (asleep || !owned() || asking || switching || M.busy || st.over && !paused) return;
  let s = null;
  try { s = await stateOf(tableId); } catch (e) {
    if (e.status !== 404) return;
    try { s = await mine(); } catch { return; }   // the next poll tries again
    if (s && !asleep && !asking && !switching) adopt(s);
    return;
  }
  if (asleep || asking || switching || M.busy || s.table !== tableId) return;
  if (s.hand !== st.hand || s.step !== st.step || s.over !== st.over) { lastActive = Date.now(); take(s); ui(); }
  else if (JSON.stringify(s.seats.map(x => x.ai || null)) !== JSON.stringify(st.seats.map(x => x.ai || null))) { st = s; showAIs(s); showHelp(s); }   // an AI joined
}

/* ---------- who holds each chair (API.md): the owner's Change Player dialog ---------- */
// At their own table the owner says who holds each chair, from one dialog (api/chair): they sit there
// themselves, give it to their agent, share it with their agent, or give it to a bot (one they pick, or
// any). Whoever held it leaves at once (a move the table waits for from them is checked or folded); who
// comes next sits down at the next hand. Each plate says whose chair it is under its name.
let waitedAt = 0;                                 // when the decision waiting began, by this browser's clock
const owned = () => !!(st && st.owner);            // the user's own table: they say who holds its chairs
const owning = () => owned() && !st.done;
// Chair i as the owner sees it: is it theirs (and are they in it), and does an agent hold or share it.
function holder(s, i) {
  const mine = i === s.you && !s.stood;
  return { mine, sitting: mine && !s.arriving, agent: s.seats[i].ai || null };
}
function showAIs(s) {
  s.seats.forEach((x, i) => {
    const box = plates[i].ai, h = holder(s, i), a = h.agent;
    box.replaceChildren();
    plates[i].el.classList.toggle('isai', !!(a && a.status === 'seated' && i !== s.you));
    const note = text => { const n = document.createElement('span'); n.textContent = text; box.append(n); };
    if (i === s.you && s.stood) note(x.name.startsWith('You') ? (s.over ? 'A bot takes your seat from the next hand' : 'You stand up after this hand') : 'You stood up');
    else if (h.mine && !h.sitting) note('You sit here from the next hand');
    const invited = a && a.status === 'invited';
    if (invited && owning()) link(box, 'Invited', 'The link to give your agent', () => showInvite(i));
    else if (a) note(invited ? 'Invited' : a.status === 'joining' ? 'an AI sits down next hand' : h.mine ? 'with your agent' : 'AI');
    if (!owning()) return;
    link(box, 'Change Player', 'Who sits in this chair: you, your agent, both of you, or a bot', () => changeSeat(i));
  });
}
// Add AI help: the owner shares their own chair with an agent (Change Player's "You and your agent") in one
// press, and gets the link to give it. A small button beside the owner's name on their own seat card, shown
// while they sit at the table with no agent in their chair; once one is invited, it shows its link again.
const helpButton = Object.assign(document.createElement('button'), {
  id: 'ai-help', type: 'button', hidden: true, ariaLabel: 'Add AI help',
  title: 'A link for your coding agent or chat AI: it plays your chair with you',
});
helpButton.innerHTML = '<span class="wide">Add </span>AI help';   // a phone's seat card fits "AI help" beside the name
function showHelp(s) {
  const h = owning() && s.you !== undefined ? holder(s, s.you) : null;
  helpButton.hidden = !(h && h.mine && (!h.agent || h.agent.status === 'invited'));
  if (!helpButton.hidden && helpButton.previousSibling !== plates[s.you].n) plates[s.you].n.after(helpButton);
}
async function addHelp() {
  const i = st.you, a = st.seats[i].ai;
  if (!(a && a.status === 'invited')) await send('api/chair', { chair: i, to: 'both' });
  showInvite(i);
}
function link(box, label, title, onclick) {
  const b = document.createElement('button');
  b.type = 'button'; b.className = 'link'; b.textContent = label; b.title = title; b.onclick = onclick;
  box.append(b);
}
// The Change Player dialog for chair i: only the choices that change something.
function changeSeat(i) {
  const h = holder(st, i), d = $('chair-choices');
  $('chair-n').textContent = i;
  d.replaceChildren();
  const choice = (label, hint, to) => {
    const b = document.createElement('button');
    b.type = 'button'; b.dataset.to = to;
    b.innerHTML = `<b></b><span></span>`;
    b.querySelector('b').textContent = label; b.querySelector('span').textContent = hint;
    b.onclick = () => choose(i, to);
    d.append(b);
  };
  const shared = h.mine && h.agent;
  if (!h.mine) choice('Sit here yourself', 'You play this chair from the next hand' + (st.stood || st.you == null ? '' : ', and a bot takes the one you sit in now'), 'me');
  else if (shared) choice('Just you', 'Your agent leaves this chair; you keep playing it', 'me');
  if (!info.visitor && !h.mine && !(h.agent && h.agent.status === 'invited')) choice('Give it to your agent', 'You get a link to give your agent; it sits down at the next hand', 'agent');
  if (!info.visitor && !shared) choice('You and your agent', 'You share this chair: either of you can play it' + (h.mine ? '' : ', from the next hand'), 'both');
  choice('Any bot', 'A bot from the house pool, drawn at random', 'bot');
  const sel = $('chair-bot');
  sel.replaceChildren(...info.pool.map(n => Object.assign(document.createElement('option'), { value: n, textContent: n })));
  $('chair-bot-go').onclick = () => choose(i, 'bot:' + sel.value);
  // Your bot: the account's versions a chair may hold (api/info's yours, at a table that seats them).
  const yours = info.yours || [];
  const vsel = $('chair-version');
  vsel.replaceChildren(...yours.map((v, k) => Object.assign(document.createElement('option'), { value: k, textContent: `${v.name} v${v.version}` })));
  $('chair-version-go').onclick = () => { closeChair(); send('api/chair', { chair: i, to: 'version', version: yours[+vsel.value] }); };
  $('chair-yours').hidden = !yours.length;
  $('chair-compile').hidden = !info.yours;
  if (info.yours) withHelp($('chair-compile'));
  $('chair-leave').hidden = !(h.mine && st.legal);
  $('chair-left').textContent = st.seats[i].left || '';
  $('chair-left').hidden = !st.seats[i].left;
  $('chair').hidden = false;
  inert(true);
  d.querySelector('button').focus();
}
// The site's help bubble (/table/site/help.js), loaded once a page has one to show: only the league's page does.
let helpLoad = null;
function withHelp(el) {
  if (!helpLoad) {
    document.head.append(Object.assign(document.createElement('link'), { rel: 'stylesheet', href: '/table/site/help.css' }));
    helpLoad = new Promise(ok => document.head.append(Object.assign(document.createElement('script'), { src: '/table/site/help.js', onload: ok })));
  }
  helpLoad.then(() => window.obglHelp && window.obglHelp(el));
}
function closeChair() { $('chair').hidden = true; inert(asleep); }
async function choose(i, to) {
  closeChair();
  await send('api/chair', { chair: i, to });
  if ((to === 'agent' || to === 'both') && st.seats[i].ai && st.seats[i].ai.code) showInvite(i);
}
// What the owner gives their agent: one line with a link. The link's page tells an agent with the
// connector how to join with it (ring_join), and lets one that can only open web pages play by its links.
const inviteText = code => `Join my poker table: ${new URL('/play/' + code, document.baseURI).href}`;
function showInvite(i) {
  const a = st.seats[i] && st.seats[i].ai;
  if (!a || !a.code) return;
  $('invite-chair').textContent = i;
  $('invite-left').textContent = Math.max(1, Math.round(a.expires / 60));
  $('invite-text').value = inviteText(a.code);
  $('invite').hidden = false;
  inert(true);
  $('invite-copy').textContent = 'Copy';
  $('invite-text').select();
}
function closeInvite() { $('invite').hidden = true; inert(asleep); }
async function mine() {                           // the user's table to play at, if they have one
  const id = (await call('GET', 'api/info')).mine;
  if (!id) return null;
  try { return await stateOf(id); } catch (e) { if (e.status === 404) return null; throw e; }
}
// Another table in place of this one (the user, or their agent, opened a new one): shown as it stands, and
// dealt on from there as any table is, unless paused or asleep. Shown alone, a table between hands would wait.
function adopt(s) { show(s); ask(); }
function ask() { if (!paused && !asleep && !asking && !switching && st && st.over && !st.done && !M.busy) send('api/next', { hand: st.hand }); }
function act(move) { send('api/act', { hand: st.hand, step: st.step, ...move }); }
function showPaused() { $('pause').textContent = paused ? 'Play' : 'Pause'; document.body.classList.toggle('paused', paused || asleep); }
function togglePause() { if (asleep) { resume(); return; } paused = !paused; showPaused(); if (!paused) ask(); }

// Asleep: no requests at all, a pause screen over the table, until Resume. A page paused by hand at a table
// only watched asks nothing either, so it does not also fall asleep; at a table the person plays it still
// looks for moves made elsewhere, so it sleeps as an unpaused page does, and wakes still paused.
let asleep = false, lastActive = Date.now();
const idleMs = () => 1000 * (IDLE_SET || (playing() ? 300 : 1800));
window.ring = { get asleep() { return asleep; }, idleMs };   // for the browser check
// Under the pause screen the page is inert: Tab cannot reach a control there, so nothing under it is clicked.
const inert = on => { for (const el of document.querySelectorAll('body > header, body > main')) el.inert = on; };
function sleep(why) {
  if (asleep || paused && !playing()) return;
  asleep = true;
  inert(true);
  $('asleep-why').textContent = why;
  $('asleep').hidden = false; $('resume').focus(); showPaused();
}
async function resume() {
  if (!asleep) return;
  asleep = false; lastActive = Date.now();
  inert(false);
  $('asleep').hidden = true; showPaused();
  await touch(true);
  ask();
}
// The server deals only while someone is there (the site's idle rule): input here tells it, at most once a
// TOUCH_MS (and at once on Resume). Moves, seat changes and Reset stats tell it by themselves.
const TOUCH_MS = 30000;
let touchedAt = 0;
async function touch(now) {
  if (replayed || !now && Date.now() - touchedAt < TOUCH_MS) return;
  touchedAt = Date.now();
  try { await call('POST', 'api/touch', {}); } catch (e) { if (e.status !== 404) console.error(e); }
}
function idleCheck() {
  if (Date.now() - lastActive >= idleMs()) sleep('Nobody has touched this page for a while.');
}
for (const ev of ['pointerdown', 'pointermove', 'keydown', 'wheel', 'touchstart']) addEventListener(ev, () => { lastActive = Date.now(); if (!asleep) touch(false); }, { capture: true, passive: true });
document.addEventListener('visibilitychange', () => { if (document.hidden) sleep('This tab was in the background.'); });

/* ---------- the dock: the person's moves, and the sizer above them ---------- */
const deciding = () => !!(st && st.legal && !asking && !M.busy);
// The dock over the table's lower right (a wide screen, ring.css), rather than under the table.
const docked = () => playing() && getComputedStyle($('dock')).position === 'absolute';
function ui() {
  const bar = $('actions'); bar.replaceChildren();
  $('dock').hidden = !playing();
  if (docked() !== G.docked) { layout(); M.snapAll(); }
  const d = deciding();
  showTurn(d);
  sizer(d);
  if (!d) return;
  const l = st.legal;
  const button = (kind, html, key, onclick) => {
    const b = document.createElement('button');
    b.type = 'button'; b.className = kind; b.dataset.key = key;
    b.innerHTML = html + `<kbd>${key}</kbd>`;
    b.onclick = onclick;
    bar.append(b);
    return b;
  };
  if (l.fold) button('fold', 'Fold', 'F', () => act({ kind: 'fold' }));
  if (l.check) button('check', 'Check', 'C', () => act({ kind: 'check' }));
  else if (l.call) button('call', `Call <small>${bb(l.call)}</small>`, 'C', () => act({ kind: 'call' }));
  if (l.wager) { button('bet', '', 'R', sizedBet).id = 'size-go'; showWager(); }
}
const you = () => st.seats[st.you];
const facing = () => Math.max(...st.seats.map(x => x.inRound));       // the bet to match in this round
const potNow = () => st.seats.reduce((a, x) => a + x.put, 0);
function showTurn(d) {
  const turn = $('turn');
  if (!playing()) return;
  if (d) {
    const l = st.legal;
    turn.innerHTML = '<b>Your turn</b> \u00b7 ' + (l.call ? `facing ${bb(facing())}` : 'you may check or bet') + ` \u00b7 pot ${bb(potNow())}`;
  } else if (st.done) turn.textContent = 'The table has ended.';
  else if (!st.over && !asking && !M.busy && st.toAct !== st.you && st.toAct >= 0) {   // another person's turn
    const s = Math.max(0, Math.round((Date.now() - waitedAt) / 1000));
    turn.textContent = `Waiting for ${st.seats[st.toAct].name}` + (s >= 5 ? ` \u00b7 ${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}` : '');
  } else turn.textContent = st.over ? (paused ? 'Paused between hands.' : '') : asking || M.busy ? '' : 'Waiting';
}

/* ---------- the sizer ---------- */
// Amounts are "raise to" chips (API.md): any whole number from legal.minTo to legal.maxTo; here they move in
// small blinds, and the ends are exact. Three spots, each with its own detents and its own remembered size. The
// track spaces the detents evenly and is linear in chips between them.
//   pre    before the flop:        x the bet you face   2x 2.5x 3x 4x
//   bet    postflop, first to bet: fraction of the pot  1/3 1/2 3/4 pot   (the pot after calling)
//   raise  postflop, facing a bet: x the bet you face   2.5x 3x 4x
// Every spot also has Min and All-in.
const SPOTS = {
  pre:   { unit: 'x',   detents: [2, 2.5, 3, 4],     labels: ['2x', '2.5x', '3x', '4x'],           def: 2.5 },
  bet:   { unit: 'pot', detents: [1 / 3, 1 / 2, 3 / 4, 1], labels: ['\u2153 pot', '\u00bd pot', '\u00be pot', 'Pot'], def: 1 / 2 },
  raise: { unit: 'x',   detents: [2.5, 3, 4],        labels: ['2.5x', '3x', '4x'],                 def: 3 },
};
const SIZE_KEY = 'ringtable.size.';               // + spot: the last size bet there, as a unit (x or pot fraction)
const SNAP = 0.12;                                // the thumb snaps within this share of the gap between two detents
const spotOf = () => st.round === 0 ? 'pre' : st.legal.call ? 'raise' : 'bet';
const toLegal = n => onGrid(st.legal, info.smallBlind, n);   // a gesture's size; the ends of the range stay exact
function unitChips(spot, k) {                     // unit value -> raise-to chips, unrounded
  const call = st.legal.call || 0;
  return SPOTS[spot].unit === 'pot' ? you().inRound + call + k * (potNow() + call) : k * facing();
}
function chipsUnit(spot, c) {
  const call = st.legal.call || 0;
  return SPOTS[spot].unit === 'pot' ? (c - you().inRound - call) / (potNow() + call) : c / facing();
}
const remembered = spot => { const k = parseFloat(localStorage.getItem(SIZE_KEY + spot)); return isNaN(k) ? null : k; };
let size = null;                                  // the sizer as set for this decision: { spot, stops, c }
let sizedFor = null;                              // the decision it was set for: re-renders keep the amount
function stopsFor(spot) {                         // the legal detents, ascending, each once
  return stops(st.legal, info.smallBlind, SPOTS[spot].detents.map((k, i) => ({ c: unitChips(spot, k), label: SPOTS[spot].labels[i] })));
}
function posOf(c) {                               // chips -> 0..1000 on the track
  const s = size.stops, n = s.length - 1;
  for (let i = 0; i < n; i++) if (c <= s[i + 1].c) return 1000 * (i + (c - s[i].c) / (s[i + 1].c - s[i].c)) / n;
  return 1000;
}
function fromPos(p) {
  const s = size.stops, n = s.length - 1, x = p / 1000 * n, i = Math.min(n - 1, Math.floor(x));
  return s[i].c + (x - i) * (s[i + 1].c - s[i].c);
}
const boxText = c => String(+(c / info.bigBlind).toFixed(2));
function sizer(d) {
  const l = d && st.legal, show = !!(l && l.wager && l.minTo < l.maxTo);   // minTo == maxTo: only all-in
  $('sizer').hidden = !show;
  if (!show) { if (d) { size = null; sizedFor = null; } return; }        // (hidden while a request is out: keep the amount)
  const at = [tableId, st.hand, st.step].join(':');
  if (at === sizedFor) return;
  sizedFor = at;
  const spot = spotOf(), stops = stopsFor(spot);
  size = { spot, stops, c: l.minTo };
  $('detents').replaceChildren(...stops.map((x, i) => {
    const b = document.createElement('button'); b.type = 'button'; b.dataset.c = x.c;
    b.innerHTML = `<span></span><kbd>${i + 1}</kbd>`; b.firstChild.textContent = x.label;
    b.onclick = () => setSize(x.c);
    return b;
  }));
  const k = remembered(spot), mem = k == null ? null : toLegal(unitChips(spot, k));
  $('ticks').innerHTML = stops.map(x => `<b style="left:${posOf(x.c) / 10}%"></b>`).join('') + (mem == null ? '' : `<i class="memo" title="your last size here" style="left:${posOf(mem) / 10}%"></i>`);
  $('size-amount').min = boxText(l.minTo); $('size-amount').max = boxText(l.maxTo);
  setSize(mem ?? toLegal(unitChips(spot, SPOTS[spot].def)));
}
function setSize(c, { snap = false, typing = false } = {}) {   // typing: leave the number box as typed
  if (!size) return;
  if (snap) {
    const gap = 1000 / (size.stops.length - 1), near = size.stops.find(x => Math.abs(posOf(x.c) - posOf(c)) < gap * SNAP);
    c = near ? near.c : toLegal(c);              // the slider: a detent exactly, else on the grid
  }
  size.c = exact(st.legal, c);                   // a detent or a typed size is sent as it is
  const p = posOf(size.c);
  $('size-range').value = p;
  $('size-range').style.setProperty('--p', p / 10 + '%');
  if (!typing) $('size-amount').value = boxText(size.c);
  for (const b of document.querySelectorAll('#detents button')) b.classList.toggle('on', +b.dataset.c === size.c);
  showWager();
}
function showWager() {                            // the third button says what it will bet
  const b = $('size-go'); if (!b) return;
  const l = st.legal, c = size ? size.c : l.maxTo, allin = c >= l.maxTo;
  b.classList.toggle('allin', allin);
  b.innerHTML = `${allin ? 'All-in' : l.wager === 'raise' ? 'Raise to' : 'Bet'} <small>${bb(c)}</small><kbd>R</kbd>`;
}
function sizedBet() {                             // the amount shown is the amount sent
  if (!deciding() || !st.legal.wager) return;
  if (size) { setSize(size.c); if (size.c < st.legal.maxTo) localStorage.setItem(SIZE_KEY + size.spot, chipsUnit(size.spot, size.c)); }
  act({ kind: st.legal.wager, amount: size ? size.c : st.legal.maxTo });
}
const nudge = steps => size && setSize(toLegal(size.c + steps * info.smallBlind));
function toDetent(dir) {                          // the next detent up or down from the current size
  if (!size) return;
  const s = size.stops, up = s.find(x => x.c > size.c), down = [...s].reverse().find(x => x.c < size.c);
  const x = dir > 0 ? up : down; if (x) setSize(x.c);
}

/* ---------- keys ---------- */
// Space pauses between hands; on your turn F folds, C checks or calls, R or Enter bets the size shown, 1-6 pick
// a size, the arrows move it a small blind (two with Shift), Page Up and Down move it a detent.
function onKey(e) {
  if (e.target.closest && e.target.closest('#league-header')) return;   // the league's header: its keys are its own
  if (!$('chair').hidden || !$('invite').hidden) {   // a dialog is open: Escape closes it, no key reaches the table
    if (e.key === 'Escape') { if (!$('chair').hidden) closeChair(); else closeInvite(); }
    return;
  }
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const el = e.target, k = e.key.toUpperCase();
  if (el.tagName === 'INPUT' && el.type === 'number') {          // the box takes its own keys; Enter in it bets
    if (k === 'ENTER' && $('size-go')) { e.preventDefault(); sizedBet(); }
    return;
  }
  if (el.tagName === 'INPUT' || el.tagName === 'BUTTON' && (k === 'ENTER' || k === ' ')) return;
  if (k === ' ') { e.preventDefault(); togglePause(); return; }
  if (asleep || !deciding()) return;                // asleep, the keys under the pause screen do nothing
  const go = () => e.preventDefault();
  if (k === 'R' || k === 'ENTER') { go(); sizedBet(); return; }
  const b = [...document.querySelectorAll('#actions button')].find(x => x.dataset.key === k);
  if (b) { go(); b.click(); return; }
  if ($('sizer').hidden || !size) return;
  if (/^[1-6]$/.test(k)) { go(); const x = size.stops[+k - 1]; if (x) setSize(x.c); }
  else if (k === 'ARROWUP' || k === 'ARROWRIGHT') { go(); nudge(e.shiftKey ? 2 : 1); }
  else if (k === 'ARROWDOWN' || k === 'ARROWLEFT') { go(); nudge(e.shiftKey ? -2 : -1); }
  else if (k === 'PAGEUP' || k === 'PAGEDOWN') { go(); toDetent(k === 'PAGEUP' ? 1 : -1); }
}

/* ---------- a table ---------- */
async function newTable(play) {
  const s = await call('POST', 'api/new', play ? { play: true } : {});
  $('log').innerHTML = '';
  return s;
}
// Playing (a chair is the user's) or watching, and what the note under the table says of it.
function showMode(s) {
  document.body.classList.toggle('playing', playing());
  $('note').textContent = replayed ? 'A recorded table: every seat is a bot, and every seat\u2019s cards show.' : playing()
    ? 'You sit at the bottom; the other five seats are bots, or AIs you give a chair to. Change Player on any chair says who plays it: you, your agent, both of you, or a bot. You see your own cards, and the others\u2019 only at a showdown. A seat that runs out of chips, yours, an AI\u2019s or a bot\u2019s, buys in again for 200 bb and keeps its place; a bot that stops stands up and another sits down.'
    : owned()
      ? 'You are watching your own table. While every seat is a bot you see all their cards. Change Player on any chair sits you down there from the next hand, or gives it to your agent or a bot you pick; once you or an AI sit down, you see your own cards, and the others\u2019 only at a showdown.'
      : 'Every seat is a bot, and a watched table shows every seat\u2019s cards. A bot that runs out of chips buys in again for 200 bb in its chair; one that stops stands up and another sits down.';
}
function show(s) {                                // a table as it stands: its seats, and a hand in play from its deal
  clearHand();
  st = s;
  useTable(s.table);
  showMode(s);
  Object.assign(shown, { hand: s.over ? s.hand : 0, n: 0, round: 0, board: 0, ended: s.over });
  seatPlates(s);
  s.seats.forEach((x, i) => { V.stack[i] = x.stack; showStack(i); });
  showHand(s.hand);
  showScore(s);
  if (s.log) showLog(s.log);
  waitedAt = Date.now() - 1000 * (s.waited || 0);
  showAIs(s); showHelp(s);
  queue(s);
  ui();
}
async function open(play) {
  if (switching || asking || asleep) return;
  switching = true;
  try {
    M.queue.length = 0; M.skip();                 // what is left of the old table's hand, dropped
    while (M.busy) await new Promise(r => setTimeout(r, 0));
    show(await newTable(play));
  } finally { switching = false; }
  ask();
}

let M;
async function boot() {
  buildSeats();
  if (LANDING) {
    const css = document.createElement('link');
    css.rel = 'stylesheet'; css.href = WAYS_CSS;
    document.head.appendChild(css);
    const ways = document.createElement('nav');
    ways.id = 'ways'; ways.setAttribute('aria-label', 'Ways into the league');
    ways.innerHTML = waysHTML();
    $('table').appendChild(ways);
    css.onload = () => { layout(); M.snapAll(); };   // the ways' height is the stylesheet's
  }
  M = new Motion($('table'), slot);
  M.rm = matchMedia('(prefers-reduced-motion: reduce)').matches;
  layout();
  // The table's own resize snaps every sprite to its slot. A plate that resizes in play (its name and stack set its
  // width) only moves the slots: sprites in flight spring to them, since Motion.step reads each slot every frame.
  const ro = new ResizeObserver(entries => { layout(); if (entries.some(e => e.target === $('table'))) M.snapAll(); });
  ro.observe($('table'));
  if (LANDING) plates.forEach(p => ro.observe(p.el));
  M.start();
  M.onIdle = idle;
  info = await call('GET', 'api/info');
  // Signed out, the table is a visitor's, kept only while the server has it: sign-in keeps it (next: back here).
  $('take').hidden = !replayed;   // a recorded table leads to the live one: the user's own, or a visitor's signed out
  if (info.visitor && !replayed) {
    const u = new URL(info.signIn, location.href);
    u.searchParams.set('next', location.pathname + '?keep=1');   // came back from this line: RingWeb.hand_over
    $('unsaved-link').href = u.pathname + u.search;
    $('unsaved').hidden = false;
  }
  // A link's ?table= first, else the table this browser had; one that has closed gets a new table.
  const want = replayed ? null : new URLSearchParams(location.search).get('table') || localStorage.getItem('ringtable');
  let s = null;
  if (want) {
    // Gone (404), not a table id (400), or its answer unreadable (0): go on as with no table remembered.
    try { s = await stateOf(want); } catch (e) { if (e.status !== 404 && e.status !== 400 && e.status !== 0) throw e; }
  }
  show(s || await mine() || await newTable(false));
  $('pause').onclick = togglePause;
  $('play').onclick = () => open(true);
  $('watch').onclick = () => open(false);
  const sp = $('speed');
  sp.oninput = () => { M.speed = SPEEDS[sp.value]; $('speed-label').textContent = SPEEDS[sp.value] + '\u00d7'; };
  sp.oninput();
  $('size-range').oninput = e => setSize(fromPos(+e.target.value), { snap: true });
  $('size-amount').oninput = e => { const v = parseFloat(e.target.value); if (!isNaN(v)) setSize(Math.round(v * info.bigBlind), { typing: true }); };
  $('size-amount').onchange = () => size && setSize(size.c);
  addEventListener('keydown', onKey);
  $('resume').onclick = resume;
  $('invite-close').onclick = closeInvite;
  helpButton.onclick = addHelp;
  $('chair-close').onclick = closeChair;
  $('reset').onclick = () => send('api/reset', {});
  $('invite-copy').onclick = async () => {
    $('invite-text').select();
    try { await navigator.clipboard.writeText($('invite-text').value); $('invite-copy').textContent = 'Copied'; }
    catch { document.execCommand('copy'); $('invite-copy').textContent = 'Copied'; }
  };
  setInterval(() => { if (st && !st.over && playing() && !deciding()) showTurn(false); }, 1000);   // the wait for an AI, counting
  setInterval(idleCheck, 1000);
  setInterval(poll, POLL);
  if (document.hidden) sleep('This tab was in the background.');
  ask();
}
boot().catch(e => { console.error(e); $('hand-label').textContent = 'The table is not answering: ' + e.message; });
