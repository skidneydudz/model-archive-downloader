import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

try:
    import tkinter as tk
except ImportError as error:
    raise unittest.SkipTest("Tkinter is unavailable on this Python installation") from error

from gui import ArchiveWindow


MODELS = [
    {"name": "First", "sources": [{"repo": "example/first", "gated": False}]},
    {"name": "Second", "sources": [{"repo": "example/second", "gated": "manual"}]},
]


class GuiTest(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        self.root.withdraw()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.root.destroy)
        self.folder = Path(self.tmp.name)
        self.worker = self.folder / "test_worker.py"
        self.catalog = self.folder / "catalog.json"
        self.catalog.write_text(json.dumps({"version": 1, "models": MODELS}), encoding="utf-8")
        self.gui = ArchiveWindow(self.root, MODELS, self.worker, self.catalog)
        self.addCleanup(lambda: self.root.after_cancel(self.gui.poll_id))
        self.gui.dest.set(str(self.folder / "folder with spaces"))

    def wait_for_child(self):
        self.wait_until(lambda: self.gui.process is None)

    def wait_until(self, condition):
        deadline = time.monotonic() + 8
        while not condition() and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.015)
        self.assertTrue(condition())

    def test_search_and_select_shown_preserves_hidden_selections(self):
        self.gui.filter_text.set("example/second")
        self.gui.select_button.invoke()
        self.assertEqual(self.gui.selection_text.get(), "1 of 2 selected")
        self.gui.filter_text.set("First")
        self.gui.select_button.invoke()
        self.gui.clear_button.invoke()
        self.gui.switch("Selected")
        self.assertEqual([row.model["name"] for row in self.gui.visible], ["Second"])
        self.assertEqual(self.gui.filter_text.get(), "")
        self.gui.clear_button.invoke()
        self.assertEqual(self.gui.visible, [])

    def test_account_tab_separates_private_choices_and_uses_pipe_for_mixed_queue(self):
        self.worker.write_text(
            "import json, os, sys\n"
            "def send(**event): print(json.dumps(event), flush=True)\n"
            "assert 'owner/private-model' not in str(sys.argv)\n"
            "assert 'example-login' not in str(sys.argv)\n"
            "assert os.environ['HF_TOKEN']=='example-login'\n"
            "if '--account' in sys.argv:\n"
            " private=dict(name='owner/private-model',sources=[dict(repo='owner/private-model',"
            "private=True,commit='a'*40,size_bytes=100)])\n"
            " send(type='account',author='owner',models=[private],matched=['First'],skipped=0)\n"
            "else:\n"
            " assert '--session' in sys.argv and '--all' not in sys.argv\n"
            " payload=input()\n"
            " assert 'example-login' not in payload\n"
            " data=json.loads(payload)\n"
            " assert data['selected']==['First','owner/private-model']\n"
            " assert [m['name'] for m in data['models']]==['owner/private-model']\n"
            " send(type='progress',model='First',total=10,downloaded=5)\n"
            " assert input()=='pause'\n"
            " send(type='control',state='paused')\n"
            " assert input()=='resume'\n"
            " for name in data['selected']: send(type='complete',model=name)\n", encoding="utf-8")
        original = self.catalog.read_bytes()
        self.gui.token.set("example-login")
        self.gui.switch("My models")
        self.gui.account_button.invoke()
        self.wait_for_child()
        self.assertEqual(self.gui.account_names, {"First", "owner/private-model"})
        private = self.gui.rows["owner/private-model"]
        self.assertEqual(private.state.get(), "Private")
        self.gui.switch("Catalogue")
        self.assertEqual(self.gui.clear_button["text"], "Clear shown")
        self.gui.select_all(True)
        self.assertFalse(private.checked.get())
        self.gui.select_all(False)
        self.gui.switch("My models")
        self.gui.select_all(True)
        self.gui.switch("Selected")
        self.assertEqual(len(self.gui.visible), 2)
        self.assertIn("1 private", self.gui.aggregate["text"])
        self.gui.start("download")
        worker = self.gui.process
        self.addCleanup(lambda: worker.kill() if worker.poll() is None else None)
        self.wait_until(lambda: self.gui.rows["First"].state.get() == "Downloading")
        self.gui.pause_button.invoke()
        self.wait_until(lambda: self.gui.control_state == "paused")
        self.gui.pause_button.invoke()
        self.wait_for_child()
        self.assertEqual(private.state.get(), "Verified")
        self.gui.show_details(private)
        dialog = next(w for w in private.frame.winfo_children() if isinstance(w, tk.Toplevel))
        self.gui.show_access()
        self.gui.forget_button.invoke()
        self.assertFalse(dialog.winfo_exists())
        self.assertEqual(private.checked.trace_info(), [])
        self.assertEqual(private.state.trace_info(), [])
        self.assertEqual(self.gui.token.get(), "")
        self.assertEqual(set(self.gui.rows), {"First", "Second"})
        self.assertEqual(self.gui.active, ["First"])
        self.assertEqual(self.gui.account_names, set())
        self.assertEqual(self.catalog.read_bytes(), original)

    def test_account_access_failure_offers_login_without_disclosing_token(self):
        self.worker.write_text(
            "import json,os,sys\n"
            "print(json.dumps(dict(type='error',message='Check token '+os.environ['HF_TOKEN'])))\n"
            "sys.exit(1)\n", encoding="utf-8")
        self.gui.token.set("fake-secret")
        self.gui.load_account()
        self.wait_for_child()
        self.assertIn("Check token", self.gui.notice.get())
        self.assertNotIn("fake-secret", self.gui.notice.get())
        self.assertTrue(self.gui.gate_window.winfo_exists())
        self.assertTrue(self.gui.account_load_button.instate(["!disabled"]))
        self.assertEqual(self.gui.account_names, set())

    def test_account_refresh_drops_replaced_revisions_and_keeps_identical_ones(self):
        def result(commit):
            return {"author": "owner", "matched": [], "models": [
                {"name": "owner/example", "sources": [{"repo": "owner/example", "private": True,
                                                        "commit": commit}]}]}
        self.gui.replace_account(result("1" * 40))
        self.gui.select_all(True)
        self.gui.replace_account(result("1" * 40))
        self.assertTrue(self.gui.rows["owner/example"].checked.get())
        self.gui.replace_account(result("2" * 40))
        self.assertFalse(self.gui.rows["owner/example"].checked.get())

    def test_junction_shows_resolved_drive_plan_only_on_checked_folder(self):
        storage = self.gui.storage
        alias = self.folder / "junction"
        actual = self.folder / "target"
        storage.add_path(alias)
        storage.populate(storage.version, {alias: None, actual: None}, {alias: actual})
        storage.show_plan([{"roots": [str(actual)], "assigned": 1024, "free": 4096}])
        self.assertEqual(storage.rows[alias].assigned, 1024)
        self.assertEqual(storage.rows[actual].assigned, 0)

    def test_drive_selection_plan_jobs_and_new_destination_invalidation(self):
        self.worker.write_text(
            "import json,sys\n"
            "args=sys.argv\n"
            "paths=[args[i+1] for i,x in enumerate(args) if x=='--destination']\n"
            "assert len(paths)==2 and 'folder with spaces' in paths[0] and 'second folder' in paths[1]\n"
            "assert args[args.index('--jobs')+1]=='4'\n"
            "def send(**k): print(json.dumps(k),flush=True)\n"
            "send(type='storage',volumes=[dict(roots=[p],free=500,assigned=100) for p in paths])\n"
            "send(type='placement',model='First',destinations=[paths[1]],total=100,remaining=100)\n"
            "send(type='complete',model='First',total=100,downloaded=0,remaining=100)\n"
            "send(type='summary',total=100,remaining=100,free=1000,fits=True)\n", encoding="utf-8")
        self.gui.storage.add_typed()
        second = self.folder / "second folder"
        self.gui.storage.add_path(second)
        self.gui.jobs.set(4)
        self.gui.rows["First"].selector.invoke()
        self.gui.start("plan")
        self.assertTrue(self.gui.storage.rows[second].button.instate(["disabled"]))
        self.wait_for_child()
        row = self.gui.rows["First"]
        self.assertEqual(row.state.get(), "Planned")
        self.assertEqual(row.locations, [str(second)])
        self.assertEqual(self.gui.storage.rows[second].assigned, 100)
        self.gui.storage.rows[second].button.invoke()
        self.assertEqual(row.locations, [])
        self.assertEqual(self.gui.storage.rows[second].assigned, 0)
        self.assertEqual(self.gui.storage.destinations(), [self.folder / "folder with spaces"])
        self.assertFalse(second.exists())


    def test_tick_pause_and_resume_preserve_worker_selection_and_progress(self):
        self.worker.write_text(
            "import json, sys\n"
            "args = sys.argv[1:]\n"
            "assert '--interactive-control' in args and '--all' not in args\n"
            "assert [args[i+1] for i,x in enumerate(args) if x=='--model'] == ['First']\n"
            "def emit(**event): print(json.dumps(event), flush=True)\n"
            "emit(type='progress', model='First', phase='verifying', downloaded=40, total=100, speed=10)\n"
            "assert input() == 'pause'\n"
            "emit(type='control', state='pausing')\n"
            "emit(type='control', state='paused')\n"
            "assert input() == 'resume'\n"
            "emit(type='control', state='running')\n"
            "emit(type='complete', model='First', downloaded=100, total=100, message='Verified')\n",
            encoding="utf-8",
        )
        self.gui.select_button.invoke()
        self.assertEqual(self.gui.selection_text.get(), "2 of 2 selected")
        self.gui.clear_button.invoke()
        self.assertEqual(self.gui.selection_text.get(), "0 of 2 selected")
        row = self.gui.rows["First"]
        row.selector.invoke()
        self.assertEqual(self.gui.selection_text.get(), "1 of 2 selected")
        self.gui.start("download")
        worker = self.gui.process
        self.addCleanup(lambda: worker.kill() if worker.poll() is None else None)
        self.wait_until(lambda: row.state.get() == "Verifying")
        self.gui.pause_button.invoke()
        self.wait_until(lambda: self.gui.control_state == "paused")
        self.assertEqual(row.state.get(), "Paused")
        self.assertEqual(row.percent.get(), "40.0%")
        self.assertEqual(row.speed.get(), "0 B/s")
        self.assertEqual(self.gui.pause_button["text"], "Resume")
        self.assertTrue(self.gui.path_entry.instate(["disabled"]))
        self.gui.select_button.invoke()
        self.gui.rows["Second"].selector.invoke()
        self.assertEqual(self.gui.selection_text.get(), "1 of 2 selected")
        self.gui.pause_button.invoke()
        self.assertIs(self.gui.process, worker)
        self.wait_for_child()
        self.assertEqual(row.state.get(), "Verified")
        self.assertEqual(self.gui.rows["Second"].state.get(), "Gated")
        self.assertTrue(self.gui.pause_button.instate(["disabled"]))
        self.assertFalse(self.gui.path_entry.instate(["disabled"]))

    def test_stop_while_paused_leaves_job_stopped(self):
        self.worker.write_text(
            "import json\n"
            "assert input() == 'pause'\n"
            "print(json.dumps({'type':'control', 'state':'paused'}), flush=True)\n"
            "input()\n",
            encoding="utf-8",
        )
        self.gui.select_all(True)
        self.gui.start("download")
        worker = self.gui.process
        self.addCleanup(lambda: worker.kill() if worker.poll() is None else None)
        self.gui.pause_button.invoke()
        self.wait_until(lambda: self.gui.control_state == "paused")
        self.gui.stop.invoke()
        self.wait_for_child()
        self.assertTrue(self.gui.pause_button.instate(["disabled"]))
        self.assertTrue(all(row.state.get() == "Stopped" for row in self.gui.rows.values()))

    def test_progress_shows_percentage_speed_remaining_and_phase(self):
        self.gui.action = "download"
        self.gui.handle({"type": "progress", "model": "First", "phase": "downloading",
                         "downloaded": 250_000, "total": 1_000_000, "speed": 80_000})
        row = self.gui.rows["First"]
        self.assertEqual(row.percent.get(), "25.0%")
        self.assertEqual(row.remaining.get(), "750.00 KB")
        self.assertEqual(row.speed.get(), "80.00 KB/s")
        self.assertEqual(row.state.get(), "Downloading")
        self.gui.handle({"type": "progress", "model": "First", "phase": "verifying"})
        self.assertEqual(row.state.get(), "Verifying")

    def test_partial_plan_keeps_space_summary_and_failure(self):
        self.gui.active = ["First", "Second"]
        self.gui.action = "plan"
        self.gui.handle({"type": "error", "model": "First", "message": "Network timeout"})
        self.gui.handle({"type": "complete", "model": "Second", "message": "Planned",
                         "downloaded": 120, "total": 150})
        self.gui.handle({"type": "summary", "model": "", "message": "Partial estimate. 30 bytes needed."})
        self.gui.finish(1)
        self.assertIn("30 bytes needed", self.gui.notice.get())
        self.assertIn("Network timeout", self.gui.notice.get())
        self.assertEqual(self.gui.rows["Second"].percent.get(), "80.0%")

    def test_human_readable_partial_space_and_gated_badge(self):
        self.assertEqual(self.gui.rows["Second"].state.get(), "Gated")
        self.assertEqual(self.gui.rows["First"].state.get(), "Ready")
        self.gui.action = "plan"
        self.gui.handle({"type": "summary", "action": "plan", "message": "bytes", "partial": True,
                         "fits": False, "total": 14_820_000_000_000, "remaining": 13_600_000_000_000,
                         "free": 11_000_000_000_000})
        self.gui.finish(1)
        notice = self.gui.notice.get()
        for text in ("Partial inventory", "14.82 TB selected", "13.60 TB to download",
                     "11.00 TB free", "needs more space"):
            self.assertIn(text, notice)

    def test_queue_retries_once_after_public_work_finishes(self):
        self.worker.write_text(
            "import json, os, sys, time\n"
            "from pathlib import Path\n"
            "base = Path(__file__).parent\n"
            "def emit(**k): print(json.dumps(k), flush=True)\n"
            "if '--all' in sys.argv:\n"
            " emit(type='access', model='Second', repo='example/second', message='Approval needed')\n"
            " for i in range(300):\n"
            "  if (base/'continue').exists(): break\n"
            "  time.sleep(.01)\n"
            " emit(type='complete', model='First', message='Verified')\n"
            "else:\n"
            " assert os.environ['HF_TOKEN'] == 'updated-fixture'\n"
            " assert sys.argv[sys.argv.index('--model')+1] == 'Second'\n"
            " with (base/'retries').open('a') as s: s.write('r')\n"
            " emit(type='access', model='Second', repo='example/second', message='Still awaiting approval')\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )
        self.gui.select_all(True)
        self.gui.start("download")
        first_process = self.gui.process
        deadline = time.monotonic() + 3
        while not self.gui.gates and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.01)
        self.assertIn("Second", self.gui.gates)
        self.gui.retry()
        self.gui.retry()
        self.assertIs(self.gui.process, first_process)
        self.assertEqual(self.gui.pending_retry, ["Second"])
        self.gui.token.set("updated-fixture")
        (self.folder / "continue").touch()
        self.wait_for_child()
        self.assertEqual((self.folder / "retries").read_text(), "r")
        self.assertEqual(self.gui.rows["First"].state.get(), "Verified")
        self.assertEqual(self.gui.rows["Second"].state.get(), "Access needed")
        self.assertFalse(self.gui.pending_retry)
        self.assertFalse(self.gui.retry_button.instate(["disabled"]))

    def test_gate_prompt_token_and_retry_only_gated_model(self):
        # A real subprocess exercises argument quoting, secret transport and JSON lines.
        self.worker.write_text(
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "argv = sys.argv[1:]\n"
            "def emit(**k): print(json.dumps(k), flush=True)\n"
            "assert argv[0] == 'download' and '--json-events' in argv\n"
            "assert 'session-only-test' not in argv\n"
            "assert Path(argv[argv.index('--destination')+1]).name == 'folder with spaces'\n"
            "assert Path(argv[argv.index('--catalog')+1]).is_file()\n"
            "if '--all' in argv:\n"
            " emit(type='complete', model='First', message='Finished')\n"
            " emit(type='access', model='Second', repo='example/second', message='Read token required')\n"
            " sys.exit(1)\n"
            "assert argv[argv.index('--model')+1] == 'Second'\n"
            "assert os.environ['HF_TOKEN'] == 'session-only-test'\n"
            "emit(type='complete', model='Second', message='Verified')\n",
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"HF_TOKEN": ""}), patch("gui.webbrowser.open") as browser:
            self.gui.select_all(True)
            self.gui.start("download")
            self.wait_for_child()
            self.assertEqual(self.gui.rows["First"].state.get(), "Verified")
            self.assertEqual(self.gui.rows["Second"].state.get(), "Access needed")
            self.assertTrue(self.gui.gate_window.winfo_exists())
            browser.assert_not_called()
            self.gui.token.set("session-only-test")
            self.gui.retry()
            self.wait_for_child()
            self.assertEqual(self.gui.rows["Second"].state.get(), "Verified")
            self.assertFalse(self.gui.gates)
            self.assertEqual(os.environ["HF_TOKEN"], "")


if __name__ == "__main__":
    unittest.main()
