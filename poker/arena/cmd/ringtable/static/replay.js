/* replay.js: a recorded table for ring.js to play back with no server. On the league's replay page
   (PAGE, league_header.REPLAY_PATH), ?replay=<file> names one of the site's own recordings (ringtable -record:
   api/info, then the state api/new answered and each api/next's, in order): a path under RECORDINGS, a
   .json file, nothing else. It is fetched without credentials and without following a redirect, so
   nothing but that file can become what the page shows. It answers the page's requests as the server did
   when it was recorded: api/next the next state, and after the last the first hand's again, so the table
   plays on from its first hand. Nothing else moves it: a move, a chair or a new table is refused, as at a table
   only watched. Anywhere else (the six-seat table itself) ?replay= means nothing. */
export const PAGE = '/table/replay/';
const RECORDING = /^\/table\/site\/[a-z0-9-]+\.json$/;

// The landing page frames its recording with ?landing: the bottom seat then carries the ways into the league, as
// the landing page's own cards do below it (the same links, icons and the site's ways.css; links leave the frame).
export const WAYS = [
  { href: '/table/ring/', icon: 'ace', label: 'Take this seat' },
  { href: '/docs/connect', icon: 'chat', label: 'Play with my AI' },
  { href: '/docs/sdk', icon: 'code', label: 'Build a Bot' },
];
export const WAYS_CSS = '/table/site/ways.css';
export function landingOf(loc) { return recordingOf(loc) != null && new URLSearchParams(loc.search).has('landing'); }
export function waysHTML() {
  return WAYS.map(w => `<a class="way" target="_top" href="${w.href}">${ICONS[w.icon]}<span>${w.label}</span></a>`).join('');
}
// Each way's icon (ways.css draws them): the same markup as the landing page's (server.py WAY_ICONS).
const ICONS = {
  ace: '<span class="way-icon way-ace" aria-hidden="true"><b>A</b><i></i></span>',
  chat: '<span class="way-icon way-chat" aria-hidden="true"></span>',
  code: '<span class="way-icon way-code" aria-hidden="true">code:</span>',
};

// The recording the page at loc is to play back: null where there is none (not the replay page, or no
// ?replay=); else the file named, which replaySource checks.
export function recordingOf(loc) {
  if (!loc.pathname.startsWith(PAGE)) return null;
  return new URLSearchParams(loc.search).get('replay');
}

export function replaySource(file) {
  const refuse = (status, error) => { const e = new Error(error); e.status = status; throw e; };
  // Refused at the first request, so the page says why.
  if (!RECORDING.test(file)) return async () => refuse(0, 'not one of this site\u2019s recordings: ' + file);
  let rec = null, at = 0;
  const load = async () => {
    if (rec) return rec;
    const r = await fetch(file, { redirect: 'error', credentials: 'omit' });
    if (!r.ok) refuse(0, 'the recording could not be read (HTTP ' + r.status + ')');
    rec = await r.json();
    return rec;
  };
  return async function call(method, path, body) {
    const { info, states } = await load();
    const [route, query] = path.split('?');
    if (route === 'api/info') return info;
    if (route === 'api/new') { at = 0; return states[0]; }
    if (route === 'api/state') {
      const id = new URLSearchParams(query).get('table');
      return id === states[at].table ? states[at] : refuse(404, 'no such table');
    }
    if (route === 'api/next') {
      if (body.hand !== states[at].hand) refuse(409, 'that hand is not the one the table has');
      // states[0] is the table before its first deal (hand 0), which the page doesn't play: wrap to the first hand.
      at = at + 1 < states.length ? at + 1 : Math.min(1, states.length - 1);
      return states[at];
    }
    return refuse(403, 'a recorded table is only watched');
  };
}
