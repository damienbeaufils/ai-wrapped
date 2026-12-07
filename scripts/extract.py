#!/usr/bin/env python3
"""AI Wrapped: read local AI coding-agent data for one year and write stats.json.

Standard library only, read-only on every source. Prompt text is read only to
count things: just slash command names and single words reach stats.json.

    python3 extract.py [--year 2026] [--out ~/ai-wrapped-2026]
    python3 extract.py --self-test
"""
import argparse
import collections
import datetime as dt
import functools
import glob
import io
import json
import os
import re
import shutil
import sqlite3
import statistics
import tempfile
from pathlib import Path

HOME = Path.home()
YEAR = dt.date.today().year
T0 = T1 = 0
GAP = 30 * 60
DAY_START = 5  # a day runs 05:00 to 05:00, so 01:00 counts as late at night, not early morning
NAMES = {'claude': 'Claude Code', 'opencode': 'OpenCode', 'codex': 'Codex', 'copilot': 'Copilot CLI'}
EDIT_TOOLS = {'edit', 'write', 'multiedit', 'notebookedit'}
Counter = collections.Counter


def set_year(year):
    global YEAR, T0, T1
    YEAR = year
    T0 = dt.datetime(year, 1, 1).timestamp()
    T1 = dt.datetime(year + 1, 1, 1).timestamp()


def in_year(ts):
    return ts is not None and T0 <= ts < T1


def day(ts):
    return dt.datetime.fromtimestamp(ts).date().isoformat()


def iso(s):
    try:
        return dt.datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp()
    except (AttributeError, ValueError):
        return None


def read_json(path):
    try:
        d = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


GENERIC = set('api app apps web www backend frontend back front server client src core mobile admin infra docs'.split())


@functools.lru_cache(maxsize=None)
def base(path):
    """Repo name: the nearest ancestor holding .git; a generic one like api gets its parent (shop/api)."""
    if not path:
        return None
    p = Path(os.path.normpath(path))
    for d in (p, *p.parents):
        if d == d.parent or d == HOME:
            break
        if (d / '.git').exists():
            p = d
            break
    if p == HOME or p in HOME.parents or not p.name:  # ~ carries the user's name: never list it as a project
        return None
    return f'{p.parent.name}/{p.name}' if p.name.lower() in GENERIC else p.name


def ext(path):
    e = os.path.splitext(path or '')[1].lower().lstrip('.')
    return e if 0 < len(e) <= 10 else None


def jsonl(path):
    if str(path).endswith('.zst'):
        from compression import zstd  # Python 3.14+; codex() skips .zst files on older versions
        f = io.TextIOWrapper(zstd.open(path), encoding='utf-8', errors='replace')
    else:
        f = open(path, encoding='utf-8', errors='replace')
    with f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict):
                yield r


def pretty_model(m):
    m = re.sub(r'-\d{8}$', '', m or 'unknown')
    return re.sub(r'(?<=\d)-(?=\d(?!\d))', '.', m)


def active_seconds(stamps):
    return sum(b - a for a, b in zip(stamps, stamps[1:]) if b - a <= GAP)


class Tool:
    def __init__(self, name):
        self.name = name
        self.prompts = []  # (ts, session, project, text, slash)
        self.events = collections.defaultdict(list)
        self.models = Counter()
        self.responses = self.sub_responses = 0
        self.tokens = Counter()
        self.tools = Counter()
        self.skills = Counter()
        self.langs = Counter()
        self.tc_num = self.tc_den = 0
        self.cost = None
        self.lines = None  # [added, removed], only where the tool records what the agent wrote
        self.cov = []

    def event(self, session, ts):
        if in_year(ts):
            self.events[session].append(ts)

    def prompt(self, ts, session, project, text, slash=None):
        if not in_year(ts):
            return
        text = text or ''
        m = re.match(r'\s*/([A-Za-z][\w:.-]*)(?=\s|$)', text)
        slash = slash or (m.group(1) if m else None)
        if m:
            text = text[m.end():]
        self.prompts.append((ts, session, project, text, slash))
        self.event(session, ts)

    def response(self, model, sub, tokens=None):
        self.models[pretty_model(model)] += 1
        self.responses += 1
        self.sub_responses += bool(sub)
        if tokens:
            self.tokens.update(dict(zip(('input', 'output', 'cache_read', 'cache_write'), tokens)))

    def add_cost(self, usd):
        self.cost = (self.cost or 0) + usd

    def add_lines(self, added, removed):
        self.lines = [(self.lines or [0, 0])[0] + added, (self.lines or [0, 0])[1] + removed]

    def tool_call(self, name, skill=None, path=None):
        self.tools[name] += 1
        if skill:
            self.skills[skill] += 1
        if (name or '').lower() in EDIT_TOOLS and ext(path):
            self.langs[ext(path)] += 1


def span(stamps):
    return [day(min(stamps)), day(max(stamps))] if stamps else [None, None]


