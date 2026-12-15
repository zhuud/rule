import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sy_sso.common import Failure
from sy_sso.store import Store


GATEWAY = {"version": 1, "origin": "https://security.soyoung.com",
           "cookies": [{"origin": "https://security.soyoung.com", "name": "sy_sso_token", "value": "fixture-gateway"}]}
SSO = {"version": 1, "user": "local-test", "token": "fixture-token", "origin": "https://sso.invalid", "visitor": "1a" * 16,
       "cookies": [{"name": "fixture", "value": "test-only"}]}
APP = {"version": 1, "origin": "https://pm.sy.soyoung.com", "system": "pm", "user": "local-test", "cookies": []}


class StoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.directory = self.home / "private"
        self.file = self.directory / "gateway.json"
        self.record = GATEWAY

    def seed(self, kind="gateway", record=None):
        with Store(self.directory) as store:
            store.save(kind, record or self.record)
        return (self.directory / {"gateway": "gateway.json", "sso": "sso.json", "pm": "app-pm.json"}[kind]).read_bytes()

    def assert_failure(self, code, call, *args, **kwargs):
        with self.assertRaises(Failure) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(str(caught.exception), code)
        return caught.exception

    def test_round_trip_replaces_file_without_relaxing_permissions(self):
        old_mask = os.umask(0)
        self.addCleanup(os.umask, old_mask)
        with Store(self.directory) as store:
            self.assertIsNone(store.load("gateway"))
            self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
            store.save("gateway", self.record)
            old_file = self.file.stat()
            self.assertEqual(stat.S_IMODE(old_file.st_mode), 0o600)
            self.assertEqual(store.load("gateway"), self.record)
            next_record = dict(self.record, cookies=[])
            store.save("gateway", next_record, expected=self.record)
            self.assertNotEqual(self.file.stat().st_ino, old_file.st_ino)
            self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        with Store(self.directory) as reopened:
            self.assertEqual(reopened.load("gateway"), next_record)
        self.assertEqual(self.listing(), [self.file.name])

    def test_one_file_per_protocol_and_per_application(self):
        with Store(self.directory) as store:
            store.save("gateway", GATEWAY)
            store.save("sso", SSO)
            store.save("pm", APP)
            store.save("wharf", dict(APP, system="wharf", origin="https://wharf.sy.soyoung.com"))
        self.assertEqual(self.listing(), ["app-pm.json", "app-wharf.json", "gateway.json", "sso.json"])
        for name in ("app-pm.json", "app-wharf.json", "gateway.json", "sso.json"):
            self.assertEqual(stat.S_IMODE((self.directory / name).stat().st_mode), 0o600)
        with Store(self.directory) as store:
            self.assertEqual(store.load("pm"), APP)
            self.assertIsNone(store.load("sqlquery"))
            self.assert_failure("LOCAL_ERROR", store.load, "other")
            self.assert_failure("LOCAL_ERROR", store.save, "other", APP)

    def test_compare_and_swap_refuses_stale_expectations(self):
        with Store(self.directory) as store:
            self.assert_failure("SESSION_CONFLICT", store.save, "gateway", self.record, expected=GATEWAY)
            store.save("gateway", self.record, expected=None)
            on_disk = dict(self.record, cookies=[])
            self.assert_failure("SESSION_CONFLICT", store.save, "gateway", on_disk, expected=on_disk)
            store.save("gateway", on_disk, expected=self.record)
            self.assertEqual(store.load("gateway"), on_disk)
            self.assert_failure("SESSION_CONFLICT", store.save, "sso", SSO, expected=SSO)
            store.save("sso", SSO, expected=None)

    def test_legacy_session_json_is_read_for_sso_but_never_written_again(self):
        self.directory.mkdir(mode=0o700)
        legacy = self.directory / "session.json"
        legacy.write_text(json.dumps(SSO))
        legacy.chmod(0o600)
        with Store(self.directory) as store:
            self.assertEqual(store.load("sso"), SSO)
            store.save("sso", dict(SSO, token="rotated"), expected=SSO)
        self.assertEqual(json.loads(legacy.read_text()), SSO)
        self.assertEqual(json.loads((self.directory / "sso.json").read_text()), dict(SSO, token="rotated"))
        with Store(self.directory) as store:
            self.assert_failure("SESSION_CONFLICT", store.save, "sso", SSO, expected=None)
            store.save("sso", SSO, expected=dict(SSO, token="rotated"))
        self.assertEqual(json.loads(legacy.read_text()), SSO)

    def test_default_store_is_isolated_from_other_tools(self):
        foreign = self.home / ".config" / "other-cli" / "credentials.json"
        foreign.parent.mkdir(parents=True)
        foreign.write_text(json.dumps(SSO))
        with patch.dict(os.environ, HOME=str(self.home), XDG_STATE_HOME=str(foreign.parent)):
            with Store() as store:
                self.assertIsNone(store.load("gateway"))
                store.save("sso", SSO)
        expected = self.home / ".local" / "state" / "sy-sso" / "sso.json"
        self.assertEqual(json.loads(expected.read_bytes()), SSO)
        self.assertEqual(json.loads(foreign.read_bytes()), SSO)

    def test_rejects_invalid_shape_on_read_and_write(self):
        self.seed()
        bad = [None, [], {}, dict(self.record, extra=True)]
        bad.extend({k: v for k, v in self.record.items() if k != missing} for missing in self.record)
        bad.extend(dict(self.record, **{k: v}) for k, values in {
            "version": (True, 1.0, 2), "origin": (None, "", "http://security.soyoung.com", "https://x.invalid/", "https://u@x.invalid"),
            "cookies": (None, {}, [42]),
        }.items() for v in values)
        with Store(self.directory) as store:
            for i, invalid in enumerate(bad):
                with self.subTest(case=i):
                    self.file.write_text(json.dumps(invalid), encoding="utf-8")
                    self.assert_failure("LOCAL_ERROR", store.load, "gateway")
                    self.assert_failure("LOCAL_ERROR", store.save, "gateway", invalid)
            for invalid in (dict(SSO, visitor="A" * 32), dict(SSO, user=" "), dict(SSO, extra=1), dict(SSO, cookies=[1])):
                self.assert_failure("LOCAL_ERROR", store.save, "sso", invalid)
            for invalid in (dict(APP, system="wharf"), dict(APP, user=""), dict(APP, user=1), dict(APP, cookies=[1])):
                self.assert_failure("LOCAL_ERROR", store.save, "pm", invalid)

    def test_corrupt_content_never_leaks_json_or_encoding_errors(self):
        self.seed()
        with Store(self.directory) as store:
            for raw in (b'{"origin":"fixture-token"', b'\xff', b'[' * 1500 + b']' * 1500,
                        self.file.read_bytes().replace(b'"fixture-gateway"', b'NaN')):
                self.file.write_bytes(raw)
                err = self.assert_failure("LOCAL_ERROR", store.load, "gateway")
                self.assertIsNone(err.__context__)
                self.assertEqual(self.file.read_bytes(), raw)

    def test_rejects_untrusted_directories_and_symlink_ancestors(self):
        self.directory.mkdir(0o755)
        self.directory.chmod(0o755)
        self.assert_failure("LOCAL_ERROR", Store(self.directory).__enter__)
        self.directory.chmod(0o700)
        link = self.home / "alias"
        link.symlink_to(self.directory, target_is_directory=True)
        for path in (link, link / "nested"):
            self.assert_failure("LOCAL_ERROR", Store(path).__enter__)
        self.assertEqual(list(self.directory.iterdir()), [])
        self.directory.chmod(0o777)
        self.assert_failure("LOCAL_ERROR", Store(self.directory / "nested").__enter__)
        self.assertFalse((self.directory / "nested").exists())

    def test_rejects_untrusted_session_without_reading_or_overwriting(self):
        self.seed()
        outside = self.home / "outside"
        outside.write_bytes(b"not a session")
        outside.chmod(0o600)
        self.file.chmod(0o644)
        with Store(self.directory) as store:
            for kind in ("unsafe_mode", "symlink", "dangling", "hardlink", "fifo", "directory"):
                with self.subTest(kind=kind):
                    if kind == "symlink":
                        self.file.symlink_to(outside)
                    elif kind == "dangling":
                        self.file.symlink_to(self.home / "absent")
                    elif kind == "hardlink":
                        os.link(outside, self.file)
                    elif kind == "fifo":
                        os.mkfifo(self.file, 0o600)
                    elif kind == "directory":
                        self.file.mkdir(0o700)
                    self.assert_failure("LOCAL_ERROR", store.load, "gateway")
                    self.assert_failure("LOCAL_ERROR", store.save, "gateway", self.record)
                    self.assertEqual(outside.read_bytes(), b"not a session")
                    if kind != "directory":
                        self.file.unlink()
        self.assertFalse((self.home / "absent").exists())

    def test_checks_owners_independently_of_permission_bits(self):
        self.seed()
        fake_uid = os.geteuid() + 1
        with patch("sy_sso.store.os.geteuid", return_value=fake_uid):
            self.assert_failure("LOCAL_ERROR", Store(self.directory).__enter__)
        with Store(self.directory) as store:
            with patch("sy_sso.store.os.geteuid", return_value=fake_uid):
                self.assert_failure("LOCAL_ERROR", store.load, "gateway")
                self.assert_failure("LOCAL_ERROR", store.save, "gateway", self.record)

    def test_failed_writes_preserve_previous_bytes_and_remove_temporary_file(self):
        original = self.seed()
        with Store(self.directory) as store:
            self.assert_failure("LOCAL_ERROR", store.save, "gateway", dict(self.record, origin=""), expected=self.record)
            self.assert_failure("LOCAL_ERROR", store.save, "gateway", dict(self.record, cookies=[{"x": object()}]), expected=self.record)
            for operation in ("fsync", "replace"):
                with self.subTest(operation=operation):
                    with patch("sy_sso.store.os." + operation, side_effect=OSError("fixture-token")):
                        err = self.assert_failure("LOCAL_ERROR", store.save, "gateway", dict(self.record, cookies=[]), expected=self.record)
                        self.assertIsNone(err.__context__)
                    self.assertEqual(self.file.read_bytes(), original)
                    self.assertEqual(self.listing(), [self.file.name])
            self.assertEqual(store.load("gateway"), self.record)

    def test_lock_is_held_only_while_saving_and_released_on_exit(self):
        # The reference holds the cross-process lock only for the compare-and-write (store.go:170-217);
        # an open Store never blocks another process, so a concurrent status never reports a conflict.
        probe = ("import sys; from sy_sso.store import Store; from sy_sso.common import Failure\n"
                 "try:\n with Store(sys.argv[1]) as s: s.save('gateway', %r, expected=s.load('gateway'))\n"
                 "except Failure as e: print(e.code)\nelse: print('ok')" % (self.record,))

        def other(directory):
            p = subprocess.run([sys.executable, "-B", "-c", probe, str(directory)],
                               cwd=Path(__file__).resolve().parents[1], capture_output=True,
                               text=True, timeout=5, check=True)
            return p.stdout.strip()

        instance = Store(self.directory)
        with self.assertRaises(KeyboardInterrupt):
            with instance as store:
                # An open Store holds no lock: the other process saves the same directory and wins the CAS.
                self.assertEqual(other(self.directory), "ok")
                self.assert_failure("SESSION_CONFLICT", store.save, "gateway", self.record, expected=None)
                self.assertEqual(store.load("gateway"), self.record)
                self.assertEqual(other(self.home / "separate"), "ok")
                self.assert_failure("SESSION_CONFLICT", instance.__enter__)
                raise KeyboardInterrupt
        self.assertEqual(other(self.directory), "ok")
        self.assert_failure("LOCAL_ERROR", instance.save, "gateway", self.record)

    def test_save_waits_for_the_compare_and_write_lock_of_another_process(self):
        held = ("import sys, os, fcntl, time; from sy_sso.store import Store\n"
                "with Store(sys.argv[1]) as s:\n"
                " fd = os.open('.store.lock', os.O_RDWR | os.O_CREAT, 0o600, dir_fd=s._fd)\n"
                " fcntl.flock(fd, fcntl.LOCK_EX)\n print('locked', flush=True)\n time.sleep(1.5)")
        seed = self.seed()
        process = subprocess.Popen([sys.executable, "-B", "-c", held, str(self.directory)],
                                   cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(process.stdout.readline().strip(), "locked")
            with Store(self.directory) as store:
                self.assert_failure("SESSION_CONFLICT", store.save, "gateway", dict(self.record, cookies=[]), expected=self.record)
            self.assertEqual(self.file.read_bytes(), seed)
        finally:
            process.wait(timeout=5)
        with Store(self.directory) as store:
            store.save("gateway", dict(self.record, cookies=[]), expected=self.record)
        self.assertEqual(json.loads(self.file.read_text()), dict(self.record, cookies=[]))

    def listing(self):
        # The lock file stays on disk between saves (store.go lock_unix.go:111-113 keeps the inode).
        return sorted(p.name for p in self.directory.iterdir() if p.name != ".store.lock")