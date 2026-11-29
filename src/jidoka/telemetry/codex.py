import json
import os
import re

from jidoka.telemetry.base import CODEX, FileIngest, as_text, diff_counts, ms


class CodexIngest(FileIngest):
    source_id = CODEX
    INSTR_RE = re.compile(r'\s*(<[a-z_]+>|# AGENTS\.md instructions)')
    ID_RE = re.compile(r'([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$')

    def __init__(self, db, file_id, path):
        super().__init__(db, file_id, path)
        m = self.ID_RE.search(path)
        self.own_id = m.group(1) if m else os.path.basename(path)
        self.history_start = None
        self.cur_turn = None   # (external id, row id, model id)
        self.is_child = False
        self.line_no = 0
        self.record_turns: set[str | None] = set()
        self.item_turns: set[str | None] = set()
        self.tc_total = None   # last cumulative token total seen in token_count (legacy usage)
        if self.session_id:
            self.tc_total = db.one('SELECT value FROM meta WHERE key = ?', (f'tc_total:{self.session_id}',))
            self.is_child = bool(db.one("SELECT relation = 'subagent' FROM session WHERE id = ?",
                                        (self.session_id,)))
            self.history_start = db.one('SELECT history_start_ordinal FROM session WHERE id = ?',
                                        (self.session_id,))
            r = db.x('SELECT external_id, id, model_id FROM turn WHERE session_id = ? ORDER BY id DESC LIMIT 1',
                     (self.session_id,)).fetchone()
            if r:
                self.cur_turn = tuple(r)

    def start(self, data=b''):
        self.ensure_session(self.own_id)
        cur_ext = self.cur_turn[0] if self.cur_turn else None
        for raw in data.splitlines():
            if not raw.strip():
                continue
            try:
                o = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(o, dict):
                continue
            t = o.get('type')
            p = o.get('payload') or {}
            if not isinstance(p, dict):
                continue
            if t == 'turn_context' and p.get('turn_id'):
                cur_ext = p['turn_id']
            elif t == 'token_usage_record':
                self.record_turns.add(p.get('turn_id') or cur_ext)
            elif t == 'event_msg' and p.get('type') == 'item_completed':
                self.item_turns.add(p.get('turn_id') or cur_ext)

    def _turn_has_records(self, turn_ext, tid):
        if turn_ext in self.record_turns:
            return True
        prefix = f'{self.own_id}:tc'
        return bool(self.db.one(
            'SELECT 1 FROM model_response WHERE session_id = ? AND turn_id IS ? '
            'AND substr(external_id, 1, ?) != ? LIMIT 1',
            (self.session_id, tid, len(prefix), prefix)))

    def _turn_has_items(self, turn_ext, tid):
        if turn_ext in self.item_turns:
            return True
        return bool(self.db.one(
            "SELECT 1 FROM action WHERE session_id = ? AND turn_id IS ? "
            "AND kind IN ('command', 'file_change') "
            "AND external_id NOT LIKE 'exec:%' AND external_id NOT LIKE 'patch:%' LIMIT 1",
            (self.session_id, tid)))

    def _drop_turn_fallback_usage(self, tid):
        prefix = f'{self.own_id}:tc'
        gone = ('SELECT id FROM model_response WHERE session_id = ? AND turn_id IS ? '
                'AND substr(external_id, 1, ?) = ?')
        args = (self.session_id, tid, len(prefix), prefix)
        for table in ('tool_call', 'message'):
            self.db.x(f'UPDATE {table} SET response_id = NULL WHERE response_id IN ({gone})', args)
        self.db.x(f'DELETE FROM model_response WHERE id IN ({gone})', args)

    def _drop_turn_fallback_items(self, tid):
        gone = ("SELECT id FROM action WHERE session_id = ? AND turn_id IS ? "
                "AND kind IN ('command', 'file_change') "
                "AND (external_id LIKE 'exec:%' OR external_id LIKE 'patch:%')")
        args = (self.session_id, tid)
        self.db.x(f'DELETE FROM command_exec WHERE action_id IN ({gone})', args)
        self.db.x(f'DELETE FROM file_edit WHERE action_id IN ({gone})', args)
        self.db.x(f'DELETE FROM action WHERE id IN ({gone})', args)

    def finish(self):
        if self.tc_total is not None:
            self.db.x('INSERT OR REPLACE INTO meta VALUES(?, ?)', (f'tc_total:{self.session_id}', str(self.tc_total)))

    def fallback_id(self, o, tag=''):
        return f'{self.own_id}:{tag}{o.get("ordinal") if o.get("ordinal") is not None else "L" + str(self.line_no)}'

    @staticmethod
    def classify(o):
        p = o.get('payload') or {}
        sub = p.get('type')
        if sub == 'item_completed':
            sub = 'item_completed:' + str((p.get('item') or {}).get('type'))
        return o.get('type'), sub

    def inherited(self, o):
        ordn = o.get('ordinal')
        return (self.history_start is not None and isinstance(ordn, int)
                and 0 < ordn < self.history_start)

    def turn_for(self, turn_ext):
        if not turn_ext:
            return self.cur_turn[1] if self.cur_turn else None
        if self.cur_turn and self.cur_turn[0] == turn_ext:
            return self.cur_turn[1]
        return self.turn(turn_ext)

    def turn_model(self, turn_id):
        if self.cur_turn and self.cur_turn[1] == turn_id:
            return self.cur_turn[2]
        return self.db.one('SELECT model_id FROM turn WHERE id = ?', (turn_id,)) if turn_id else None

    def line(self, o, ev_id, ts):
        t = o.get('type')
        p = o.get('payload') or {}
        pt = p.get('type')
        md = p.get('internal_chat_message_metadata_passthrough') or {}
        if t == 'session_meta':
            if p.get('id') == self.own_id:
                git = p.get('git') or {}
                src = p.get('source')
                spawn = ((src or {}).get('subagent') or {}).get('thread_spawn') if isinstance(src, dict) else None
                if isinstance(spawn, dict):   # legacy layout nests the parent link here
                    p = {**spawn, **{k: v for k, v in p.items() if v is not None}}
                rel = 'subagent' if p.get('parent_thread_id') else ('fork' if p.get('forked_from_id') else None)
                self.history_start = p.get('subagent_history_start_ordinal')
                self.is_child = rel == 'subagent'
                self.fill(workdir_id=self.db.workdir(p.get('cwd')), cli_version=p.get('cli_version'),
                          entrypoint=src if isinstance(src, str) else 'subagent',
                          git_branch=git.get('branch'), git_remote=git.get('repository_url'),
                          relation=rel, parent_external_id=p.get('parent_thread_id') or p.get('forked_from_id'),
                          agent_name=p.get('agent_nickname'), agent_type=p.get('agent_path'),
                          history_start_ordinal=self.history_start, started_at=ms(p.get('timestamp')))
            return
        if t == 'turn_context':
            mid = self.db.model('openai', p.get('model'))
            tid = self.turn(p.get('turn_id'))
            sp = (p.get('sandbox_policy') or {}).get('type')
            self.update_turn(tid, model_id=mid, effort=p.get('effort'),
                             permission_mode=f'{p.get("approval_policy")}/{sp}')
            self.cur_turn = (p.get('turn_id'), tid, mid)
            return
        if t == 'event_msg':
            if pt == 'task_started':
                tid = self.turn(p.get('turn_id'))
                self.update_turn(tid, started_at=ms(p.get('started_at')))
            elif pt in ('task_complete', 'turn_aborted'):
                tid = self.turn(p.get('turn_id'))
                status = 'aborted' if pt == 'turn_aborted' else ('error' if p.get('error') else 'completed')
                self.update_turn(tid, ended_at=ms(p.get('completed_at')), duration_ms=p.get('duration_ms'),
                                 ttft_ms=p.get('time_to_first_token_ms'), status=status)
            elif pt == 'user_message':
                tid = self.turn_for(None)
                if tid:
                    self.db.x("UPDATE turn SET trigger = coalesce(trigger, 'human') WHERE id = ?", (tid,))
            elif pt == 'item_completed':
                self.item(p, ev_id, ts)
            elif pt == 'token_count':
                cur_ext = self.cur_turn[0] if self.cur_turn else None
                if not self._turn_has_records(cur_ext, self.turn_for(None)):
                    self.legacy_usage(o, p, ev_id, ts)
            elif pt == 'patch_apply_end':
                turn_ext = p.get('turn_id') or (self.cur_turn[0] if self.cur_turn else None)
                tid = self.turn_for(p.get('turn_id'))
                if not self._turn_has_items(turn_ext, tid):
                    call = self.find_call(p.get('call_id'))
                    status = 'completed' if p.get('success') else 'failed'
                    self.file_change(ev_id, f'patch:{p.get("call_id")}', p.get('changes'),
                                     dict(turn_id=tid, tool_call_id=call[0] if call else None,
                                          started_at=ts, ended_at=ts, status=status,
                                          is_error=0 if p.get('success') else 1))
            return
        if t == 'compacted':
            self.db.ins('compaction', {'session_id': self.session_id, 'event_id': ev_id, 'ts': ts,
                                       'trigger': 'auto'})
            return
        if t == 'token_usage_record':
            u = p.get('usage') or {}
            tid = self.turn_for(p.get('turn_id'))
            self._drop_turn_fallback_usage(tid)
            inp = u.get('input_tokens')
            raw_cached = u.get('cached_input_tokens')
            cached = raw_cached if raw_cached is not None else (0 if inp is not None else None)
            self.db.ins('model_response', {
                'session_id': self.session_id, 'turn_id': tid, 'event_id': ev_id,
                'external_id': p.get('response_id') or self.fallback_id(o, 'u'),
                'model_id': self.turn_model(tid), 'created_at': ts,
                'input_tokens': inp - (cached or 0) if inp is not None else None, 'cache_read_tokens': cached,
                'cache_write_tokens': u.get('cache_write_input_tokens'),
                'output_tokens': u.get('output_tokens'), 'reasoning_tokens': u.get('reasoning_output_tokens')})
            return
        if t != 'response_item':
            return
        tid = self.turn_for(md.get('turn_id'))
        ext = p.get('id') or self.fallback_id(o)
        if pt == 'message':
            role = p.get('role')
            kinds = md.get('content_item_kinds') or []
            if role == 'assistant':
                kind = 'response'
            elif role == 'developer' or any(k != 'user.text' for k in kinds):
                kind = 'instructions'
            elif not md.get('content_item_kinds') and self.INSTR_RE.match(as_text(p.get('content')) or ''):
                kind = 'instructions'   # legacy files carry no content_item_kinds
            else:
                kind = 'prompt'
            origin = None
            if kind == 'prompt':
                origin = 'parent_agent' if self.is_child else 'human'
                if tid:
                    self.db.x('UPDATE turn SET trigger = coalesce(trigger, ?) WHERE id = ?', (origin, tid))
            mid = self.add_message(ev_id, ext, role=role or '?', kind=kind, subtype=p.get('phase'),
                                   origin=origin, turn_id=tid, created_at=ts)
            if mid:
                for i, c in enumerate(p.get('content') or []):
                    if isinstance(c, dict):
                        ct = c.get('type', '?')
                        self.add_block(mid, i, 'image' if 'image' in ct else 'text',
                                       None if 'image' in ct else c.get('text'))
        elif pt == 'reasoning':
            mid = self.add_message(ev_id, ext, role='assistant', kind='reasoning', turn_id=tid, created_at=ts)
            if mid:
                parts = [s.get('text') for s in (p.get('summary') or []) + (p.get('content') or [])
                         if isinstance(s, dict) and s.get('text')]
                self.add_block(mid, 0, 'reasoning', '\n'.join(parts) if parts else None)
        elif pt == 'agent_message':
            mid = self.add_message(ev_id, ext, role='assistant', kind='agent_message', turn_id=tid,
                                   subtype=f'{p.get("author")}->{p.get("recipient")}', created_at=ts)
            if mid:
                self.add_block(mid, 0, 'text', as_text(p.get('content')))
        elif pt in ('function_call', 'custom_tool_call', 'tool_search_call'):
            name = p.get('name') or pt.replace('_call', '')
            inp = p.get('input') if pt == 'custom_tool_call' else p.get('arguments')
            cid = self.db.ins('tool_call', {
                'session_id': self.session_id, 'turn_id': tid, 'event_id': ev_id,
                'external_id': p.get('call_id') or ext,
                'tool_id': self.db.tool(CODEX, name, p.get('namespace') or ''),
                'input_blob_id': self.db.blob(inp), 'started_at': ts})
            if cid:
                self.calls[p.get('call_id')] = (cid, name, inp, ts)
        elif pt in ('function_call_output', 'custom_tool_call_output', 'tool_search_output'):
            call = self.find_call(p.get('call_id'))
            if call:
                text = as_text(p.get('output'))
                err = None
                if call[1] == 'exec' and text:
                    err = 0 if text.startswith('Script completed') else (1 if text.startswith('Script') else None)
                m = re.search(r'Process exited with code (-?\d+)', text or '')
                if call[1] == 'exec_command' and m:
                    err = int(m.group(1) != '0')
                self.db.x('''UPDATE tool_call SET ended_at = ?, duration_ms = ?, result_event_id = ?,
                             output_blob_id = ?, is_error = ? WHERE id = ?''',
                          (ts, ts - call[3] if ts and call[3] else None, ev_id, self.db.blob(text), err, call[0]))
                if call[1] == 'exec_command':
                    cur_ext = self.cur_turn[0] if self.cur_turn else None
                    if not self._turn_has_items(cur_ext, self.turn_for(None)):
                        self.legacy_exec(ev_id, call, ts, text, m)

    def legacy_exec(self, ev_id, call, ts, text, m):
        cid, _, inp, started = call
        try:
            args = json.loads(inp) if isinstance(inp, str) else (inp or {})
        except ValueError:
            args = {}
        code = int(m.group(1)) if m else None
        out = text.split('Output:\n', 1)[1] if text and 'Output:\n' in text else text
        aid = self.add_action(ev_id, f'exec:{self.db.one("SELECT external_id FROM tool_call WHERE id = ?", (cid,))}',
                              'command', name='exec_command', tool_call_id=cid, started_at=started, ended_at=ts,
                              duration_ms=ts - started if ts and started else None,
                              is_error=None if code is None else int(code != 0), turn_id=self.turn_for(None))
        if aid:
            self.db.ins('command_exec', {'action_id': aid, 'command': args.get('cmd'), 'cwd': args.get('workdir'),
                                         'exit_code': code, 'stdout_blob_id': self.db.blob(out)})

    def legacy_usage(self, o, p, ev_id, ts):
        info = p.get('info') or {}
        total = (info.get('total_token_usage') or {}).get('total_tokens')
        u = info.get('last_token_usage')
        if not u or total is None or str(total) == str(self.tc_total):
            return            # token_count is re-emitted with unchanged totals
        self.tc_total = total
        tid = self.turn_for(None)
        inp, cached = u.get('input_tokens'), u.get('cached_input_tokens') or 0
        self.db.ins('model_response', {
            'session_id': self.session_id, 'turn_id': tid, 'event_id': ev_id,
            'external_id': self.fallback_id(o, 'tc'), 'model_id': self.turn_model(tid), 'created_at': ts,
            'input_tokens': inp - cached if inp is not None else None, 'cache_read_tokens': cached,
            'cache_write_tokens': u.get('cache_write_input_tokens'),
            'output_tokens': u.get('output_tokens'), 'reasoning_tokens': u.get('reasoning_output_tokens')})

    def file_change(self, ev_id, ext, changes, common):
        aid = self.add_action(ev_id, ext, 'file_change', name='apply_patch', **common)
        if not aid:
            return
        for path, ch in (changes or {}).items():
            ch = ch or {}
            ct = ch.get('type')
            if ch.get('move_path'):
                ct = 'move'
            if ct == 'add':
                ct = 'create'
            add, rem = diff_counts((ch.get('unified_diff') or '').splitlines())
            if ct == 'create' and not ch.get('unified_diff'):
                add = len((ch.get('content') or '').splitlines())
            self.db.ins('file_edit', {'action_id': aid, 'path': path, 'change_type': ct,
                                      'lines_added': add, 'lines_removed': rem})

    def item(self, p, ev_id, ts):
        it = p.get('item') or {}
        typ = it.get('type')
        tid = self.turn_for(p.get('turn_id'))
        ext = it.get('id')
        if not ext:
            return
        if typ in ('CommandExecution', 'FileChange'):
            self._drop_turn_fallback_items(tid)
        start, end = p.get('started_at_ms'), p.get('completed_at_ms')
        dur = (end - start) if start and end else None
        common = dict(turn_id=tid, started_at=start, ended_at=end, duration_ms=dur, status=it.get('status'))
        if typ == 'CommandExecution':
            cmd = it.get('command')
            if isinstance(cmd, list):
                cmd = cmd[-1] if len(cmd) >= 3 and cmd[-2] in ('-lc', '-c') else ' '.join(cmd)
            ec = it.get('exit_code')
            aid = self.add_action(ev_id, ext, 'command', name='exec_command',
                                  is_error=None if ec is None else int(ec != 0), **common)
            if aid:
                self.db.ins('command_exec', {
                    'action_id': aid, 'command': cmd, 'cwd': (it.get('cwd') or '').removeprefix('file://'),
                    'exit_code': ec, 'stdout_blob_id': self.db.blob(it.get('aggregated_output'))})
        elif typ == 'FileChange':
            self.file_change(ev_id, ext, it.get('changes'),
                             dict(is_error=int(it.get('status') not in (None, 'completed')), **common))
        elif typ == 'McpToolCall':
            res = it.get('result') or {}
            self.add_action(ev_id, ext, 'mcp', name=f'{it.get("server")}.{it.get("tool")}',
                            is_error=1 if (res.get('isError') or it.get('error')) else 0, **common)
        elif typ == 'Extension':
            self.add_action(ev_id, ext, 'web' if str(it.get('kind', '')).startswith('web') else 'other',
                            name=it.get('kind'), **common)
        elif typ == 'ImageView':
            self.add_action(ev_id, ext, 'image_view', name='view_image', **common)