def claude(t):
    root = Path(os.environ.get('CLAUDE_CONFIG_DIR') or HOME / '.claude')
    hist = root / 'history.jsonl'
    if hist.exists():
        for r in jsonl(hist):
            if str(r.get('display') or '').startswith('!'):  # bash mode: a shell command, not a prompt
                continue
            ts = (r.get('timestamp') or 0) / 1000
            # Without a sessionId, fall back to one pseudo-session per project and day.
            sid = r.get('sessionId') or f"{r.get('project')}:{day(ts) if ts else ''}"
            t.prompt(ts, sid, base(r.get('project')), r.get('display'))
        p = [x[0] for x in t.prompts]
        t.cov.append(dict(source='~/.claude/history.jsonl', first=span(p)[0], last=span(p)[1], records=len(p),
                          supplies=['prompts', 'sessions', 'active days', 'projects', 'slash commands', 'words',
                                    'time of day', 'hours (prompt timestamps)']))

    # Forked sessions copy their parent's lines, so one response or tool call can sit in several sessions.
    responses = {}  # message.id -> [ts, model, is_subagent, sessions, tokens]
    tool_uses = {}  # tool_use id -> (name, sessions, skill, file path)
    cost_state = {}  # (sessionId, startTime) -> last line: totals restart at 0 in each new process
    files = sorted(glob.glob(str(root / 'projects/*/*.jsonl'))) + \
        sorted(glob.glob(str(root / 'projects/*/*/subagents/*.jsonl')))
    for f in files:
        in_sub = os.sep + 'subagents' + os.sep in f
        for r in jsonl(f):
            typ, sid = r.get('type'), r.get('sessionId')
            if typ == 'cost-state':
                cost_state[(sid, r.get('startTime'))] = r
                continue
            if typ not in ('user', 'assistant'):
                continue
            ts = iso(r.get('timestamp'))
            if not in_year(ts):
                continue
            t.event(sid, ts)
            m = r.get('message') or {}
            if typ != 'assistant' or m.get('model') == '<synthetic>':
                continue
            u = m.get('usage') or {}
            tok = [u.get(k) or 0 for k in ('input_tokens', 'output_tokens', 'cache_read_input_tokens',
                                           'cache_creation_input_tokens')]
            mid = m.get('id') or r.get('uuid')
            prev = responses.get(mid)
            if prev:  # streamed lines repeat usage; early ones can hold a partial output count
                tok = [max(a, b) for a, b in zip(prev[4], tok)]
            # Older versions logged subagent turns in the main file, flagged isSidechain.
            responses[mid] = [ts, m.get('model'), in_sub or bool(r.get('isSidechain')),
                              (prev[3] if prev else set()) | {sid}, tok]
            for b in m.get('content') or []:
                if isinstance(b, dict) and b.get('type') == 'tool_use':
                    i = b.get('input') if isinstance(b.get('input'), dict) else {}
                    seen = tool_uses.get(b.get('id'))
                    tool_uses[b.get('id')] = (b.get('name'), (seen[1] if seen else set()) | {sid},
                                              i.get('skill') if b.get('name') == 'Skill' else None,
                                              i.get('file_path') or i.get('notebook_path'))

    tx_days = set()
    for ts, model, sub, sids, tok in responses.values():
        tx_days.add(day(ts))
        t.response(model, sub, tok)
    prompted = Counter(p[1] for p in t.prompts)
    tx_sessions = set().union(*(r[3] for r in responses.values()))
    for name, sids, skill, path in tool_uses.values():
        t.tool_call(name, skill, path)
        t.tc_num += not sids.isdisjoint(prompted)
    t.tc_den += sum(n for s, n in prompted.items() if s in tx_sessions)
    for r in cost_state.values():
        if in_year((r.get('startTime') or 0) / 1000):
            t.add_cost(r.get('totalCostUSD') or 0)
            t.add_lines(r.get('totalLinesAdded') or 0, r.get('totalLinesRemoved') or 0)
    rts = [r[0] for r in responses.values()]
    first_tx = min(rts) if rts else None
    last_prompt = {}
    for p in t.prompts:
        last_prompt[p[1]] = max(last_prompt.get(p[1], 0), p[0])
    missing = [s for s, last in last_prompt.items() if s not in tx_sessions and first_tx and last >= first_tx]
    if files or t.prompts:
        first_prompt = min((p[0] for p in t.prompts), default=None)
        t.cov.append(dict(source='~/.claude/projects (transcripts)', first=span(rts)[0], last=span(rts)[1],
                          records=len(files), responses=len(responses),
                          supplies=['tokens (split)', 'models', 'agent tools', 'subagents', 'API value',
                                    'lines changed', 'hours (all events)'],
                          sessions_with_prompts=len(prompted), sessions_with_transcript=len(set(prompted) & tx_sessions),
                          sessions_missing_since_first_transcript=len(missing),
                          # A prompt precedes its first response by seconds: only a day or more means deleted files.
                          cleaned_up=bool(first_prompt) and (first_tx is None or first_tx - first_prompt > 86400)))

    sc_days = set()
    d = read_json(root / 'stats-cache.json')
    if d:
        for a in d.get('dailyActivity') or []:
            date = str((a or {}).get('date') or '')
            if date.startswith(str(YEAR)) and date not in tx_days:
                sc_days.add(date)
                t.tc_num += a.get('toolCallCount') or 0
        t.tc_den += sum(1 for p in t.prompts if day(p[0]) in sc_days)
        for a in d.get('dailyModelTokens') or []:
            if (a or {}).get('date') in sc_days:
                # One input+output total per model, no cache split: kept apart from the split counters.
                t.tokens['unsplit'] += sum((a.get('tokensByModel') or {}).values())
        s = sorted(sc_days)
        t.cov.append(dict(source='~/.claude/stats-cache.json', first=s[0] if s else None, last=s[-1] if s else None,
                          records=len(s), lastComputedDate=d.get('lastComputedDate'),
                          supplies=['tool calls per day', 'tokens per model (input+output, unsplit)'],
                          note='used only on days without transcripts'))
    gap = sorted({day(p[0]) for p in t.prompts} - tx_days - sc_days)
    if gap:
        t.cov.append(dict(source='Claude Code detail gap', days_with_prompts_but_no_token_data=len(gap),
                          months=sorted({g[:7] for g in gap})))


