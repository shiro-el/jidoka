import json
import os

from jidoka.telemetry.base import CLAUDE, FileIngest, as_text, diff_counts


class ClaudeIngest(FileIngest):
    source_id = CLAUDE

    def __init__(self, db, file_id, path):
        super().__init__(db, file_id, path)
        self.msg_turn = {}   # uuid -> turn id

    def start(self, data=b''):
        stem = os.path.basename(self.path)[:-len('.jsonl')]
        if os.path.basename(os.path.dirname(self.path)) == 'subagents':
            parent = os.path.basename(os.path.dirname(os.path.dirname(self.path)))
            agent_type = None
            meta = self.path[:-len('.jsonl')] + '.meta.json'
            if os.path.exists(meta):
                try:
                    with open(meta) as f:
                        agent_type = json.load(f).get('agentType')
                except (ValueError, OSError):
                    pass
            self.ensure_session(stem, relation='subagent', parent_external_id=parent,
                                agent_type=agent_type)
        else:
            self.ensure_session(stem)

    @staticmethod
    def classify(o):
        return o.get('type'), (o.get('subtype') or (o.get('attachment') or {}).get('type')
                               or ClaudeIngest.first_block_type(o))

    @staticmethod
    def first_block_type(o):
        m = o.get('message')
        if isinstance(m, dict):
            c = m.get('content')
            if isinstance(c, list) and c and isinstance(c[0], dict):
                return c[0].get('type')
        return None

    def turn_of_parent(self, parent_uuid):
        if not parent_uuid:
            return None
        if parent_uuid in self.msg_turn:
            return self.msg_turn[parent_uuid]
        # only inherit a turn this session owns; a copied parent belongs to another session
        t = self.db.one('''SELECT m.turn_id FROM message m JOIN turn t ON t.id = m.turn_id
                           WHERE m.external_id = ? AND t.session_id = ?''', (parent_uuid, self.session_id))
        self.msg_turn[parent_uuid] = t
        return t

    def line(self, o, ev_id, ts):
        t = o.get('type')
        self.fill(workdir_id=self.db.workdir(o.get('cwd')), git_branch=o.get('gitBranch'),
                  cli_version=o.get('version'), entrypoint=o.get('entrypoint'))
        if o.get('forkedFrom') and isinstance(o['forkedFrom'], dict):
            self.fill(relation='fork', parent_external_id=o['forkedFrom'].get('sessionId'))
        if t == 'ai-title':
            self.db.x('UPDATE session SET ai_title = ? WHERE id = ?', (o.get('aiTitle'), self.session_id))
        elif t == 'custom-title':
            self.db.x('UPDATE session SET custom_title = ? WHERE id = ?', (o.get('customTitle'), self.session_id))
        elif t == 'agent-name':
            self.db.x('UPDATE session SET agent_name = ? WHERE id = ?', (o.get('agentName'), self.session_id))
        elif t == 'agent-setting':
            self.fill(agent_type=o.get('agentSetting'))
        elif t == 'cost-state':
            self.db.x('UPDATE session SET total_cost_usd = ?, lines_added = ?, lines_removed = ? WHERE id = ?',
                      (o.get('totalCostUSD'), o.get('totalLinesAdded'), o.get('totalLinesRemoved'),
                       self.session_id))
        elif t == 'pr-link':
            self.db.ins('pr_link', {'session_id': self.session_id, 'repo': o.get('prRepository') or '',
                                    'number': o.get('prNumber') or 0, 'url': o.get('prUrl'), 'ts': ts})
        if not o.get('uuid') or t not in ('user', 'assistant', 'system', 'attachment'):
            return
        uuid, parent = o['uuid'], o.get('parentUuid') or o.get('logicalParentUuid')
        common = {'parent_external_id': parent, 'created_at': ts,
                  'is_sidechain': 1 if o.get('isSidechain') else 0}
        if t == 'assistant':
            self.assistant(o, ev_id, ts, uuid, parent, common)
        elif t == 'user':
            self.user(o, ev_id, ts, uuid, common)
        elif t == 'system':
            turn_id = self.turn_of_parent(parent)
            mid = self.add_message(ev_id, uuid, role='system', kind='system', subtype=o.get('subtype'),
                                   turn_id=turn_id, **common)
            self.msg_turn[uuid] = turn_id if mid else None
            if mid:
                self.system(o, ev_id, ts, turn_id)
        else:
            turn_id = self.turn_of_parent(parent)
            mid = self.add_message(ev_id, uuid, role='attachment', kind='attachment',
                                   subtype=(o.get('attachment') or {}).get('type'), turn_id=turn_id, **common)
            self.msg_turn[uuid] = turn_id if mid else None

    def assistant(self, o, ev_id, ts, uuid, parent, common):
        m = o.get('message') or {}
        turn_id = self.turn_of_parent(parent)
        self.msg_turn[uuid] = turn_id
        resp_id = None
        if m.get('id') and not self.db.one('SELECT 1 FROM message WHERE external_id = ?', (uuid,)):
            u = m.get('usage') or {}
            cc = u.get('cache_creation') or {}
            row = {'session_id': self.session_id, 'turn_id': turn_id, 'event_id': ev_id,
                   'external_id': m['id'], 'request_id': o.get('requestId'),
                   'model_id': self.db.model('anthropic', m.get('model')), 'created_at': ts,
                   'stop_reason': m.get('stop_reason'), 'effort': o.get('effort'),
                   'input_tokens': u.get('input_tokens'),
                   'cache_read_tokens': u.get('cache_read_input_tokens'),
                   'cache_write_tokens': u.get('cache_creation_input_tokens'),
                   'cache_write_1h_tokens': cc.get('ephemeral_1h_input_tokens'),
                   'output_tokens': u.get('output_tokens'),
                   'reasoning_tokens': (u.get('output_tokens_details') or {}).get('thinking_tokens'),
                   'service_tier': u.get('service_tier'),
                   'is_api_error': 1 if o.get('isApiErrorMessage') else 0}
            resp_id = self.db.ins('model_response', row)
            if resp_id is None:
                self.db.x('''UPDATE model_response SET output_tokens = max(coalesce(output_tokens, 0), ?),
                             stop_reason = coalesce(?, stop_reason) WHERE external_id = ?''',
                          (row['output_tokens'] or 0, row['stop_reason'], m['id']))
                resp_id = self.db.one('SELECT id FROM model_response WHERE external_id = ?', (m['id'],))
        mid = self.add_message(ev_id, uuid, role='assistant', kind='response', turn_id=turn_id,
                               response_id=resp_id, **common)
        if mid is None:
            self.msg_turn[uuid] = None
            return
        content = m.get('content')
        if isinstance(content, str):
            self.add_block(mid, 0, 'text', content)
            return
        for i, b in enumerate(content or []):
            if not isinstance(b, dict):
                continue
            bt = b.get('type')
            idx = o.get('apiBlockIndex', i) if len(content) == 1 else i
            if bt == 'text':
                self.add_block(mid, idx, 'text', b.get('text'))
            elif bt == 'thinking':
                self.add_block(mid, idx, 'thinking', b.get('thinking'))
            elif bt == 'redacted_thinking':
                self.add_block(mid, idx, 'thinking', None)
            elif bt in ('tool_use', 'server_tool_use'):
                name = b.get('name') or '?'
                ns, is_mcp = '', 0
                if name.startswith('mcp__'):
                    parts = name.split('__', 2)
                    if len(parts) == 3:
                        ns, name, is_mcp = parts[1], parts[2], 1
                inp = b.get('input')
                cid = self.db.ins('tool_call', {
                    'session_id': self.session_id, 'turn_id': turn_id, 'response_id': resp_id,
                    'message_id': mid, 'event_id': ev_id, 'external_id': b.get('id') or f'{uuid}:{idx}',
                    'tool_id': self.db.tool(CLAUDE, name, ns, is_mcp),
                    'input_blob_id': self.db.blob(inp), 'started_at': ts})
                if cid:
                    self.calls[b.get('id')] = (cid, name, inp, ts)
                self.add_block(mid, idx, 'tool_use', None, cid)
            else:
                self.add_block(mid, idx, bt or '?', b)

    def user(self, o, ev_id, ts, uuid, common):
        m = o.get('message') or {}
        content = m.get('content')
        origin = (o.get('origin') or {}).get('kind')
        has_result = isinstance(content, list) and any(
            isinstance(b, dict) and b.get('type') == 'tool_result' for b in content)
        if has_result:
            kind = 'tool_result'
        elif o.get('isCompactSummary'):
            kind = 'compact_summary'
        elif o.get('isMeta'):
            kind = 'meta'
        elif origin == 'task-notification':
            kind = 'notification'
        elif origin in ('peer', 'coordinator'):
            kind = 'agent_message'
        else:
            kind = 'prompt'
        if kind == 'prompt' and not origin:
            origin = 'parent_agent' if o.get('isSidechain') or o.get('agentId') else o.get('promptSource')
        pid = o.get('promptId')
        turn_id = None
        if pid:
            if self.db.one('SELECT 1 FROM message WHERE external_id = ?', (uuid,)):
                turn_id = None      # copy of another session's message; add_message records it
            else:
                turn_id = self.turn(pid, trigger=origin if kind == 'prompt' else (origin or kind),
                                    started_at=ts, permission_mode=o.get('permissionMode'))
        else:
            turn_id = self.turn_of_parent(o.get('parentUuid'))
        self.msg_turn[uuid] = turn_id
        mid = self.add_message(ev_id, uuid, role='user', kind=kind, origin=origin, turn_id=turn_id,
                               subtype=o.get('promptSource'), **common)
        if mid is None:
            self.msg_turn[uuid] = None
            return
        if isinstance(content, str):
            self.add_block(mid, 0, 'text', content)
            return
        for i, b in enumerate(content or []):
            if not isinstance(b, dict):
                continue
            bt = b.get('type')
            if bt == 'text':
                self.add_block(mid, i, 'text', b.get('text'))
            elif bt == 'image':
                self.add_block(mid, i, 'image', None)
            elif bt == 'tool_result':
                call = self.find_call(b.get('tool_use_id'))
                text = as_text(b.get('content'))
                self.add_block(mid, i, 'tool_result', text, call[0] if call else None)
                if call:
                    self.tool_result(o, ev_id, ts, mid, call, b, text, turn_id)
            else:
                self.add_block(mid, i, bt or '?', b)

    def tool_result(self, o, ev_id, ts, mid, call, b, text, turn_id):
        cid, name, inp, started = call
        pd = o.get('permissionDecision') or {}
        r = o.get('toolUseResult')
        spawned = r.get('agentId') if isinstance(r, dict) and name in ('Agent', 'Task') else None
        self.db.x('''UPDATE tool_call SET ended_at = ?, duration_ms = ?, result_message_id = ?,
                     result_event_id = ?, output_blob_id = ?, is_error = ?, permission_decision = ?,
                     permission_source = ?, denial_kind = ?, spawned_external_id = ? WHERE id = ?''',
                  (ts, ts - started if ts and started else None, mid, ev_id, self.db.blob(text),
                   1 if b.get('is_error') else 0, pd.get('decision'), pd.get('reasonType') or pd.get('source'),
                   o.get('toolDenialKind'), f'agent-{spawned}' if spawned else None, cid))
        if not isinstance(inp, dict):
            inp = {}
        rr = r if isinstance(r, dict) else {}
        common = dict(turn_id=turn_id, tool_call_id=cid, started_at=started, ended_at=ts,
                      duration_ms=ts - started if ts and started else None,
                      is_error=1 if b.get('is_error') else 0)
        ext = f'claude:{b.get("tool_use_id")}'
        if name == 'Bash':
            aid = self.add_action(ev_id, ext, 'command', name='Bash', **common)
            if aid:
                self.db.ins('command_exec', {
                    'action_id': aid, 'command': inp.get('command'), 'cwd': o.get('cwd'),
                    'interrupted': 1 if rr.get('interrupted') else 0,
                    'timed_out': 1 if rr.get('timedOutAfterMs') else 0,
                    'background': 1 if (inp.get('run_in_background') or rr.get('backgroundTaskId')) else 0,
                    'stdout_blob_id': self.db.blob(rr.get('stdout')) if rr else self.db.blob(text),
                    'stderr_blob_id': self.db.blob(rr.get('stderr') or None)})
        elif name in ('Edit', 'Write', 'MultiEdit', 'NotebookEdit'):
            path = rr.get('filePath') or inp.get('file_path') or inp.get('notebook_path')
            aid = self.add_action(ev_id, ext, 'file_change', name=name, **common)
            if aid and path:
                if rr.get('type') == 'create':
                    add, rem, ct = len((rr.get('content') or '').splitlines()), 0, 'create'
                else:
                    lines = [ln for h in rr.get('structuredPatch') or [] for ln in h.get('lines', [])]
                    add, rem = diff_counts(lines)
                    ct = 'update'
                self.db.ins('file_edit', {'action_id': aid, 'path': path, 'change_type': ct,
                                          'lines_added': add, 'lines_removed': rem})
        elif name.startswith('Web'):
            self.add_action(ev_id, ext, 'web', name=name, **common)
        else:
            row = self.db.x('SELECT t.is_mcp, t.namespace FROM tool_call tc JOIN tool t ON t.id = tc.tool_id '
                            'WHERE tc.id = ?', (cid,)).fetchone()
            if row and row[0]:
                self.add_action(ev_id, ext, 'mcp', name=f'{row[1]}.{name}', **common)

    def system(self, o, ev_id, ts, turn_id):
        st = o.get('subtype')
        if st == 'compact_boundary':
            cm = o.get('compactMetadata') or {}
            self.db.ins('compaction', {'session_id': self.session_id, 'event_id': ev_id, 'ts': ts,
                                       'trigger': cm.get('trigger'), 'pre_tokens': cm.get('preTokens'),
                                       'post_tokens': cm.get('postTokens'), 'duration_ms': cm.get('durationMs')})
        elif st == 'turn_duration':
            self.update_turn(turn_id, ended_at=ts, duration_ms=o.get('durationMs'), status='completed')
        elif st == 'stop_hook_summary':
            for h in o.get('hookInfos') or []:
                self.db.ins('hook_run', {'session_id': self.session_id, 'event_id': ev_id, 'ts': ts,
                                         'hook_event': 'Stop', 'command': h.get('command'),
                                         'duration_ms': h.get('durationMs')})

