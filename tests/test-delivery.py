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
           'slot':0, 'visible':True, 'alpha':1}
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
        # Label resolution is separately exercised by test-label.py. This suite
        # freezes a controlled producer sidecar instead of reading personal state.
        source_patch=patch.object(MOD,'HERE',self.root)
        source_patch.start()
        self.addCleanup(source_patch.stop)
        self.env = patch.dict(os.environ, {'CLAUDE_PEON_DIR':str(self.root), 'TERM_PROGRAM':'',
                                         'TMUX':'', '__CFBundleIdentifier':'', 'CLAUDE_CODE_ENTRYPOINT':'',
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
        self.assertEqual([r.get('duration_seconds') for r in self.records()],[12.5,4])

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
        self.assertEqual(row,dict(sid='claude-old',generation=2,started=10,completed=20,prompt_started=0))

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
        label=self.root/'.label-parts/codex-chat-a.json'
        label.parent.mkdir()
        label.write_text('{"platform":"Codex","project":"Demo","chat":"Original title"}')
        self.admit()
        self.admit(self.event(sid='codex-chat-b'))
        label.write_text('{"platform":"Codex","chat":"Later title"}')
        self.assertTrue(self.render())
        self.assertTrue(self.render())
        rows=self.delivery.history()
        self.assertEqual(len(rows),2)
        self.assertIn('Original title',[x['chat'] for x in rows])
        self.assertEqual(len(self.sounds()),1)
        self.assertEqual(self.sounds()[0][0:2],['-v','0.2'])

    def test_priority_requests_admit_independently_with_longer_lifetime(self):
        self.admit()
        self.admit(self.event(sid='codex-chat-b',event='PermissionRequest'))
        self.admit(self.event(sid='codex-chat-b',event='PermissionRequest'))
        self.assertEqual(len(self.delivery.pending()),3)
        self.render()
        first=json.loads((self.root/'renders.jsonl').read_text().splitlines()[0])
        self.assertEqual(first['args'][4],'13')
        self.assertEqual(self.delivery.history()[0]['status'],'permission')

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

    def test_history_is_bounded_and_unsafe_destination_is_omitted(self):
        label=self.root/'.label-parts/codex-chat-a.json'; label.parent.mkdir()
        label.write_text('{"platform":"Codex","click_url":"https://bad.example","chat":"Safe label"}')
        for n in range(22):
            self.admit(self.event(turn=str(n)))
            self.render()
        self.assertEqual(len(self.delivery.history()),20)
        self.assertTrue(all(not x['click_url'] for x in self.delivery.history()))


if __name__=='__main__':unittest.main()