def connect_ro(path):
    try:
        con = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)
        con.execute('select count(*) from sqlite_master').fetchone()
        return con
    except sqlite3.OperationalError:
        # Locked, or WAL without its -shm file: read a private copy, moved into memory so the temp
        # files (auth tables included) are gone before anything else runs.
        mem = sqlite3.connect(':memory:')
        with tempfile.TemporaryDirectory() as tmp:
            for suffix in ('', '-wal', '-shm'):
                if os.path.exists(f'{path}{suffix}'):
                    shutil.copy2(f'{path}{suffix}', os.path.join(tmp, 'db' + suffix))
            disk = sqlite3.connect(os.path.join(tmp, 'db'))
            try:
                disk.backup(mem)
            finally:
                disk.close()
        return mem


def opencode(t):
    root = Path(os.environ.get('XDG_DATA_HOME') or HOME / '.local/share') / 'opencode'
    sessions, messages, parts = {}, {}, collections.defaultdict(list)
    db = root / 'opencode.db'
    if db.exists():
        cov = dict(source='~/.local/share/opencode/opencode.db',
                   supplies=['prompts', 'sessions', 'models', 'tokens', 'agent tools', 'subagents', 'hours'])
        try:
            con = connect_ro(db)
            # Only session, message and part are read: other tables hold auth tokens and share secrets.
            for sid, parent, directory in con.execute('select id, parent_id, directory from session'):
                sessions[sid] = dict(parent=parent, dir=directory)
            for mid, sid, data in con.execute('select id, session_id, data from message'):
                try:
                    m = json.loads(data)
                except (TypeError, ValueError):
                    continue
                if isinstance(m, dict):
                    messages[mid] = (sid, m)
            q = """select message_id, json_extract(data, '$.type'), json_extract(data, '$.tool'),
                          json_extract(data, '$.synthetic'), json_extract(data, '$.ignored'),
                          case json_extract(data, '$.type') when 'text' then json_extract(data, '$.text') end,
                          json_extract(data, '$.command'),
                          json_extract(data, '$.state.input.name'), json_extract(data, '$.state.input.filePath')
                   from part"""  # json_extract keeps multi-MB tool outputs out of Python
            for mid, *p in con.execute(q):
                parts[mid].append(p)
            con.close()
        except sqlite3.DatabaseError as e:  # corrupt, empty or an unknown schema: keep what was read
            cov['note'] = f'read stopped early: {e}'
        cov['records'] = len(sessions)
        t.cov.append(cov)
    st = root / 'storage'
    old = 0
    for f in glob.glob(str(st / 'session/*/*.json')):
        s = read_json(f)
        if not s or not s.get('id') or s['id'] in sessions:
            continue
        old += 1
        sessions[s['id']] = dict(parent=s.get('parentID'), dir=s.get('directory'), old=True)
    for f in glob.glob(str(st / 'message/*/*.json')):
        if sessions.get(Path(f).parent.name, {}).get('old'):
            m = read_json(f)
            if m and m.get('id'):
                messages[m['id']] = (m.get('sessionID'), m)
    for f in glob.glob(str(st / 'part/*/*.json')):
        mid = Path(f).parent.name
        if mid in messages and sessions.get(messages[mid][0], {}).get('old'):
            p = read_json(f)
            if p:
                i = (p.get('state') or {}).get('input') or {}
                parts[mid].append([p.get('type'), p.get('tool'), p.get('synthetic'), p.get('ignored'),
                                   p.get('text') if p.get('type') == 'text' else None, p.get('command'),
                                   i.get('name'), i.get('filePath')])
    if st.exists():
        t.cov.append(dict(source='~/.local/share/opencode/storage (legacy JSON)', records=old,
                          note=f'{old} sessions beyond opencode.db'))

    def root_of(sid):
        for _ in range(50):
            parent = sessions.get(sid, {}).get('parent')
            if not parent:
                break
            sid = parent
        return sid

    stamps = []
    for mid, (sid, m) in messages.items():
        tm = m.get('time') or {}
        ts = (tm.get('created') or 0) / 1000
        if not in_year(ts):
            continue
        stamps.append(ts)
        rs = root_of(sid)
        t.event(rs, ts)
        if tm.get('completed'):
            t.event(rs, tm['completed'] / 1000)
        s = sessions.get(sid, {})
        if m.get('role') == 'assistant':
            tk = m.get('tokens') or {}
            cache = tk.get('cache') or {}
            t.response(m.get('modelID'), bool(s.get('parent')),
                       [tk.get('input') or 0, tk.get('output') or 0, cache.get('read') or 0, cache.get('write') or 0])
            if m.get('providerID') != 'github-copilot' and m.get('cost'):  # Copilot reports 0
                t.add_cost(m['cost'])
            for typ, tool, *_, skill, path in parts.get(mid, []):
                if typ == 'tool':
                    t.tool_call(tool, skill if tool == 'skill' else None, path)
                    t.tc_num += 1
        elif m.get('role') == 'user' and not s.get('parent'):
            ps = parts.get(mid, [])
            # synthetic = injected by OpenCode, ignored = plugin notices; neither was typed
            texts = [p[4] for p in ps if p[0] == 'text' and not p[2] and not p[3] and p[4]]
            cmds = [p[5] for p in ps if p[0] == 'subtask' and p[5]]
            if texts or cmds:
                t.prompt(ts, rs, base(s.get('dir')), '\n'.join(texts), cmds[0] if cmds else None)
    t.tc_den = len(t.prompts)
    # No lines added/removed: session summary_additions/deletions diff the whole working tree, so
    # branch switches and pulls count as if the agent wrote them.
    if t.cov:
        t.cov[0].update(first=span(stamps)[0], last=span(stamps)[1])


