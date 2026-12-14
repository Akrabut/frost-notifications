#!/usr/bin/env python3
"""Exercise real label output and sidecars with isolated session metadata."""
import json
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "peon-label.sh"
SID = "11111111-2222-4333-8444-555555555555"
DESKTOP_SID = "local_aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


class Labels(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.peon = self.home / "peon"
        self.env = dict(os.environ)
        for key in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "__CFBundleIdentifier"):
            self.env.pop(key, None)
        self.env.update(HOME=str(self.home), CLAUDE_PEON_DIR=str(self.peon),
                        PEON_SESSION_ID=SID, PEON_CWD="/repo", PEON_IDE="claude")

    def label(self):
        result = subprocess.run(["bash", str(SCRIPT)], env=self.env, text=True,
                                capture_output=True, check=True, timeout=2)
        self.assertEqual(result.stderr, "")
        sidecar = self.peon / ".label-parts" / (self.env["PEON_SESSION_ID"] + ".json")
        return result.stdout, json.loads(sidecar.read_text())

    def transcript(self, slug, records):
        path = self.home / ".claude/projects" / slug / (SID + ".jsonl")
        path.parent.mkdir(parents=True)
        path.write_text("\n".join(json.dumps(r) for r in records) + "\n")
        return path

    def desktop_session(self, desktop_id=DESKTOP_SID, **changes):
        path = self.home / "Library/Application Support/Claude/claude-code-sessions/account/org" / (desktop_id + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = dict(sessionId=desktop_id, cliSessionId=SID, cwd="/repo",
                   isArchived=False, title='Review "quoted" title')
        doc.update(changes)
        path.write_text(json.dumps(doc))

    def codex_database(self, *, named=True):
        base = self.home / "custom-codex"
        base.mkdir()
        self.env.update(CODEX_HOME=str(base), PEON_IDE="codex", PEON_SESSION_ID="codex-" + SID)
        with sqlite3.connect(base / "state_5.sqlite") as db:
            db.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, name TEXT, title TEXT)")
            db.execute("INSERT INTO threads VALUES (?, ?, ?)", (SID, "Named task" if named else None, "Private initial prompt"))

    def test_transcript_decodes_quotes_unicode_and_backslashes(self):
        self.transcript("-repo", [{"type": "custom-title", "customTitle": 'Review "quoted" Café 🚀 \\ path'}])
        _, data = self.label()
        self.assertEqual(data["chat"], 'Review "quoted" Café 🚀 \\ path')

    def test_real_record_type_and_last_title_win(self):
        self.transcript("-repo", [
            {"type": "custom-title", "customTitle": "Old"},
            {"type": "custom-title", "customTitle": "Latest"},
            {"type": "user", "customTitle": "Not a title event"},
        ])
        _, data = self.label()
        self.assertEqual(data["chat"], "Latest")

    def test_claude_worktree_slug_replaces_punctuation(self):
        self.env["PEON_CWD"] = "/repo/.claude/worktrees/example"
        self.transcript("-repo--claude-worktrees-example", [{"type": "custom-title", "customTitle": "Worktree title"}])
        _, data = self.label()
        self.assertEqual(data["chat"], "Worktree title")

    def test_claude_tail_skips_partial_and_malformed_lines(self):
        path = self.transcript("-repo", [])
        path.write_text('x' * 4_100_000 + '\nnot json\n' + json.dumps({"type": "custom-title", "customTitle": "Tail title"}) + '\n')
        _, data = self.label()
        self.assertEqual(data["chat"], "Tail title")

    def test_claude_maps_cli_id_to_existing_desktop_session(self):
        self.desktop_session()
        _, data = self.label()
        self.assertEqual(data.get("click_url"), "claude://claude.ai/epitaxy/" + DESKTOP_SID)
        self.assertEqual(data["chat"], 'Review "quoted" title')

    def test_desktop_registry_resolves_only_the_matching_chat(self):
        self.desktop_session()
        sessions = self.home / '.claude/sessions'
        sessions.mkdir(parents=True)
        pid = os.getpid()
        started = subprocess.check_output(['/bin/ps', '-p', str(pid), '-o', 'lstart='],
                                          text=True, env=dict(os.environ, LC_ALL='C', TZ='UTC')).strip()
        entry = dict(sessionId=SID, pid=pid, entrypoint='claude-desktop', kind='interactive',
                     hostSessionId=DESKTOP_SID, procStart=started)
        path = sessions / f'{pid}.json'
        path.write_text(json.dumps(entry))
        self.desktop_session('local_second', title='Duplicate')
        with patch.dict(os.environ, self.env, clear=True):
            delivery = runpy.run_path(str(SCRIPT.with_name('frost-dispatch.py')))['Delivery'](self.peon)
            def labels():
                return delivery.labels(dict(session_id=SID, cwd='/repo'), 'Claude')
            self.assertEqual(labels()['chat'], 'Review "quoted" title')
            self.assertEqual(labels()['click_url'], 'claude://claude.ai/epitaxy/' + DESKTOP_SID)
            self.assertFalse((self.peon / '.label-parts').exists())
            self.desktop_session(cliSessionId='another-chat', title='Not our chat')
            self.assertFalse(labels()['click_url'])
            self.desktop_session()
            path.write_text(json.dumps(dict(entry, procStart='stale')))
            self.assertFalse(labels()['click_url'])

    def test_claude_never_guesses_desktop_id_from_cli_id(self):
        _, data = self.label()
        self.assertFalse(data.get("click_url"))

    def test_claude_ambiguous_or_archived_session_has_no_link(self):
        self.desktop_session(isArchived=True)
        _, data = self.label()
        self.assertFalse(data.get("click_url"))
        self.desktop_session()
        self.desktop_session("local_bbbbbbbb-cccc-4ddd-8eee-ffffffffffff")
        _, data = self.label()
        self.assertFalse(data.get("click_url"))

    def test_codex_respects_codex_home_and_links_existing_thread(self):
        self.codex_database()
        _, data = self.label()
        self.assertEqual(data["chat"], "Named task")
        self.assertEqual(data.get("click_url"), "codex://threads/" + SID)

    def test_codex_unnamed_task_uses_sidebar_fallback(self):
        self.codex_database(named=False)
        _, data = self.label()
        self.assertEqual(data["chat"], "Private initial prompt")
        self.assertEqual(data.get("click_url"), "codex://threads/" + SID)

    def write_codex_description(self, descriptions):
        path = Path(self.env['CODEX_HOME']) / '.codex-global-state.json'
        path.write_text(json.dumps({'electron-persisted-atom-state':
                                  {'thread-descriptions-v1': descriptions}}))
        return path

    def test_codex_generated_description_precedes_message_when_saved_name_is_missing(self):
        self.codex_database(named=False)
        with sqlite3.connect(Path(self.env['CODEX_HOME']) / 'state_5.sqlite') as db:
            db.execute('UPDATE threads SET title=?', ("What should we decide for the release?",))
        self.write_codex_description({SID: 'Review the release checklist'})
        _, data = self.label()
        self.assertEqual(data['chat'], 'Review the release checklist')
        self.assertEqual(data['click_url'], 'codex://threads/' + SID)

    def test_current_codex_description_uses_only_the_active_owner(self):
        self.codex_database(named=False)
        self.write_codex_description({SID: 'Stale legacy title'})
        path = Path(self.env['CODEX_HOME']) / '.codex-global-state.sqlite'
        owner = 'a' * 64
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE settings(scope TEXT, key TEXT, value TEXT, PRIMARY KEY(scope,key))')
            db.executemany('INSERT INTO settings VALUES(?,?,?)', [
                ('global', 'electron-renderer-content-owner', json.dumps(owner)),
                ('electron-owner-atoms:' + owner, 'thread-descriptions-v1', json.dumps({SID: 'Current title'})),
                ('electron-owner-atoms:' + 'b' * 64, 'thread-descriptions-v1', json.dumps({SID: 'Other account'})),
            ])
        self.assertEqual(self.label()[1]['chat'], 'Current title')
        with sqlite3.connect(path) as db:
            db.execute("DELETE FROM settings WHERE scope='global'")
        self.assertEqual(self.label()[1]['chat'], 'Private initial prompt')

    def test_codex_saved_name_precedes_generated_description(self):
        self.codex_database()
        self.write_codex_description({SID: 'A generated summary of the older task'})
        _, data = self.label()
        self.assertEqual(data['chat'], 'Named task')

    def test_codex_description_is_exact_session_only_and_unknown_sessions_do_not_borrow_it(self):
        self.codex_database(named=False)
        other = '22222222-3333-4444-8555-666666666666'
        self.write_codex_description({other: 'Another chat description'})
        _, data = self.label()
        self.assertEqual(data['chat'], 'Private initial prompt')
        self.env['PEON_SESSION_ID'] = 'codex-' + other
        _, data = self.label()
        self.assertEqual(data['chat'], '')
        self.assertFalse(data.get('click_url'))

    def test_codex_missing_or_malformed_description_preserves_message_fallback(self):
        self.codex_database(named=False)
        for value in ('', ' \t ', None, {'summary': 'not a string'}, ['not a string']):
            with self.subTest(value=value):
                self.write_codex_description({SID: value})
                _, data = self.label()
                self.assertEqual(data['chat'], 'Private initial prompt')
        path = self.write_codex_description({SID: 'Description'})
        for malformed in ('{invalid', '[]', '{"electron-persisted-atom-state": []}',
                          '{"electron-persisted-atom-state":{"thread-descriptions-v1":[]}}'):
            with self.subTest(malformed=malformed):
                path.write_text(malformed)
                _, data = self.label()
                self.assertEqual(data['chat'], 'Private initial prompt')

    def test_codex_generated_description_is_bounded_and_sanitized(self):
        self.codex_database(named=False)
        self.write_codex_description({SID: 'Review [output](https://example.test/private)\n' + 'details ' * 50})
        _, data = self.label()
        self.assertEqual(data['chat'], ('Review output ' + 'details ' * 50).strip()[:200])

    def test_codex_whitespace_name_uses_bounded_sanitized_sidebar_fallback(self):
        self.codex_database()
        title = 'Review [output](https://example.test/private)\n' + 'details ' * 50
        with sqlite3.connect(Path(self.env['CODEX_HOME']) / 'state_5.sqlite') as db:
            db.execute('UPDATE threads SET name=?, title=?', (' \t ', title))
        _, data = self.label()
        self.assertEqual(data['chat'], ('Review output ' + 'details ' * 50).strip()[:200])
        self.assertNotIn('https://', data['chat'])
        self.assertNotIn('\n', data['chat'])

    def test_codex_title_only_schema_uses_sidebar_fallback(self):
        base = self.home / 'custom-codex'
        base.mkdir()
        self.env.update(CODEX_HOME=str(base), PEON_IDE='codex', PEON_SESSION_ID='codex-' + SID)
        with sqlite3.connect(base / 'state_5.sqlite') as db:
            db.execute('CREATE TABLE threads (id TEXT PRIMARY KEY, title TEXT)')
            db.execute('INSERT INTO threads VALUES (?, ?)', (SID, 'Imported chat title'))
        _, data = self.label()
        self.assertEqual(data['chat'], 'Imported chat title')
        self.assertEqual(data['click_url'], 'codex://threads/' + SID)

    def test_codex_without_any_title_is_explicitly_untitled(self):
        self.codex_database(named=False)
        with sqlite3.connect(Path(self.env['CODEX_HOME']) / 'state_5.sqlite') as db:
            db.execute('UPDATE threads SET title = ? WHERE id = ?', ('', SID))
        _, data = self.label()
        self.assertEqual(data['chat'], 'Untitled chat')
        self.assertEqual(data['project'], 'repo')
        self.assertEqual(data['click_url'], 'codex://threads/' + SID)

    def test_codex_unknown_session_cannot_borrow_another_chat_title(self):
        self.codex_database()
        self.env['PEON_SESSION_ID'] = 'codex-22222222-3333-4444-8555-666666666666'
        _, data = self.label()
        self.assertEqual(data['chat'], '')
        self.assertFalse(data.get('click_url'))

    def write_codex_context(self, **overrides):
        state = {'projectless-thread-ids': [SID],
                 'thread-project-assignments': {},
                 'thread-projectless-output-directories': {SID: self.env['PEON_CWD'] + '/outputs'}}
        state.update(overrides)
        path = Path(self.env['CODEX_HOME']) / '.codex-global-state.json'
        path.write_text(json.dumps(state))
        return path

    def test_generated_projectless_folder_has_human_context(self):
        self.codex_database()
        self.env['PEON_CWD'] = str(self.home / 'workspaces/generated-chat')
        self.write_codex_context()
        output, data = self.label()
        self.assertEqual(data['project'], 'Codex chat')
        self.assertEqual(data['chat'], 'Named task')
        self.assertEqual(data['click_url'], 'codex://threads/' + SID)
        self.assertNotIn('Codex Codex', output)

    def test_saved_project_assignment_preserves_directory_context(self):
        self.codex_database()
        self.env['PEON_CWD'] = '/real-project/we'
        self.write_codex_context(**{'thread-project-assignments': {SID: '/real-project/we'}})
        _, data = self.label()
        self.assertEqual(data['project'], 'we')

    def test_current_workspace_context_is_owner_scoped_and_checks_assignment(self):
        self.codex_database()
        self.env['PEON_CWD'] = '/generated/we'
        self.write_codex_context(**{'thread-projectless-output-directories': {}})
        with sqlite3.connect(Path(self.env['CODEX_HOME']) / '.codex-global-state.sqlite') as db:
            db.execute('CREATE TABLE settings(scope TEXT, key TEXT, value TEXT, PRIMARY KEY(scope,key))')
            key = 'electron-owner-value:thread-projectless-output-directories:'
            db.executemany("INSERT INTO settings VALUES('global',?,?)", [
                ('electron-renderer-content-owner', json.dumps('active')),
                ('projectless-thread-ids', json.dumps([SID])),
                ('thread-project-assignments', '{}'),
                (key + 'active', json.dumps({SID:'/generated/we/outputs'})),
                (key + 'other', json.dumps({SID:'/other/name/outputs'})),
            ])
            db.commit()
            self.assertEqual(self.label()[1]['project'], 'Codex chat')
            self.env['PEON_CWD'] = '/other/name'
            self.assertEqual(self.label()[1]['project'], 'name')
            self.env['PEON_CWD'] = '/generated/we'
            db.execute("UPDATE settings SET value=? WHERE key='thread-project-assignments'",
                       (json.dumps({SID: {'path':'/generated/we'}}),))
            db.commit()
            self.assertEqual(self.label()[1]['project'], 'we')

    def test_unrelated_directory_is_not_renamed_by_projectless_flag(self):
        self.codex_database()
        self.env['PEON_CWD'] = '/repo/sample-app'
        self.write_codex_context(**{'thread-projectless-output-directories': {SID: '/generated/we/outputs'}})
        _, data = self.label()
        self.assertEqual(data['project'], 'sample-app')

    def test_unreadable_project_context_keeps_existing_label(self):
        self.codex_database()
        self.write_codex_context().write_text('{invalid')
        _, data = self.label()
        self.assertEqual(data['project'], 'repo')
        self.assertEqual(data['chat'], 'Named task')

    def test_codex_recovers_missing_working_directory(self):
        self.codex_database()
        with sqlite3.connect(Path(self.env['CODEX_HOME']) / 'state_5.sqlite') as db:
            db.execute('ALTER TABLE threads ADD COLUMN cwd TEXT')
            db.execute('UPDATE threads SET cwd = ?', ('/repo/sample-app',))
        self.env['PEON_CWD'] = '/'
        _, data = self.label()
        self.assertEqual(data['project'], 'sample-app')
        self.assertEqual(data['chat'], 'Named task')

    def test_codex_explicit_directory_overrides_saved_directory(self):
        self.codex_database()
        with sqlite3.connect(Path(self.env['CODEX_HOME']) / 'state_5.sqlite') as db:
            db.execute('ALTER TABLE threads ADD COLUMN cwd TEXT')
            db.execute('UPDATE threads SET cwd = ?', ('/repo/old-project',))
        self.env['PEON_CWD'] = '/repo/current-project'
        _, data = self.label()
        self.assertEqual(data['project'], 'current-project')

    def test_codex_identity_wins_over_startup_ide(self):
        self.codex_database()
        self.env['PEON_IDE'] = 'startup'
        _, data = self.label()
        self.assertEqual(data['platform'], 'Codex')
        self.assertEqual(data['chat'], 'Named task')

    def test_codex_unknown_thread_has_no_link(self):
        self.env.update(PEON_IDE="codex", PEON_SESSION_ID="codex-" + SID)
        _, data = self.label()
        self.assertFalse(data.get("click_url"))


if __name__ == "__main__":
    unittest.main()
