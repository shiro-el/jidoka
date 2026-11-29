import json
import os
import re
import sqlite3
from urllib.parse import unquote

from jidoka.telemetry.base import AGY, FileIngest


class AgyIngest(FileIngest):
    source_id = AGY
    USER_REQ_RE = re.compile(r'<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>', re.S)
    T3_USER_REQ_RE = re.compile(r'<user_request>\s*(.*?)\s*</user_request>', re.S)
    EFFORT_RE = re.compile(r'-(low|medium|high|xhigh|max)$')
    EXIT_RE = re.compile(r'Command exited with code (-?\d+)\.')
    TITLE_RE = re.compile(r'^\s*title\s*:\s*"((?:[^"\\]|\\.)*)"', re.M)
    _meta_cache = {}

    @staticmethod
    def app_dir_of(path):
        # .../<app_dir>/brain/<conv_id>/.system_generated/logs/transcript[_full].jsonl
        conv_dir = os.path.dirname(os.path.dirname(os.path.dirname(path)))
        return os.path.dirname(os.path.dirname(conv_dir))

    @staticmethod
    def parse_workspace_uris(raw):
        if not raw:
            return None
        try:
            uris = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(uris, list):
            return None
        paths = [unquote(u[len('file://'):]) for u in uris if isinstance(u, str) and u.startswith('file://')]
        for p in paths:
            if '/.t3/userdata/attachments' not in p:
                return p
        return paths[0] if paths else None

    @classmethod
    def load_meta(cls, app_dir):
        meta = cls._meta_cache.get(app_dir)
        if meta is not None:
            return meta
        meta = {}
        hpath = os.path.join(app_dir, 'history.jsonl')
        if os.path.exists(hpath):
            try:
                with open(hpath, encoding='utf-8', errors='replace') as f:
                    for ln in f:
                        if 'conversationId' not in ln:
                            continue
                        try:
                            row = json.loads(ln)
                        except ValueError:
                            continue
                        cid, ws = row.get('conversationId'), row.get('workspace')
                        if cid and ws:
                            meta.setdefault(cid, {})['workspace'] = ws
            except OSError:
                pass
        dbp = os.path.join(app_dir, 'conversation_summaries.db')
        if os.path.exists(dbp):
            try:
                c = sqlite3.connect(f'file:{dbp}?mode=ro', uri=True, timeout=2.0)
                try:
                    q = ('SELECT conversation_id, title, workspace_uris, parent_conversation_id, agent_name '
                         'FROM conversation_summaries')
                    for cid, title, ws_uris, parent_id, agent_name in c.execute(q):
                        if not cid:
                            continue
                        entry = meta.setdefault(cid, {})
                        ws = cls.parse_workspace_uris(ws_uris)
                        if ws:
                            entry['workspace'] = ws
                        if title:
                            entry['title'] = title
                        if parent_id:
                            entry['parent'] = parent_id
                        if agent_name:
                            entry['agent_name'] = agent_name
                finally:
                    c.close()
            except sqlite3.Error:
                pass
        cls._meta_cache[app_dir] = meta
        return meta

    @classmethod
    def title_from_annotation(cls, app_dir, conv_id):
        apath = os.path.join(app_dir, 'annotations', f'{conv_id}.pbtxt')
        if not os.path.exists(apath):
            return None
        try:
            with open(apath, encoding='utf-8', errors='replace') as f:
                m = cls.TITLE_RE.search(f.read())
            if m:
                return json.loads('"' + m.group(1) + '"')
        except (OSError, ValueError):
            pass
        return None

    @classmethod
    def meta_for(cls, app_dir, conv_id):
        entry = dict(cls.load_meta(app_dir).get(conv_id) or {})
        if not entry.get('title'):
            title = cls.title_from_annotation(app_dir, conv_id)
            if title:
                entry['title'] = title
        return entry

    @staticmethod
    def provider_of(model_name):
        if not model_name:
            return 'google'
        low = model_name.lower()
        if low.startswith('claude'):
            return 'anthropic'
        if low.startswith(('gpt', 'o1', 'o3', 'o4')):
            return 'openai'
        return 'google'

    @classmethod
    def effort_of(cls, model_name):
        if not model_name:
            return None
        m = cls.EFFORT_RE.search(model_name)
        return m.group(1) if m else None

    @staticmethod
    def unwrap_arg(val):
        if isinstance(val, str) and len(val) >= 2 and val[0] == '"' and val[-1] == '"':
            try:
                decoded = json.loads(val)
                if isinstance(decoded, str):
                    return decoded
            except ValueError:
                pass
        return val

    def __init__(self, db, file_id, path):
        super().__init__(db, file_id, path)
        self.own_id = os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(path))))
        self.app_dir = self.app_dir_of(path)
        self.cur_turn = None
        self.cur_turn_start = None
        self.pending_calls = []  # FIFO of (call_id, tool_name, ns, is_mcp, clean_args, started_at, turn_id)
        if self.session_id:
            r = db.x('SELECT id, started_at FROM turn WHERE session_id = ? ORDER BY id DESC LIMIT 1',
                     (self.session_id,)).fetchone()
            if r:
                self.cur_turn, self.cur_turn_start = r[0], r[1]
            for cid, tname, ns, is_mcp, inp_txt, st, tid in db.x('''
                SELECT tc.id, t.name, t.namespace, t.is_mcp, b.text, tc.started_at, tc.turn_id
                  FROM tool_call tc
                  JOIN tool t ON t.id = tc.tool_id
                  LEFT JOIN blob b ON b.id = tc.input_blob_id
                 WHERE tc.session_id = ? AND tc.result_event_id IS NULL
                 ORDER BY tc.id ASC''', (self.session_id,)).fetchall():
                try:
                    inp = json.loads(inp_txt) if inp_txt else {}
                except ValueError:
                    inp = {}
                self.pending_calls.append((cid, tname, ns or '', int(is_mcp or 0), inp, st, tid))

    def start(self, data=b''):
        meta = self.meta_for(self.app_dir, self.own_id)
        ws = meta.get('workspace')
        title = meta.get('title')
        parent = meta.get('parent')
        agent_name = meta.get('agent_name')
        entrypoint = 't3-acp' if os.path.basename(self.app_dir) == 'antigravity-acp' else 'cli'
        self.ensure_session(
            self.own_id,
            entrypoint=entrypoint,
            workdir_id=self.db.workdir(ws),
            ai_title=title,
            relation='subagent' if parent else None,
            parent_external_id=parent,
            agent_name=agent_name,
        )
        if title:
            self.db.x('UPDATE session SET ai_title = coalesce(ai_title, ?) WHERE id = ?',
                      (title, self.session_id))
        self.fill(
            workdir_id=self.db.workdir(ws),
            relation='subagent' if parent else None,
            parent_external_id=parent,
            agent_name=agent_name,
        )

    @staticmethod
    def classify(o):
        return o.get('type'), o.get('source') or o.get('status')

    def line(self, o, ev_id, ts):
        t = o.get('type')
        step = o.get('step_index')
        step_tag = str(step) if step is not None else f'L{self.line_no}'

        if t == 'USER_INPUT':
            raw_content = o.get('content') or ''
            m = self.USER_REQ_RE.search(raw_content)
            text = m.group(1) if m else raw_content
            m_inner = self.T3_USER_REQ_RE.search(text)
            if m_inner:
                text = m_inner.group(1)
            src = (o.get('source') or '').upper()
            trigger = 'human' if src == 'USER_EXPLICIT' else (src.lower() or 'user')
            tid = self.turn(f'{self.own_id}:t{step_tag}', trigger=trigger, started_at=ts)
            self.cur_turn, self.cur_turn_start = tid, ts
            self.pending_calls = []
            mid = self.add_message(ev_id, f'{self.own_id}:m{step_tag}', role='user', kind='prompt',
                                   origin=trigger, turn_id=tid, created_at=ts)
            if mid:
                self.add_block(mid, 0, 'text', text)
            return

        if t == 'PLANNER_RESPONSE':
            tid = self.cur_turn
            model_name = o.get('model')
            model_id = self.db.model(self.provider_of(model_name), model_name) if model_name else None
            effort = self.effort_of(model_name)
            tcs = o.get('tool_calls') or []
            if tid:
                self.update_turn(
                    tid,
                    model_id=model_id,
                    effort=effort,
                    ended_at=ts if not tcs else None,
                    duration_ms=(ts - self.cur_turn_start) if (not tcs and ts and self.cur_turn_start) else None,
                    status='error' if o.get('status') == 'ERROR' else ('completed' if not tcs else None),
                )
            resp_id = self.db.ins('model_response', {
                'session_id': self.session_id,
                'turn_id': tid,
                'event_id': ev_id,
                'external_id': f'{self.own_id}:r{step_tag}',
                'model_id': model_id,
                'created_at': ts,
                'effort': effort,
                'input_tokens': o.get('input_tokens'),
                'cache_read_tokens': o.get('cache_read_tokens'),
                'output_tokens': o.get('output_tokens'),
                'is_api_error': 1 if o.get('status') == 'ERROR' else 0,
            })
            mid = self.add_message(ev_id, f'{self.own_id}:m{step_tag}', role='assistant', kind='response',
                                   turn_id=tid, response_id=resp_id, created_at=ts)
            idx = 0
            if mid and o.get('thinking'):
                self.add_block(mid, idx, 'thinking', o['thinking'])
                idx += 1
            if mid and o.get('content'):
                self.add_block(mid, idx, 'text', o['content'])
                idx += 1
            for tc_i, tc in enumerate(tcs):
                if not isinstance(tc, dict):
                    continue
                raw_name = tc.get('name') or '?'
                ns, name, is_mcp = '', raw_name, 0
                if raw_name.startswith('mcp_'):
                    parts = raw_name.split('_', 2)
                    if len(parts) == 3:
                        ns, name, is_mcp = parts[1], parts[2], 1
                raw_args = tc.get('args') or {}
                clean_args = {k: self.unwrap_arg(v) for k, v in raw_args.items()} if isinstance(raw_args, dict) else {}
                cid = self.db.ins('tool_call', {
                    'session_id': self.session_id,
                    'turn_id': tid,
                    'response_id': resp_id,
                    'message_id': mid,
                    'event_id': ev_id,
                    'external_id': f'{self.own_id}:c{step_tag}:{tc_i}',
                    'tool_id': self.db.tool(AGY, name, ns, is_mcp),
                    'input_blob_id': self.db.blob(clean_args),
                    'started_at': ts,
                })
                if mid and cid:
                    self.add_block(mid, idx, 'tool_use', None, cid)
                    idx += 1
                if cid:
                    self.pending_calls.append((cid, name, ns, is_mcp, clean_args, ts, tid))
            return

        if t == 'GENERIC':
            if not self.pending_calls:
                return
            cid, name, ns, is_mcp, args, started, tid = self.pending_calls.pop(0)
            content = o.get('content') or ''
            exit_code = None
            m_ex = self.EXIT_RE.search(content) if name == 'run_command' else None
            if m_ex:
                exit_code = int(m_ex.group(1))
            failed = o.get('status') == 'ERROR' or o.get('error') or (exit_code is not None and exit_code != 0)
            is_err = 1 if failed else 0
            dur = (ts - started) if (ts and started) else None
            self.db.x('''UPDATE tool_call SET ended_at = ?, duration_ms = ?, result_event_id = ?,
                         output_blob_id = ?, is_error = ? WHERE id = ?''',
                      (ts, dur, ev_id, self.db.blob(content), is_err, cid))
            common = dict(turn_id=tid, tool_call_id=cid, started_at=started, ended_at=ts,
                          duration_ms=dur, status=(o.get('status') or '').lower() or None, is_error=is_err)
            ext = f'agy:{self.own_id}:a{step_tag}'
            if name == 'run_command':
                aid = self.add_action(ev_id, ext, 'command', name='run_command', **common)
                if aid:
                    self.db.ins('command_exec', {
                        'action_id': aid,
                        'command': args.get('CommandLine'),
                        'cwd': self.meta_for(self.app_dir, self.own_id).get('workspace'),
                        'exit_code': exit_code,
                        'stdout_blob_id': self.db.blob(content),
                    })
            elif name in ('write_file', 'edit_file'):
                path = args.get('Path')
                aid = self.add_action(ev_id, ext, 'file_change', name=name, **common)
                if aid and path:
                    self.db.ins('file_edit', {
                        'action_id': aid,
                        'path': path,
                        'change_type': 'create' if name == 'write_file' else 'update',
                    })
            elif name == 'search_web':
                self.add_action(ev_id, ext, 'web', name='search_web', **common)
            elif is_mcp:
                self.add_action(ev_id, ext, 'mcp', name=f'{ns}.{name}', **common)
            return

        if t == 'SYSTEM_MESSAGE':
            mid = self.add_message(ev_id, f'{self.own_id}:m{step_tag}', role='system', kind='system',
                                   turn_id=self.cur_turn, created_at=ts)
            if mid and o.get('content'):
                self.add_block(mid, 0, 'text', o['content'])