def patch_text(p):
    """apply_patch body: custom_tool_call carries it in input, function_call in a JSON arguments string."""
    if isinstance(p.get('input'), str):
        return p['input']
    try:
        a = json.loads(p.get('arguments') or '{}')
    except (TypeError, ValueError):
        return ''
    v = (a.get('input') or a.get('command') or '') if isinstance(a, dict) else ''
    return '\n'.join(map(str, v)) if isinstance(v, list) else str(v)


def codex(t):
    root = Path(os.environ.get('CODEX_HOME') or HOME / '.codex')
    files = sorted(glob.glob(str(root / 'sessions/**/rollout-*.jsonl'), recursive=True))
    zst = glob.glob(str(root / 'sessions/**/rollout-*.jsonl.zst'), recursive=True)
    try:
        import compression.zstd  # noqa: F401
        files += zst
        zst = []
    except ImportError:
        pass
    stamps = []
    for f in files:
        sid, cwd, model, before, last, seen = f, None, None, {}, None, set()
        for r in jsonl(f):
            typ, p = r.get('type'), r.get('payload') or {}
            if typ == 'session_meta':
                sid, cwd = p.get('id') or sid, p.get('cwd') or cwd
            elif typ == 'turn_context':
                model, cwd = p.get('model') or model, p.get('cwd') or cwd
            ts = iso(r.get('timestamp'))
            if ts is not None and ts < T0 and p.get('type') == 'token_count' and p.get('info'):
                before = p['info'].get('total_token_usage') or {}  # a rollout open over New Year's Day
            if not in_year(ts):
                continue
            stamps.append(ts)
            t.event(sid, ts)
            if typ == 'event_msg' and p.get('type') == 'user_message':
                t.prompt(ts, sid, base(cwd), p.get('message'))
            elif typ == 'event_msg' and p.get('type') == 'token_count' and p.get('info'):
                total = p['info'].get('total_token_usage') or {}
                if total.get('total_tokens') not in seen:  # each event is logged twice; a new total = a new response
                    seen.add(total.get('total_tokens'))
                    t.response(model, False)
                last = total
            elif typ == 'response_item' and p.get('type') in ('function_call', 'custom_tool_call'):
                t.tool_call(p.get('name'))
                t.tc_num += 1
                if p.get('name') == 'apply_patch':
                    for path in re.findall(r'^\*\*\* (?:Add|Update) File: (.+)$', patch_text(p), re.M):
                        t.langs[ext(path)] += bool(ext(path))
        if last:  # cumulative; OpenAI's input_tokens already includes the cached part
            d = {k: (last.get(k) or 0) - (before.get(k) or 0)
                 for k in ('input_tokens', 'cached_input_tokens', 'output_tokens')}
            t.tokens.update(input=d['input_tokens'] - d['cached_input_tokens'], output=d['output_tokens'],
                            cache_read=d['cached_input_tokens'])
    t.tc_den = len(t.prompts)
    if files or zst:
        t.cov.append(dict(source='~/.codex/sessions', first=span(stamps)[0], last=span(stamps)[1], records=len(files),
                          supplies=['prompts', 'sessions', 'models', 'tokens', 'agent tools', 'hours'],
                          note=f'{len(zst)} compressed .zst rollouts skipped (need Python 3.14+)' if zst else None))


