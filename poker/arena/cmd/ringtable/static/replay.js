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
