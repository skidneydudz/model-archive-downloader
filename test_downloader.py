import contextlib
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import archive
import downloader
import hub
import storage_plan


COMMIT = "a" * 40


class Response(io.BytesIO):
    def __init__(self, content, offset):
        super().__init__(content[offset:])
        self.status = 206 if offset else 200
        self.headers = {"Content-Length": str(len(content)-offset)}
        if offset:
            self.headers["Content-Range"] = f"bytes {offset}-{len(content)-1}/{len(content)}"


class PublicDownloaderTests(unittest.TestCase):
    def setUp(self):
        # A deeply nested system temp directory can put selected-file fixtures over MAX_PATH.
        temp = self.enterContext(tempfile.TemporaryDirectory(dir=archive._archive_root(tempfile.gettempdir())))
        self.base = Path(temp)
        self.dest = self.base / "chosen archive"
        self.catalog = self.base / "catalog.json"
        self.payload = {
            "maker/wan": {"hi.gguf": b"H"*14, "lo.gguf": b"L"*8, "vae.bin": b"V"*4},
            "maker/common": {"encoder.bin": b"E"*6, "card.txt": b"c"},
            "maker/gated": {"weights.bin": b"g"*12},
        }
        self.looked_up, self.transfers = [], []
        self.enterContext(patch.object(hub, "resolve_snapshot", side_effect=self.resolve))
        self.enterContext(patch.object(hub, "open_file", side_effect=self.stream))
        self.enterContext(patch.object(downloader, "check_gate", side_effect=self.access))
        self.set_catalog([
            self.model("High", self.source("maker/wan", ["hi.gguf","vae.bin"]),
                       self.source("maker/common", ["encoder.bin"])),
            self.model("Low", self.source("maker/wan", ["vae.bin","lo.gguf"]),
                       self.source("maker/common", ["encoder.bin"])),
            self.model("Gated", self.source("maker/gated", gate="manual")),
            self.model("Complete", self.source("maker/common")),
        ])

    @staticmethod
    def model(name, *sources):
        return {"name":name, "sources":list(sources)}

    @staticmethod
    def source(repo, files=None, gate=False):
        s = {"repo":repo,"commit":COMMIT,"gated":gate,"url":"https://huggingface.co/"+repo}
        if files is not None:
            s["files"] = files
        return s

    def set_catalog(self, models):
        self.catalog.write_text(json.dumps({"version":1,"models":models}), encoding="utf-8")

    def resolve(self, repo, commit):
        self.looked_up.append((repo,commit))
        return hub.HubSnapshot(repo, commit, tuple(hub.HubFile(p,len(b),"sha256",hashlib.sha256(b).hexdigest())
                                                  for p,b in self.payload[repo].items()))

    def stream(self, snap, file, offset=0):
        self.transfers.append((snap.repo_id,file.path,offset))
        return Response(self.payload[snap.repo_id][file.path],offset)

    def access(self, source):
        if source.repo == "maker/gated":
            raise hub.HubError("Publisher approval pending",403)

    def invoke(self, action, *selection, jobs=1):
        args = ["--catalog",str(self.catalog), action,"--json-events","--destination",str(self.dest),
                "--jobs",str(jobs), *selection]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = downloader.main(args)
        return code, [json.loads(line) for line in buf.getvalue().splitlines()]

    def test_plan_scopes_revisions_and_deduplicates_sources(self):
        result, events = self.invoke("plan","--model","high","--model","LOW")
        self.assertEqual(result,0)
        self.assertCountEqual(self.looked_up,[("maker/wan",COMMIT),("maker/common",COMMIT)])
        self.assertFalse(self.dest.exists())
        plans = [e for e in events if e["type"]=="complete"]
        self.assertEqual([(e["model"],e["total"]) for e in plans],[("Low",18),("High",24)])
        summary = events[-1]
        # The common encoder is stored once. The two subsets each include a VAE.
        self.assertEqual((summary["type"],summary["total"],summary["remaining"]),("summary",36,36))
        self.assertGreater(summary["free"],0)
        self.assertFalse(summary["partial"])
        self.assertFalse(self.transfers)

    def test_two_drives_preview_download_and_offline_verify_shared_files(self):
        second = self.base / "second drive"
        selection = ("--destination", str(second), "--model", "High", "--model", "Low", "--model", "Complete")
        capacity = {self.dest: 25, second: 18}

        def probe(path):
            return path, capacity[path] + archive.RESERVE_BYTES

        with patch.object(storage_plan, "probe_volume", side_effect=probe):
            code, preview = self.invoke("plan", *selection)
            self.assertEqual(code, 0, preview)
            volumes = next(e["volumes"] for e in preview if e["type"] == "storage")
            self.assertEqual([v["assigned"] for v in volumes], [25, 18])
            self.assertFalse(self.dest.exists() or second.exists())
            self.assertEqual(preview[-1]["remaining"], 43)
            code, transfers = self.invoke("download", *selection, jobs=2)
            self.assertEqual(code, 0, transfers)
            self.assertEqual(len(list(self.dest.rglob("manifest.json"))), 3)
            self.assertEqual(len(list(second.rglob("manifest.json"))), 1)
            self.looked_up.clear()
            code, verified = self.invoke("verify", *selection)
            self.assertEqual(code, 0, verified)
            self.assertFalse(self.looked_up)
            for events in (preview, transfers, verified):
                placements = {e["model"]: e["destinations"] for e in events if e["type"] == "placement"}
                primary = storage_plan.display_path(self.dest)
                self.assertEqual(placements["Complete"], [primary])
                self.assertEqual(placements["Low"], [primary])
                self.assertCountEqual(placements["High"], [primary, storage_plan.display_path(second)])

    def test_same_filesystem_capacity_once_and_no_transfer_if_too_small(self):
        other = self.base / "another folder"
        selection = ("--destination", str(other), "--destination", str(self.dest),
                     "--model", "Low", "--model", "Complete")
        free = archive.RESERVE_BYTES + 20
        with patch.object(storage_plan, "probe_volume", return_value=(1, free)):
            code, preview = self.invoke("plan", *selection)
            self.assertEqual(code, 1)
            self.assertEqual(preview[-1]["free"], free)
            self.assertFalse(preview[-1]["fits"])
            self.assertEqual(preview[-1]["remaining"], 25)
            self.assertEqual(self.invoke("download", *selection)[0], 1)
        self.assertFalse(self.dest.exists() or other.exists())
        self.assertFalse(self.transfers)

    def test_fresh_multisource_model_requires_one_drive(self):
        selection = ("--destination", str(self.base / "other"), "--model", "High")
        with patch.object(storage_plan, "probe_volume", side_effect=lambda path: (path, archive.RESERVE_BYTES + 20)):
            code, events = self.invoke("download", *selection)
        self.assertEqual(code, 1)
        self.assertIn("single drive", events[-1]["message"])
        self.assertFalse(self.transfers)

    def test_planner_recovers_when_both_greedy_orders_strand_space(self):
        # Two 12-byte slots fit 6+4+2 and 5+3+2+2. Both greedy plans leave 1 byte per drive.
        models = []
        for index, length in enumerate((6, 5, 4, 3, 2, 2, 2)):
            repo = f"lab/release{index}"
            self.payload[repo] = {"weights": b"W" * length}
            models.append(self.model(f"Example {index}", self.source(repo)))
        self.set_catalog(models)
        with patch.object(storage_plan, "probe_volume", side_effect=lambda path: (path, archive.RESERVE_BYTES + 12)):
            code, events = self.invoke("plan", "--all", "--destination", str(self.base / "other"))
        self.assertEqual(code, 0, events)
        volumes = next(e["volumes"] for e in events if e["type"] == "storage")
        self.assertEqual([v["assigned"] for v in volumes], [12, 12])
        self.assertFalse(self.transfers)

    def test_partial_on_second_drive_takes_priority_and_must_fit_there(self):
        second = self.base / "resumable"
        selection = ("--destination", str(second), "--model", "Complete")
        snap = self.resolve("maker/common", COMMIT)
        _, partial = archive._places(second, snap)
        (partial / "files").mkdir(parents=True)
        (partial / "files" / "encoder.bin").write_bytes(b"EE")
        capacity = {self.dest: 100, second: 4}

        def probe(path):
            return path, archive.RESERVE_BYTES + capacity[path]

        with patch.object(storage_plan, "probe_volume", side_effect=probe):
            code, events = self.invoke("download", *selection)
            self.assertEqual(code, 1)
            self.assertFalse(self.transfers)
            self.assertIn("partial", events[-1]["message"])
            capacity[second] = 5
            code, events = self.invoke("plan", *selection)
            self.assertEqual((code, events[-1]["remaining"]), (0, 5))
            self.assertEqual(self.invoke("download", *selection)[0], 0)
        self.assertIn(("maker/common", "encoder.bin", 2), self.transfers)
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.invoke("verify", *selection)[0], 0)

    def test_legacy_archive_on_secondary_drive_is_reused(self):
        second = self.base / "old drive"
        spec, snapshot = self.pinned("maker/wan", ["lo.gguf"])
        self.set_catalog([self.model("Low", spec)])
        self.legacy(second / "Old releases" / "selected-files", snapshot)
        self.looked_up.clear()
        for action in ("plan", "download", "verify"):
            code, events = self.invoke(action, "--destination", str(second), "--all")
            self.assertEqual(code, 0, events)
            location = next(e for e in events if e["type"] == "placement")
            self.assertEqual(location["destinations"], [storage_plan.display_path(second)])
        self.assertFalse(self.dest.exists())
        self.assertFalse(self.looked_up or self.transfers)

    def test_inaccessible_destination_prevents_any_transfer(self):
        invalid = self.base / "a file"
        invalid.write_text("unchanged")
        code, events = self.invoke("download", "--model", "Complete", "--destination", str(invalid))
        self.assertEqual(code, 1)
        self.assertIn("Choose a folder", events[-1]["message"])
        self.assertFalse(self.looked_up or self.transfers)
        self.assertFalse(self.dest.exists())

    def test_two_selections_shared_dependency_and_full_repo_verify_offline(self):
        selection = ("--model","high","--model","low","--model","complete")
        code, events = self.invoke("download",*selection,jobs=2)
        self.assertEqual(code,0,events)
        self.assertEqual(len([e for e in events if e["type"]=="complete"]),3)
        # The full repository and a subset are intentionally independent.
        self.assertEqual(self.transfers.count(("maker/common","encoder.bin",0)),2)
        self.assertEqual(len(list(self.dest.rglob("publisher-inventory.sha256"))),4)
        before = self.looked_up.copy()
        code, checked = self.invoke("verify",*selection,jobs=2)
        self.assertEqual(code,0,checked)
        self.assertEqual(self.looked_up,before)
        self.assertEqual({e["phase"] for e in checked if e["type"]=="progress"},{"verifying"})
        n,plans=self.invoke("plan",*selection)
        self.assertEqual((n,plans[-1]["remaining"]),(0,0))

    def test_missing_verify_and_changed_full_inventory_never_pass_offline(self):
        code, events = self.invoke("verify","--model","Complete")
        self.assertEqual(code,1)
        self.assertFalse(self.dest.exists())
        self.assertFalse(self.looked_up)
        self.assertFalse(any(e["type"]=="complete" for e in events))
        self.assertEqual(self.invoke("download","--model","Complete")[0],0)
        manifest = next(self.dest.rglob("manifest.json"))
        data = json.loads(manifest.read_text())
        missing = data["files"].pop()
        manifest.write_text(json.dumps(data))
        (manifest.parent/"files"/missing["path"]).unlink()
        result, events = self.invoke("verify","--model","Complete")
        self.assertEqual(result,1)
        self.assertIn("publisher inventory",events[-1]["message"])

    def test_gate_denial_does_not_stop_other_models(self):
        result, events = self.invoke("download","--model","Gated","--model","Complete")
        self.assertEqual(result,1)
        gated = [e for e in events if e["type"]=="access"]
        self.assertEqual([(e["model"],e["url"]) for e in gated],
                         [("Gated","https://huggingface.co/maker/gated")])
        self.assertEqual([e["model"] for e in events if e["type"]=="complete"],["Complete"])
        self.assertFalse(any(repo=="maker/gated" for repo,_,_ in self.transfers))

    def test_unannounced_gate_and_masked_metadata_report_approval(self):
        with patch.object(hub,"open_file",side_effect=hub.HubError("access required",401)):
            code, events = self.invoke("download","--model","Complete")
        self.assertEqual((code,events[-1]["type"]),(1,"access"))
        with patch.object(hub,"resolve_snapshot",side_effect=hub.HubError("invalid digest")):
            code, events = self.invoke("plan","--model","Gated")
        self.assertEqual(code,1)
        self.assertTrue(any(e["type"]=="access" for e in events))
        self.assertTrue(events[-1]["partial"])

    def test_resume_counts_existing_bytes_and_verifies_final_checksum(self):
        src = downloader.read_catalog(self.catalog)["complete"].sources[0]
        snap = self.resolve(src.repo,src.commit)
        _,partial=archive._places(self.dest,snap)
        (partial/"files").mkdir(parents=True)
        (partial/"files"/"encoder.bin").write_bytes(b"EE")
        code,events = self.invoke("download","--model","Complete")
        self.assertEqual(code,0,events)
        self.assertIn(("maker/common","encoder.bin",2),self.transfers)
        start=next(e for e in events if e["message"]=="Downloading" and e["type"]=="status")
        self.assertEqual(start["downloaded"],2)
        self.assertEqual((events[-1]["total"],events[-1]["downloaded"]),(7,7))
        (src.directory(self.dest)/"files"/"encoder.bin").write_bytes(b"X"*6)
        self.assertEqual(self.invoke("verify","--model","Complete")[0],1)

    @unittest.skipUnless(os.name == "nt", "Windows MAX_PATH regression")
    def test_long_selected_file_download_and_offline_verification(self):
        # Use an extended path for the temporary directory's own cleanup while
        # passing an ordinary path to the app, as a folder picker would.
        temp_parent = Path(tempfile.gettempdir())
        with tempfile.TemporaryDirectory(dir=archive._archive_root(temp_parent)) as directory:
            self.dest = temp_parent / Path(directory).name / ("model storage " * 6).strip()
            filename = "assets/checkpoints/" + "compressed-weights-" * 5 + "part.gguf"
            content = b"portable model fixture"
            self.payload["maker/long-checkpoint"] = {filename: content}
            spec, snap = self.pinned("maker/long-checkpoint", [filename])
            self.set_catalog([self.model("Long path", spec)])
            code, events = self.invoke("download", "--all")
            self.assertEqual(code, 0, events)
            source = downloader.read_catalog(self.catalog)["long path"].sources[0]
            done, stage = archive._places(source.root(archive._archive_root(self.dest)), snap)
            for folder in (stage, done):
                self.assertGreater(len(str(folder / "files" / filename)), 264)
            self.assertEqual((done / "files" / filename).read_bytes(), content)
            self.looked_up.clear()
            self.assertEqual(self.invoke("verify", "--all")[0], 0)
            self.assertEqual(self.looked_up, [])

    def test_invalid_pins_and_missing_selected_files(self):
        bad = self.source("maker/wan")
        bad["commit"]="main"
        self.set_catalog([self.model("Floating",bad)])
        self.assertNotEqual(self.invoke("plan","--all")[0],0)
        self.assertFalse(self.looked_up)
        self.set_catalog([self.model("Bad path",self.source("maker/wan",["../foo"]))])
        self.assertNotEqual(self.invoke("plan","--all")[0],0)
        self.set_catalog([self.model("Gone",self.source("maker/wan",["absent.bin"]))])
        code,events=self.invoke("download","--all")
        self.assertEqual(code,1)
        self.assertFalse(self.transfers)
        self.assertTrue(any(e["type"]=="error" and "absent.bin" in e["message"] for e in events))

    def pinned(self, repo, files=None):
        spec = self.source(repo, files)
        src = downloader.Source(repo, COMMIT, tuple(sorted(files)) if files else None, False)
        snap = downloader.inventory(src, self.resolve(repo, COMMIT))
        spec["inventory_sha256"] = downloader.fingerprint(snap)
        return spec, snap

    def legacy(self, root, snap):
        folder, _ = archive._places(root, snap)
        payload = folder/"files"
        for f in snap.files:
            disk = payload/f.path
            disk.parent.mkdir(parents=True, exist_ok=True)
            disk.write_bytes(self.payload[snap.repo_id][f.path])
        archive._write_manifest(folder, archive._manifest(snap,[]))
        return folder

    def test_full_and_selected_legacy_group_reuse_no_network_or_writes(self):
        full, full_snapshot = self.pinned("maker/common")
        high, high_snapshot = self.pinned("maker/wan", ["hi.gguf", "vae.bin"])
        low, low_snapshot = self.pinned("maker/wan", ["lo.gguf", "vae.bin"])
        self.set_catalog([self.model("Complete", full),self.model("High",high),self.model("Low",low)])
        self.legacy(self.dest,full_snapshot)
        self.legacy(self.dest/"selected-files",low_snapshot)
        self.legacy(self.dest/"Other releases"/"selected-files",high_snapshot)
        self.looked_up.clear()
        with patch.object(archive,"snapshot_writer",side_effect=AssertionError("Touched a legacy archive")):
            code, events = self.invoke("plan","--all")
            self.assertEqual((code,events[-1]["remaining"]),(0,0),events)
            self.assertEqual(self.invoke("download","--all",jobs=2)[0],0)
            self.assertEqual(self.invoke("verify","--all")[0],0)
        self.assertEqual(self.looked_up,[])
        self.assertEqual(self.transfers,[])
        self.assertEqual(list(self.dest.rglob("publisher-inventory.sha256")),[])

    def test_corrupt_legacy_is_reported_without_replacement(self):
        spec, snap = self.pinned("maker/common")
        self.set_catalog([self.model("Complete", spec)])
        folder=self.legacy(self.dest/"Prior archive",snap)
        datafile=folder/"files"/"encoder.bin"
        datafile.write_bytes(b"X"*6)
        code,events=self.invoke("download","--all")
        self.assertEqual(code,1)
        self.assertTrue(any(e["type"]=="error" and "damaged" in e["message"] for e in events))
        self.assertFalse((self.dest/"models").exists())
        self.assertFalse(self.transfers)
        datafile.unlink()
        code,events=self.invoke("plan","--all")
        self.assertEqual(code,1)
        self.assertTrue(events[-1]["partial"])
        manifest = json.loads((folder/"manifest.json").read_text())
        manifest["files"] = [f for f in manifest["files"] if f["path"] != "encoder.bin"]
        (folder/"manifest.json").write_text(json.dumps(manifest))
        code,events=self.invoke("verify","--all")
        self.assertEqual(code,1)
        self.assertIn("fingerprint",events[-1]["message"])

    def test_new_layout_priority_and_bounded_legacy_search(self):
        selected, snap=self.pinned("maker/wan",["hi.gguf"])
        self.set_catalog([self.model("High",selected)])
        self.legacy(self.dest/".hidden"/"selected-files",snap)
        self.legacy(self.dest/"outer"/"too deep"/"selected-files",snap)
        code,events=self.invoke("plan","--all")
        self.assertEqual((code,events[-1]["remaining"]),(0,14))
        source=downloader.read_catalog(self.catalog)["high"].sources[0]
        self.legacy(source.root(self.dest),snap)
        stale=self.legacy(self.dest/"visible"/"selected-files",snap)
        (stale/"manifest.json").write_text("bad")
        self.assertEqual(self.invoke("verify","--all")[0],0)

    def test_fingerprint_is_validated_and_applied_to_remote(self):
        spec, _=self.pinned("maker/common")
        spec["inventory_sha256"]="abc"
        self.set_catalog([self.model("Bad",spec)])
        self.assertEqual(self.invoke("list","--all")[0],1)
        spec["inventory_sha256"]="0"*64
        self.set_catalog([self.model("Wrong",spec)])
        code,events=self.invoke("download","--all")
        self.assertEqual(code,1)
        self.assertIn("fingerprint",events[-1]["message"])
        self.assertFalse(self.transfers)


if __name__ == "__main__":
    unittest.main()