def copilot(t):
    root = HOME / '.copilot/session-state'
    files = glob.glob(str(root / '*/events.jsonl')) + glob.glob(str(root / '*.jsonl'))
    # shortcut: no Copilot CLI data on the machine this was written on, so only `user.message`
    # events are read; sample a real events.jsonl before adding models/tools.
    for f in files:
        sid = Path(f).parent.name if f.endswith('events.jsonl') else Path(f).stem
        for r in jsonl(f):
            if r.get('type') == 'user.message' and r.get('timestamp'):
                content = (r.get('data') or {}).get('content')
                if content:
                    t.prompt(iso(r['timestamp']), sid, None, content)
    if files:
        p = [x[0] for x in t.prompts]
        t.cov.append(dict(source='~/.copilot/session-state', first=span(p)[0], last=span(p)[1], records=len(files),
                          supplies=['prompts', 'sessions', 'hours']))


STOP = set("""
a about above after again against all also am an and any are as at be because been before being below between both
but by can could did do does doing done down during each else even ever every few for from further get gets got had
has have having he her here hers him his how i if in into is it its itself just let like make me more most my myself
need needs no nor not now of off on once one only or other our ours out over own please same she should so some such
than that the their theirs them then there these they this those through to too under until up us use used using very
want was we were what when where which while who whom why will with would yes yeah you your yours yourself ok okay
sure thanks thank also still really well way thing things something anything everything there's it's i'm don't can't
doesn't isn't won't let's that's what's you're we're they're i've i'll i'd you'll didn't wasn't aren't shouldn't
au aux avec ce ces cet cette dans de des du elle elles en est et eux il ils je la le les leur leurs lui ma mais me
même mes moi mon ne nos notre nous on ou où par pas pour qu que qui sa se ses son sur ta te tes toi ton tu un une vos
votre vous c d j l m n s t y été être avoir ai as avons avez ont suis es sommes êtes sont était fait faire fais peux
peut veux veut faut tout tous toute toutes plus moins bien aussi alors donc car si comme quand comment quoi ça cela ceci
celui celle ceux là ici oui non très trop encore déjà juste après avant sans sous chez entre vers voici voilà ya
est-ce qu'il qu'on qu'est-ce merci stp svp
""".split())
CODE = set("""
const let var function return true false null none undefined import export from class def self this async await new
http https www com org json yaml yml html css js ts tsx jsx py src lib dist npm pnpm yarn npx git main master
string int bool void public private static err error println printf console log todo fixme env dev prod md txt
""".split())
ELISION = re.compile(r"^(?:l|d|j|m|n|s|t|c|qu|jusqu|lorsqu|puisqu)['’]")
LETTERS = re.compile(r"^[a-zà-öø-ÿœæ]+(?:['’-][a-zà-öø-ÿœæ]+)*$")
NOISE = re.compile(r"```.*?```|`[^`]*`|https?://\S+|\[(?:Pasted text|Image)[^\]]*\]", re.S)


def words(text):
    out = []
    for raw in NOISE.sub(' ', text).split():
        w = raw.strip('.,;:!?()[]{}"«»“”…*_<>')
        if re.search(r'[a-z][A-Z]', w):  # camelCase identifier
            continue
        w = ELISION.sub('', w.lower())
        if 3 <= len(w) <= 20 and LETTERS.match(w) and w not in STOP and w not in CODE:
            out.append(w)
    return out


FR = set('le la les des est une pour pas que qui dans avec sur je tu nous vous ce cette mais ou fait faire peux ça'.split())
EN = set('the is are for not that which in with on i you we this but or do does make can it what'.split())
COUNTERS = {
    'please': r"\b(?:please|pls|plz|merci|thanks|thank you|thx|svp|stp|s'il (?:te|vous) pla[iî]t)\b",
    'wtf': r"\b(?:wtf|wth|fuck\w*|shit\w*|damn|crap|ffs|merde|putain|bordel)\b",
    'why': r"\b(?:why|pourquoi)\b",
    'fix': r"\bfix(?:es|ed|ing)?\b",
}


