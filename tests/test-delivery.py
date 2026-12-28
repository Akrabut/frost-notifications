#!/usr/bin/env python3
"""Exercise durable dispatch with real SQLite and controlled process fixtures."""
import concurrent.futures
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1] / 'frost-dispatch.py'
MOD = None
if SOURCE.exists():
    spec = importlib.util.spec_from_file_location('delivery', SOURCE)
    MOD = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(MOD)

FAKE_RENDERER = r'''
import json, os, sys, time
from pathlib import Path
root = Path(os.environ['PEON_DIR'])
meta = json.loads(Path(os.environ['PEON_FROST_METADATA']).read_text())
with (root/'renders.jsonl').open('a') as f:
    f.write(json.dumps({'args':sys.argv[1:], 'metadata':meta})+'\n')
mode = (root/'render-mode').read_text() if (root/'render-mode').exists() else 'shown'
if mode == 'overflow':
    (root/'render-mode').write_text('shown')
    sys.exit(0)
if mode == 'error': sys.exit(1)
if mode == 'slow':time.sleep(.5)
if mode != 'missing':
    token = os.environ['PEON_FROST_ATTEMPT'] if mode != 'stale' else 'old-attempt'
    ack = {'attempt':token, 'pid':os.getpid(), 'shown_at':time.time(), 'display':1,
           'slot':0, 'visible':True, 'alpha':1, 'pattern':'orbit', 'tint':'twilight'}
    Path(os.environ['PEON_FROST_ACK_PATH']).write_text(json.dumps(ack))
time.sleep(.05)
'''
FAKE_PLAYER = r'''
import json, os, sys
from pathlib import Path
with (Path(os.environ['PEON_DIR'])/'sounds.jsonl').open('a') as f:
    f.write(json.dumps(sys.argv[1:])+'\n')
'''


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(MOD, 'durable dispatcher has not been implemented')
        self.temp = tempfile.TemporaryDirectory(prefix='frost-delivery-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        # Isolate tests from the user's installed label producer and metadata.
        source_patch=patch.object(MOD,'HERE',self.root)
        source_patch.start()
        self.addCleanup(source_patch.stop)
        self.env = patch.dict(os.environ, {'CLAUDE_PEON_DIR':str(self.root), 'TERM_PROGRAM':'',
                                         'TMUX':'', '__CFBundleIdentifier':'', 'CLAUDE_CODE_ENTRYPOINT':'',
                                         'CLAUDE_CONFIG_DIR':str(self.root/'claude'),
                                         'CODEX_HOME':str(self.root/'codex')})
        self.env.start()
        self.addCleanup(self.env.stop)
        (self.root/'frost.json').write_text('{"delivery_enabled":true}')
        self.cfg = {'enabled':True, 'desktop_notifications':True, 'overlay_theme':'glass',
                    'default_pack':'fixture', 'volume':.2, 'notification_dismiss_seconds':7}
        self.config()
        pack = self.root/'packs/fixture'
        (pack/'sounds').mkdir(parents=True)
        (pack/'sounds/tone.mp3').write_bytes(b'fixture')
        (pack/'openpeon.json').write_text(json.dumps({'categories':{
            k:{'sounds':[{'file':'sounds/tone.mp3'}]} for k in ('task.complete','input.required','resource.limit')}}))
        self.renderer = self.root/'render.py'
        self.renderer.write_text(FAKE_RENDERER)
        self.player = self.root/'player.py'
        self.player.write_text(FAKE_PLAYER)
        self.delivery = MOD.Delivery(self.root)
        self.addCleanup(lambda: [child.wait(timeout=3) for child in self.delivery.children+self.delivery.players])

    def config(self):
        (self.root/'config.json').write_text(json.dumps(self.cfg))

    def event(self, sid='codex-chat-a', turn='turn-a', event='Stop', **extra):
        return dict(hook_event_name=event, session_id=sid, turn_id=turn,
                    cwd=str(self.root), last_assistant_message='private response', **extra)

    def admit(self, payload=None, now=None, platform='Codex'):
        return self.delivery.admit(payload or self.event(), platform, now=now, start_worker=False)

    def render(self):
        return self.delivery.deliver_one([sys.executable,str(self.renderer)], [sys.executable,str(self.player)])

    def sounds(self):
        p = self.root/'sounds.jsonl'
        deadline = time.monotonic()+1
        while not p.exists() and time.monotonic()<deadline:
            time.sleep(.01)
        return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []

    def records(self):
        return [json.loads(row['record']) for row in self.delivery.pending()]

    def ready(self):
        with self.delivery.database(True) as db:
            db.execute('UPDATE jobs SET ready=0')

    def codex_rollout(self, duration=3250, turn='turn-a', event_type='task_complete'):
        base=self.root/'codex'; base.mkdir(exist_ok=True)
        transcript=base/'rollout.jsonl'
        transcript.write_text(json.dumps({'type':'event_msg','payload':{
            'type':event_type,'turn_id':turn,'duration_ms':duration}})+'\n')
        tid='019f0000-1234-4567-89ab-123456789abc'
        with sqlite3.connect(base/'state_5.sqlite') as db:
            db.execute('CREATE TABLE IF NOT EXISTS threads (id TEXT PRIMARY KEY, rollout_path TEXT)')
            db.execute('INSERT OR REPLACE INTO threads VALUES (?,?)',(tid,str(transcript)))
        return self.event(sid='codex-'+tid,transcript_path=str(transcript)),transcript

    def test_claude_prompt_duration_is_per_task_and_only_on_completion(self):
        self.admit(self.event(sid='claude-a',event='UserPromptSubmit',turn=''),now=100,platform='Claude')
        self.admit(self.event(sid='claude-a',event='PermissionRequest',turn=''),now=104,platform='Claude')
        self.assertNotIn('duration_seconds',self.records()[0])
        self.admit(self.event(sid='claude-a',turn=''),now=112.5,platform='Claude')
        self.assertEqual(self.records()[0]['duration_seconds'],12.5)
        self.admit(self.event(sid='claude-a',turn=''),now=113,platform='Claude')
        self.assertEqual(len(self.records()),1)
        self.admit(self.event(sid='claude-a',event='UserPromptSubmit',turn=''),now=200,platform='Claude')
        self.admit(self.event(sid='claude-a',turn=''),now=204,platform='Claude')
        self.assertEqual([r.get('duration_seconds') for r in self.records()],[13,4])

    def test_claude_timing_ignores_children_and_other_sessions(self):
        self.admit(self.event(sid='claude-a',event='UserPromptSubmit'),now=100,platform='Claude')
        self.admit(self.event(sid='claude-b',event='UserPromptSubmit'),now=103,platform='Claude')
        self.admit(self.event(sid='claude-a',event='UserPromptSubmit',agent_id='child'),now=104,platform='Claude')
        self.admit(self.event(sid='claude-a',agent_id='child'),now=105,platform='Claude')
        self.admit(self.event(sid='claude-a',event='UserPromptSubmit',transcript_path='/tmp/subagents/child.jsonl'),now=106,platform='Claude')
        self.admit(self.event(sid='claude-a'),now=110,platform='Claude')
        self.admit(self.event(sid='claude-b'),now=112,platform='Claude')
        self.assertEqual([r['duration_seconds'] for r in self.records()],[10,9])

    def test_claude_resume_startup_and_session_end_clear_timing_but_compact_preserves(self):
        for source in ('resume','startup','compact','end'):
            with self.subTest(source=source):
                sid='claude-'+source
                self.admit(self.event(sid=sid,event='UserPromptSubmit'),now=100,platform='Claude')
                payload=self.event(sid=sid,event='SessionEnd' if source=='end' else 'SessionStart',source=source)
                self.admit(payload,now=105,platform='Claude')
                self.admit(self.event(sid=sid),now=110,platform='Claude')
                record=next(r for r in self.records() if r['session_id']==sid)
                self.assertEqual(record.get('duration_seconds'),10 if source=='compact' else None)

    def test_claude_missing_nonpositive_or_clock_reversed_timing_is_omitted(self):
        for start,stop in ((None,100),(0,100),(100,100),(101,100)):
            with self.subTest(start=start,stop=stop):
                sid='claude-'+str(start)
                if start is not None:
                    self.admit(self.event(sid=sid,event='UserPromptSubmit'),now=start,platform='Claude')
                self.admit(self.event(sid=sid),now=stop,platform='Claude')
                self.assertNotIn('duration_seconds',next(r for r in self.records() if r['session_id']==sid))

    def test_claude_old_stop_cannot_consume_new_prompt_while_labels_resolve(self):
        self.admit(self.event(sid='claude-a',event='UserPromptSubmit',turn=''),now=100,platform='Claude')
        original=self.delivery.labels
        def labels(payload,platform):
            self.delivery.observe(self.event(sid='claude-a',event='UserPromptSubmit',turn=''),104)
            return original(payload,platform)
        with patch.object(self.delivery,'labels',side_effect=labels):
            self.admit(self.event(sid='claude-a',turn=''),now=103,platform='Claude')
        self.admit(self.event(sid='claude-a',turn=''),now=108,platform='Claude')
        self.assertEqual([r.get('duration_seconds') for r in self.records()],[3,4])

    def test_claude_quiet_completion_does_not_consume_prompt_timing(self):
        self.admit(self.event(sid='claude-a',event='UserPromptSubmit'),now=100,platform='Claude')
        self.cfg['categories']={'task.complete':False};self.config()
        self.admit(self.event(sid='claude-a'),now=105,platform='Claude')
        self.cfg.pop('categories');self.config()
        self.admit(self.event(sid='claude-a'),now=110,platform='Claude')
        self.assertEqual(self.records()[0]['duration_seconds'],10)

    def test_session_timing_migration_is_idempotent_and_concurrent(self):
        legacy=self.root/'legacy'; state=legacy/'.frost-delivery';state.mkdir(parents=True)
        with sqlite3.connect(state/'queue.sqlite') as db:
            db.execute('CREATE TABLE sessions (sid TEXT PRIMARY KEY,generation INTEGER DEFAULT 0,started REAL DEFAULT 0,completed REAL DEFAULT 0)')
            db.execute("INSERT INTO sessions VALUES ('claude-old',2,10,20)")
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            deliveries=list(pool.map(lambda _: MOD.Delivery(legacy),range(12)))
        with deliveries[0].database() as db:
            row=dict(db.execute('SELECT * FROM sessions').fetchone())
        self.assertEqual(row,dict(sid='claude-old',generation=2,started=10,completed=20,prompt_started=0,input_turn=None))

    def test_codex_native_duration_is_read_after_admission_and_frozen_across_retry(self):
        payload,transcript=self.codex_rollout(event_type='task_started')
        accepted=time.time()
        clock=[accepted]
        original=self.delivery.labels
        def slow_labels(payload,platform):
            clock[0]+=1
            return original(payload,platform)
        with patch.object(MOD.time,'time',side_effect=lambda:clock[0]), patch.object(self.delivery,'labels',side_effect=slow_labels):
            self.admit(payload)
        self.assertEqual(self.delivery.pending()[0]['accepted'],accepted)
        self.assertAlmostEqual(self.delivery.pending()[0]['ready'],accepted+1.2)
        self.assertFalse(self.render(),'post-hook lookup must not run during slow admission')
        self.assertNotIn('duration_seconds',self.records()[0])
        transcript.write_text(json.dumps({'type':'event_msg','payload':{
            'type':'task_complete','turn_id':'turn-a','duration_ms':3250}})+'\n')
        (self.root/'render-mode').write_text('overflow')
        self.ready();self.assertFalse(self.render())
        self.assertEqual(self.records()[0]['duration_seconds'],3.25)
        self.assertNotIn('transcript_path',self.records()[0])
        transcript.write_text(json.dumps({'type':'event_msg','payload':{
            'type':'task_complete','turn_id':'turn-a','duration_ms':99000}})+'\n')
        self.ready();self.assertTrue(self.render())
        rendered=[json.loads(line) for line in (self.root/'renders.jsonl').read_text().splitlines()]
        self.assertEqual([r['metadata'].get('duration_seconds') for r in rendered],[3.25,3.25])
        self.assertNotIn('transcript_path',json.dumps(self.delivery.history()))
        self.assertNotIn('duration_seconds',json.dumps(self.delivery.history()))

    def test_codex_missing_malformed_or_wrong_turn_duration_never_uses_session_age(self):
        for index,case in enumerate(('wrong-turn','missing-file','malformed','wrong-type','missing-turn','no-path')):
            with self.subTest(case=case):
                payload,transcript=self.codex_rollout(turn='other' if case=='wrong-turn' else str(index))
                payload['turn_id']=str(index)
                self.delivery.observe(dict(session_id=payload['session_id'],hook_event_name='SessionStart'),time.time()-60)
                if case=='missing-file':transcript.unlink()
                elif case=='malformed':transcript.write_text('{broken}\n')
                elif case=='wrong-type':transcript.write_text(json.dumps({'type':'task_complete','payload':{'turn_id':str(index),'duration_ms':1000}}))
                elif case=='missing-turn':payload.pop('turn_id')
                elif case=='no-path':payload.pop('transcript_path')
                self.admit(payload);self.ready();self.assertTrue(self.render())
                rendered=json.loads((self.root/'renders.jsonl').read_text().splitlines()[-1])
                self.assertNotIn('duration_seconds',rendered['metadata'])

    def test_codex_index_handles_rotated_logs_and_only_exact_completed_turns(self):
        payload, path = self.codex_rollout()
        tid = payload['session_id'].removeprefix('codex-')
        with sqlite3.connect(path.parent / 'thread_history_1.sqlite') as db:
            db.execute('CREATE TABLE thread_turns(thread_id, turn_id, status, duration_ms)')
            db.executemany('INSERT INTO thread_turns VALUES (?,?,?,?)', [
                (tid, 'turn-a', 'completed', 3250),
                (tid, 'no-path', 'completed', 4100),
                (tid, 'different', 'completed', 85000),
                (tid, 'running', 'in_progress', 3000),
                ('other', 'missing', 'completed', 7000),
                (tid, 'bad', 'completed', -1),
            ])
        path.unlink()
        for turn in ('turn-a', 'running', 'bad', 'missing', 'no-path'):
            with self.subTest(turn=turn):
                if turn == 'no-path':
                    payload.pop('transcript_path')
                self.admit(dict(payload, turn_id=turn))
                self.ready()
                self.assertTrue(self.render())
                metadata = json.loads((self.root/'renders.jsonl').read_text().splitlines()[-1])['metadata']
                self.assertEqual(metadata.get('duration_seconds'), {'turn-a':3.25, 'no-path':4.1}.get(turn))

    def test_codex_rollout_path_must_match_saved_exact_thread(self):
        payload,transcript=self.codex_rollout()
        arbitrary=self.root/'arbitrary.jsonl';arbitrary.write_text(transcript.read_text())
        payload['transcript_path']=str(arbitrary)
        with patch.object(Path,'open',autospec=True,side_effect=Path.open) as opened:
            self.admit(payload);self.ready();self.assertTrue(self.render())
        self.assertFalse(any(call.args and call.args[0]==arbitrary for call in opened.call_args_list))
        self.assertNotIn('duration_seconds',json.loads((self.root/'renders.jsonl').read_text().splitlines()[-1])['metadata'])
        payload['transcript_path']=str(transcript);payload['session_id']='codex-019f0000-1234-4567-89ab-123456789abd'
        self.admit(payload);self.ready();self.assertTrue(self.render())
        self.assertNotIn('duration_seconds',json.loads((self.root/'renders.jsonl').read_text().splitlines()[-1])['metadata'])

    def test_codex_duration_requires_nonnegative_integer_milliseconds_in_bounded_tail(self):
        for index,value in enumerate((True,-1,1.5,'1000',None,float('nan'),float('inf'))):
            with self.subTest(value=value):
                payload,transcript=self.codex_rollout(duration=value,turn=str(index))
                payload['turn_id']=str(index)
                self.admit(payload);self.ready();self.assertTrue(self.render())
                self.assertNotIn('duration_seconds',json.loads((self.root/'renders.jsonl').read_text().splitlines()[-1])['metadata'])
        payload,transcript=self.codex_rollout(duration=0,turn='zero');payload['turn_id']='zero'
        transcript.write_bytes(b'x'*(256*1024)+b'\n'+transcript.read_bytes())
        self.admit(payload);self.ready();self.assertTrue(self.render())
        self.assertEqual(json.loads((self.root/'renders.jsonl').read_text().splitlines()[-1])['metadata']['duration_seconds'],0)
        payload['turn_id']='oversized'
        transcript.write_text(json.dumps({'type':'event_msg','payload':{'type':'task_complete',
            'turn_id':'oversized','duration_ms':1000,'other':'x'*(256*1024)}})+'\n')
        self.admit(payload);self.ready();self.assertTrue(self.render())
        self.assertNotIn('duration_seconds',json.loads((self.root/'renders.jsonl').read_text().splitlines()[-1])['metadata'])

    def test_only_documented_claude_limit_failures_show_and_details_are_private(self):
        for event in ('PreCompact','PostCompact'):
            self.assertTrue(self.admit(self.event(event=event),platform='Claude'))
        self.assertTrue(self.admit(self.event(event='Notification',notification_type='idle_prompt'),platform='Claude'))
        self.assertFalse(self.admit(self.event(event='StopFailure',error='server_error'),platform='Claude'))
        self.assertEqual(self.records(),[])
        for error,detail in [('rate_limit','Rate limit'),('max_output_tokens','Output token cap')]:
            self.assertTrue(self.admit(self.event(event='StopFailure',error=error,error_details='secret diagnostic'),platform='Claude'))
            self.assertTrue(self.render())
            rendered = json.loads((self.root/'renders.jsonl').read_text().splitlines()[-1])
            self.assertEqual((rendered['args'][10],rendered['args'][8]),('limit',detail))
            self.assertNotIn('secret diagnostic',str(rendered))
            self.assertEqual(self.delivery.history()[0]['status'],'limit')

    def test_claude_questions_show_as_input_not_approval(self):
        self.assertTrue(self.admit(self.event(event='PermissionRequest',tool_name='AskUserQuestion'),platform='Claude'))
        self.assertTrue(self.admit(self.event(event='Notification',notification_type='elicitation_url_dialog'),platform='Claude'))
        self.assertEqual([row['kind'] for row in self.records()],['question','question'])

    def claude_box(self, ask='Which private choice?', answer='See the next step.'):
        sid = 'be9b728e-0c39-4ee8-ac34-30b0b67e95d2'
        path = self.root/'claude/projects/demo'/(sid+'.jsonl')
        path.parent.mkdir(parents=True, exist_ok=True)
        stop = self.event(sid=sid, turn='', prompt_id='prompt', transcript_path=str(path))
        stop['last_assistant_message'] = answer
        tool = dict(type='tool_use', name='mcp__ccd_turn__wrap_up', id='box', input=dict(ask=ask))
        result = dict(type='tool_result', tool_use_id='box')
        rows = [
            dict(type='assistant', message=dict(content=[tool], stop_reason='tool_use')),
            dict(type='user', promptId='prompt', message=dict(content=[result])),
            dict(type='assistant', message=dict(content=[dict(type='thinking')], stop_reason='end_turn')),
            dict(type='assistant', message=dict(content=[dict(type='text', text=answer)], stop_reason='end_turn')),
        ]
        for row in rows:
            row['sessionId'] = sid
        def save():
            path.write_text(''.join(json.dumps(r)+'\n' for r in rows))
        save()
        return stop, rows, save

    def test_claude_box_asks_for_input_even_when_the_reply_omits_the_question(self):
        stop, _, _ = self.claude_box()
        sid = stop['session_id']
        self.admit(self.event(sid=sid, event='UserPromptSubmit'), now=time.time()-15, platform='Claude')
        self.admit(stop, platform='Claude')
        self.admit(stop, platform='Claude')
        job, = self.delivery.pending()
        self.assertEqual((job['priority'], self.records()[0]['category']), (0, 'input.required'))
        self.assertGreater(job['ready'], job['accepted'])
        self.assertNotIn('burst', self.records()[0])
        self.claude_registry(sid, 'idle', time.time()+.01)
        self.ready()
        self.assertTrue(self.render())
        rendered = json.loads((self.root/'renders.jsonl').read_text())
        self.assertEqual((rendered['args'][10], rendered['args'][4]), ('question','13'))
        self.assertNotIn('duration_seconds', rendered['metadata'])
        self.assertEqual([r['status'] for r in self.delivery.history()], ['question'])
        self.assertEqual(len(self.sounds()), 1)
        with self.delivery.database() as db:
            self.assertEqual(db.execute('SELECT category FROM sounds').fetchone()[0], 'input.required')
            self.assertEqual(db.execute('SELECT prompt_started FROM sessions WHERE sid=?',(sid,)).fetchone()[0], 0)
        for private in ('Which private choice?', 'See the next step.', stop['transcript_path']):
            self.assertNotIn(private, str((job, rendered, self.delivery.history())))

    def test_claude_box_cannot_reuse_an_old_or_unconfirmed_question(self):
        for case in ('recap', 'failed', 'unrelated', 'other prompt', 'other chat', 'different reply',
                     'sidechain', 'lookalike', 'missing', 'outside', 'bad input', 'question mark'):
            with self.subTest(case=case):
                stop, rows, save = self.claude_box(answer='A rhetorical question?')
                tool = rows[0]['message']['content'][0]
                result = rows[1]['message']['content'][0]
                if case == 'recap': tool['input'] = {'recap':'Complete'}
                if case == 'failed': result['is_error'] = True
                if case == 'unrelated': result['tool_use_id'] = 'different'
                if case == 'other prompt': rows[1]['promptId'] = 'previous'
                if case == 'other chat': rows[0]['sessionId'] = 'other'
                if case == 'different reply': stop['last_assistant_message'] = 'New response'
                if case == 'sidechain': rows[0]['isSidechain'] = True
                if case == 'lookalike': tool['name'] = 'mcp__other__wrap_up'
                if case == 'bad input': tool['input'] = ['ask']
                if case == 'question mark': del rows[:2]
                save()
                path = Path(stop['transcript_path'])
                if case == 'missing': path.unlink()
                if case == 'outside':
                    outside = self.root/path.name
                    path.rename(outside)
                    path.symlink_to(outside)
                try:
                    self.assertFalse(MOD.claude_stop_asks_user(stop))
                finally:
                    if path.is_symlink(): path.unlink()

    def test_only_a_repeated_question_survives_a_peer_continuation(self):
        for answer, expected in [('Still waiting. Which private choice?', True), ('Done.', False)]:
            stop, rows, save = self.claude_box(answer=answer)
            rows.insert(2, dict(type='user', sessionId=stop['session_id'], isMeta=True,
                                turnOrigin='peer', promptId='peer', message=dict(content='Update')))
            stop['prompt_id'] = 'peer'
            save()
            self.assertEqual(MOD.claude_stop_asks_user(stop), expected)
            rows[2]['isMeta'] = False
            save()
            self.assertFalse(MOD.claude_stop_asks_user(stop))

    def test_claude_box_matches_only_the_latest_response_in_a_bounded_tail(self):
        stop, rows, save = self.claude_box()
        path = Path(stop['transcript_path'])
        old = path.read_bytes()
        path.write_bytes(b'x'*300000 + b'\n' + old)
        self.assertTrue(MOD.claude_stop_asks_user(stop))
        path.write_bytes(old + b'x'*300000 + b'\n')
        self.assertFalse(MOD.claude_stop_asks_user(stop))
        rows.insert(-1, dict(type='user', sessionId=stop['session_id'], promptId='prompt',
                             message=dict(content=[dict(type='text', text='Continue')])))
        save()
        self.assertFalse(MOD.claude_stop_asks_user(stop))

    def test_unfinished_claude_box_replaced_by_a_regular_completion(self):
        stop, rows, save = self.claude_box()
        self.admit(self.event(sid=stop['session_id'], event='UserPromptSubmit'), platform='Claude')
        self.admit(stop, platform='Claude')
        rows[0]['message']['content'][0]['input'] = {'recap':'Done'}
        save()
        self.admit(stop, platform='Claude')
        self.ready()
        self.assertTrue(self.render())
        self.assertEqual(self.records(), [])
        self.assertEqual([r['status'] for r in self.delivery.history()], ['complete'])
        self.assertEqual(len(self.sounds()), 1)

    def test_claude_box_obeys_input_settings_and_is_cancelled_on_resume(self):
        stop, _, _ = self.claude_box()
        self.cfg['categories'] = {'input.required':False}
        self.config()
        self.admit(stop, platform='Claude')
        self.assertEqual(self.records(), [])
        self.cfg['categories'] = {'task.complete':False}
        self.config()
        self.admit(stop, platform='Claude')
        self.assertEqual(len(self.records()), 1)
        self.admit(self.event(sid=stop['session_id'], event='UserPromptSubmit'), platform='Claude')
        self.ready()
        self.assertFalse(self.render())
        self.assertEqual(self.records(), [])
        self.assertFalse((self.root/'renders.jsonl').exists())
        self.assertEqual(self.delivery.players, [])

    def test_delayed_input_cannot_reappear_after_a_terminal_event_or_new_prompt(self):
        for event in ('Stop','SessionEnd','UserPromptSubmit','StopFailure'):
            with self.subTest(event=event):
                sid='claude-'+event
                original=self.delivery.labels
                def interrupted(payload,platform):
                    self.delivery.observe(self.event(sid=sid,event=event),time.time())
                    return original(payload,platform)
                with patch.object(self.delivery,'labels',side_effect=interrupted):
                    self.assertTrue(self.admit(self.event(sid=sid,event='PermissionRequest'),platform='Claude'))
                self.assertEqual(self.records(),[])

    def claude_registry(self, sid, status, changed, **overrides):
        directory = Path(os.environ['CLAUDE_CONFIG_DIR']) / 'sessions'
        directory.mkdir(parents=True, exist_ok=True)
        pid = os.getpid()
        started = subprocess.check_output(['/bin/ps', '-p', str(pid), '-o', 'lstart='],
                                          text=True, env=dict(os.environ, LC_ALL='C', TZ='UTC')).strip()
        state = dict(sessionId=sid, kind='interactive', status=status, pid=pid,
                     procStart=started, statusUpdatedAt=int(changed*1000))
        state.update(overrides)
        (directory / f'{pid}.json').write_text(json.dumps(state))

    def test_claude_automatic_denials_never_become_pending_input(self):
        sid = 'claude-running'
        self.claude_registry(sid, 'busy', time.time()-1200)
        request = self.event(sid=sid, turn='', event='PermissionRequest', tool_name='Bash',
                             permission_mode='bypassPermissions')
        for _ in range(2):
            self.assertTrue(self.admit(request, platform='Claude'), 'stock Peon must not re-announce it')
        self.assertFalse(self.render())
        self.assertEqual(self.delivery.pending(), [])
        self.assertEqual(self.delivery.history(), [])
        self.assertFalse((self.root/'renders.jsonl').exists())
        self.assertFalse((self.root/'sounds.jsonl').exists())
        with self.delivery.database() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM sessions WHERE input_turn IS NOT NULL').fetchone())

    def test_late_claude_approval_hook_cannot_erase_a_real_completion(self):
        sid = 'claude-finished'
        self.claude_registry(sid, 'idle', time.time()-5)
        self.admit(self.event(sid=sid, turn=''), now=time.time()-3, platform='Claude')
        self.assertTrue(self.admit(self.event(sid=sid, turn='', event='PermissionRequest'), platform='Claude'))
        self.assertTrue(self.render())
        self.assertEqual([r['status'] for r in self.delivery.history()], ['complete'])
        self.assertEqual(self.delivery.pending(), [])

    def test_claude_genuine_wait_even_in_bypass_mode_still_alerts(self):
        sid = 'claude-waiting'
        self.claude_registry(sid, 'waiting', time.time()-1, waitingFor='permission prompt')
        self.admit(self.event(sid=sid, turn='', event='PermissionRequest', tool_name='Bash',
                              permission_mode='bypassPermissions'), platform='Claude')
        self.assertTrue(self.render())
        self.assertEqual([r['status'] for r in self.delivery.history()], ['permission'])
        self.assertEqual(len(self.sounds()), 1)
        self.assertEqual(json.loads((self.root/'renders.jsonl').read_text())['args'][8], 'Run a command')
        self.assertNotIn('permission_wait', self.delivery.history()[0])

    def test_claude_can_publish_wait_after_the_request_hook(self):
        sid = 'claude-transition'
        self.claude_registry(sid, 'busy', time.time()-2)
        def publish(_delay):
            self.claude_registry(sid, 'waiting', time.time())
        with patch.object(MOD.time, 'sleep', side_effect=publish):
            self.admit(self.event(sid=sid, event='PermissionRequest'), platform='Claude')
        self.assertTrue(self.render())
        self.assertEqual(self.delivery.history()[0]['status'], 'permission')

    def test_claude_unconfirmed_request_checks_live_activity_when_worker_starts(self):
        sid = 'claude-late-registry'
        self.admit(self.event(sid=sid, event='PermissionRequest'), platform='Claude')
        self.claude_registry(sid, 'busy', time.time()-30)
        self.assertFalse(self.render())
        self.assertEqual(self.delivery.pending(), [])
        self.assertFalse((self.root/'renders.jsonl').exists())

    def test_claude_missing_or_unrelated_registry_keeps_the_hook_fallback(self):
        self.claude_registry('other', 'busy', time.time()-1)
        self.admit(self.event(sid='legacy', event='PermissionRequest'), platform='Claude')
        self.assertTrue(self.render())
        self.assertEqual(self.delivery.history()[0]['session_id'], 'legacy')

    def test_claude_approval_filter_preserves_stock_delivery_modes(self):
        self.claude_registry('terminal', 'busy', time.time()-10)
        with patch.dict(os.environ, TERM_PROGRAM='Terminal'):
            self.assertFalse(self.admit(self.event(sid='terminal', event='PermissionRequest'), platform='Claude'))
        self.assertEqual(self.delivery.pending(), [])

    def test_claude_recovery_never_sounds_an_already_answered_approval(self):
        sid = 'claude-recovery'
        self.claude_registry(sid, 'waiting', time.time()-2, waitingFor='permission prompt')
        self.admit(self.event(sid=sid, event='PermissionRequest'), platform='Claude')
        token, now = 'd'*32, time.time()
        with self.delivery.database(True) as db:
            db.execute('UPDATE jobs SET attempt=?,launched=?,pid=?', (token,now,123456))
        (self.delivery.root/(token+'.ack.json')).write_text(json.dumps(dict(
            attempt=token, pid=123456, shown_at=now, display=1, slot=0, visible=True, alpha=1)))
        self.claude_registry(sid, 'busy', time.time())
        self.assertTrue(self.render())
        self.assertEqual(self.delivery.pending(), [])
        self.assertEqual(self.delivery.history()[0]['status'], 'permission')
        self.assertFalse((self.root/'renders.jsonl').exists())
        self.assertEqual(self.delivery.players, [])

    def test_claude_approval_cannot_borrow_a_question_wait(self):
        sid = 'claude-question'
        self.claude_registry(sid, 'waiting', time.time()-1, waitingFor='input needed')
        self.admit(self.event(sid=sid, turn='', event='PermissionRequest', tool_name='AskUserQuestion'), platform='Claude')
        self.admit(self.event(sid=sid, turn='', event='PermissionRequest', tool_name='Bash'), platform='Claude')
        self.assertEqual([r['kind'] for r in self.records()], ['question'])
        self.assertTrue(self.render())
        self.assertEqual(self.delivery.history()[0]['status'], 'question')

    def test_queued_claude_approval_expires_with_its_own_wait(self):
        sid = 'claude-same-turn'
        self.claude_registry(sid, 'waiting', time.time()-3, waitingFor='permission prompt')
        self.admit(self.event(sid=sid, turn='', event='PermissionRequest', tool_name='Bash'), platform='Claude')
        self.claude_registry(sid, 'waiting', time.time(), waitingFor='permission prompt')
        self.admit(self.event(sid=sid, turn='', event='PermissionRequest', tool_name='Read'), platform='Claude')
        self.assertFalse(self.render(), 'the first wait already ended')
        self.assertTrue(self.render())
        self.assertEqual(json.loads((self.root/'renders.jsonl').read_text())['args'][8], 'Read a file')
        self.assertEqual(len(self.sounds()), 1)

    def test_claude_answer_while_banner_opens_suppresses_sound_and_history(self):
        sid = 'claude-race'
        self.claude_registry(sid, 'waiting', time.time()-1, waitingFor='permission prompt')
        self.admit(self.event(sid=sid, turn='', event='PermissionRequest'), platform='Claude')
        (self.root/'render-mode').write_text('slow')
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.render)
            deadline = time.monotonic()+2
            while not (self.root/'renders.jsonl').exists() and time.monotonic()<deadline:
                time.sleep(.01)
            self.assertTrue((self.root/'renders.jsonl').exists())
            self.claude_registry(sid, 'waiting', time.time(), waitingFor='input needed')
            self.assertFalse(pending.result(timeout=3))
        self.assertEqual(self.delivery.history(), [])
        self.assertFalse((self.root/'sounds.jsonl').exists())

    def test_claude_busy_ending_turn_settles_to_idle_and_shows_once(self):
        stop = time.time()
        self.claude_registry('claude-a', 'busy', stop - 10)
        self.admit(self.event(sid='claude-a'), now=stop, platform='Claude')
        self.ready()
        self.assertFalse(self.render())
        self.assertEqual(len(self.delivery.pending()), 1)
        self.assertFalse((self.root/'renders.jsonl').exists())
        self.claude_registry('claude-a', 'idle', stop + .01)
        self.ready()
        self.assertTrue(self.render())
        self.assertEqual(self.delivery.pending(), [])
        self.assertEqual(len(self.delivery.history()), 1)

    def test_claude_still_busy_after_grace_expires_without_alert(self):
        stop = time.time() - 6
        self.claude_registry('claude-a', 'busy', stop - 10)
        self.admit(self.event(sid='claude-a'), now=stop, platform='Claude')
        self.assertFalse(self.render())
        self.assertEqual(self.delivery.pending(), [])
        self.assertEqual(self.delivery.history(), [])
        self.assertFalse((self.root/'renders.jsonl').exists())

    def test_claude_newer_registry_activity_suppresses_completion(self):
        for state in ('busy', 'waiting'):
            with self.subTest(state=state):
                sid = f'claude-{state}'
                stop = time.time() - 2
                self.claude_registry(sid, state, stop + .5)
                self.admit(self.event(sid=sid), now=stop, platform='Claude')
                self.assertFalse(self.render())
                self.assertEqual(self.delivery.pending(), [])
        self.assertFalse((self.root/'renders.jsonl').exists())
        self.assertEqual(self.delivery.history(), [])

    def test_real_final_reply_with_identical_text_times_from_original_prompt(self):
        for final_before_worker in (False, True):
            with self.subTest(final_before_worker=final_before_worker):
                sid = f'claude-repeat-{final_before_worker}'
                first = time.time() - 3
                final = first + 1
                stop = self.event(sid=sid, turn='')  # Same message and prompt generation.
                self.admit(dict(stop, hook_event_name='UserPromptSubmit'), now=first-10, platform='Claude')
                self.admit(stop, now=first, platform='Claude')
                self.claude_registry(sid, 'busy', first + .2)
                if not final_before_worker:
                    self.assertFalse(self.render())
                self.claude_registry(sid, 'idle', final + .1)
                self.admit(stop, now=final, platform='Claude')
                self.ready()
                self.assertTrue(self.render())
                self.assertEqual(self.delivery.pending(), [])
                rendered = json.loads((self.root/'renders.jsonl').read_text().splitlines()[-1])
                self.assertEqual(rendered['metadata']['duration_seconds'], 11)

    def test_claude_resumes_during_entrance_without_completion_audio(self):
        stop = time.time() - 2
        self.claude_registry('claude-a', 'idle', stop + .1)
        self.admit(self.event(sid='claude-a'), now=stop, platform='Claude')
        (self.root/'render-mode').write_text('slow')
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.render)
            deadline = time.monotonic() + 2
            while not (self.root/'renders.jsonl').exists() and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue((self.root/'renders.jsonl').exists())
            self.claude_registry('claude-a', 'busy', time.time())
            self.assertFalse(pending.result(timeout=3))
        self.assertEqual(self.delivery.history(), [])
        self.assertEqual(self.delivery.pending(), [])
        self.assertFalse((self.root/'sounds.jsonl').exists())

    def test_claude_wrong_session_or_reused_pid_does_not_hide_completion(self):
        for sid, overrides in [('wrong-session', {'sessionId':'other-chat'}),
                               ('reused-pid', {'procStart':'Sun Jan  1 00:00:00 1984'})]:
            with self.subTest(sid=sid):
                stop = time.time() - 2
                self.claude_registry(sid, 'busy', stop + .5, **overrides)
                self.admit(self.event(sid=sid), now=stop, platform='Claude')
                self.assertTrue(self.render())
        self.assertEqual(len(self.delivery.history()), 2)

    def test_claude_new_prompt_during_labels_suppresses_old_completion_at_render(self):
        original = self.delivery.labels
        def labels(payload, platform):
            self.delivery.observe(dict(payload, hook_event_name='UserPromptSubmit'), time.time())
            return original(payload, platform)
        with patch.object(self.delivery, 'labels', side_effect=labels):
            self.admit(self.event(sid='claude-a'), now=time.time()-2, platform='Claude')
        self.assertFalse(self.render())
        self.assertEqual(self.delivery.pending(), [])
        self.assertFalse((self.root/'renders.jsonl').exists())

    def test_claude_request_replaces_a_pending_completion_without_registry(self):
        self.admit(self.event(sid='claude-a', turn=''), now=time.time()-2, platform='Claude')
        self.admit(self.event(sid='claude-a', turn='', event='PermissionRequest'), platform='Claude')
        self.assertTrue(self.render())
        self.assertFalse(self.render())
        self.assertEqual([row['status'] for row in self.delivery.history()], ['permission'])
        self.assertEqual(self.delivery.pending(), [])

    def test_quick_reply_to_real_prompt_still_sounds_after_its_timer_is_cleared(self):
        start = time.time() - 2
        for event, offset in [('SessionStart', 0), ('UserPromptSubmit', .1), ('Stop', .3)]:
            self.admit(self.event(sid='claude-quick', event=event, turn=''), now=start+offset, platform='Claude')
        self.assertTrue(self.render())
        self.assertEqual(len(self.sounds()), 1)

    def test_codex_request_arriving_while_stop_resolves_cannot_outlive_stop(self):
        original = self.delivery.labels
        def overlap(payload, platform):
            if payload['hook_event_name'] == 'Stop':
                self.admit(self.event(event='PermissionRequest'))
            return original(payload, platform)
        with patch.object(self.delivery, 'labels', side_effect=overlap):
            self.admit()
        self.assertEqual([row['kind'] for row in self.delivery.pending()], ['complete'])

    def test_resuming_chat_retires_only_its_own_visible_completion(self):
        # Both renderer handles stay alive after acknowledging native visibility.
        self.renderer.write_text(FAKE_RENDERER + '\ntime.sleep(1.4)\n')
        stop = time.time() - 2
        self.claude_registry('resumed', 'idle', stop + .2)
        for sid in ('resumed', 'other'):
            self.admit(self.event(sid=sid), now=stop, platform='Claude')
            self.assertTrue(self.render())
        resumed, other = self.delivery.children
        self.claude_registry('resumed', 'busy', time.time())
        self.delivery.retire_resumed_banners()
        self.assertLess(resumed.wait(timeout=2), 0)
        self.assertIsNone(other.poll())
        self.assertEqual(len(self.delivery.history()), 2)

    def test_two_chats_and_distinct_turns_are_not_globally_suppressed(self):
        self.assertTrue(self.admit(now=100))
        self.assertTrue(self.admit(self.event(sid='codex-chat-b'),now=100.1))
        self.assertTrue(self.admit(self.event(turn='turn-b'),now=100.2))
        self.assertEqual(len(self.delivery.pending()),3)
        self.assertTrue(self.admit(now=100.3))
        self.assertEqual(len(self.delivery.pending()),3)

    def test_claude_fallback_is_chat_scoped_and_bounded(self):
        payload=self.event(sid='claude-a',turn='')
        self.admit(payload,now=100,platform='Claude')
        self.admit(payload,now=104,platform='Claude')
        self.assertEqual(len(self.delivery.pending()),1)
        self.admit(payload,now=106,platform='Claude')
        self.admit(self.event(sid='claude-b',turn=''),now=106,platform='Claude')
        self.assertEqual(len(self.delivery.pending()),3)

    def test_concurrent_admission_deduplicates_same_turn_atomically(self):
        def send(_):
            return MOD.Delivery(self.root).admit(self.event(), 'Codex', start_worker=False)
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            self.assertTrue(all(pool.map(send,range(12))))
        self.assertEqual(len(self.delivery.pending()),1)

    def test_no_raw_messages_or_tool_input_persist(self):
        self.admit(self.event(tool_input={'command':'SECRET_TOOL_TEXT'}))
        self.assertNotIn(b'private response',self.delivery.db_path.read_bytes())
        self.assertNotIn(b'SECRET_TOOL_TEXT',self.delivery.db_path.read_bytes())

    def test_frozen_metadata_and_one_sound_per_completion_burst(self):
        label = self.root/'producer.json'
        (self.root/'peon-label.sh').write_text('cat "$CLAUDE_PEON_DIR/producer.json"')
        label.write_text('{"platform":"Codex","project":"Demo","chat":"Original title"}')
        self.admit()
        label.write_text('{"platform":"Codex","chat":"Later title"}')
        self.admit(self.event(sid='codex-chat-b'))
        self.assertTrue(self.render())
        self.assertTrue(self.render())
        rows=self.delivery.history()
        self.assertEqual(len(rows),2)
        self.assertIn('Original title',[x['chat'] for x in rows])
        self.assertIn('Later title',[x['chat'] for x in rows])
        self.assertEqual(len(self.sounds()),1)
        self.assertEqual(self.sounds()[0][0:2],['-v','0.2'])

    def test_startup_does_not_mute_live_approval_or_explicit_question(self):
        for platform, tool, expected in [('Claude', 'AskUserQuestion', 'question'), ('Codex', 'Bash', 'permission')]:
            with self.subTest(platform=platform):
                sid = platform + '-early'
                self.admit(self.event(sid=sid, event='SessionStart'), platform=platform)
                self.admit(self.event(sid=sid, event='PermissionRequest', tool_name=tool), platform=platform)
                self.assertTrue(self.render())
                self.assertEqual(self.delivery.history()[0]['status'], expected)

    def test_permission_detail_only_exposes_a_known_action(self):
        for tool, expected in [('Bash', 'Run a command'), ('Edit', 'Edit a file'), ('ExitPlanMode', 'Review plan'),
                               ('mcp__private_workspace__secret_tool', ''), (None, '')]:
            with self.subTest(tool=tool):
                payload = self.event(event='PermissionRequest', tool_name=tool, tool_input={'command':'sensitive'})
                self.admit(payload)
                self.assertTrue(self.render())
                line = (self.root/'renders.jsonl').read_text().splitlines()[-1]
                self.assertEqual(json.loads(line)['args'][8], expected)
                self.assertNotIn('sensitive', line)
                self.assertNotIn('private_workspace', line)

    def test_paused_and_child_events_skip_title_lookups(self):
        with patch.object(self.delivery, 'labels', side_effect=AssertionError('unexpected lookup')):
            self.admit(self.event(agent_id='child'))
            (self.root/'.paused').touch()
            self.admit()
        self.assertEqual(self.delivery.pending(), [])

    def test_broken_audio_player_does_not_block_later_jobs_or_leave_files(self):
        self.admit()
        self.admit(self.event(sid='codex-chat-b'))
        self.delivery.worker([sys.executable, str(self.renderer)], [str(self.root/'missing-player')])
        self.assertEqual(len(self.delivery.history()), 2)
        self.assertEqual(self.delivery.pending(), [])
        self.assertFalse(list(self.delivery.root.glob('*.meta.json')))
        self.assertFalse(list(self.delivery.root.glob('*.ack.json')))

    def test_invalid_project_ttl_does_not_stall_other_chats(self):
        self.cfg['notification_dismiss_seconds'] = 'NaN'
        self.config()
        self.admit()
        self.assertTrue(self.render())
        row = json.loads((self.root/'renders.jsonl').read_text().splitlines()[0])
        self.assertEqual(row['args'][4], '7')

    def test_stop_retires_already_visible_approval_only_for_its_session(self):
        self.renderer.write_text(FAKE_RENDERER + '\ntime.sleep(1.5)\n')
        for sid in ('codex-a', 'codex-b'):
            self.admit(self.event(sid=sid, event='PermissionRequest'))
            self.assertTrue(self.render())
        done, waiting = self.delivery.children
        self.admit(self.event(sid='codex-a'))
        self.delivery.retire_resumed_banners()
        self.assertLess(done.wait(timeout=2), 0)
        self.assertIsNone(waiting.poll())
        self.assertEqual(len(self.delivery.history()), 2)

    def test_duplicate_stop_does_not_cancel_another_turn_approval(self):
        self.admit(self.event(turn='finished'))
        self.admit(self.event(turn='waiting', event='PermissionRequest'))
        self.admit(self.event(turn='finished'))
        self.assertEqual([(row['kind'], row['turn']) for row in self.delivery.pending()],
                         [('permission', 'waiting'), ('complete', 'finished')])

    def test_codex_answer_retires_only_the_matching_question(self):
        def question(call, event='Notification'):
            return self.event(event=event, notification_type='elicitation_dialog', question_id=call)
        self.admit(question('one'))
        self.admit(question('one'))
        self.admit(question('two'))
        self.admit(self.event(event='PermissionRequest'))
        self.assertEqual(len(self.records()), 3)
        self.assertTrue(self.admit(question('one', 'QuestionAnswered')))
        self.assertEqual([r['kind'] for r in self.records()], ['question','permission'])
        self.assertTrue(self.render())
        self.assertEqual(self.delivery.history()[0]['status'], 'question')
        self.assertNotIn('question_id', self.delivery.history()[0])
        self.assertTrue(self.render())
        self.assertEqual(self.delivery.history()[0]['status'], 'permission')
        self.admit(question('one'))
        self.assertEqual(self.records(), [])

    def test_answered_codex_question_cannot_remain_visible_or_reappear(self):
        self.renderer.write_text(FAKE_RENDERER + '\ntime.sleep(1.5)\n')
        q = self.event(event='Notification', notification_type='elicitation_dialog', question_id='current')
        self.admit(q)
        self.assertTrue(self.render())
        child, = self.delivery.children
        self.admit(dict(q, hook_event_name='QuestionAnswered'))
        self.delivery.retire_resumed_banners()
        self.assertLess(child.wait(timeout=2), 0)
        self.admit(q)
        self.assertEqual(self.records(), [])
        self.assertEqual(len(self.sounds()), 1)

    def test_late_codex_question_after_stop_is_silent(self):
        self.admit()
        self.admit(self.event(event='Notification', notification_type='elicitation_dialog', question_id='late'))
        self.assertEqual([r['kind'] for r in self.records()], ['complete'])

    def test_old_codex_question_replay_cannot_cancel_a_new_approval(self):
        q = self.event(event='Notification', notification_type='elicitation_dialog', question_id='old')
        self.admit(q)
        self.admit(self.event(event='PermissionRequest', turn='turn-b'))
        self.admit(q)
        self.assertEqual([(r['kind'], r['turn']) for r in self.delivery.pending()], [('permission','turn-b')])

    def test_priority_requests_admit_independently_with_longer_lifetime(self):
        self.admit()
        self.admit(self.event(sid='codex-chat-b',event='PermissionRequest'))
        self.admit(self.event(sid='codex-chat-b',event='PermissionRequest'))
        self.assertEqual(len(self.delivery.pending()),3)
        self.render()
        first=json.loads((self.root/'renders.jsonl').read_text().splitlines()[0])
        self.assertEqual(first['args'][4],'13')
        self.assertEqual(self.delivery.history()[0]['status'],'permission')

    def test_only_shown_styles_guide_the_next_banner_in_the_same_worker(self):
        self.admit()
        (self.root/'render-mode').write_text('stale')
        self.assertFalse(self.render())
        (self.root/'render-mode').write_text('shown')
        self.ready()
        self.assertTrue(self.render())
        for i in range(5):
            self.admit(self.event(sid='codex-other-' + str(i)))
            self.assertTrue(self.render())
        rendered = [json.loads(s)['metadata'] for s in (self.root/'renders.jsonl').read_text().splitlines()]
        self.assertNotIn('recent_styles', rendered[0])
        self.assertNotIn('recent_styles', rendered[1])
        self.assertEqual(rendered[2]['recent_styles'], {'pattern':['orbit'], 'tint':['twilight']})
        self.assertEqual(rendered[-1]['recent_styles'], {'pattern':['orbit'] * 4, 'tint':['twilight'] * 4})
        self.assertNotIn('recent_styles', json.dumps(self.delivery.history()))
        self.assertNotIn('twilight', json.dumps(self.delivery.history()))

    def test_overflow_retains_job_until_later_display(self):
        self.admit()
        (self.root/'render-mode').write_text('overflow')
        self.assertFalse(self.render())
        self.assertEqual(len(self.delivery.pending()),1)
        self.assertEqual(self.delivery.history(),[])
        self.assertFalse((self.root/'sounds.jsonl').exists())
        recovered=MOD.Delivery(self.root)
        self.addCleanup(lambda: [child.wait(timeout=3) for child in recovered.children+recovered.players])
        time.sleep(.3)  # Retry becomes eligible after the real overflow backoff.
        self.assertTrue(recovered.deliver_one([sys.executable,str(self.renderer)],[sys.executable,str(self.player)]))
        self.assertEqual(len(recovered.history()),1)

    def test_missing_and_stale_ack_do_not_create_history_or_audio(self):
        for mode in ('missing','stale'):
            with self.subTest(mode=mode):
                self.admit(self.event(turn=mode))
                (self.root/'render-mode').write_text(mode)
                self.render()
                self.assertEqual(self.delivery.history(),[])
                self.assertFalse((self.root/'sounds.jsonl').exists())

    def test_pause_after_enqueue_does_not_replay_later(self):
        self.admit()
        (self.root/'.paused').touch()
        self.assertFalse(self.render())
        self.assertEqual(self.delivery.pending(),[])
        self.assertFalse((self.root/'renders.jsonl').exists())
        (self.root/'.paused').unlink()
        self.assertFalse(self.render())

    def test_category_and_replay_silence_are_not_overflow(self):
        self.cfg['categories']={'task.complete':False}; self.config()
        self.assertTrue(self.admit())
        self.assertEqual(self.delivery.pending(),[])
        self.cfg.pop('categories'); self.config()
        self.assertFalse(self.admit(self.event(event='SessionStart'),now=100))
        self.assertTrue(self.admit(now=102))
        self.assertEqual(self.delivery.pending(),[])

    def test_compatibility_modes_delegate_without_queue(self):
        for field,value in [('desktop_notifications',False),('overlay_theme','jarvis'),
                            ('headphones_only',True),('pack_rotation',['fixture'])]:
            with self.subTest(field=field):
                old=self.cfg.get(field)
                self.cfg[field]=value; self.config()
                self.assertFalse(self.admit())
                self.assertEqual(self.delivery.pending(),[])
                if old is None:self.cfg.pop(field)
                else:self.cfg[field]=old
        self.config()

    def test_pending_requests_cancel_on_observed_later_work(self):
        self.admit(self.event(event='PermissionRequest'))
        self.admit(self.event(turn='turn-b',event='PermissionRequest'))
        self.assertEqual(len(self.delivery.pending()),1)
        self.admit(self.event(turn='turn-b'))
        self.assertEqual([x['kind'] for x in self.delivery.pending()],['complete'])

    def test_spawn_failure_after_commit_retains_ownership(self):
        with patch.object(self.delivery,'start_worker',side_effect=OSError('fixture launch failure')):
            self.assertTrue(self.delivery.admit(self.event(),'Codex'))
        self.assertEqual(len(self.delivery.pending()),1)

    def test_two_worker_launches_share_one_lease_and_drain_overflow(self):
        for n in range(6):self.admit(self.event(turn=str(n)))
        (self.root/'render-mode').write_text('overflow')
        workers=[MOD.Delivery(self.root),MOD.Delivery(self.root)]
        self.addCleanup(lambda: [child.wait(timeout=3) for worker in workers for child in worker.children+worker.players])
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results=[pool.submit(worker.worker,[sys.executable,str(self.renderer)],[sys.executable,str(self.player)]) for worker in workers]
            for result in results:result.result(timeout=10)
        self.assertEqual(len(self.delivery.history()),6)
        self.assertEqual(self.delivery.pending(),[])
        self.assertEqual(len((self.root/'renders.jsonl').read_text().splitlines()),7)
        self.assertEqual(len(self.sounds()),1)

    def test_old_display_ack_recovers_without_a_second_render(self):
        self.admit()
        row=self.delivery.pending()[0]
        token='0123456789abcdef0123456789abcdef'
        now=time.time()
        with self.delivery.database(True) as db:
            db.execute('UPDATE jobs SET attempt=?,launched=?,pid=? WHERE id=?',(token,now,123456,row['id']))
        (self.delivery.root/(token+'.ack.json')).write_text(json.dumps({'attempt':token,'pid':123456,'shown_at':now,
                                                          'display':1,'slot':0,'visible':True,'alpha':1}))
        self.assertTrue(self.render())
        self.assertEqual(len(self.delivery.history()),1)
        self.assertFalse((self.root/'renders.jsonl').exists())

    def test_waiting_for_a_crashed_worker_does_not_block_another_chat(self):
        self.admit(self.event(event='PermissionRequest'))
        with self.delivery.database(True) as db:
            db.execute('UPDATE jobs SET attempt=?,launched=?,pid=0',('c' * 32, time.time()))
        self.admit(self.event(sid='codex-other',event='PermissionRequest'))
        self.assertTrue(self.render())
        self.assertEqual([x['session_id'] for x in self.delivery.history()], ['codex-other'])
        self.assertEqual([x['sid'] for x in self.delivery.pending()], ['codex-chat-a'])
        self.assertFalse(self.render())

    def test_no_queue_writes_while_only_a_visible_banner_remains(self):
        self.delivery.children.append(subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(.25)']))
        with patch.object(self.delivery, 'deliver_one', wraps=self.delivery.deliver_one) as launch:
            self.delivery.worker()
            launch.assert_not_called()

    def test_duplicate_event_restarts_previously_unspawned_queue(self):
        self.admit()
        with patch.object(self.delivery,'start_worker') as start:
            self.assertTrue(self.delivery.admit(self.event(),'Codex'))
            start.assert_called_once()
        self.assertEqual(len(self.delivery.pending()),1)

    def test_cancelled_input_is_not_launched_after_selection(self):
        self.admit(self.event(event='PermissionRequest'))
        original=MOD.atomic_json
        def cancel_after_metadata(path,value):
            original(path,value)
            self.delivery.observe(dict(session_id='codex-chat-a',hook_event_name='UserPromptSubmit'),time.time())
        with patch.object(MOD,'atomic_json',side_effect=cancel_after_metadata):
            self.assertFalse(self.render())
        self.assertFalse((self.root/'renders.jsonl').exists())
        self.assertEqual(self.delivery.history(),[])

    def test_cancel_during_startup_terminates_only_owned_renderer(self):
        self.admit(self.event(event='PermissionRequest'))
        (self.root/'render-mode').write_text('slow')
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(self.render)
            deadline=time.monotonic()+3
            while not (self.root/'renders.jsonl').exists() and time.monotonic()<deadline:time.sleep(.01)
            self.assertTrue((self.root/'renders.jsonl').exists())
            self.delivery.observe(dict(session_id='codex-chat-a',hook_event_name='Stop'),time.time())
            self.assertFalse(future.result(timeout=3))
        self.assertEqual(self.delivery.history(),[])
        self.assertFalse((self.root/'sounds.jsonl').exists())
        self.assertTrue(all(child.wait(timeout=3)<0 for child in self.delivery.children))

    def test_pid_zero_startup_grace_accepts_delayed_ack_without_relaunch(self):
        self.admit()
        row=self.delivery.pending()[0]
        token='fedcba9876543210fedcba9876543210'
        now=time.time()
        with self.delivery.database(True) as db:
            db.execute('UPDATE jobs SET attempt=?,launched=?,pid=0 WHERE id=?',(token,now,row['id']))
        self.assertFalse(self.render(),'recent unresolved spawn must await original ACK')
        self.assertFalse((self.root/'renders.jsonl').exists())
        (self.delivery.root/(token+'.ack.json')).write_text(json.dumps({'attempt':token,'pid':123456,'shown_at':now+.2,
                                                            'display':1,'slot':0,'visible':True,'alpha':1}))
        self.assertTrue(self.render())
        self.assertEqual(len(self.delivery.history()),1)
        self.assertFalse((self.root/'renders.jsonl').exists())

    def test_failed_lookup_never_reuses_a_stale_title_or_destination(self):
        label = self.root/'.label-parts/claude-a.json'
        label.parent.mkdir()
        label.write_text('{"chat":"Old title","click_url":"claude://claude.ai/epitaxy/local_old"}')
        (self.root/'peon-label.sh').write_text('exit 1')
        self.admit(self.event(sid='claude-a'), platform='Claude')
        self.assertEqual(self.records()[0]['chat'], '')
        self.assertEqual(self.records()[0]['click_url'], '')

    def test_history_is_bounded_and_unsafe_destination_is_omitted(self):
        label = self.root/'producer.json'
        (self.root/'peon-label.sh').write_text('cat "$CLAUDE_PEON_DIR/producer.json"')
        label.write_text('{"platform":"Codex","click_url":"https://bad.example","chat":"Safe label"}')
        for n in range(22):
            self.admit(self.event(turn=str(n)))
            self.render()
        self.assertEqual(len(self.delivery.history()),20)
        self.assertTrue(all(x['chat']=='Safe label' for x in self.delivery.history()))
        self.assertTrue(all(not x['click_url'] for x in self.delivery.history()))


if __name__=='__main__':unittest.main()
