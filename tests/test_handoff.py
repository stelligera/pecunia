"""scripts/handoff.py: private project handoff between two working copies, with synthetic repositories only.

Every repository here is a new temporary Git repository without remotes; its commit is deterministic, so a "home" and
a "work" copy share the same SHA. Nothing touches the Pecunia repository or its private folder.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
import warnings
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "handoff.py"
specification = importlib.util.spec_from_file_location("pecunia_handoff_script", SCRIPT)
handoff = importlib.util.module_from_spec(specification)
specification.loader.exec_module(handoff)

CHECKPOINT = "mandate/CHECKPOINT.md"
ALLOWLIST = "open-items/*.md\n*/CHECKPOINT.md\nmandate/runs/*/*\nhandoff-allowlist.txt\n" \
            "not-transferred: The synthetic wheel stays on each PC.\n"


class Handoff(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        # Match the tool's canonical repository root even when Windows TEMP uses a short (8.3) name.
        self.base = Path(folder.name).resolve()
        settings = self.base / "gitconfig"
        settings.write_text("", encoding="utf-8")
        # Deterministic commits and no user or system Git settings, hooks or signing.
        environment = {"GIT_CONFIG_GLOBAL": str(settings), "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_AUTHOR_NAME": "Synthetic", "GIT_AUTHOR_EMAIL": "synthetic@example.invalid",
                       "GIT_COMMITTER_NAME": "Synthetic", "GIT_COMMITTER_EMAIL": "synthetic@example.invalid",
                       "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z"}
        patcher = mock.patch.dict(os.environ, environment)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.home = self.repository("home")
        self.work = self.repository("work")
        self.write(self.home, "handoff-allowlist.txt", ALLOWLIST)
        self.write(self.home, "open-items/REGISTER.md", "# Register\n\nSynthetic entry.\n")
        self.write(self.home, CHECKPOINT, "# Checkpoint\n\nNext action: synthetic.\n")
        self.write(self.home, "mandate/runs/run-01/result.txt", "PASS 3/3\n")

    def repository(self, name, content="# Synthetic\n"):
        root = self.base / name
        root.mkdir()
        for arguments in (["init", "-q", "-b", "main"], ["config", "core.autocrlf", "false"]):
            subprocess.run(["git", "-C", str(root), *arguments], check=True, capture_output=True)
        (root / ".gitignore").write_bytes(b".local/\n")
        (root / "README.md").write_bytes(content.encode("utf-8"))
        subprocess.run(["git", "-C", str(root), "add", "."], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", "Synthetic"], check=True, capture_output=True)
        return root

    def write(self, root, relative, text):
        path = root / ".local" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
        return path

    def run_tool(self, root, *arguments):
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = handoff.main(list(arguments), root=root)
        return code, output.getvalue() + errors.getvalue()

    def export(self, root=None, source="home"):
        code, text = self.run_tool(root or self.home, "export", "--source", source, "--checkpoint", CHECKPOINT)
        self.assertEqual(code, 0, text)
        return self.archives(root or self.home)[-1]

    def archives(self, root):
        return sorted((root / ".local" / "transfer").glob("*.zip"))

    def carry(self, archive, root=None):
        """Copy an archive to the other working copy, as the owner does by hand."""
        target = (root or self.work) / ".local" / "transfer"
        target.mkdir(parents=True, exist_ok=True)
        return Path(shutil.copy2(archive, target / archive.name))

    def plan(self, root, archive, *decisions):
        code, text = self.run_tool(root, "import", "--archive", str(archive), *decisions)
        digest = text.split("--apply ")[-1].strip() if "--apply " in text else None
        return code, text, digest

    def apply(self, root, archive, *decisions):
        code, text, digest = self.plan(root, archive, *decisions)
        self.assertIsNotNone(digest, text)
        return self.run_tool(root, "import", "--archive", str(archive), *decisions, "--apply", digest)

    def tree(self, root):
        private = root / ".local"
        return {path.relative_to(private).as_posix(): path.read_bytes() for path in private.rglob("*")
                if path.is_file() and path.relative_to(private).parts[0] not in ("transfer", "handoff-review")}


class Cycle(Handoff):
    def test_a_full_cycle_between_two_copies_with_a_later_checkpoint_update_and_a_conflict(self):
        archive = self.carry(self.export())
        code, text, _ = self.plan(self.work, archive)
        self.assertEqual(code, 0, text)
        self.assertIn("add 4", text)
        self.assertFalse((self.work / ".local" / CHECKPOINT).exists(), "the preview writes nothing")
        code, text = self.apply(self.work, archive)
        self.assertEqual(code, 0, text)
        self.assertEqual(self.tree(self.work), self.tree(self.home), "byte-for-byte equal")

        # At work: the checkpoint moves on and a new run appears; a file that only exists at home stays there.
        self.write(self.work, CHECKPOINT, "# Checkpoint\n\nNext action: updated at work.\n")
        self.write(self.work, "mandate/runs/run-02/result.txt", "PASS 1/1\n")
        self.write(self.home, "mandate/runs/home-only/notes.txt", "Kept at home.\n")
        back = self.carry(self.export(self.work, "work"), self.home)
        code, text, digest = self.plan(self.home, back)
        self.assertIn(f"undecided  {CHECKPOINT}", text)
        self.assertIsNone(digest, "a plan with an undecided conflict cannot be applied")
        code, text = self.run_tool(self.home, "import", "--archive", str(back), "--apply", "0" * 16)
        self.assertEqual(code, 1)
        self.assertNotIn("run-02", str(self.tree(self.home)), "nothing applied while a conflict is undecided")

        old = (self.home / ".local" / CHECKPOINT).read_bytes()
        code, text = self.apply(self.home, back, "--replace", CHECKPOINT)
        self.assertEqual(code, 0, text)
        self.assertIn(b"updated at work", (self.home / ".local" / CHECKPOINT).read_bytes())
        manifest = handoff.read_archive(back)["manifest"]
        saved = self.home / ".local" / "transfer" / "review" / manifest["archive_id"] / "previous" / CHECKPOINT
        self.assertEqual(saved.read_bytes(), old, "the replaced version is kept")
        self.assertTrue((self.home / ".local" / "mandate/runs/home-only/notes.txt").exists(), "nothing deleted")
        self.assertTrue((self.home / ".local" / "mandate/runs/run-02/result.txt").exists())

        # Repeating the same import changes nothing.
        code, text, digest = self.plan(self.home, back)
        self.assertIn("identical 5", text)
        before = self.tree(self.home)
        code, text = self.run_tool(self.home, "import", "--archive", str(back), "--apply", digest)
        self.assertEqual(code, 0, text)
        self.assertIn("0 files written", text)
        self.assertEqual(self.tree(self.home), before)

    def test_keeping_a_conflict_saves_the_archive_version_for_a_manual_reconciliation(self):
        self.write(self.work, CHECKPOINT, "# Checkpoint\n\nWork version.\n")
        archive = self.carry(self.export())
        code, text = self.apply(self.work, archive, "--keep", CHECKPOINT)
        self.assertEqual(code, 0, text)
        kept = (self.work / ".local" / CHECKPOINT).read_text(encoding="utf-8")
        self.assertEqual(kept, "# Checkpoint\n\nWork version.\n")
        incoming = next((self.work / ".local" / "transfer" / "review").glob("*/incoming/" + CHECKPOINT))
        self.assertEqual(incoming.read_bytes(), (self.home / ".local" / CHECKPOINT).read_bytes())

    def test_a_destination_without_a_private_folder_gets_everything_including_the_allowlist(self):
        medium = self.base / "medium"
        medium.mkdir()
        archive = Path(shutil.copy2(self.export(), medium))  # outside the destination, as on a removable drive
        self.assertFalse((self.work / ".local").exists())
        code, text = self.run_tool(self.work, "status", "--archive", str(archive))
        self.assertIn("No allowlist", text)
        self.assertIn("plan: add 4", text)
        self.assertFalse((self.work / ".local").exists(), "status writes nothing")
        code, text = self.apply(self.work, archive)
        self.assertEqual(code, 0, text)
        self.assertEqual(self.tree(self.work), self.tree(self.home))
        code, text = self.run_tool(self.work, "status")
        self.assertIn("Private material: 4 files", text, "the restored allowlist is the one in use")
        self.assertIn("Export: possible", text)

    def test_the_manifest_is_versioned_and_records_no_machine_details(self):
        archive = self.export()
        manifest = handoff.read_archive(archive)["manifest"]
        self.assertEqual((manifest["format"], manifest["schema"], manifest["source"]), ("pecunia-handoff", 1, "home"))
        commit = subprocess.run(["git", "-C", str(self.home), "rev-parse", "HEAD"], capture_output=True, text=True,
                                check=True).stdout.strip()
        self.assertEqual(manifest["repository"], {"commit": commit, "branch": "main"})
        self.assertEqual(manifest["not_transferred"], ["The synthetic wheel stays on each PC."])
        raw = json.dumps(manifest)
        for detail in (str(self.base), str(self.base).replace("\\", "\\\\"), Path.home().name, platform.node()):
            self.assertNotIn(detail, raw)
        sidecar = archive.with_name(archive.name + ".sha256").read_text(encoding="utf-8")
        self.assertEqual(sidecar, f"{handoff.sha256(archive.read_bytes())}  {archive.name}\n")


class Preconditions(Handoff):
    def test_export_refuses_a_working_copy_with_changes_or_untracked_files(self):
        for change in ("README.md", "new.txt"):
            with self.subTest(change=change):
                (self.home / change).write_text("changed\n", encoding="utf-8")
                code, text = self.run_tool(self.home, "export", "--source", "home", "--checkpoint", CHECKPOINT)
                self.assertEqual(code, 1)
                self.assertIn("not clean", text)
                self.assertEqual(self.archives(self.home), [])
                subprocess.run(["git", "-C", str(self.home), "checkout", "-q", "--", "README.md"], check=True)
                (self.home / "new.txt").unlink(missing_ok=True)

    def test_import_refuses_another_commit_or_a_dirty_destination(self):
        other = self.repository("other", content="# Another commit\n")
        archive = self.export()
        code, text, digest = self.plan(other, self.carry(archive, other))
        self.assertEqual(code, 1)
        self.assertIn("is for commit", text)
        self.assertIsNone(digest)
        (self.work / "README.md").write_text("changed\n", encoding="utf-8")
        code, text, digest = self.plan(self.work, self.carry(archive))
        self.assertIn("not clean", text)
        self.assertIsNone(digest)

    def test_an_existing_archive_name_is_never_overwritten(self):
        moment = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
        fixed = type("Fixed", (datetime,), {"now": classmethod(lambda cls, tz=None: moment)})
        with mock.patch.object(handoff, "datetime", fixed), \
                mock.patch.object(handoff.uuid, "uuid4", return_value=mock.Mock(hex="a" * 32)):
            first = self.export()
            before = first.read_bytes()
            code, text = self.run_tool(self.home, "export", "--source", "home", "--checkpoint", CHECKPOINT)
        self.assertEqual(code, 1)
        self.assertIn("already present", text)
        self.assertEqual(first.read_bytes(), before)

    def test_a_source_file_changing_during_export_invalidates_it(self):
        real_fsync = os.fsync
        def change_then_sync(descriptor):
            self.write(self.home, CHECKPOINT, "# Checkpoint\n\nChanged during the export.\n")
            real_fsync(descriptor)
        with mock.patch.object(handoff.os, "fsync", change_then_sync):
            code, text = self.run_tool(self.home, "export", "--source", "home", "--checkpoint", CHECKPOINT)
        self.assertEqual(code, 1)
        self.assertIn("changed while it was exported", text)
        self.assertEqual(list((self.home / ".local" / "transfer").iterdir()), [], "no archive, no partial file")

    def test_a_plan_changed_after_the_preview_is_refused(self):
        self.write(self.work, CHECKPOINT, "# Checkpoint\n\nWork version.\n")
        archive = self.carry(self.export())
        code, text, digest = self.plan(self.work, archive, "--replace", CHECKPOINT)
        self.write(self.work, CHECKPOINT, "# Checkpoint\n\nEdited after the preview.\n")
        code, text = self.run_tool(self.work, "import", "--archive", str(archive), "--replace", CHECKPOINT,
                                   "--apply", digest)
        self.assertEqual(code, 1)
        self.assertIn("plan changed since the preview", text)
        self.assertIn(b"Edited after the preview", (self.work / ".local" / CHECKPOINT).read_bytes())
        self.assertFalse((self.work / ".local" / "open-items").exists(), "nothing written")


class Selection(Handoff):
    def test_excluded_material_never_travels_and_credential_marks_stop_the_export(self):
        self.write(self.home, "handoff-allowlist.txt", ALLOWLIST + "mandate/*\nmandate/*/*\n")
        for relative in ("mandate/tools/CHECKPOINT.md", "mandate/api-key.txt", "mandate/profile.db",
                         "mandate/screen.png", "mandate/.venv/notes.md", "mandate/preferences.json",
                         "mandate/binary.log"):
            self.write(self.home, relative, b"\x00\x01binary" if relative.endswith(".log") else "synthetic\n")
        self.write(self.home, "mandate/runs/run-01/leak.txt",
                   "-----BEGIN PRIVATE KEY-----\nsynthetic\n-----END PRIVATE KEY-----\n")
        code, text = self.run_tool(self.home, "export", "--source", "home", "--checkpoint", CHECKPOINT)
        self.assertEqual(code, 1)
        self.assertIn("mandate/runs/run-01/leak.txt: credential mark: private key block", text)
        self.assertNotIn("synthetic\n-----END", text, "the secret itself is never printed")
        self.write(self.home, "handoff-allowlist.txt", ALLOWLIST + "mandate/*\nmandate/*/*\n!mandate/runs/*/leak.txt\n")
        files = handoff.read_archive(self.export())["files"]
        self.assertEqual(sorted(files), ["handoff-allowlist.txt", CHECKPOINT, "mandate/runs/run-01/result.txt",
                                         "open-items/REGISTER.md"])

    def test_a_link_or_junction_in_the_private_folder_is_refused(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "CHECKPOINT.md").write_text("outside\n", encoding="utf-8")
        link = self.home / ".local" / "linked"
        if sys.platform == "win32":
            import _winapi
            _winapi.CreateJunction(str(outside), str(link))  # a real junction; needs no elevation
        else:
            os.symlink(outside, link)
        code, text = self.run_tool(self.home, "export", "--source", "home", "--checkpoint", CHECKPOINT)
        self.assertEqual(code, 1)
        self.assertIn("linked: link or junction", text)
        os.rmdir(link) if sys.platform == "win32" else link.unlink()
        archive = self.carry(self.export())
        # The destination folder of a carried file is a junction: refused before anything is written.
        if sys.platform == "win32":
            _winapi.CreateJunction(str(outside), str(self.work / ".local" / "mandate"))
        else:
            os.symlink(outside, self.work / ".local" / "mandate")
        code, text, digest = self.plan(self.work, archive)
        self.assertEqual(code, 1)
        self.assertIn("Link or junction on the way to mandate/CHECKPOINT.md", text)
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ["CHECKPOINT.md"])
        junction = self.work / ".local" / "mandate"
        os.rmdir(junction) if sys.platform == "win32" else junction.unlink()


    def link_folder(self, target, link):
        if sys.platform == "win32":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            os.symlink(target, link)
        # Remove only a link still in place: the test may have replaced it with a real folder.
        self.addCleanup(lambda: (os.rmdir(link) if os.path.isjunction(link) else link.unlink())
                        if os.path.isjunction(link) or os.path.islink(link) else None)

    def test_links_at_the_private_folder_the_review_area_or_a_file_are_refused(self):
        outside = self.base / "outside"
        outside.mkdir()
        victim = outside / "victim.md"
        victim.write_text("outside the private folder\n", encoding="utf-8")
        archive = self.export()
        medium = self.base / "medium"
        medium.mkdir()
        archive = Path(shutil.copy2(archive, medium))
        # The repository is reached through a junction or link.
        alias = self.base / "alias"
        self.link_folder(self.work, alias)
        code, text, digest = self.plan(alias, archive)
        self.assertEqual(code, 1)
        self.assertIn("reached through a link or junction", text)
        # The private folder itself is a junction or link.
        self.link_folder(outside, self.work / ".local")
        code, text, digest = self.plan(self.work, archive)
        self.assertEqual(code, 1)
        self.assertIn(".local is not an ordinary folder", text)
        os.rmdir(self.work / ".local") if sys.platform == "win32" else (self.work / ".local").unlink()
        # The review area is a junction: the saved copy of a kept conflict would land outside.
        self.write(self.work, CHECKPOINT, "# Checkpoint\n\nWork version.\n")
        review = self.work / ".local" / "transfer" / "review"
        review.parent.mkdir()
        self.link_folder(outside, review)
        code, text = self.apply(self.work, archive, "--keep", CHECKPOINT)
        self.assertEqual(code, 1)
        self.assertIn("Link or junction on the way to transfer/review/", text)
        # A carried file's destination is a hard link to a file outside.
        os.rmdir(review) if sys.platform == "win32" else review.unlink()
        (self.work / ".local" / CHECKPOINT).unlink()
        os.link(victim, self.work / ".local" / CHECKPOINT)
        code, text, digest = self.plan(self.work, archive, "--replace", CHECKPOINT)
        self.assertEqual(code, 1)
        self.assertIn("Not an ordinary single-link file: mandate/CHECKPOINT.md", text)
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ["victim.md"])
        self.assertEqual(victim.read_text(encoding="utf-8"), "outside the private folder\n")


def craft(target: Path, manifest, members: dict, *, extra_infos=()):
    """Write a ZIP archive by hand, as a damaged or hostile one could be."""
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        if manifest is not None:
            archive.writestr("handoff-manifest.json", json.dumps(manifest))
        for name, data in members.items():
            info = zipfile.ZipInfo("placeholder")
            info.filename = name  # unchanged: ZipInfo would otherwise turn a backslash into "/" on Windows
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
        for info, data in extra_infos:
            archive.writestr(info, data)
    return target


class Archive(Handoff):
    def setUp(self):
        super().setUp()
        self.good = self.export()
        self.content = handoff.read_archive(self.good)
        self.manifest = self.content["manifest"]
        self.members = {"files/" + path: data for path, data in self.content["files"].items()}

    def refused(self, path, message):
        with self.assertRaisesRegex(handoff.HandoffError, message):
            handoff.read_archive(path)

    def variant(self, name, manifest=None, members=None, **options):
        return craft(self.base / name, self.manifest if manifest is None else manifest,
                     self.members if members is None else members, **options)

    def test_damaged_or_altered_archives_are_refused(self):
        damaged = self.base / "damaged.zip"
        damaged.write_bytes(self.good.read_bytes()[:-40])
        self.refused(damaged, "Not a valid ZIP archive")
        altered = dict(self.members, **{"files/" + CHECKPOINT: b"# Checkpoint\n\nNext action: altered!!\n"})
        self.refused(self.variant("hash.zip", members=altered), "Size or SHA-256 differs")
        longer = dict(self.members, **{"files/" + CHECKPOINT: self.members["files/" + CHECKPOINT] + b"more"})
        self.refused(self.variant("size.zip", members=longer), "larger than declared")
        missing = {name: data for name, data in self.members.items() if not name.endswith("REGISTER.md")}
        self.refused(self.variant("missing.zip", members=missing), "Missing: files/open-items/REGISTER.md")
        self.refused(self.variant("extra.zip", members=dict(self.members, **{"files/extra.md": b"x"})),
                     "Extra: files/extra.md")
        self.refused(self.variant("schema.zip", manifest=dict(self.manifest, schema=2)),
                     "Unsupported manifest schema 2")
        self.refused(craft(self.base / "legacy.zip", None, {"SHA256SUMS.txt": b"", "open-items/R.md": b"x"}),
                     "Legacy continuation archive")
        self.refused(self.variant("tampered.zip", manifest=dict(self.manifest, files=[
            dict(self.manifest["files"][0], path="tools/CHECKPOINT.md")])), "never travels")

    def test_unsafe_member_names_and_records_are_refused(self):
        for name in ("../escape.md", "/absolute.md", "C:/drive.md", "files/a\\b.md", "files/stream.md:hidden",
                     "files/CON.md", "files/com1", "files/trailing.md.", "files/space.md ", "files//empty.md",
                     "//server/share.md", "files/./dot.md"):
            with self.subTest(name=name):
                self.refused(self.variant("unsafe.zip", members=dict(self.members, **{name: b"x"})),
                             "Unsafe|ambiguous|Unusable")
                (self.base / "unsafe.zip").unlink()
        self.refused(self.variant("case.zip", members=dict(self.members, **{"files/OPEN-ITEMS/register.md": b"x",
                                                                          "FILES/x.md": b"x"})),
                     "Repeated or colliding|differ")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # zipfile warns about the duplicate it is asked to write
            duplicate = zipfile.ZipInfo("files/" + CHECKPOINT)
            self.refused(self.variant("duplicate.zip", extra_infos=[(duplicate, b"x")]), "Repeated or colliding")
        link = zipfile.ZipInfo("files/link.md")
        link.external_attr = 0o120777 << 16
        self.refused(self.variant("link.zip", extra_infos=[(link, b"target")]), "Not an ordinary file")
        folder = zipfile.ZipInfo("files/folder/")
        self.refused(self.variant("folder.zip", extra_infos=[(folder, b"")]), "Not an ordinary file")
        target = self.variant("encrypted.zip")
        data = bytearray(target.read_bytes())
        # Set the "encrypted" flag on the first central directory entry.
        central = data.find(b"PK\x01\x02")
        data[central + 8] |= 0x01
        target.write_bytes(bytes(data))
        self.refused(target, "Encrypted member")

    def test_limits_are_enforced_while_reading(self):
        with mock.patch.object(handoff, "MAX_FILES", 2):
            self.refused(self.good, "Too many members")
        with mock.patch.object(handoff, "MAX_ARCHIVE_BYTES", 100):
            self.refused(self.good, "larger than the limit")
        bomb = dict(self.members, **{"files/" + CHECKPOINT: b"\x00" * (handoff.MAX_FILE_BYTES + 1)})
        self.refused(self.variant("bomb.zip", members=bomb), "larger than declared or allowed")


class Safety(Handoff):
    def test_an_interrupted_application_reports_what_was_applied_and_resumes(self):
        archive = self.carry(self.export())
        real_link, calls = os.link, []
        def fail_second(source, target):
            calls.append(target)
            if len(calls) == 2:
                raise OSError("synthetic write failure")
            real_link(source, target)
        with mock.patch.object(handoff.os, "link", fail_second):
            code, text = self.apply(self.work, archive)
        self.assertEqual(code, 1)
        self.assertIn("Applied 1 of 4", text)
        self.assertIn("synthetic write failure", text)
        self.assertEqual(len(self.tree(self.work)), 1, "one file applied, the others not")
        self.assertEqual([p for p in (self.work / ".local").rglob("*.partial")], [], "no temporary file left")
        code, text = self.apply(self.work, archive)
        self.assertEqual(code, 0, text)
        self.assertIn("3 files written, 1 already identical", text)
        self.assertEqual(self.tree(self.work), self.tree(self.home))

    def test_only_read_only_git_runs_and_no_carried_file_is_executed(self):
        marker = self.base / "executed"
        self.write(self.home, "mandate/runs/run-01/tool.py",
                   f"open({str(marker)!r}, 'w').close()\n")
        commands, real_run = [], subprocess.run
        def record(command, *arguments, **options):
            commands.append(command)
            return real_run(command, *arguments, **options)
        with mock.patch.object(handoff.subprocess, "run", record):
            archive = self.carry(self.export())
            self.apply(self.work, archive)
            self.run_tool(self.work, "status", "--archive", str(archive))
        self.assertTrue(commands)
        self.assertEqual({command[0] for command in commands}, {"git"})
        self.assertLessEqual({command[3] for command in commands}, set(handoff.READ_ONLY_GIT))
        self.assertTrue((self.work / ".local" / "mandate/runs/run-01/tool.py").exists())
        self.assertFalse(marker.exists())
        with self.assertRaises(AssertionError):
            handoff.git(self.home, "commit", "-m", "never")

    def test_status_reads_only_and_never_chooses_an_archive(self):
        archive = self.carry(self.export())
        self.carry(self.export(), self.work)
        before = self.tree(self.work)
        code, text = self.run_tool(self.work, "status")
        self.assertEqual(code, 0, text)
        self.assertIn("none is chosen automatically", text)
        self.assertNotIn("plan:", text)
        code, text = self.run_tool(self.work, "status", "--archive", str(archive))
        self.assertIn("plan: add 4", text)
        self.assertEqual(self.tree(self.work), before)


class Paths(unittest.TestCase):
    def test_paths_must_mean_one_file_on_every_system(self):
        for path in ("a/b.md", "mandate/runs/run-01/result.txt", "ÿ.md"):
            self.assertEqual(handoff.check_relative(path), path)
        for path in ("", "a/../b.md", "a/./b.md", "a//b.md", "/a.md", "a/b.md/", "C:/a.md", "a:b.md",
                     "a\\b.md", "nul", "aux.txt", "LPT9.log", "a.", "a ", "e\u0301.md", "x" * 201, "a/*.md"):
            with self.subTest(path=path), self.assertRaises(handoff.HandoffError):
                handoff.check_relative(path)
        self.assertEqual(handoff.check_relative("a/*.md", pattern=True), "a/*.md")

    def test_names_and_folders_that_never_travel(self):
        for path in ("tools/a.md", "x/.venv/a.md", "transfer/a.md", "transfer/review/a.md", "handoff-review/a.md",
                     "collaudo-e/a.md", "a/update-key.txt",
                     "a/session.json", "a/preferences.json", "a/instance.json", "a/data.db", "a/screen.png",
                     "a/patch.patch", "a/.env"):
            self.assertIsNotNone(handoff.excluded_reason(path), path)
        for path in ("a/keyboard-only.txt", "a/CHECKPOINT.md", "a/run.log"):
            self.assertIsNone(handoff.excluded_reason(path), path)


class WorkRecordsAndStructuredPreview(Handoff):
    def test_only_top_level_work_records_can_travel(self):
        self.write(self.home, "handoff-allowlist.txt", ALLOWLIST + "work/*/*.md\nwork/*/work/*.md\n"
                   "archive/*/work/*.md\n")
        self.write(self.home, "work/W0001-example/PLAN.md", "Synthetic plan\n")
        self.write(self.home, "work/W0001-example/work/build.md", "Build scratch\n")
        self.write(self.home, "archive/1.0.0/work/build.md", "Build scratch\n")
        archive = self.carry(self.export())
        files = handoff.read_archive(archive)["files"]
        self.assertIn("work/W0001-example/PLAN.md", files)
        self.assertNotIn("work/W0001-example/work/build.md", files)
        self.assertNotIn("archive/1.0.0/work/build.md", files)
        self.assertEqual(self.apply(self.work, archive)[0], 0)
        self.assertEqual((self.work / ".local/work/W0001-example/PLAN.md").read_text(), "Synthetic plan\n")
        self.assertIsNotNone(handoff.excluded_reason("Work/W0001-example/PLAN.md"))

    def test_json_preview_is_read_only_and_uses_the_same_approved_plan(self):
        archive = self.carry(self.export())
        self.write(self.work, CHECKPOINT, "Local checkpoint\n")
        before = self.tree(self.work)
        code, result = self.run_tool(self.work, "import", "--archive", str(archive), "--plan-json")
        self.assertEqual(code, 0, result)
        preview = json.loads(result)
        self.assertEqual(preview["archive_sha256"], handoff.sha256(archive.read_bytes()))
        conflicts = [entry for entry in preview["plan"]["entries"] if entry["action"] == "undecided"]
        self.assertEqual([entry["path"] for entry in conflicts], [CHECKPOINT])
        self.assertEqual(self.tree(self.work), before)
        decisions = ("--replace", CHECKPOINT)
        code, result = self.run_tool(self.work, "import", "--archive", str(archive), *decisions, "--plan-json")
        self.assertEqual(code, 0, result)
        approved = json.loads(result)["plan"]["digest"]
        self.assertEqual(self.plan(self.work, archive, *decisions)[2], approved)
        code, _ = self.run_tool(self.work, "import", "--archive", str(archive), *decisions,
                                "--plan-json", "--apply", approved)
        self.assertNotEqual(code, 0)
        self.assertEqual(self.tree(self.work), before)
        self.assertEqual(self.run_tool(self.work, "import", "--archive", str(archive), *decisions,
                                      "--apply", approved)[0], 0)
        self.assertEqual((self.work / ".local" / CHECKPOINT).read_bytes(),
                         (self.home / ".local" / CHECKPOINT).read_bytes())

    def test_failed_git_status_cannot_be_treated_as_clean(self):
        original = handoff.git

        def fail_status(root, *arguments):
            if arguments[0] == "status":
                return subprocess.CompletedProcess(arguments, 128, stdout="", stderr="Synthetic failure")
            return original(root, *arguments)

        with mock.patch.object(handoff, "git", side_effect=fail_status):
            code, result = self.run_tool(self.home, "export", "--source", "home", "--checkpoint", CHECKPOINT)
        self.assertNotEqual(code, 0, result)
        self.assertIn("Cannot establish the local Git state", result)
        self.assertEqual(self.archives(self.home), [])


if __name__ == "__main__":
    unittest.main()
