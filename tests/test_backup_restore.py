"""Two-stage restore of synthetic backups: real file boundaries and real process interruptions."""
import hashlib
import json
import os
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from pecunia import backup, profiles, storage
from tests.test_avatar import png
from tests.test_profile_protection import oracle_profile

# Independent oracle from the documented restore contract, never read from the engine's own constant.
EXPECTED_DEFAULTS = (1, 0, "weekly", 3, None, None, None, None)


def digest(path):
    # Independent of Path.open fault injection on the product's actual I/O boundary.
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def rows(connection):
    return {table: connection.execute(f"SELECT * FROM {table} ORDER BY {', '.join(keys)}").fetchall()
            for table, keys in storage.DIGEST_TABLES.items()}


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.lock = profiles.acquire_instance_lock(self.root / "private")
        self.addCleanup(self.lock.release)
        self.source = profiles.create_profile(self.lock, "Original", None, "GBP")
        self.archive = self.root / "synthetic.pecunia"
        with closing(profiles.open_profile(self.lock, self.source.id, None)) as connection:
            with backup.create_profile_backup(self.lock, self.source.id, connection) as result:
                self.archive.write_bytes(result.path.read_bytes())

    def state(self):
        return {p.name: (digest(p), p.stat().st_size, p.stat().st_mtime_ns)
                for p in self.lock.profiles_dir.iterdir() if p.is_file()}

    def restore(self, **kwargs):
        return backup.restore_profile(self.lock, self.archive, name=kwargs.pop("name", "Restored"), password=kwargs.pop("password", None), **kwargs)

    def assert_refused(self, code):
        before, original = self.state(), digest(self.archive)
        with self.assertRaises(storage.StorageError) as caught:
            self.restore()
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(self.state(), before)
        self.assertEqual(digest(self.archive), original)
        self.assertEqual(list(self.lock.staging_dir.iterdir()), [])
        return caught.exception

    def test_plain_default_round_trip_and_two_distinct_profiles(self):
        original = digest(self.archive)
        for name in ("One", "Two"):
            entry = self.restore(name=name)
            self.assertNotEqual(entry.id, self.source.id)
            self.assertEqual(entry.currency_code, "GBP")
            self.assertFalse(entry.protected)
            self.assertEqual(entry.name, name)
            with closing(profiles.open_profile(self.lock, entry.id, None)) as connection:
                self.assertEqual(connection.execute("SELECT * FROM backup_settings").fetchone(), EXPECTED_DEFAULTS)
        self.assertEqual(digest(self.archive), original)
        self.assertEqual(len(profiles.list_profiles(self.lock)), 3)
        self.assertEqual(list(self.lock.staging_dir.iterdir()), [])

    def test_complete_financial_oracle_and_original_password(self):
        for password in (None, "SyntheticPassword-42!"):
            create = profiles.create_profile
            with mock.patch.object(profiles, "create_profile",
                                   side_effect=lambda lock, name, key, currency: create(lock, name, key, "USD")):
                source, _ = oracle_profile(SimpleNamespace(lock_object=self.lock))
            if password:
                profiles.protect_profile(self.lock, source.id, password)
            profiles.set_profile_avatar(self.lock, source.id, png(4, 3))
            with closing(profiles.open_profile(self.lock, source.id, password)) as connection:
                connection.execute("UPDATE meta SET lock_minutes=60")
                expected = rows(connection)
                with backup.create_profile_backup(self.lock, source.id, connection) as result:
                    self.archive.write_bytes(result.path.read_bytes())
            source_name = "Complete protected" if password else "Complete plain"
            if password:
                profiles.change_password(self.lock, source.id, password, "ChangedSyntheticPassword-42!")
            before = self.state()
            entry = self.restore(name=source_name, password=password)
            with closing(profiles.open_profile(self.lock, entry.id, password)) as connection:
                actual = rows(connection)
                for table in expected:
                    if table not in {"backup_settings", "auto_backup_copies"}:
                        self.assertEqual(actual[table], expected[table], table)
                self.assertEqual(actual["backup_settings"], [EXPECTED_DEFAULTS])
                self.assertEqual(actual["auto_backup_copies"], [])
                storage._validate(connection, encrypted=password is not None, expected_currency="USD", full_integrity=True)
            self.assertEqual(profiles.read_profile_avatar(self.lock, entry.id), png(4, 3))
            self.assertEqual({name: value for name, value in self.state().items() if name in before}, before)
            profiles.rename_profile(self.lock, source.id, "Used oracle source")
            # The fixture deliberately uses its original name again in the next subcase.
            if password is None:
                profiles.rename_profile(self.lock, source.id, "Plain oracle source")

    def test_password_present_for_plain_is_refused(self):
        with self.assertRaises(storage.StorageError) as caught:
            self.restore(password="SyntheticPassword-42!")
        self.assertEqual(caught.exception.code, "profile.credentials")
        self.assertEqual(list(self.lock.staging_dir.iterdir()), [])

    def test_name_conflict_is_refused_without_staging(self):
        with mock.patch.object(backup, "_restore_archive", side_effect=AssertionError("Archive should not open")):
            with self.assertRaises(storage.StorageError) as caught:
                self.restore(name=" original ")
        self.assertEqual(caught.exception.code, "profile.name_conflict")

    def test_archive_is_read_only_and_no_session_is_opened(self):
        with mock.patch.object(profiles, "open_profile", side_effect=AssertionError("No session")), \
                mock.patch.object(zipfile.ZipFile, "extract", side_effect=AssertionError("No extract")), \
                mock.patch.object(zipfile.ZipFile, "extractall", side_effect=AssertionError("No extractall")):
            self.restore()

    def test_data_digest_and_backup_reset_are_independent(self):
        original = backup._restore_reset
        for change in ("revision", "settings", "registry"):
            def reset(path, password, **kwargs):
                original(path, password, **kwargs)
                with backup._restore_connection(path, password, "rw", owner=kwargs["owner"]) as connection:
                    if change == "revision":
                        connection.execute("UPDATE meta SET data_revision=data_revision+1")
                    elif change == "settings":
                        connection.execute("UPDATE backup_settings SET copies=7")
                    else:
                        connection.execute("INSERT INTO auto_backup_copies VALUES ('synthetic','backup_test.pecunia',1,?,'2026-11-26T12:00:00Z')", ("0"*64,))
            with self.subTest(change=change), mock.patch.object(backup, "_restore_reset", reset):
                self.assert_refused("backup.verification")

    def test_restore_digest_scope_keeps_full_default_for_rekey(self):
        with closing(profiles.open_profile(self.lock, self.source.id, None)) as connection:
            full = storage._content_digest(connection, "main")
            limited = storage._content_digest(connection, "main", for_restore=True)
            connection.execute("UPDATE backup_settings SET copies=7")
            self.assertNotEqual(storage._content_digest(connection, "main"), full)
            self.assertEqual(storage._content_digest(connection, "main", for_restore=True), limited)

    def test_publication_order_and_width_of_reset(self):
        events = []
        native = os.replace
        def replace(source, destination):
            events.append(Path(destination).suffix)
            return native(source, destination)
        with mock.patch.object(os, "replace", replace):
            self.restore()
        self.assertEqual(events, [".json", ".db"])

    def test_post_replace_failure_retains_published_profile(self):
        native = profiles._publish_database
        def publish(*args):
            native(*args)
            raise OSError("synthetic post-rename failure")
        with mock.patch.object(profiles, "_publish_database", publish):
            with self.assertRaises(storage.StorageError) as caught:
                self.restore()
        self.assertEqual(caught.exception.code, "profile.restore_unverified")
        self.assertEqual(len(profiles.list_profiles(self.lock)), 2)
        with closing(profiles.open_profile(self.lock, next(p.id for p in profiles.list_profiles(self.lock) if p.id != self.source.id), None)) as connection:
            self.assertEqual(connection.execute("SELECT * FROM backup_settings").fetchone(), EXPECTED_DEFAULTS)

    def test_pre_replace_failure_publishes_no_database(self):
        with mock.patch.object(profiles, "_publish_database", side_effect=PermissionError("synthetic rename failure")):
            self.assert_refused("storage.io")

    def test_file_io_failures_reach_real_boundaries(self):
        import errno
        native = Path.open
        for role in ("src", "new"):
            for point in ("write", "flush", "close", "read"):
                events = []
                class Fault:
                    def __init__(self, file): self.file = file
                    def __getattr__(self, key): return getattr(self.file, key)
                    def __enter__(self): return self
                    def __exit__(self, *args): return self.file.__exit__(*args)
                    def write(self, data):
                        if point == "write":
                            self.file.write(data[:17]); events.append(point)
                            raise OSError(errno.ENOSPC, "synthetic partial write")
                        return self.file.write(data)
                    def flush(self):
                        if point == "flush":
                            events.append(point); raise OSError(errno.EIO, "synthetic flush")
                        return self.file.flush()
                    def close(self):
                        self.file.close()
                        if point == "close":
                            events.append(point); raise OSError(errno.EIO, "synthetic close")
                    def read(self, size=-1):
                        self.assert_bounded(size)
                        if point == "read":
                            events.append(point); raise OSError(errno.EIO, "synthetic read")
                        return self.file.read(size)
                    def assert_bounded(self, size):
                        if not 0 < size <= backup.BLOCK_SIZE: raise AssertionError("Unbounded restore read")
                def open_file(path, mode="r", *args, **kwargs):
                    mode = kwargs.pop("mode", mode)
                    file = native(path, mode, *args, **kwargs)
                    if path.name.startswith("pecunia-restore-" + role + "-"):
                        return Fault(file)
                    return file
                with self.subTest(role=role, point=point), mock.patch.object(Path, "open", open_file):
                    self.assert_refused("storage.io")
                self.assertIn(point, events)

    def test_fsync_failure_at_both_stages_and_public_file(self):
        native = os.fsync
        for role in ("src", "new", "public"):
            reached = []
            # Native writer flush and close still execute. Only this actual fsync fails.
            target = storage._fsync_file
            def sync(path):
                if "pecunia-restore-" + role in path.name:
                    reached.append(role)
                    with mock.patch.object(os, "fsync", side_effect=OSError("synthetic sync")):
                        return target(path)
                return target(path)
            if role == "public":
                original = backup._restore_public_file
                def public(*args):
                    with mock.patch.object(os, "fsync", side_effect=OSError("synthetic public sync")):
                        reached.append(role)
                        return original(*args)
                patch = mock.patch.object(backup, "_restore_public_file", public)
            else:
                patch = mock.patch.object(storage, "_fsync_file", sync)
            with self.subTest(role=role), patch:
                self.assert_refused("storage.io")
            self.assertEqual(reached, [role])

    def test_source_and_new_exclusive_collisions_preserve_foreign_file(self):
        for role in ("src", "new"):
            foreign = self.lock.staging_dir / ("pecunia-restore-" + role + "-" + "f"*32 + ".db")
            foreign.write_bytes(b"foreign sentinel")
            before = self.state()
            try:
                with mock.patch.object(backup.secrets, "token_hex", return_value="f"*32):
                    with self.assertRaises(storage.StorageError) as caught:
                        self.restore()
                self.assertEqual(caught.exception.code, "storage.io")
                self.assertEqual(foreign.read_bytes(), b"foreign sentinel")
                self.assertEqual(list(self.lock.staging_dir.iterdir()), [foreign])
                self.assertEqual(self.state(), before)
            finally:
                foreign.unlink()

    def test_sync_truncation_and_actual_byte_change_are_refused(self):
        native = storage._fsync_file
        for role in ("src", "new"):
            for change in ("truncate", "byte"):
                def sync(path):
                    native(path)
                    if path.name.startswith("pecunia-restore-" + role):
                        with open(path, "r+b") as file:
                            if change == "truncate": file.truncate(30)
                            else:
                                file.seek(100); value=file.read(1); file.seek(100)
                                file.write(bytes([value[0] ^ 255]))
                with self.subTest(role=role, change=change), mock.patch.object(storage, "_fsync_file", sync):
                    with self.assertRaises(storage.StorageError):
                        self.restore()
                self.assertEqual(len(profiles.list_profiles(self.lock)), 1)
                self.assertEqual(list(self.lock.staging_dir.iterdir()), [])

    def test_name_is_rechecked_after_staging_without_renaming(self):
        native = backup._restore_digest
        actor = []
        def validate(path, *args, **kwargs):
            result = native(path, *args, **kwargs)
            if path.name.startswith("pecunia-restore-new") and not actor:
                actor.append(profiles.create_profile(self.lock, "Restored", None, "CHF"))
            return result
        with mock.patch.object(backup, "_restore_digest", validate):
            with self.assertRaises(storage.StorageError) as caught:
                self.restore()
        self.assertEqual(caught.exception.code, "profile.name_conflict")
        self.assertEqual({p.id for p in profiles.list_profiles(self.lock)}, {self.source.id, actor[0].id})

    def test_all_four_currencies_and_canonical_public_metadata(self):
        for currency in ("EUR", "USD", "GBP", "CHF"):
            source = profiles.create_profile(self.lock, "Source "+currency, None, currency)
            with closing(profiles.open_profile(self.lock, source.id, None)) as connection:
                internal_date = connection.execute("SELECT created_at FROM meta").fetchone()[0]
                with backup.create_profile_backup(self.lock, source.id, connection) as result:
                    self.archive.write_bytes(result.path.read_bytes())
            entry = self.restore(name="  Restore "+currency+" e\u0301  ")
            self.assertEqual(entry.name, "Restore "+currency+" é")
            public = json.loads((self.lock.profiles_dir/(entry.id+".json")).read_bytes())
            self.assertEqual(set(public), profiles.PROFILE_JSON_KEYS)
            self.assertEqual(public["currency_code"], currency)
            self.assertTrue(public["created_at"].isascii())
            with closing(profiles.open_profile(self.lock, entry.id, None)) as connection:
                self.assertEqual(connection.execute("SELECT created_at FROM meta").fetchone()[0], internal_date)

    def test_restore_uses_the_same_rejections_as_inspection(self):
        from tests.test_backup_inspection import members_of, write_zip
        original = self.archive.read_bytes()
        for kind in ("extra", "duplicate", "traversal", "manifest", "version", "timestamp", "hash", "avatar"):
            with zipfile.ZipFile(self.archive) as file:
                manifest = json.loads(file.read("manifest.json"))
                data = file.read(manifest["database_file"])
            entries = [(manifest["database_file"], data, zipfile.ZIP_DEFLATED)]
            if kind == "version": manifest["format_version"] = 2
            if kind == "timestamp": manifest["created_at"] = "２０２６-11-26T12:00:00Z"
            if kind == "hash": manifest["database_sha256"] = "0"*64
            if kind == "avatar": manifest["avatar"] = True
            body = b"{}" if kind == "manifest" else json.dumps(manifest).encode()
            entries.append(("manifest.json", body, zipfile.ZIP_DEFLATED))
            if kind in {"extra","traversal"}:
                entries.append(("../foreign" if kind=="traversal" else "foreign", b"x", zipfile.ZIP_STORED))
            if kind == "duplicate": entries.append(entries[-1])
            try:
                write_zip(self.archive, entries)
                self.assert_refused("backup.invalid_archive")
            finally:
                self.archive.write_bytes(original)

    def test_sqlite_refusals_create_no_new_copy(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        from tests.test_backup_inspection import write_zip
        original = self.archive.read_bytes()
        with zipfile.ZipFile(self.archive) as file:
            base = json.loads(file.read("manifest.json"))
            data = file.read(base["database_file"])
        for kind in ("application", "version", "schema", "currency", "fk"):
            damaged = self.root/"deliberately-invalid.db"
            damaged.write_bytes(data)
            if kind == "currency":
                damaged.unlink()
                storage.create_database(damaged, None, "USD", owner=temporary_connections)
            with closing(storage._connect(damaged.absolute(), "rw", None, owner=temporary_connections)) as connection:
                if kind=="application": connection.execute("PRAGMA application_id=2")
                if kind=="version": connection.execute("PRAGMA user_version=2")
                if kind=="schema": connection.execute("DROP TABLE meta")
                if kind=="fk":
                    connection.execute("PRAGMA foreign_keys=OFF")
                    connection.execute("INSERT INTO products(id,group_id,name,name_key,type,position) VALUES (?,?,'Bad','bad','cash',0)", ("1"*32,"2"*32))
            body = damaged.read_bytes()
            manifest = {**base,"database_size":len(body),"database_sha256":hashlib.sha256(body).hexdigest()}
            reached = []
            native = Path.open
            def opened(path,*args,**kwargs):
                if path.name.startswith("pecunia-restore-new"): reached.append(path.name)
                return native(path,*args,**kwargs)
            try:
                write_zip(self.archive, [(base["database_file"],body,zipfile.ZIP_DEFLATED),
                                         ("manifest.json",json.dumps(manifest).encode(),zipfile.ZIP_DEFLATED)])
                with self.subTest(kind=kind), mock.patch.object(Path,"open",opened):
                    self.assert_refused("profile.incompatible" if kind in {"application","version","schema"} else "profile.damaged")
                self.assertEqual(reached, [])
            finally:
                self.archive.write_bytes(original)
                damaged.unlink()

    def test_missing_and_wrong_encrypted_password_before_new_copy(self):
        password="SyntheticPassword-42!"
        profiles.protect_profile(self.lock,self.source.id,password)
        with closing(profiles.open_profile(self.lock,self.source.id,password)) as connection:
            with backup.create_profile_backup(self.lock,self.source.id,connection) as result:
                self.archive.write_bytes(result.path.read_bytes())
        for choice in (None,"WrongSyntheticPassword-42!"):
            native = Path.open
            new = []
            def opened(path,*args,**kwargs):
                if path.name.startswith("pecunia-restore-new"): new.append(path.name)
                return native(path,*args,**kwargs)
            before = self.state()
            with mock.patch.object(Path,"open",opened), self.assertRaises(storage.StorageError) as caught:
                self.restore(password=choice)
            self.assertEqual(caught.exception.code,"profile.credentials" if choice is None else "backup.password")
            self.assertEqual(new,[])
            self.assertEqual(self.state(),before)
            self.assertEqual(list(self.lock.staging_dir.iterdir()),[])

    def test_read_only_source_before_any_read_write_new_connection(self):
        native=storage._connect
        seen=[]
        def connect(path, mode, password, *, owner):
            seen.append((path.name,mode))
            return native(path,mode,password, owner=owner)
        with mock.patch.object(storage,"_connect",connect):
            self.restore()
        self.assertTrue(seen)
        self.assertTrue(all(mode=="ro" for name,mode in seen if name.startswith("pecunia-restore-src")))
        self.assertEqual([mode for name,mode in seen if name.startswith("pecunia-restore-new")],["rw","ro"])

    def test_native_process_crashes_at_all_publication_boundaries(self):
        import subprocess
        import sys
        from tests.test_backup import checkpoint, stop_child
        stages = ["src-partial", "src-verified", "new-transaction", "new-ready", "png", "json", "db"]
        for protected in (False, True):
            password = "SyntheticPassword-42!" if protected else None
            if protected:
                profiles.protect_profile(self.lock, self.source.id, password)
            profiles.set_profile_avatar(self.lock, self.source.id, png(4, 3))
            with closing(profiles.open_profile(self.lock, self.source.id, password)) as connection:
                # The transaction crash must interrupt a real value change, not an UPDATE of existing defaults.
                connection.execute("UPDATE backup_settings SET auto_enabled=1, frequency='monthly', copies=7, "
                                   "last_error_code='synthetic-before-restore'")
                with backup.create_profile_backup(self.lock, self.source.id, connection) as result:
                    self.archive.write_bytes(result.path.read_bytes())
            for stage in stages if not protected else ("new-transaction", "db"):
                before, archive_hash = self.state(), digest(self.archive)
                name = "Crash " + stage + str(protected)
                sentinel = self.lock.staging_dir / "unrelated.zip"
                sentinel.write_bytes(b"foreign synthetic sentinel")
                self.lock.release()
                process = subprocess.Popen([sys.executable,"-B","-E","-s","-m","tests.test_backup_restore",
                                            "child",str(self.root/"private"),str(self.archive),stage,name],
                                           stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
                try:
                    process.stdin.write(json.dumps(password)+"\n");process.stdin.flush()
                    checkpoint(process,stage)
                    if stage == "new-transaction":
                        journals = list((self.root/"private"/"staging").glob("pecunia-restore-new-*.db-journal"))
                        self.assertEqual(len(journals), 1)
                        self.assertGreater(journals[0].stat().st_size, 0)
                    process.terminate()
                    process.wait(timeout=30)
                    self.assertNotEqual(process.returncode,0)
                finally:
                    stop_child(process)
                self.lock = profiles.acquire_instance_lock(self.root/"private")
                self.addCleanup(self.lock.release)
                self.assertEqual(digest(self.archive),archive_hash)
                actual=self.state()
                self.assertEqual({key:actual[key] for key in before},before)
                entries=[p for p in profiles.list_profiles(self.lock) if p.name==name]
                if stage=="db":
                    self.assertEqual(len(entries),1)
                    self.assertEqual(entries[0].status,"available")
                    with closing(profiles.open_profile(self.lock,entries[0].id,password)) as connection:
                        storage._validate(connection,encrypted=protected,expected_currency="GBP",full_integrity=True)
                        self.assertEqual(connection.execute("SELECT * FROM backup_settings").fetchone(),EXPECTED_DEFAULTS)
                elif stage=="json":
                    self.assertEqual(len(entries),1)
                    self.assertEqual(entries[0].status,"unavailable")
                else:
                    self.assertEqual(entries,[])
                profiles.remove_creation_residues(self.lock)
                self.assertEqual(sentinel.read_bytes(),b"foreign synthetic sentinel")
                self.assertEqual(list(self.lock.staging_dir.iterdir()),[sentinel])
                if stage=="json":
                    profiles.remove_missing_profile_reference(self.lock,entries[0].id)
                sentinel.unlink()
                print(f"[info] restore crash: stage={stage}; protected={protected}; child_exit={process.returncode}; originals=unchanged; state=verified; sweep=verified.")

    def test_restore_sweep_is_exact_and_preserves_unknown_objects(self):
        for role in ("src","new"):
            database=self.lock.staging_dir/("pecunia-restore-"+role+"-"+"f"*32+".db")
            journal=Path(str(database)+"-journal")
            database.write_bytes(b"synthetic staging");journal.write_bytes(b"native role journal fixture")
            removed,_=profiles.remove_creation_residues(self.lock)
            self.assertEqual(removed,2)
            self.assertFalse(database.exists());self.assertFalse(journal.exists())
        names=["pecunia-restore-new-"+"a"*32+".db-journal",
               "pecunia-restore-new-"+"A"*32+".db",
               "pecunia-restore-src-"+"a"*31+".db","foreign.db","foreign.zip"]
        for name in names:(self.lock.staging_dir/name).write_bytes(b"untouched")
        self.assertEqual(profiles.remove_creation_residues(self.lock),(0,len(names)))
        for name in names:self.assertEqual((self.lock.staging_dir/name).read_bytes(),b"untouched")

    def test_restore_sweep_refuses_hardlink_and_anomalous_sidecars(self):
        database=self.lock.staging_dir/("pecunia-restore-new-"+"a"*32+".db")
        database.write_bytes(b"retained")
        target=self.root/"controlled-hardlink"
        os.link(database,target)
        self.assertEqual(profiles.remove_creation_residues(self.lock),(0,1))
        self.assertEqual(target.read_bytes(),b"retained")
        target.unlink()
        wal=Path(str(database)+"-wal");wal.write_bytes(b"unowned sidecar")
        profiles.remove_creation_residues(self.lock)
        self.assertEqual(database.read_bytes(),b"retained")
        self.assertEqual(wal.read_bytes(),b"unowned sidecar")



    def test_staging_swap_before_sink_is_refused_before_creation(self):
        import _winapi
        stage=self.lock.staging_dir
        saved=self.root/"own-saved-staging"
        target=self.root/"controlled-junction-target"
        target.mkdir()
        native=backup._check_manifest
        def manifest(*args):
            result=native(*args)
            stage.rename(saved)
            _winapi.CreateJunction(str(target),str(stage))
            return result
        try:
            with mock.patch.object(backup,"_check_manifest",manifest):
                with self.assertRaises(storage.StorageError):
                    self.restore()
            self.assertEqual(list(target.iterdir()),[],"Restore must not create S through a substituted staging junction")
        finally:
            if stage.is_junction():stage.rmdir()
            if saved.exists():saved.rename(stage)


    def test_foreign_database_appearing_before_replace_is_not_our_publication(self):
        native=profiles._publish_database
        foreign=[]
        def publish(source,target):
            target.write_bytes(b"foreign database sentinel")
            foreign.append(target)
            return native(source,target)
        with mock.patch.object(profiles,"_publish_database",publish):
            with self.assertRaises(storage.StorageError) as caught:
                self.restore()
        self.assertEqual(caught.exception.code,"storage.io")
        self.assertEqual(foreign[0].read_bytes(),b"foreign database sentinel")
        self.assertFalse(foreign[0].with_suffix(".json").exists())
        self.assertEqual(list(self.lock.staging_dir.iterdir()),[])


    def test_every_table_and_column_has_the_required_digest_scope(self):
        from tests.test_profile_protection import ContentDigest
        connection = ContentDigest.memory_database(self)
        tables = dict(connection.execute("SELECT name, name FROM sqlite_schema WHERE type='table'"))
        self.assertEqual(set(tables), set(storage.DIGEST_TABLES))
        for table in tables:
            columns = connection.execute(f"PRAGMA table_info({table})").fetchall()
            values = [1 if column[2] == "INTEGER" else "x" for column in columns]
            connection.execute(f"INSERT INTO {table} VALUES ({','.join('?' for _ in values)})", values)
        full = storage._content_digest(connection, "main")
        restore = storage._content_digest(connection, "main", for_restore=True)
        for table in tables:
            for column in connection.execute(f"PRAGMA table_info({table})").fetchall():
                connection.execute("SAVEPOINT isolated_change")
                value = 2 if column[2] == "INTEGER" else "y"
                connection.execute(f"UPDATE {table} SET {column[1]}=?", (value,))
                self.assertNotEqual(storage._content_digest(connection, "main"), full, (table,column[1]))
                current = storage._content_digest(connection, "main", for_restore=True)
                if table in {"backup_settings","auto_backup_copies"}:
                    self.assertEqual(current, restore, (table,column[1]))
                else:
                    self.assertNotEqual(current, restore, (table,column[1]))
                connection.execute("ROLLBACK TO isolated_change")
                connection.execute("RELEASE isolated_change")

    def test_commit_and_rollback_and_close_errors_do_not_publish(self):
        import sqlcipher3
        native = storage._connect
        for point in ("commit-before","commit-after","update-rollback","close"):
            reached = []
            class Broken:
                def __init__(self, connection): self.connection=connection
                def __getattr__(self, key): return getattr(self.connection,key)
                def execute(self,sql,*args):
                    if point=="update-rollback" and sql.startswith("UPDATE backup_settings"):
                        reached.append("update")
                        raise sqlcipher3.OperationalError("synthetic update")
                    if point=="commit-before" and sql=="COMMIT":
                        reached.append("commit")
                        raise sqlcipher3.OperationalError("synthetic commit")
                    result=self.connection.execute(sql,*args)
                    if point=="commit-after" and sql=="COMMIT":
                        reached.append("commit")
                        raise sqlcipher3.OperationalError("synthetic post-commit")
                    return result
                def rollback(self):
                    if point=="update-rollback":
                        reached.append("rollback")
                        raise sqlcipher3.OperationalError("synthetic rollback")
                    return self.connection.rollback()
                def close(self):
                    self.connection.close()
                    if point=="close":
                        reached.append("close")
                        raise sqlcipher3.OperationalError("synthetic close")
            def connect(path,mode,password, *, owner):
                connection=native(path,mode,password, owner=owner)
                return Broken(connection) if mode=="rw" else connection
            with self.subTest(point=point), mock.patch.object(storage,"_connect",connect):
                error=self.assert_refused("storage.io" if point == "close" else "internal")
            self.assertTrue(reached)
            if point=="update-rollback":self.assertIn("rollback",reached)

    def test_native_junctions_and_linked_restore_residues_are_preserved(self):
        import _winapi
        target=self.root/"controlled-restore-target";target.mkdir()
        sentinel=target/"sentinel";sentinel.write_bytes(b"foreign")
        path=self.lock.staging_dir/("pecunia-restore-new-"+"a"*32+".db")
        _winapi.CreateJunction(str(target),str(path))
        try:
            self.assertEqual(profiles.remove_creation_residues(self.lock),(0,1))
            self.assertEqual(sentinel.read_bytes(),b"foreign")
        finally:
            path.rmdir()

    def test_unverified_source_identity_is_not_adopted(self):
        original=backup._restore_digest
        replacements=[]
        def validate(path,*args,**kwargs):
            result=original(path,*args,**kwargs)
            if path.name.startswith("pecunia-restore-src"):
                saved=self.root/"owned-displaced-source"
                path.rename(saved)
                path.write_bytes(saved.read_bytes())
                replacements.append(path)
            return result
        with mock.patch.object(backup,"_restore_digest",validate):
            with self.assertRaises(storage.StorageError) as caught:
                self.restore()
        self.assertEqual(caught.exception.code,"storage.io")
        self.assertEqual(len(replacements),1)
        self.assertTrue(replacements[0].exists())
        self.assertTrue(caught.exception.__notes__)
        self.assertEqual(len(profiles.list_profiles(self.lock)),1)


    def test_source_sidecar_appearing_after_validation_blocks_publication(self):
        native=backup._restore_digest
        actors=[]
        def validate(path,*args,**kwargs):
            result=native(path,*args,**kwargs)
            if path.name.startswith("pecunia-restore-src"):
                wal=Path(str(path)+"-wal");wal.write_bytes(b"unowned WAL sentinel")
                actors.append(wal)
            return result
        with mock.patch.object(backup,"_restore_digest",validate):
            with self.assertRaises(storage.StorageError):
                self.restore()
        self.assertEqual(len(profiles.list_profiles(self.lock)),1)
        self.assertEqual(actors[0].read_bytes(),b"unowned WAL sentinel")


    def test_public_creation_time_is_new_and_internal_time_unchanged(self):
        with closing(profiles.open_profile(self.lock,self.source.id,None)) as connection:
            original=connection.execute("SELECT created_at FROM meta").fetchone()[0]
        with mock.patch.object(profiles,"_utc_timestamp",return_value="2027-01-02T03:04:05Z"):
            entry=self.restore()
        self.assertEqual(entry.created_at,"2027-01-02T03:04:05Z")
        with closing(profiles.open_profile(self.lock,entry.id,None)) as connection:
            self.assertEqual(connection.execute("SELECT created_at FROM meta").fetchone()[0],original)

    def test_password_policy_and_invalid_path_arguments_have_no_staging(self):
        for password in ("","short"," spaces password",False,b"password","secret\u0000test"):
            with self.subTest(password_type=type(password).__name__), self.assertRaises(storage.StorageError) as caught:
                self.restore(password=password)
            self.assertEqual(caught.exception.code,"password.policy")
            self.assertEqual(list(self.lock.staging_dir.iterdir()),[])
        for path in (None,0,b"file","bad\0path","bad\ud800path"):
            with self.assertRaises(storage.StorageError):
                backup.restore_profile(self.lock,path,name="Restored",password=None)
            self.assertEqual(list(self.lock.staging_dir.iterdir()),[])

    def test_archive_identity_change_is_refused_before_publishing(self):
        original=backup._restore_digest
        def validate(path,*args,**kwargs):
            result=original(path,*args,**kwargs)
            if path.name.startswith("pecunia-restore-new"):
                info=self.archive.stat()
                os.utime(self.archive,ns=(info.st_atime_ns,info.st_mtime_ns+1_000_000))
            return result
        before=self.state()
        with mock.patch.object(backup,"_restore_digest",validate):
            with self.assertRaises(storage.StorageError) as caught:
                self.restore()
        self.assertEqual(caught.exception.code,"storage.io")
        self.assertEqual(self.state(),before)
        self.assertEqual(list(self.lock.staging_dir.iterdir()),[])

    def test_archive_io_wrapped_by_zipfile_retains_io_classification(self):
        from tests.test_backup import ObservedFile
        native=Path.open
        reached=[]
        class ReadFailure:
            def __init__(self,file):self.file=file
            def __getattr__(self,key):return getattr(self.file,key)
            def read(self,*args):
                reached.append("read")
                raise OSError("synthetic archive read")
        def open_file(path,*args,**kwargs):
            file=native(path,*args,**kwargs)
            return ReadFailure(file) if path==self.archive else file
        with mock.patch.object(Path,"open",open_file):
            self.assert_refused("storage.io")
        self.assertTrue(reached)

    def test_lost_lock_during_staging_refuses_publication_and_retains_residue(self):
        native=backup._restore_digest
        def validate(*args,**kwargs):
            result=native(*args,**kwargs)
            self.lock.release()
            return result
        with mock.patch.object(backup,"_restore_digest",validate):
            with self.assertRaises(storage.StorageError) as caught:
                self.restore()
        self.assertEqual(caught.exception.code,"internal")
        self.assertTrue(caught.exception.__notes__)
        self.lock=profiles.acquire_instance_lock(self.root/"private")
        self.addCleanup(self.lock.release)
        self.assertEqual(len(profiles.list_profiles(self.lock)),1)
        profiles.remove_creation_residues(self.lock)
        self.assertEqual(list(self.lock.staging_dir.iterdir()),[])

    def test_restore_does_not_contact_backup_paths_or_create_new_folder(self):
        unc=r"\\restore-synthetic.invalid\no-contact\backup"
        with closing(profiles.open_profile(self.lock,self.source.id,None)) as connection:
            connection.execute("UPDATE backup_settings SET auto_enabled=1,folder=?,last_error_code='synthetic'",(unc,))
            with backup.create_profile_backup(self.lock,self.source.id,connection) as result:
                self.archive.write_bytes(result.path.read_bytes())
        native_stat=os.stat
        native_open=Path.open
        def reject(path):
            if str(path).startswith(unc):
                raise AssertionError("Restore contacted an archived backup path")
        def stat(path,*args,**kwargs):
            reject(path)
            return native_stat(path,*args,**kwargs)
        def opened(path,*args,**kwargs):
            reject(path)
            return native_open(path,*args,**kwargs)
        with mock.patch.object(os,"stat",stat), mock.patch.object(Path,"open",opened):
            entry=self.restore()
        self.assertFalse((self.lock.data_dir/"backups").exists())
        with closing(profiles.open_profile(self.lock,entry.id,None)) as connection:
            self.assertEqual(connection.execute("SELECT * FROM backup_settings").fetchone(),EXPECTED_DEFAULTS)

    def test_real_multiblock_zip64_round_trip_has_bounded_database_streams(self):
        from tests.test_backup import ObservedFile
        product="a"*32
        with closing(profiles.open_profile(self.lock,self.source.id,None)) as connection:
            def seed(db):
                db.execute("INSERT INTO products(id,name,name_key,type,position) VALUES (?, 'Synthetic','synthetic','cash',0)",(product,))
                db.executemany("INSERT INTO transactions(id,product_id,date,kind,amount_minor,description,note,created_at,updated_at) "
                    "VALUES (?,?,'2026-11-26','expense',-3000,'Synthetic',?,'2026-11-26T12:00:00Z','2026-11-26T12:00:00Z')",
                    [(f"{i:032x}",product,"x"*2000) for i in range(1200)])
            storage.write(connection,storage.read_revision(connection),seed)
            expected=rows(connection)
            with mock.patch.object(zipfile,"ZIP64_LIMIT",1024):
                with backup.create_profile_backup(self.lock,self.source.id,connection) as result:
                    self.archive.write_bytes(result.path.read_bytes())
        self.assertIn(b"PK\x06\x06",self.archive.read_bytes())
        native_open=Path.open
        reads=[];writes=[]
        class Stream:
            def __init__(self,file):self.file=file
            def __getattr__(self,key):return getattr(self.file,key)
            def __enter__(self):return self
            def __exit__(self,*args):return self.file.__exit__(*args)
            def read(self,size=-1):
                if not 0<size<=backup.BLOCK_SIZE:raise AssertionError("Unbounded DB read")
                reads.append(size)
                return self.file.read(size)
            def write(self,block):
                writes.append(len(block))
                if len(block)>backup.BLOCK_SIZE:raise AssertionError("Unbounded DB write")
                return self.file.write(block)
        def opened(path,*args,**kwargs):
            file=native_open(path,*args,**kwargs)
            return Stream(file) if path.name.startswith("pecunia-restore-") else file
        with mock.patch.object(Path,"open",opened):
            entry=self.restore()
        self.assertGreater(len(writes),4)
        self.assertTrue(reads)
        self.assertLessEqual(max(writes),backup.BLOCK_SIZE)
        with closing(profiles.open_profile(self.lock,entry.id,None)) as connection:
            actual=rows(connection)
            for table in expected:
                if table not in {"backup_settings","auto_backup_copies"}:
                    self.assertEqual(actual[table],expected[table],table)
        print(f"[info] restore reduced ZIP64: {len(expected['transactions'])} movements; {len(writes)} writes; maximum {max(writes)} bytes.")

    def test_corrupt_database_error_during_full_validation_is_damage_not_io(self):
        import sqlcipher3
        native=storage._connect
        seen=[]
        class Damaged:
            def __init__(self,connection):self.connection=connection
            def __getattr__(self,key):return getattr(self.connection,key)
            def execute(self,sql,*args):
                if sql=="PRAGMA integrity_check":
                    seen.append(sql)
                    error=sqlcipher3.DatabaseError("synthetic corrupt page")
                    error.sqlite_errorcode=sqlcipher3.SQLITE_CORRUPT
                    raise error
                return self.connection.execute(sql,*args)
        def connect(path,mode,password, *, owner):
            connection=native(path,mode,password, owner=owner)
            return Damaged(connection) if path.name.startswith("pecunia-restore-src") else connection
        with mock.patch.object(storage,"_connect",connect):
            self.assert_refused("profile.damaged")
        self.assertEqual(seen,["PRAGMA integrity_check"])


    def test_public_file_bytes_are_verified_independently_after_writing(self):
        from contextlib import contextmanager
        profiles.set_profile_avatar(self.lock,self.source.id,png(4,3))
        with closing(profiles.open_profile(self.lock,self.source.id,None)) as connection:
            with backup.create_profile_backup(self.lock,self.source.id,connection) as result:
                self.archive.write_bytes(result.path.read_bytes())
        native=backup._restore_writer
        for role in (".json.tmp-",".png.tmp-"):
            class Changed:
                def __init__(self,file):self.file=file
                def __getattr__(self,key):return getattr(self.file,key)
                def write(self,block):
                    wrong=(block.replace(b"Restored",b"Tampered") if role==".json.tmp-"
                           else bytes([block[0]^255])+block[1:])
                    self.file.write(wrong)
                    return len(block)
            @contextmanager
            def writer(lock,path,owned):
                with native(lock,path,owned) as file:
                    yield Changed(file) if role in path.name else file
            with self.subTest(role=role), mock.patch.object(backup,"_restore_writer",writer):
                self.assert_refused("backup.verification")


    def test_replaced_new_file_is_never_modified_by_the_rw_connection(self):
        with closing(profiles.open_profile(self.lock,self.source.id,None)) as connection:
            connection.execute("UPDATE backup_settings SET copies=7")
            with backup.create_profile_backup(self.lock,self.source.id,connection) as result:
                self.archive.write_bytes(result.path.read_bytes())
        native=storage._connect
        foreign=[]
        expected=[]
        def connect(path,mode,password, *, owner):
            if path.name.startswith("pecunia-restore-new") and mode=="rw" and not foreign:
                displaced=self.root/"own-displaced-new"
                path.rename(displaced)
                path.write_bytes(displaced.read_bytes())
                foreign.append(path)
                expected.append(digest(path))
            return native(path,mode,password, owner=owner)
        with mock.patch.object(storage,"_connect",connect):
            with self.assertRaises(storage.StorageError):
                self.restore()
        self.assertEqual(len(foreign),1)
        self.assertEqual(digest(foreign[0]),expected[0],"The replacement must be closed without any write")
        with closing(native(foreign[0].absolute(),"ro",None, owner=self.lock.temporary_connections)) as connection:
            self.assertEqual(connection.execute("SELECT copies FROM backup_settings").fetchone(),(7,))


    def test_native_archive_access_denied_is_io_without_changes(self):
        from tests.test_profile_metadata import deny_read, allow_read
        before=self.state()
        fingerprint=digest(self.archive)
        deny_read(self.archive)
        try:
            with self.assertRaises(storage.StorageError) as caught:
                self.restore()
            self.assertEqual(caught.exception.code,"storage.io")
            self.assertEqual(list(self.lock.staging_dir.iterdir()),[])
        finally:
            allow_read(self.archive)
        self.assertEqual(self.state(),before)
        self.assertEqual(digest(self.archive),fingerprint)

    def test_archive_regular_looking_reparse_flag_is_refused_before_reading(self):
        import stat
        native=os.lstat
        def lstat(path,*args,**kwargs):
            info=native(path,*args,**kwargs)
            if str(path)==str(self.archive):
                values={key:getattr(info,key) for key in dir(info) if key.startswith("st_")}
                values["st_file_attributes"]=getattr(info,"st_file_attributes",0)|stat.FILE_ATTRIBUTE_REPARSE_POINT
                return SimpleNamespace(**values)
            return info
        with mock.patch.object(os,"lstat",lstat):
            self.assert_refused("storage.io")

    def test_cleanup_failure_after_success_reports_residue_without_rollback(self):
        native=Path.unlink
        retained=[]
        def unlink(path,*args,**kwargs):
            if path.name.startswith("pecunia-restore-src"):
                retained.append(path)
                raise PermissionError("synthetic cleanup refusal")
            return native(path,*args,**kwargs)
        with mock.patch.object(Path,"unlink",unlink):
            with self.assertRaises(storage.StorageError) as caught:
                self.restore()
        self.assertEqual(caught.exception.code,"storage.io")
        self.assertIn("was restored",str(caught.exception))
        self.assertEqual(len(profiles.list_profiles(self.lock)),2)
        self.assertEqual(len(retained),1)
        self.assertTrue(retained[0].exists())
        profiles.remove_creation_residues(self.lock)
        self.assertEqual(list(self.lock.staging_dir.iterdir()),[])

    def test_primary_error_survives_cleanup_refusal(self):
        native=Path.unlink
        def unlink(path,*args,**kwargs):
            if path.name.startswith("pecunia-restore-src"):
                raise PermissionError("synthetic cleanup")
            return native(path,*args,**kwargs)
        with mock.patch.object(Path,"unlink",unlink), mock.patch.object(backup,"_restore_digest",
                side_effect=storage.StorageError("profile.damaged","synthetic primary")):
            with self.assertRaises(storage.StorageError) as caught:
                self.restore()
        self.assertEqual(caught.exception.code,"profile.damaged")
        self.assertTrue(caught.exception.__notes__)
        self.assertEqual(len(profiles.list_profiles(self.lock)),1)
        profiles.remove_creation_residues(self.lock)

    def test_complete_validation_failures_stop_before_new_copy(self):
        import sqlcipher3
        source=profiles.create_profile(self.lock,"Encrypted checks","SyntheticPassword-42!","CHF")
        with closing(profiles.open_profile(self.lock,source.id,"SyntheticPassword-42!")) as connection:
            with backup.create_profile_backup(self.lock,source.id,connection) as result:
                self.archive.write_bytes(result.path.read_bytes())
        queries=["PRAGMA integrity_check","PRAGMA cipher_integrity_check","PRAGMA foreign_key_check",
                 *storage.INVARIANT_QUERIES.values()]
        native=storage._connect
        for bad_query in queries:
            seen=[]
            class FailedQuery:
                def __init__(self,connection):self.connection=connection
                def __getattr__(self,key):return getattr(self.connection,key)
                def execute(self,sql,*args):
                    if sql==bad_query:
                        seen.append(sql)
                        return SimpleNamespace(fetchall=lambda:[("synthetic anomaly",)],fetchone=lambda:(1,))
                    return self.connection.execute(sql,*args)
            def connect(path,mode,password, *, owner):
                connection=native(path,mode,password, owner=owner)
                return FailedQuery(connection) if path.name.startswith("pecunia-restore-src") else connection
            before=self.state()
            with self.subTest(query=bad_query), mock.patch.object(storage,"_connect",connect):
                with self.assertRaises(storage.StorageError) as caught:
                    self.restore(password="SyntheticPassword-42!")
            self.assertEqual(caught.exception.code,"profile.damaged")
            self.assertEqual(seen,[bad_query])
            self.assertEqual(self.state(),before)
            self.assertEqual(list(self.lock.staging_dir.iterdir()),[])

    def test_unicode_password_is_normalized_without_rekey(self):
        import unicodedata
        password="SécretPassword42!"
        profiles.protect_profile(self.lock,self.source.id,password)
        with closing(profiles.open_profile(self.lock,self.source.id,password)) as connection:
            with backup.create_profile_backup(self.lock,self.source.id,connection) as result:
                self.archive.write_bytes(result.path.read_bytes())
        entry=self.restore(password=unicodedata.normalize("NFD",password))
        with closing(profiles.open_profile(self.lock,entry.id,password)) as connection:
            storage._validate(connection,encrypted=True,expected_currency="GBP",full_integrity=True)


    def test_short_member_reads_and_premature_eof_have_distinct_outcomes(self):
        native=zipfile.ZipExtFile.read
        for mode in ("short","eof"):
            calls=[]
            def read(member,size=-1):
                if str(member.name).endswith(".db"):
                    calls.append(size)
                    if mode=="eof" and len(calls)>1:
                        return b""
                    return native(member,min(size,7))
                return native(member,size)
            with self.subTest(mode=mode), mock.patch.object(zipfile.ZipExtFile,"read",read):
                if mode=="short":
                    self.restore(name="Short reads")
                else:
                    self.assert_refused("backup.invalid_archive")
            self.assertGreater(len(calls),1)

    def test_member_open_and_read_io_errors_clean_the_owned_source(self):
        native_open=zipfile.ZipFile.open
        native_read=zipfile.ZipExtFile.read
        for point in ("open","read"):
            reached=[]
            def opened(archive,name,*args,**kwargs):
                filename=name.filename if isinstance(name,zipfile.ZipInfo) else str(name)
                if filename.endswith(".db"):
                    reached.append(point)
                    if point=="open":
                        raise PermissionError("synthetic member-open refusal")
                return native_open(archive,name,*args,**kwargs)
            def read(member,*args,**kwargs):
                if str(member.name).endswith(".db"):
                    raise OSError("synthetic member-read failure")
                return native_read(member,*args,**kwargs)
            with self.subTest(point=point), mock.patch.object(zipfile.ZipFile,"open",opened):
                if point=="read":
                    with mock.patch.object(zipfile.ZipExtFile,"read",read):
                        self.assert_refused("storage.io")
                else:
                    self.assert_refused("storage.io")
            self.assertTrue(reached)

    def test_original_identifier_is_rejected_even_when_free_in_new_library(self):
        before=self.state()
        archive_hash=digest(self.archive)
        with profiles.acquire_instance_lock(self.root/"other-private") as lock:
            with mock.patch.object(profiles,"new_profile_id",return_value=self.source.id):
                with self.assertRaises(storage.StorageError) as caught:
                    backup.restore_profile(lock,self.archive,name="Other library",password=None)
            self.assertEqual(caught.exception.code,"storage.io")
            self.assertEqual(profiles.list_profiles(lock),[])
            self.assertEqual(list(lock.staging_dir.iterdir()),[])
        self.assertEqual(self.state(),before)
        self.assertEqual(digest(self.archive),archive_hash)

    def test_names_include_unavailable_profiles_and_unicode_casefold(self):
        profiles.rename_profile(self.lock,self.source.id,"Straße É")
        database=self.lock.profiles_dir/(self.source.id+".db")
        saved=self.root/"own-unavailable-original.db"
        database.rename(saved)
        try:
            with self.assertRaises(storage.StorageError) as caught:
                self.restore(name=" STRASSE E\u0301 ")
            self.assertEqual(caught.exception.code,"profile.name_conflict")
            self.assertEqual(list(self.lock.staging_dir.iterdir()),[])
        finally:
            saved.rename(database)


    def test_source_binary_open_is_bound_before_creating_new_copy(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        from contextlib import contextmanager
        foreign_plain=self.root/"controlled-foreign-plain.db"
        storage.create_database(foreign_plain,None,"GBP", owner=temporary_connections)
        plain_bytes=foreign_plain.read_bytes()
        for protected in (False,True):
            password="SyntheticPassword-42!" if protected else None
            if protected:
                profiles.protect_profile(self.lock,self.source.id,password)
            with closing(profiles.open_profile(self.lock,self.source.id,password)) as connection:
                with backup.create_profile_backup(self.lock,self.source.id,connection) as result:
                    self.archive.write_bytes(result.path.read_bytes())
            before=self.state()
            validated=[]
            swapped=[]
            new_writers=[]
            native_digest=backup._restore_digest
            native_folders=backup._folders
            native_writer=backup._restore_writer
            def validate(path,*args,**kwargs):
                result=native_digest(path,*args,**kwargs)
                if path.name.startswith("pecunia-restore-src"):validated.append(True)
                return result
            def folders(lock):
                native_folders(lock)
                if validated and not swapped:
                    source=next(p for p in lock.staging_dir.iterdir() if p.name.startswith("pecunia-restore-src"))
                    saved=self.root/("own-displaced-source-"+str(protected))
                    source.rename(saved)
                    source.write_bytes(plain_bytes)
                    swapped.append(source)
            @contextmanager
            def writer(lock,path,owned):
                if path.name.startswith("pecunia-restore-new"):new_writers.append(path)
                with native_writer(lock,path,owned) as file:
                    yield file
            with mock.patch.object(backup,"_restore_digest",validate), mock.patch.object(backup,"_folders",folders), \
                    mock.patch.object(backup,"_restore_writer",writer):
                with self.assertRaises(storage.StorageError):
                    self.restore(password=password)
            self.assertEqual(self.state(),before)
            self.assertEqual(new_writers,[],"No N may be created from a substituted source, including plaintext for a protected backup")
            self.assertEqual(swapped[0].read_bytes(),plain_bytes)
            # Only fixture-owned replacement; the runtime correctly retained this unowned identity.
            swapped[0].unlink()
            profiles.remove_creation_residues(self.lock)


    def test_public_write_sync_and_replace_faults_preserve_originals(self):
        import errno
        profiles.set_profile_avatar(self.lock,self.source.id,png(4,3))
        with closing(profiles.open_profile(self.lock,self.source.id,None)) as connection:
            with backup.create_profile_backup(self.lock,self.source.id,connection) as result:
                self.archive.write_bytes(result.path.read_bytes())
        native_open=Path.open
        native_public=backup._restore_public_file
        native_replace=os.replace
        for role in (".png",".json"):
            for point in ("write","sync","replace"):
                reached=[]
                class Partial:
                    def __init__(self,file):self.file=file
                    def __getattr__(self,key):return getattr(self.file,key)
                    def write(self,block):
                        self.file.write(block[:7])
                        reached.append(point)
                        raise OSError(errno.ENOSPC,"synthetic partial public write")
                def opened(path,*args,**kwargs):
                    file=native_open(path,*args,**kwargs)
                    return Partial(file) if point=="write" and role+".tmp-" in path.name else file
                def sync(descriptor):
                    reached.append(point)
                    raise OSError(errno.EIO,"synthetic public fsync")
                def public(lock,path,content,owned):
                    if point=="sync" and path.suffix==role:
                        with mock.patch.object(os,"fsync",sync):
                            return native_public(lock,path,content,owned)
                    return native_public(lock,path,content,owned)
                def replace(source,target):
                    if point=="replace" and Path(target).suffix==role:
                        reached.append(point)
                        raise PermissionError("synthetic public replace")
                    return native_replace(source,target)
                with self.subTest(role=role,point=point), mock.patch.object(Path,"open",opened), \
                        mock.patch.object(backup,"_restore_public_file",public), mock.patch.object(os,"replace",replace):
                    self.assert_refused("storage.io")
                self.assertEqual(reached,[point])

    def test_actual_database_open_boundary_before_and_after_publication(self):
        import sqlcipher3
        native=sqlcipher3.connect
        for role in ("src-ro","new-rw","new-ro","published-ro"):
            reached=[]
            def connect(database_argument,*args,**kwargs):
                text=str(database_argument)
                selected=(("pecunia-restore-src-" in text and "mode=ro" in text) if role=="src-ro" else
                          ("pecunia-restore-new-" in text and ("mode=rw" if role=="new-rw" else "mode=ro") in text)
                          if role.startswith("new-") else "/profiles/" in text and "mode=ro" in text)
                if selected:
                    reached.append(role)
                    error=sqlcipher3.OperationalError("synthetic driver open failure")
                    error.sqlite_errorcode=sqlcipher3.SQLITE_CANTOPEN
                    raise error
                return native(database_argument,*args,**kwargs)
            before=self.state()
            with self.subTest(role=role), mock.patch.object(sqlcipher3,"connect",connect):
                with self.assertRaises(storage.StorageError) as caught:
                    self.restore(name=role)
            self.assertEqual(reached,[role])
            self.assertEqual(caught.exception.code,"profile.restore_unverified" if role=="published-ro" else "storage.io")
            actual=self.state()
            self.assertEqual({name:actual[name] for name in before},before)
            self.assertEqual(list(self.lock.staging_dir.iterdir()),[])
            entries=[p for p in profiles.list_profiles(self.lock) if p.name==role]
            self.assertEqual(len(entries),1 if role=="published-ro" else 0)
            if entries:
                with closing(profiles.open_profile(self.lock,entries[0].id,None)) as connection:
                    self.assertEqual(connection.execute("SELECT * FROM backup_settings").fetchone(),EXPECTED_DEFAULTS)

    def test_binary_restore_writer_preserves_final_control_z(self):
        path=self.lock.staging_dir/("pecunia-restore-src-"+"a"*32+".db")
        owned={}
        content=b"Synthetic binary boundary\x1a"
        with backup._restore_writer(self.lock,path,owned) as file:
            file.write(content)
        self.assertEqual(path.read_bytes(),content)
        backup._restore_cleanup(self.lock,owned,set())
        self.assertFalse(path.exists())


    def test_unexpected_journals_are_retained_in_process_not_claimed_as_ours(self):
        native_digest=backup._restore_digest
        native_reset=backup._restore_reset
        for role in ("src","new"):
            journals=[]
            def add(path):
                journal=Path(str(path)+"-journal")
                journal.write_bytes(b"foreign journal sentinel")
                journals.append(journal)
            def validate(path,*args,**kwargs):
                result=native_digest(path,*args,**kwargs)
                if role=="src" and path.name.startswith("pecunia-restore-src"):
                    add(path)
                return result
            def reset(path,*args,**kwargs):
                if role=="new":add(path)
                return native_reset(path,*args,**kwargs)
            with self.subTest(role=role), mock.patch.object(backup,"_restore_digest",validate), \
                    mock.patch.object(backup,"_restore_reset",reset):
                with self.assertRaises(storage.StorageError) as caught:
                    self.restore()
            self.assertEqual(caught.exception.code,"storage.journal_present")
            self.assertEqual(len(profiles.list_profiles(self.lock)),1)
            self.assertTrue(journals[0].exists(),"A refused, externally introduced journal is not an in-process cleanup target")
            self.assertEqual(journals[0].read_bytes(),b"foreign journal sentinel")
            journals[0].unlink()  # Fixture-owned actor file, never runtime cleanup.
            profiles.remove_creation_residues(self.lock)


    def test_metadata_modified_after_its_writer_returns_is_not_adopted(self):
        native=backup._restore_public_file
        changed=[]
        def public(lock,path,content,owned):
            result=native(lock,path,content,owned)
            if path.suffix==".json":
                body=path.read_bytes().replace(b"Restored",b"Tampered")
                path.write_bytes(body)
                changed.append(path)
            return result
        with mock.patch.object(backup,"_restore_public_file",public):
            self.assert_refused("storage.io")
        self.assertEqual(len(changed),1)


    def test_native_invalid_database_text_is_refused_without_raw_driver_error(self):
        temporary_connections = storage.TemporaryConnections()
        self.addCleanup(temporary_connections.finish)
        from tests.test_backup_inspection import write_zip
        with zipfile.ZipFile(self.archive) as archive:
            manifest=json.loads(archive.read("manifest.json"))
            body=archive.read(manifest["database_file"])
        hostile=self.root/"controlled-invalid-text.db"
        hostile.write_bytes(body)
        with closing(storage._connect(hostile.absolute(),"rw",None, owner=temporary_connections)) as connection:
            connection.execute("INSERT INTO products(id,name,name_key,type,position) VALUES (?, 'Synthetic','synthetic','cash',0)",("a"*32,))
            connection.execute("INSERT INTO transactions(id,product_id,date,kind,amount_minor,description,note,created_at,updated_at) "
                "VALUES (?,?,'2026-11-26','expense',-1,'Synthetic',CAST(X'80' AS TEXT),'2026-11-26T12:00:00Z','2026-11-26T12:00:00Z')",
                ("b"*32,"a"*32))
        body=hostile.read_bytes()
        manifest.update(database_size=len(body),database_sha256=hashlib.sha256(body).hexdigest())
        write_zip(self.archive,[(manifest["database_file"],body,zipfile.ZIP_DEFLATED),
                               ("manifest.json",json.dumps(manifest).encode(),zipfile.ZIP_DEFLATED)])
        self.assert_refused("profile.damaged")


    def test_invalid_text_in_preserved_and_reset_tables_is_refused_before_new_copy(self):
        from tests.test_storage import put_invalid_text, assert_private_error, BOUNDARY_PASSWORD
        native_writer = backup._restore_writer
        for table in ("transactions", "backup_settings", "auto_backup_copies"):
            for protected in (False, True):
                password = BOUNDARY_PASSWORD if protected else None
                entry = profiles.create_profile(self.lock, table + str(protected), password, "CHF")
                with closing(profiles.open_profile(self.lock, entry.id, password)) as connection:
                    put_invalid_text(connection, table)
                    # A backup preserves bytes. Its structural validation does not claim to scan every TEXT value.
                    with backup.create_profile_backup(self.lock, entry.id, connection) as result:
                        self.archive.write_bytes(result.path.read_bytes())
                inspected = backup.inspect_backup(self.lock, self.archive)
                self.assertEqual(inspected.currency_code, "CHF")
                before, archive_hash = self.state(), digest(self.archive)
                created = []
                def writer(lock, path, owned):
                    created.append(path.name)
                    return native_writer(lock, path, owned)
                with self.subTest(table=table, protected=protected), mock.patch.object(backup, "_restore_writer", writer):
                    try:
                        self.restore(name="Refused " + table + str(protected), password=password)
                    except storage.StorageError as error:
                        assert_private_error(self, error, "profile.damaged")
                    else:
                        self.fail("Restore accepted invalid source TEXT")
                self.assertEqual(len(created), 1)
                self.assertTrue(created[0].startswith("pecunia-restore-src-"))
                self.assertEqual(self.state(), before)
                self.assertEqual(digest(self.archive), archive_hash)
                self.assertEqual(list(self.lock.staging_dir.iterdir()), [])

    def test_uncoded_source_read_errors_have_safe_non_damage_code(self):
        import sqlcipher3
        from tests.test_storage import INVALID_TEXT_MARKER, BOUNDARY_PASSWORD, assert_private_error
        native = storage._connect
        missing = object()
        for code in (missing, None, "11", True):
            reached = []
            class Failure:
                def __init__(self, connection): self.connection = connection
                def __getattr__(self, name): return getattr(self.connection, name)
                @property
                def text_factory(self): return self.connection.text_factory
                @text_factory.setter
                def text_factory(self, value): self.connection.text_factory = value
                def execute(self, sql, *args):
                    if sql == "PRAGMA integrity_check":
                        reached.append(sql)
                        raise driver_error
                    return self.connection.execute(sql, *args)
            driver_error = sqlcipher3.OperationalError(INVALID_TEXT_MARKER + BOUNDARY_PASSWORD)
            if code is not missing:
                driver_error.sqlite_errorcode = code
            def connect(path, mode, password, *, owner):
                connection = native(path, mode, password, owner=owner)
                return Failure(connection) if path.name.startswith("pecunia-restore-src-") else connection
            with mock.patch.object(storage, "_connect", connect):
                error = self.assert_refused("internal")
            assert_private_error(self, error, "internal")
            self.assertEqual(reached, ["PRAGMA integrity_check"])

    def test_invalid_new_text_and_post_publication_read_failure_preserve_boundary(self):
        import sqlcipher3
        from tests.test_storage import put_invalid_text, assert_private_error, INVALID_TEXT_MARKER, BOUNDARY_PASSWORD
        native_reset = backup._restore_reset
        def reset(path, password, **kwargs):
            native_reset(path, password, **kwargs)
            with backup._restore_connection(path, password, "rw", owner=kwargs["owner"]) as connection:
                put_invalid_text(connection)
        with mock.patch.object(backup, "_restore_reset", reset):
            error = self.assert_refused("profile.damaged")
        assert_private_error(self, error, "profile.damaged")
        native = storage._connect
        class Failure:
            def __init__(self, connection): self.connection = connection
            def __getattr__(self, name): return getattr(self.connection, name)
            @property
            def text_factory(self): return self.connection.text_factory
            @text_factory.setter
            def text_factory(self, value): self.connection.text_factory = value
            def execute(self, sql, *args):
                if sql == "PRAGMA integrity_check":
                    raise sqlcipher3.OperationalError(INVALID_TEXT_MARKER + BOUNDARY_PASSWORD)
                return self.connection.execute(sql, *args)
        def connect(path, mode, password, *, owner):
            connection = native(path, mode, password, owner=owner)
            return Failure(connection) if path.parent == self.lock.profiles_dir and path.stem != self.source.id else connection
        before, archive_hash = self.state(), digest(self.archive)
        with mock.patch.object(storage, "_connect", connect):
            try:
                self.restore()
            except storage.StorageError as error:
                assert_private_error(self, error, "profile.restore_unverified")
            else:
                self.fail("Post-publication failure was hidden")
        actual = self.state()
        self.assertEqual({name: actual[name] for name in before}, before)
        self.assertEqual(digest(self.archive), archive_hash)
        entry = next(p for p in profiles.list_profiles(self.lock) if p.id != self.source.id)
        with closing(profiles.open_profile(self.lock, entry.id, None)) as connection:
            self.assertEqual(connection.execute("SELECT * FROM backup_settings").fetchone(), EXPECTED_DEFAULTS)

    def test_validation_and_backup_cleanup_keep_primary_error_private(self):
        import sqlcipher3
        from tests.test_storage import INVALID_TEXT_MARKER, BOUNDARY_PASSWORD, assert_private_error
        with closing(profiles.open_profile(self.lock, self.source.id, None)) as connection:
            original_factory = lambda raw: raw.decode("utf-8")
            connection.text_factory = original_factory
            class Failure:
                def __getattr__(self, name): return getattr(connection, name)
                @property
                def text_factory(self): return connection.text_factory
                @text_factory.setter
                def text_factory(self, value): connection.text_factory = value
                def execute(self, sql, *args):
                    if sql == "PRAGMA integrity_check":
                        raise sqlcipher3.OperationalError(INVALID_TEXT_MARKER + BOUNDARY_PASSWORD)
                    return connection.execute(sql, *args)
                def rollback(self):
                    connection.rollback()
                    raise sqlcipher3.OperationalError(INVALID_TEXT_MARKER + BOUNDARY_PASSWORD)
            before = self.state()
            try:
                with backup.create_profile_backup(self.lock, self.source.id, Failure()):
                    self.fail("Failed validation produced a backup")
            except storage.StorageError as error:
                assert_private_error(self, error, "internal")
                self.assertTrue(error.__notes__)
            else:
                self.fail("Backup ignored failed validation")
            self.assertEqual(self.state(), before)
            self.assertIs(connection.text_factory, original_factory)
            self.assertFalse(connection.in_transaction)
            self.assertEqual(connection.execute("SELECT data_revision FROM meta").fetchone(), (0,))

    def test_restore_secondary_rollback_close_errors_do_not_expose_driver_context(self):
        import sqlcipher3
        from tests.test_storage import INVALID_TEXT_MARKER, BOUNDARY_PASSWORD, assert_private_error
        native = storage._connect
        class Failure:
            def __init__(self, connection): self.connection = connection
            def __getattr__(self, name): return getattr(self.connection, name)
            def execute(self, sql, *args):
                if sql.startswith("UPDATE backup_settings"):
                    raise sqlcipher3.OperationalError(INVALID_TEXT_MARKER + BOUNDARY_PASSWORD)
                return self.connection.execute(sql, *args)
            def rollback(self):
                self.connection.rollback()
                raise sqlcipher3.OperationalError(INVALID_TEXT_MARKER + BOUNDARY_PASSWORD)
            def close(self):
                self.connection.close()
                raise sqlcipher3.OperationalError(INVALID_TEXT_MARKER + BOUNDARY_PASSWORD)
        def connect(path, mode, password, *, owner):
            connection = native(path, mode, password, owner=owner)
            return Failure(connection) if mode == "rw" else connection
        with mock.patch.object(storage, "_connect", connect):
            error = self.assert_refused("internal")
        assert_private_error(self, error, "internal")
        self.assertTrue(error.__notes__)


    def test_archive_decoding_and_cleanup_errors_have_no_private_exception_chain(self):
        from tests.test_backup_inspection import write_zip
        from tests.test_storage import INVALID_TEXT_BYTES, assert_private_error, INVALID_TEXT_MARKER, BOUNDARY_PASSWORD
        with zipfile.ZipFile(self.archive) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            body = archive.read(manifest["database_file"])
        write_zip(self.archive, [(manifest["database_file"], body, zipfile.ZIP_DEFLATED),
                               ("manifest.json", INVALID_TEXT_BYTES, zipfile.ZIP_DEFLATED)])
        for action in (lambda: backup.inspect_backup(self.lock, self.archive), self.restore):
            before, original = self.state(), digest(self.archive)
            try:
                action()
            except storage.StorageError as error:
                assert_private_error(self, error, "backup.invalid_archive")
            else:
                self.fail("Invalid UTF-8 archive was accepted")
            self.assertEqual(self.state(), before)
            self.assertEqual(digest(self.archive), original)
            self.assertEqual(list(self.lock.staging_dir.iterdir()), [])

    def test_post_success_cleanup_filesystem_error_is_sanitized(self):
        from tests.test_storage import INVALID_TEXT_MARKER, BOUNDARY_PASSWORD, assert_private_error
        before = self.state()
        with mock.patch.object(backup, "_restore_cleanup",
                               side_effect=PermissionError(13, INVALID_TEXT_MARKER + BOUNDARY_PASSWORD, "synthetic-private-path")):
            try:
                self.restore()
            except storage.StorageError as error:
                assert_private_error(self, error, "storage.io")
                self.assertIn("was restored", str(error))
            else:
                self.fail("Cleanup failure was hidden")
        actual = self.state()
        self.assertEqual({name: actual[name] for name in before}, before)
        entry = next(p for p in profiles.list_profiles(self.lock) if p.id != self.source.id)
        with closing(profiles.open_profile(self.lock, entry.id, None)) as connection:
            self.assertEqual(connection.execute("SELECT * FROM backup_settings").fetchone(), EXPECTED_DEFAULTS)


    def test_sweep_preserves_database_when_associated_journal_is_linked_or_junction(self):
        import _winapi
        database = self.lock.staging_dir / ("pecunia-restore-new-" + "f"*32 + ".db")
        journal = Path(str(database) + "-journal")
        database.write_bytes(b"owned synthetic staging")
        target = self.root / "foreign-synthetic-journal"
        target.write_bytes(b"foreign synthetic sentinel")
        os.link(target, journal)
        self.assertEqual(profiles.remove_creation_residues(self.lock)[0], 0)
        self.assertEqual(database.read_bytes(), b"owned synthetic staging")
        self.assertEqual(journal.read_bytes(), b"foreign synthetic sentinel")
        self.assertEqual(target.read_bytes(), b"foreign synthetic sentinel")
        journal.unlink()
        directory = self.root / "foreign-journal-directory"
        directory.mkdir()
        (directory / "sentinel").write_bytes(b"foreign")
        _winapi.CreateJunction(str(directory), str(journal))
        try:
            self.assertEqual(profiles.remove_creation_residues(self.lock)[0], 0)
            self.assertEqual(database.read_bytes(), b"owned synthetic staging")
            self.assertEqual((directory / "sentinel").read_bytes(), b"foreign")
        finally:
            journal.rmdir()

    def test_png_modified_after_its_writer_returns_is_not_adopted(self):
        profiles.set_profile_avatar(self.lock, self.source.id, png(4, 3))
        with closing(profiles.open_profile(self.lock, self.source.id, None)) as connection:
            with backup.create_profile_backup(self.lock, self.source.id, connection) as result:
                self.archive.write_bytes(result.path.read_bytes())
        native = backup._restore_public_file
        changed = []
        def public(lock, path, content, owned):
            result = native(lock, path, content, owned)
            if path.suffix == ".png":
                path.write_bytes(content[:-1] + bytes([content[-1] ^ 1]))
                changed.append(path)
            return result
        with mock.patch.object(backup, "_restore_public_file", public):
            self.assert_refused("storage.io")
        self.assertEqual(len(changed), 1)


    def test_unknown_driver_errors_outside_validation_are_not_claimed_as_io_or_damage(self):
        import sqlcipher3
        from tests.test_storage import INVALID_TEXT_MARKER, BOUNDARY_PASSWORD, assert_private_error
        native = storage._connect
        for stage in ("begin", "defaults", "update"):
            reached = []
            class Failure:
                def __init__(self, connection): self.connection = connection
                def __getattr__(self, name): return getattr(self.connection, name)
                @property
                def text_factory(self): return self.connection.text_factory
                @text_factory.setter
                def text_factory(self, value): self.connection.text_factory = value
                def execute(self, sql, *args):
                    selected = ((stage == "begin" and sql == "BEGIN") or
                                (stage == "defaults" and sql == "SELECT * FROM backup_settings") or
                                (stage == "update" and sql.startswith("UPDATE backup_settings")))
                    if selected:
                        reached.append(stage)
                        raise sqlcipher3.OperationalError(INVALID_TEXT_MARKER + BOUNDARY_PASSWORD)
                    return self.connection.execute(sql, *args)
            def connect(path, mode, password, *, owner):
                connection = native(path, mode, password, owner=owner)
                selected = ((stage == "begin" and path.name.startswith("pecunia-restore-src-")) or
                            (stage in ("defaults", "update") and path.name.startswith("pecunia-restore-new-")))
                return Failure(connection) if selected else connection
            with self.subTest(stage=stage), mock.patch.object(storage, "_connect", connect):
                error = self.assert_refused("internal")
            assert_private_error(self, error, "internal")
            self.assertEqual(reached, [stage])


def child_restore():
    import sys
    from contextlib import contextmanager
    _,_,data,archive,stage,name=sys.argv
    password=json.loads(sys.stdin.readline())
    def pause():
        print(stage,flush=True)
        sys.stdin.read(1)
    if stage=="src-partial":
        native=backup._check_database
        class PartialWriter:
            def __init__(self,target):self.target=target
            def write(self,block):
                self.target.write(block[:max(1,len(block)//2)])
                self.target.flush()
                pause()
                return len(block)
        def read(archive,member,manifest,*,target=None):
            return native(archive,member,manifest,target=PartialWriter(target))
        backup._check_database=read
    elif stage=="src-verified":
        native=backup._restore_digest
        def validate(path,*args,**kwargs):
            result=native(path,*args,**kwargs)
            if path.name.startswith("pecunia-restore-src"):pause()
            return result
        backup._restore_digest=validate
    elif stage=="new-transaction":
        native=backup._restore_connection
        class InsideTransaction:
            def __init__(self,connection):self.connection=connection
            def __getattr__(self,key):return getattr(self.connection,key)
            def execute(self,sql,*args):
                result=self.connection.execute(sql,*args)
                if sql.startswith("UPDATE backup_settings"):pause()
                return result
        @contextmanager
        def connect(path,password,mode,**kwargs):
            with native(path,password,mode,**kwargs) as connection:
                yield InsideTransaction(connection) if mode=="rw" else connection
        backup._restore_connection=connect
    elif stage=="new-ready":
        native=backup._restore_public_file
        def public(*args):
            pause()
            return native(*args)
        backup._restore_public_file=public
    else:
        native=os.replace
        def replace(source,target):
            result=native(source,target)
            if Path(target).suffix=="."+stage:pause()
            return result
        os.replace=replace
    with profiles.acquire_instance_lock(Path(data)) as lock:
        backup.restore_profile(lock,Path(archive),name=name,password=password)



class LockMinutesCompatibilityTests(unittest.TestCase):
    """Only this CHECK changes: exact v1 schema rejection and native backup round trips."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def make_source(self, lock, protected):
        entry, _ = oracle_profile(SimpleNamespace(lock_object=lock))
        password = "SyntheticLockMinutes-42!" if protected else None
        if protected:
            profiles.protect_profile(lock, entry.id, password)
        return entry, password

    def files(self, directory):
        return {p.name: digest(p) for p in directory.iterdir() if p.is_file()}

    def test_new_range_round_trip_plain_and_encrypted(self):
        for protected, minutes in ((False, 37), (False, 240), (True, 37), (True, 240)):
            with self.subTest(protected=protected, minutes=minutes), profiles.acquire_instance_lock(
                    self.root / (str(protected) + "-" + str(minutes))) as lock:
                source, password = self.make_source(lock, protected)
                archive = self.root / (source.id + ".pecunia")
                with closing(profiles.open_profile(lock, source.id, password)) as connection:
                    from pecunia import settings
                    settings.save_lock_minutes(connection, storage.read_revision(connection), minutes)
                    expected = rows(connection)
                    self.assertEqual(connection.execute("PRAGMA user_version").fetchone(), (1,))
                    with backup.create_profile_backup(lock, source.id, connection) as made:
                        archive.write_bytes(made.path.read_bytes())
                original, before = digest(archive), self.files(lock.profiles_dir)
                restored = backup.restore_profile(lock, archive, name="Restored synthetic", password=password)
                self.assertNotEqual(restored.id, source.id)
                self.assertEqual((restored.name, restored.currency_code, restored.protected),
                                 ("Restored synthetic", source.currency_code, protected))
                with closing(profiles.open_profile(lock, restored.id, password)) as connection:
                    actual = rows(connection)
                    self.assertEqual(connection.execute("SELECT lock_minutes FROM meta").fetchone(), (minutes,))
                    for table in expected:
                        if table not in {"backup_settings", "auto_backup_copies"}:
                            self.assertEqual(actual[table], expected[table], table)
                    self.assertEqual(actual["backup_settings"], [EXPECTED_DEFAULTS])
                    self.assertEqual(actual["auto_backup_copies"], [])
                self.assertEqual(digest(archive), original)
                self.assertEqual({name:value for name,value in self.files(lock.profiles_dir).items() if name in before}, before)
                self.assertEqual(list(lock.staging_dir.iterdir()), [])

    def test_old_check_at_version_one_is_refused_without_changes(self):
        current = storage._schema_sql()
        old = current.replace("CHECK (lock_minutes BETWEEN 5 AND 240)",
                              "CHECK (lock_minutes IN (5, 15, 30, 60))")
        self.assertNotEqual(old, current)
        for protected in (False, True):
            with self.subTest(protected=protected), profiles.acquire_instance_lock(
                    self.root / ("old-" + str(protected))) as old_lock:
                # This old DDL is solely a negative synthetic fixture. Clear only
                # the test process's cached reference around its temporary override.
                storage._expected_schema.cache_clear()
                try:
                    with mock.patch.object(storage, "_schema_sql", return_value=old):
                        source, password = self.make_source(old_lock, protected)
                        archive = self.root / (source.id + ".pecunia")
                        with closing(profiles.open_profile(old_lock, source.id, password)) as connection:
                            self.assertEqual(connection.execute("PRAGMA user_version").fetchone(), (1,))
                            with backup.create_profile_backup(old_lock, source.id, connection) as made:
                                archive.write_bytes(made.path.read_bytes())
                finally:
                    storage._expected_schema.cache_clear()
                before_source, before_archive = self.files(old_lock.profiles_dir), digest(archive)
                with self.assertRaises(storage.StorageError) as caught:
                    with closing(profiles.open_profile(old_lock, source.id, password)):
                        self.fail("An incompatible profile must never open")
                self.assertEqual(caught.exception.code, "profile.incompatible")
                with profiles.acquire_instance_lock(self.root / ("destination-" + str(protected))) as target:
                    profiles.create_profile(target, "Existing synthetic", None, "CHF")
                    before_target = self.files(target.profiles_dir)
                    self.assertEqual(backup.inspect_backup(target, archive).protected, protected)
                    with self.assertRaises(storage.StorageError) as caught:
                        backup.restore_profile(target, archive, name="Rejected synthetic", password=password)
                    self.assertEqual(caught.exception.code, "profile.incompatible")
                    self.assertEqual(self.files(target.profiles_dir), before_target)
                    self.assertEqual(list(target.staging_dir.iterdir()), [])
                self.assertEqual(self.files(old_lock.profiles_dir), before_source)
                self.assertEqual(digest(archive), before_archive)
                self.assertEqual(list(old_lock.staging_dir.iterdir()), [])


if __name__ == "__main__":
    import sys
    if len(sys.argv)>1 and sys.argv[1]=="child":
        child_restore()
    else:
        unittest.main()