def refresh_meta(db):
    """Backfill workspace, title, and subagent parent for agy sessions from conversation_summaries.db."""
    db.x('BEGIN')
    rows = db.x('''SELECT s.id, s.external_id, f.path, s.workdir_id, s.ai_title, s.parent_external_id, s.agent_name
                     FROM session s JOIN ingest_file f ON f.id = s.file_id
                    WHERE s.source_id = ?
                      AND (s.workdir_id IS NULL OR s.ai_title IS NULL OR s.parent_external_id IS NULL)''',
                (AGY,)).fetchall()
    for sid, ext_id, path, wd_id, title, parent_ext, agent_name in rows:
        meta = AgyIngest.meta_for(AgyIngest.app_dir_of(path), ext_id)
        new_wd = db.workdir(meta.get('workspace')) if wd_id is None and meta.get('workspace') else wd_id
        new_title = title or meta.get('title')
        new_parent = parent_ext or meta.get('parent')
        new_agent = agent_name or meta.get('agent_name')
        if (new_wd, new_title, new_parent, new_agent) != (wd_id, title, parent_ext, agent_name):
            db.x('''UPDATE session
                       SET workdir_id = coalesce(workdir_id, ?),
                           ai_title = coalesce(ai_title, ?),
                           relation = coalesce(relation, ?),
                           parent_external_id = coalesce(parent_external_id, ?),
                           agent_name = coalesce(agent_name, ?)
                     WHERE id = ?''',
                 (new_wd, new_title, 'subagent' if new_parent else None, new_parent, new_agent, sid))
    db.x('COMMIT')