def merged_counter(items):
    """Case-insensitive merge (Bash/bash), labelled with the most used spelling."""
    total, spell = Counter(), collections.defaultdict(Counter)
    for name, n in items:
        if name:
            total[name.lower()] += n
            spell[name.lower()][name] += n
    return [(spell[k].most_common(1)[0][0], n) for k, n in total.most_common()]


def top(counter_items, n, total=None):
    total = total or sum(c for _, c in counter_items) or 1
    return [dict(name=k, count=c, share=round(100 * c / total, 1)) for k, c in counter_items[:n]]


def stats(tools):
    P = sorted((p for t in tools for p in t.prompts), key=lambda p: p[0])
    if not P:
        return None
    days = Counter(day(p[0]) for p in P)
    events = sorted(e for t in tools for v in t.events.values() for e in v)
    prompted = {(t.name, p[1]) for t in tools for p in t.prompts}
    sess_len, sess_meta = {}, {}
    for t in tools:
        for s, v in t.events.items():
            if (t.name, s) in prompted and len(v) > 1:  # one timestamp = length unknown, not zero
                v.sort()
                sess_len[(t.name, s)] = active_seconds(v) / 60
                sess_meta[(t.name, s)] = (t.name, day(v[0]))
    longest = max(sess_len, key=sess_len.get, default=None)
    proj_of = {(t.name, p[1]): p[2] for t in tools for p in t.prompts}

    dates = sorted(dt.date.fromisoformat(d) for d in days)
    streak = best = 1
    best_end = dates[0]
    for a, b in zip(dates, dates[1:]):
        streak = streak + 1 if (b - a).days == 1 else 1
        if streak > best:
            best, best_end = streak, b

    texts = [p[3] for p in P]
    wc = Counter()
    for tx in texts:
        if len(tx) <= 1000:  # longer prompts are mostly pasted logs or command templates
            wc.update(set(words(tx)))
    hours_of = [dt.datetime.fromtimestamp(p[0]) for p in P]
    hour_hist = [0] * 24
    for h in hours_of:
        hour_hist[h.hour] += 1
    late_hours = sorted((h.hour - DAY_START) % 24 + h.minute / 60 for h in hours_of)
    tok = sum((t.tokens for t in tools), Counter())
    split = tok['input'] + tok['output'] + tok['cache_read'] + tok['cache_write']
    tok_in = tok['input'] + tok['cache_read'] + tok['cache_write']
    with_lines = [t for t in tools if t.lines]
    resp = sum(t.responses for t in tools)
    tc_den = sum(t.tc_den for t in tools)
    costs = [t.cost for t in tools if t.cost is not None]
    models = merged_counter(sum((t.models for t in tools), Counter()).items())
    per_session = Counter((t.name, p[1]) for t in tools for p in t.prompts).values()
    buckets = {k: sum(1 for n in per_session if lo <= n <= hi)
               for k, lo, hi in (('1', 1, 1), ('2-3', 2, 3), ('4-8', 4, 8), ('9+', 9, 10 ** 9))}
    return dict(
        prompts=len(P),
        sessions=len(prompted),
        active_days=len(days),
        hours_with_ai=round(active_seconds(events) / 3600, 1),
        tokens=dict(input=tok['input'], output=tok['output'], cache_read=tok['cache_read'],
                    cache_write=tok['cache_write'], input_output_unsplit=tok['unsplit'], total=split + tok['unsplit']),
        cache_hit_ratio=round(tok['cache_read'] / tok_in, 3) if tok_in else None,
        api_value_usd=round(sum(costs), 2) if costs else None,
        api_value_tools=[NAMES[t.name] for t in tools if t.cost is not None],
        responses=resp,
        top_models=top(models, 5),
        top_projects=top(Counter(p[2] for p in P if p[2]).most_common(), 5, len(P)),
        top_agent_tools=top(merged_counter(sum((t.tools for t in tools), Counter()).items()), 10),
        agent_tool_calls=sum(sum(t.tools.values()) for t in tools),
        top_skills=top(merged_counter(sum((t.skills for t in tools), Counter()).items()), 5),
        top_languages=top(sum((t.langs for t in tools), Counter()).most_common(), 5),
        prompts_per_session=buckets,
        top_slash_commands=top(Counter(p[4] for p in P if p[4]).most_common(), 5, len(P)),
        # A word must recur across 3+ prompts, or a tool with few prompts would spell one out.
        top_words=top([(w, n) for w, n in wc.most_common() if n >= 3], 10, len(P)),
        counters={k: sum(1 for tx in texts if re.search(rx, tx, re.I)) for k, rx in COUNTERS.items()},
        prompts_per_month=[sum(1 for h in hours_of if h.month == m) for m in range(1, 13)],
        prompts_per_weekday=[sum(1 for h in hours_of if h.weekday() == w) for w in range(7)],
        prompts_per_hour=hour_hist,
        peak_hour=hour_hist.index(max(hour_hist)),
        median_prompt_hour=round((statistics.median(late_hours) + DAY_START) % 24, 2),
        night_share=round(sum(1 for h in hours_of if h.hour >= 18 or h.hour < DAY_START) / len(P), 3),
        morning_share=round(sum(1 for h in hours_of if DAY_START <= h.hour < 12) / len(P), 3),
        biggest_day=dict(date=days.most_common(1)[0][0], prompts=days.most_common(1)[0][1]),
        longest_streak=dict(days=best, start=(best_end - dt.timedelta(days=best - 1)).isoformat(),
                            end=best_end.isoformat()),
        median_session_minutes=round(statistics.median(sess_len.values()), 1) if sess_len else 0,
        longest_session=dict(minutes=round(sess_len[longest]), date=sess_meta[longest][1],
                             tool=NAMES[sess_meta[longest][0]], project=proj_of.get(longest)) if longest else None,
        first_prompt=dict(date=day(P[0][0]), project=P[0][2]),
        tool_calls_per_prompt=round(sum(t.tc_num for t in tools) / tc_den, 2) if tc_den else None,
        subagent_share=round(sum(t.sub_responses for t in tools) / resp, 3) if resp else None,
        lines_added=sum(t.lines[0] for t in with_lines) if with_lines else None,
        lines_removed=sum(t.lines[1] for t in with_lines) if with_lines else None,
        lines_tools=[NAMES[t.name] for t in with_lines],
    )


