"""A concurrent editor update must survive a failed scraper push."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PushRecovery(unittest.TestCase):
    def test_push_race_merges_stories_and_renders_only_during_recovery(self):
        self._race(editor_touches_build=True)

    def test_unrelated_commit_on_main_is_stacked_without_a_rebuild(self):
        self._race(editor_touches_build=False)

    def test_new_manual_article_on_main_is_stacked_without_a_rebuild(self):
        # 9 Nov 2026: a new manual article is published by its own run
        # (publish.yml), so the scrape stacks on it instead of rebuilding.
        self._race(editor_touches_build=False, manual_article=True)

    def test_burst_of_publishes_is_outlasted_within_the_recovery_budget(self):
        # 30 Nov 2026: canonical publishes beat two ~7-minute rebuilds in a row
        # and the run went red; with a recovery budget the third rebuild wins.
        result = self._race(editor_touches_build=True, keeps_moving=2, budget='600')
        self.assertIn('recovery 3,', result.stdout)

    def test_without_a_budget_two_lost_rebuilds_still_fail_loudly(self):
        result = self._race(editor_touches_build=True, keeps_moving=2, budget=None, expect_success=False)
        self.assertIn('Could not publish after 2 race-safe rebuild attempt(s)', result.stderr)

    def _race(self, editor_touches_build, manual_article=False, keeps_moving=0, budget=None, expect_success=True):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            remote, local, editor = [root / name for name in ('remote.git', 'local', 'editor')]
            def git(*args, cwd=None):
                return subprocess.check_output(['git', *args], cwd=cwd, stderr=subprocess.STDOUT, text=True)
            git('init', '--bare', str(remote))
            git('clone', str(remote), str(local))
            git('checkout', '-b', 'main', cwd=local)
            for name in ('user.name', 'user.email'):
                git('config', name, 'test' if name.endswith('name') else 'test@example.org', cwd=local)
            script = (ROOT / 'scraper/publish_newsroom_snapshot.sh').read_text()
            # Populate every staged path so missing optional fixture files do
            # not obscure the push-race behavior under test.
            import re
            stage = script.split('stage_newsroom() {', 1)[1].split('finalise_cards_policy()', 1)[0]
            # The staging list is a bash array since 24 Oct 2026 (only paths
            # that exist are added).
            paths = re.search(r'local paths=\((.*?)\)', stage, re.S).group(1).split()
            for name in paths:
                path = local / name
                if name in {'manual_articles.d','assets/img/cards','articles','wards/','news/'}:
                    path.mkdir(parents=True, exist_ok=True)
                    (path / '.keep').write_text('fixture')
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text('[]' if name.endswith('.json') else 'fixture')
            (local / 'scraper').mkdir(exist_ok=True)
            (local / 'scraper/publish_newsroom_snapshot.sh').write_text(script)
            (local / 'story_blocklist.json').write_text('{}')
            git('add', '.', cwd=local)
            git('commit', '-m', 'base', cwd=local)
            git('push', '-u', 'origin', 'main', cwd=local)
            git('clone', '--branch', 'main', str(remote), str(editor))
            git('config', 'user.name', 'editor', cwd=editor)
            git('config', 'user.email', 'editor@example.org', cwd=editor)
            existing = {'id':'editor-story','slug':'editor-story','title':'Queen’s Drive homes approved',
                        'content_html':'<p>New homes in Kirkholt.</p>', 'editorial_lock':True,
                        'source_url':'https://example.org/editor', 'published_at':'2026-10-14T10:00:00Z'}
            if editor_touches_build:
                (editor / 'articles.json').write_text(json.dumps([existing]))
                git('add', 'articles.json', cwd=editor)
            elif manual_article:
                (editor / 'manual_articles.d/2026-11-09-new-comment-piece.json').write_text(json.dumps(existing))
                git('add', 'manual_articles.d/2026-11-09-new-comment-piece.json', cwd=editor)
            else:
                (editor / 'reports').mkdir(exist_ok=True)
                (editor / 'reports/email_submission_state.json').write_text('{"submissions": []}')
                git('add', 'reports/email_submission_state.json', cwd=editor)
            git('commit', '-m', 'concurrent editor story', cwd=editor)
            git('push', 'origin', 'main', cwd=editor)
            incoming = {'id':'scraper-story','slug':'scraper-story','title':'Littleborough cricket club wins match',
                        'content_html':'<p>Local cricket match report.</p>',
                        'source_url':'https://example.org/scraper', 'published_at':'2026-10-14T11:00:00Z'}
            (local / 'articles.json').write_text(json.dumps([incoming]))
            binary = root / 'bin'; binary.mkdir()
            calls = root / 'calls.jsonl'
            shim = binary / 'python'
            shim.write_text('#!' + sys.executable + '\n' +
                'import json,os,subprocess,sys\n' +
                'with open(os.environ["CALLS"],"a") as f:f.write(json.dumps(sys.argv[1:])+"\\n")\n' +
                'if sys.argv[1:2]==["scraper/content_hygiene.py"]:\n' +
                ' open("story_blocklist.json","a").write(" ")\n' +  # build leaves an unstaged edit, as in production
                'if sys.argv[1:2]==["scraper/generate_archive.py"] and os.environ.get("EDITOR_DIR"):\n' +
                ' n=sum(1 for l in open(os.environ["CALLS"]) if "generate_archive.py" in l)\n' +
                ' if n<=int(os.environ.get("KEEPS_MOVING","0")):\n' +
                '  d=os.environ["EDITOR_DIR"]\n' +
                '  subprocess.check_call(["git","pull","-q","origin","main"],cwd=d)\n' +
                '  open(os.path.join(d,"archive-index.json"),"w").write(json.dumps({"publish":n}))\n' +
                '  subprocess.check_call(["git","commit","-qam","canonical publish %d"%n],cwd=d)\n' +
                '  subprocess.check_call(["git","push","-q","origin","main"],cwd=d)\n' +
                'if sys.argv[1:2]==["scraper/merge_feeds.py"]:\n' +
                ' sys.exit(subprocess.call([sys.executable,os.environ["MERGER"],*sys.argv[2:]]))\n')
            shim.chmod(0o755)
            env={**os.environ,'PATH':str(binary)+os.pathsep+os.environ['PATH'],
                 'CALLS':str(calls),'MERGER':str(ROOT/'scraper/merge_feeds.py'),
                 'GITHUB_REF_NAME':'main','GITHUB_OUTPUT':str(root/'output'),
                 'EDITOR_DIR':str(editor),'KEEPS_MOVING':str(keeps_moving)}
            env.pop('PUSH_RECOVERY_BUDGET_SECONDS', None)
            if budget is not None:
                env['PUSH_RECOVERY_BUDGET_SECONDS'] = budget
            result=subprocess.run(['bash','scraper/publish_newsroom_snapshot.sh'],cwd=local,env=env,text=True,capture_output=True)
            if not expect_success:
                self.assertNotEqual(result.returncode,0,result.stdout+result.stderr)
                return result
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            published=json.loads(git('--git-dir',str(remote),'show','main:articles.json'))
            commands=[json.loads(line) for line in calls.read_text().splitlines()]
            renders=[c for c in commands if any('render_main' in arg or 'generate_newspaper_pages.py' in arg for arg in c)]
            if editor_touches_build:
                self.assertEqual({r['slug'] for r in published},{'editor-story','scraper-story'})
                self.assertTrue(next(r for r in published if r['slug']=='editor-story')['editorial_lock'])
                self.assertEqual(len(renders),keeps_moving+1,commands)
            else:
                # Stacked: this run's build pushed as-is on top of the editor's
                # commit, with no rebuild, and the editor's file survives.
                self.assertEqual({r['slug'] for r in published},{'scraper-story'})
                self.assertEqual(renders,[],commands)
                self.assertNotIn(['scraper/merge_feeds.py'], [c[:1] for c in commands])
                if manual_article:
                    self.assertEqual(json.loads(git('--git-dir',str(remote),'show',
                                     'main:manual_articles.d/2026-11-09-new-comment-piece.json'))['slug'], 'editor-story')
                else:
                    self.assertEqual(git('--git-dir',str(remote),'show','main:reports/email_submission_state.json'),'{"submissions": []}')
                self.assertIn('stacking this commit on top', result.stdout)
            self.assertIn('published=true',(root/'output').read_text())
            return result


if __name__ == '__main__':
    unittest.main()