def personality(c, n_tools):
    """Fixed thresholds, so two teammates with the same code have the same habits."""
    tc, sub = c['tool_calls_per_prompt'] or 0, c['subagent_share'] or 0
    top_share = c['top_models'][0]['share'] if c['top_models'] else 100
    night, morning = c['night_share'], c['morning_share']
    d = tc >= 8 or sub >= 0.10
    n = night > morning
    m = c['median_session_minutes'] >= 45
    x = top_share < 60 or n_tools >= 3
    code = ('D' if d else 'P') + ('N' if n else 'E') + ('M' if m else 'S') + ('X' if x else 'L')
    sess = round(c['median_session_minutes'])
    role_en = {(1, 1): 'Orchestrator', (1, 0): 'Conductor', (0, 1): 'Test Pilot', (0, 0): 'Captain'}[(d, x)]
    role_fr = {(1, 1): "L'Orchestrateur", (1, 0): "Le Chef d'orchestre", (0, 1): "Le Pilote d'essai",
               (0, 0): 'Le Capitaine'}[(d, x)]
    return dict(
        code=code,
        name=dict(en=f"The {'Midnight' if n else 'Daylight'} {role_en}",
                  fr=f"{role_fr} {'de minuit' if n else 'du grand jour'}"),
        why=dict(en=[f"{tc:.1f} tool calls per prompt and {sub:.0%} of responses from subagents: "
                     f"{'you delegate' if d else 'you keep your hands on the wheel'}.",
                     f"{night:.0%} of prompts between 18:00 and 05:00, {morning:.0%} before noon. "
                     f"Median session {sess} min, top model at {top_share:.0f}% of responses, "
                     f"{n_tools} AI tools in regular use."],
                 fr=[f"{tc:.1f} appels d'outils par prompt et {sub:.0%} des réponses venues de sous-agents : "
                     f"{'tu délègues' if d else 'tu gardes la main'}.",
                     f"{night:.0%} des prompts entre 18 h et 5 h, {morning:.0%} avant midi. "
                     f"Session médiane de {sess} min, modèle n°1 à {top_share:.0f} % des réponses, "
                     f"{n_tools} outils IA utilisés régulièrement."]),
        axes=dict(delegator=d, night_owl=n, marathoner=m, explorer=x),
        inputs=dict(tool_calls_per_prompt=tc, subagent_share=sub, night_share=night, morning_share=morning,
                    median_session_minutes=c['median_session_minutes'], top_model_share=top_share,
                    ai_tools_in_regular_use=n_tools))


def collect():
    tools = {k: Tool(k) for k in NAMES}
    claude(tools['claude'])
    opencode(tools['opencode'])
    codex(tools['codex'])
    copilot(tools['copilot'])
    return tools


def prompt_texts():
    """Every prompt typed this year, for render.py's leak check. Never written anywhere."""
    return [p[3] for t in collect().values() for p in t.prompts]


DEFINITIONS = {
    'prompts': 'messages the user typed (slash commands included); subagent and injected messages, and Claude Code '
               '! shell commands, excluded',
    'sessions': 'distinct conversations that got at least one prompt',
    'hours_with_ai': 'time between consecutive events of all tools merged, counting only gaps of 30 min or less',
    'top_models.share': '% of AI responses, not of tokens',
    'top_languages': 'edit-tool calls by file extension',
    'counters': 'number of prompts containing the word (please also counts thanks/merci), not occurrences',
    'prompts_per_weekday': 'index 0 is Monday',
    'cache_hit_ratio': 'cache_read / (input + cache_read + cache_write)',
    'api_value_usd': 'cost recorded by the tools listed in api_value_tools only; other tools record none',
    'median_session_minutes': 'active time per session, sessions with a single timestamp left out',
    'lines_added/removed': 'lines the agent wrote, from the tools in lines_tools only (Claude Code records them; '
                           "OpenCode's session diff also counts pulls and branch switches, so it is left out)",
    'median_prompt_hour': 'median time of day of prompts, on a day running from 05:00 to 05:00 (0.5 = 00:30)',
    'night_share/morning_share': 'share of prompts sent 18:00-05:00 / 05:00-12:00',
    'personality': 'D if tool_calls_per_prompt >= 8 or subagent_share >= 10%; N if night_share > morning_share; '
                   'M if median_session_minutes >= 45; X if top model < 60% of responses or 3+ AI tools '
                   'each with 5%+ of prompts',
    'coverage': 'per source: first and last day with data; gaps mean token/model stats miss those days',
}


def build(tools):
    used = [t for t in tools.values() if t.prompts]
    combined = stats(used)
    fr = en = 0
    for t in used:
        for p in t.prompts:
            ws = p[3].lower().split()
            fr += sum(w in FR for w in ws)
            en += sum(w in EN for w in ws)
    lang = 'fr' if fr > en else 'en'
    return dict(
        year=YEAR,
        generated_at=dt.datetime.now().isoformat(timespec='seconds'),
        language=lang,
        combined=combined,
        per_tool={NAMES[k]: stats([t]) for k, t in tools.items() if t.prompts},
        tool_split=[dict(tool=NAMES[t.name], prompts=len(t.prompts),
                         share=round(100 * len(t.prompts) / combined['prompts'], 1))
                    for t in sorted(used, key=lambda t: -len(t.prompts))],
        # A tool needs 5% of prompts to count, so trying one twice doesn't make you an explorer.
        personality=personality(combined, sum(len(t.prompts) >= 0.05 * combined['prompts'] for t in used))
        if combined else None,
        coverage={NAMES[k]: t.cov for k, t in tools.items()},
        definitions=DEFINITIONS,
    )


def self_test():
    set_year(2026)
    assert words("Fix the `npm run` bug in l'API please https://x.io [Pasted text #1 +3 lines]") == ['fix', 'bug', 'api']
    assert pretty_model('claude-sonnet-4-5-20250929') == 'claude-sonnet-4.5'
    assert pretty_model('claude-opus-5-5') == 'claude-opus-5.5'
    assert active_seconds([0, 60, 60 + GAP + 1, 60 + GAP + 61]) == 120  # the 30-min+ gap is not counted
    assert ext('/a/b/Main.TS') == 'ts' and ext('/a/Makefile') is None
    t = Tool('claude')
    day0 = dt.datetime(2026, 3, 1, 10).timestamp()
    for d, n in ((0, 1), (1, 3), (2, 2), (5, 9)):  # 3-day streak, then a gap, then a 9-prompt day
        for i in range(n):
            t.prompt(day0 + d * 86400 + i * 60, f's{d}', 'repo', 'ship it')
    s = stats([t])
    assert s['prompts'] == 15 and s['active_days'] == 4
    assert s['longest_streak'] == dict(days=3, start='2026-03-01', end='2026-03-03')
    assert s['biggest_day'] == dict(date='2026-03-06', prompts=9)
    assert s['prompts_per_session'] == {'1': 1, '2-3': 2, '4-8': 0, '9+': 1}
    assert base(str(HOME)) is None and base(str(HOME / 'shop' / 'api')) == 'shop/api'
    assert patch_text(dict(arguments=json.dumps(dict(input='*** Add File: a.py')))) == '*** Add File: a.py'
    night = Tool('codex')
    for i, h in enumerate((22.5, 23, 23.5, 0, 0.5, 1, 2.5)):  # one evening, past midnight
        night.prompt(dt.datetime(2026, 5, 4).timestamp() + h * 3600 + (i > 2) * 86400, 'n', None, 'go')
    night.tokens.update(output=50)
    s = stats([night])
    assert s['median_prompt_hour'] == 0.0 and s['cache_hit_ratio'] is None
    assert personality(s, 1)['code'][1] == 'N'
    print('self-test ok')


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--year', type=int, default=dt.date.today().year)
    ap.add_argument('--out', help='output folder (default ~/ai-wrapped-YEAR)')
    ap.add_argument('--self-test', action='store_true')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    set_year(a.year)
    out = Path(a.out or HOME / f'ai-wrapped-{a.year}').expanduser()
    out.mkdir(parents=True, exist_ok=True)
    (out / 'stats.json').write_text(json.dumps(build(collect()), indent=2, ensure_ascii=False) + '\n',
                                    encoding='utf-8')
    print(out / 'stats.json')


if __name__ == '__main__':
    main()
