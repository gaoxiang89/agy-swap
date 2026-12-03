import json
import time
import unittest
from pathlib import Path
from unittest import mock

import psutil

from tests import bootstrap

bootstrap.reset()

from agyswap import credentials, paths  # noqa: E402
from agyswap.switcher import AgyError, AgySwitcher, current_email  # noqa: E402
from tests.test_credentials import make_token  # noqa: E402


class SwitcherTestCase(unittest.TestCase):
    """Every test runs with the OS keyring stubbed out.

    Without this, a Windows test run would read -- and worse, *write* -- the
    developer's real Credential Manager entry for agy.
    """

    def setUp(self):
        bootstrap.reset()
        paths.GEMINI_DIR.mkdir(parents=True, exist_ok=True)
        paths.BACKUP_ROOT.mkdir(parents=True, exist_ok=True)

        self._patches = [
            mock.patch("agyswap.switcher.shared_agy_pids", return_value=[]),
            mock.patch.object(credentials, "read_keyring", return_value=None),
            mock.patch.object(credentials, "write_keyring", return_value=False),
            mock.patch.object(credentials, "email_from_token",
                              side_effect=lambda text, allow_network=True:
                              self._offline_email(text)),
        ]
        for patch in self._patches:
            patch.start()
        self._keyring_written = []

    def tearDown(self):
        for patch in self._patches:
            patch.stop()

    @staticmethod
    def _offline_email(text):
        return credentials._jwt_claims(
            credentials.token_json(text).get("id_token")
        ).get("email")

    def set_live_token(self, email, **kwargs):
        token = make_token(email, **kwargs)
        paths.TOKEN_PATH.write_text(token, encoding="utf-8")
        return token


class AddTest(SwitcherTestCase):
    def test_add_creates_account_from_token_identity(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        account = switcher.add_current()
        self.assertEqual(account.number, 1)
        self.assertEqual(account.email, "alice@example.com")
        self.assertIsNotNone(
            credentials.read_token_backup(1, "alice@example.com")
        )

    def test_add_without_token_raises(self):
        switcher = AgySwitcher()
        with self.assertRaises(AgyError):
            switcher.add_current()

    def test_add_twice_is_idempotent(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        first = switcher.add_current()
        second = switcher.add_current()
        self.assertEqual(first.number, second.number)

    def test_add_second_account_gets_next_number(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        self.set_live_token("bob@example.com")
        second = switcher.add_current()
        self.assertEqual(second.number, 2)

    def test_email_override_rejected_when_identity_known(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        with self.assertRaises(AgyError):
            switcher.add_current(email_override="work@example.com")
        self.assertEqual(switcher.list_accounts(), [])

    def test_email_override_used_when_identity_unknown(self):
        # No id_token and no network: the override is the only signal left.
        token = json.dumps({"token": {"access_token": "a", "refresh_token": "r"}})
        paths.TOKEN_PATH.write_text(token, encoding="utf-8")
        switcher = AgySwitcher()
        account = switcher.add_current(email_override="work@example.com")
        self.assertEqual(account.email, "work@example.com")


class AddMultipleSourcesTest(SwitcherTestCase):
    """A machine can hold two different accounts in two different stores."""

    def test_add_captures_keyring_login_next_to_file_login(self):
        self.set_live_token("file@example.com")
        ring = make_token("ring@example.com", expiry=time.time() + 7200)

        with mock.patch.object(credentials, "read_keyring", return_value=ring):
            captured = AgySwitcher().add_sources()

        self.assertEqual(
            [account.email for _source, account in captured],
            ["file@example.com", "ring@example.com"],
        )
        self.assertEqual([account.number for _source, account in captured], [1, 2])
        self.assertIsNotNone(
            credentials.read_token_backup(2, "ring@example.com")
        )

    def test_identical_token_in_both_stores_is_one_account(self):
        token = self.set_live_token("same@example.com", expiry=time.time() + 600)

        with mock.patch.object(credentials, "read_keyring", return_value=token):
            captured = AgySwitcher().add_sources()

        self.assertEqual([a.email for _source, a in captured], ["same@example.com"])
        self.assertEqual(len(AgySwitcher().list_accounts()), 1)

    def test_email_override_rejected_when_several_logins_are_live(self):
        self.set_live_token("file@example.com")
        ring = make_token("ring@example.com", expiry=time.time() + 7200)

        with mock.patch.object(credentials, "read_keyring", return_value=ring):
            with self.assertRaises(AgyError):
                AgySwitcher().add_sources(email_override="work@example.com")

        self.assertEqual(AgySwitcher().list_accounts(), [])


class RecoverTest(SwitcherTestCase):
    """A lost registry must not mean lost accounts: backups can re-adopt."""

    def test_recover_adopts_orphaned_backups(self):
        credentials.save_token_backup(4, "old@example.com", make_token("old@example.com"))
        credentials.save_token_backup(1, "new@example.com", make_token("new@example.com"))

        recovered = AgySwitcher().recover_accounts()

        self.assertEqual(
            [account.email for account in recovered],
            ["new@example.com", "old@example.com"],
        )
        self.assertEqual([account.number for account in recovered], [1, 4])
        self.assertEqual(
            [row["email"] for row in AgySwitcher().list_accounts()],
            ["new@example.com", "old@example.com"],
        )

    def test_recover_skips_registered_accounts(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        credentials.save_token_backup(
            1, "alice@example.com", make_token("alice@example.com")
        )
        credentials.save_token_backup(7, "bob@example.com", make_token("bob@example.com"))

        recovered = switcher.recover_accounts()

        self.assertEqual([a.email for a in recovered], ["bob@example.com"])
        self.assertEqual(switcher.orphan_backups(), [])

    def test_recover_avoids_a_taken_slot_number(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        credentials.save_token_backup(1, "bob@example.com", make_token("bob@example.com"))

        recovered = switcher.recover_accounts()

        self.assertEqual([a.number for a in recovered], [2])

    def test_recover_takes_newer_orphan_copy_of_managed_account(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        fresher = make_token("alice@example.com", expiry=time.time() + 7200)
        credentials.save_token_backup(9, "alice@example.com", fresher)

        recovered = switcher.recover_accounts()

        self.assertEqual(recovered, [])
        self.assertEqual(
            credentials.read_token_backup(1, "alice@example.com"), fresher
        )


class ListAndStatusTest(SwitcherTestCase):
    def test_list_reports_quota_windows(self):
        from agyswap import quota
        from tests.test_quota import REAL_STATUSLINE

        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        quota.statusline_capture({**REAL_STATUSLINE, "email": "alice@example.com"})

        rows = switcher.list_accounts()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertTrue(row["has_token"])
        self.assertEqual(
            [w["label"] for w in row["quota_windows"]],
            ["gemini 5h", "gemini 7d", "argon 7d", "3p 5h", "3p 7d"],
        )
        self.assertEqual(row["quota_status"], "ok")

    def test_active_flag_follows_token(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        self.set_live_token("bob@example.com")
        switcher.add_current()

        rows = {row["email"]: row for row in switcher.list_accounts()}
        self.assertFalse(rows["alice@example.com"]["active"])
        self.assertTrue(rows["bob@example.com"]["active"])

    def test_status_reports_slot(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        info = switcher.status()
        self.assertEqual(info["active"], "alice@example.com")
        self.assertEqual(info["number"], 1)


class SwitchTest(SwitcherTestCase):
    def test_shared_process_blocks_explicit_and_automatic_switches_before_writing(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        bob_token = self.set_live_token("bob@example.com")
        switcher.add_current()
        registry = paths.SEQUENCE_FILE.read_bytes()

        with mock.patch("agyswap.switcher.shared_agy_pids", return_value=[42, 49]), \
             mock.patch.object(credentials, "write_token") as write:
            for identifier in ("1", None):
                with self.subTest(identifier=identifier):
                    with self.assertRaisesRegex(AgyError, r"PIDs: 42, 49"):
                        switcher.switch(identifier)

        write.assert_not_called()
        self.assertEqual(paths.TOKEN_PATH.read_text(encoding="utf-8"), bob_token)
        self.assertEqual(paths.SEQUENCE_FILE.read_bytes(), registry)

    def test_force_skips_detection_during_automatic_rotation(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        self.set_live_token("bob@example.com")
        switcher.add_current()

        with mock.patch("agyswap.switcher.shared_agy_pids", return_value=[42]) as scan:
            self.assertEqual(switcher.switch(force=True)["active"], "alice@example.com")

        scan.assert_not_called()

    def test_kill_closes_running_sessions_then_switches(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        self.set_live_token("bob@example.com")
        switcher.add_current()

        with mock.patch("agyswap.switcher.shared_agy_pids",
                        side_effect=[[42, 49], []]), \
             mock.patch("agyswap.switcher.terminate_pids") as terminate:
            result = switcher.switch("1", kill_running=True)

        terminate.assert_called_once_with([42, 49])
        self.assertEqual(result["killed"], [42, 49])
        self.assertEqual(result["active"], "alice@example.com")

    def test_kill_fails_closed_when_sessions_survive(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        self.set_live_token("bob@example.com")
        switcher.add_current()

        with mock.patch("agyswap.switcher.shared_agy_pids",
                        side_effect=[[42], [42]]), \
             mock.patch("agyswap.switcher.terminate_pids"), \
             mock.patch.object(credentials, "write_token") as write:
            with self.assertRaisesRegex(AgyError, r"PIDs: 42"):
                switcher.switch("1", kill_running=True)

        write.assert_not_called()

    def test_failed_scan_blocks_switch(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        with mock.patch("agyswap.switcher.shared_agy_pids", side_effect=psutil.AccessDenied), \
             mock.patch.object(credentials, "write_token") as write:
            with self.assertRaisesRegex(AgyError, "Could not check"):
                switcher.switch("1")
        write.assert_not_called()

    def test_switch_replaces_token_file(self):
        live = self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        bob_token = self.set_live_token("bob@example.com")
        switcher.add_current()

        result = switcher.switch("1")
        self.assertEqual(result["active"], "alice@example.com")
        self.assertEqual(paths.TOKEN_PATH.read_text(encoding="utf-8"), live)
        self.assertNotEqual(paths.TOKEN_PATH.read_text(encoding="utf-8"), bob_token)

    def test_switch_preserves_google_accounts_old(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        self.set_live_token("bob@example.com")
        switcher.add_current()

        paths.GOOGLE_ACCOUNTS_PATH.write_text(
            json.dumps({"active": "bob@example.com", "old": ["prev1", "prev2"]}),
            encoding="utf-8",
        )
        switcher.switch("1")
        data = json.loads(paths.GOOGLE_ACCOUNTS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(data["active"], "alice@example.com")
        self.assertEqual(data["old"], ["prev1", "prev2"])

    def test_switch_by_alias_and_email(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        self.set_live_token("bob@example.com")
        switcher.add_current()
        switcher.alias("1", "work")

        self.assertEqual(switcher.switch("work")["active"], "alice@example.com")
        self.assertEqual(switcher.switch("bob@example.com")["active"], "bob@example.com")

    def test_rotate_cycles_enabled_accounts(self):
        self.set_live_token("a@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        self.set_live_token("b@example.com")
        switcher.add_current()
        self.set_live_token("c@example.com")
        switcher.add_current()

        self.assertEqual(switcher.switch()["active"], "a@example.com")
        switcher.reload()
        self.assertEqual(switcher.switch()["active"], "b@example.com")

    def test_rotate_skips_disabled(self):
        self.set_live_token("a@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        self.set_live_token("b@example.com")
        switcher.add_current()
        switcher.set_disabled("2", True)
        switcher.switch("1")

        # 1 is active and 2 is disabled: rotation must stay on 1.
        self.assertEqual(switcher.switch()["active"], "a@example.com")

    def test_switch_rejects_mismatched_token(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        self.set_live_token("bob@example.com")
        switcher.add_current()

        # Corrupt alice's backup with bob's token.
        credentials.save_token_backup(
            1, "alice@example.com", make_token("bob@example.com")
        )
        with self.assertRaises(AgyError):
            switcher.switch("1")

    def test_switch_reports_written_targets(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        self.set_live_token("bob@example.com")
        switcher.add_current()
        result = switcher.switch("1")
        self.assertTrue(result["targets"])


class SyncTest(SwitcherTestCase):
    def _remove_live_files(self):
        for path in (paths.SSH_TOKEN_PATH, paths.TOKEN_PATH):
            path.unlink(missing_ok=True)

    def test_sync_requires_a_token(self):
        switcher = AgySwitcher()
        with self.assertRaises(AgyError):
            switcher.sync()

    def test_sync_writes_every_target(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        result = switcher.sync()
        self.assertEqual(result["status"], "synced")
        for path in (paths.SSH_TOKEN_PATH, paths.TOKEN_PATH, paths.SSH_TOKEN_MIRROR):
            self.assertTrue(path.exists(), path)

    def test_sync_restores_the_active_backup(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        self._remove_live_files()
        result = switcher.sync()
        self.assertEqual(result["source"], "backup:alice@example.com")
        self.assertEqual(
            credentials.email_from_token(
                paths.SSH_TOKEN_PATH.read_text(encoding="utf-8"),
                allow_network=False,
            ),
            "alice@example.com",
        )

    def test_sync_prefers_the_keyring(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        ring = make_token("ring@example.com", expiry=time.time() + 7200)
        with mock.patch.object(credentials, "read_keyring", return_value=ring):
            result = switcher.sync()
        self.assertTrue(result["source"].startswith("keyring:"))
        self.assertEqual(
            credentials.email_from_token(
                paths.SSH_TOKEN_PATH.read_text(encoding="utf-8"),
                allow_network=False,
            ),
            "ring@example.com",
        )

    def test_sync_if_missing_leaves_an_existing_file_alone(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        paths.SSH_TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
        paths.SSH_TOKEN_PATH.write_text(
            make_token("agy@example.com"), encoding="utf-8"
        )
        result = switcher.sync(if_missing=True)
        self.assertEqual(result["status"], "present")
        self.assertEqual(result["targets"], [])
        self.assertEqual(
            credentials.email_from_token(
                paths.SSH_TOKEN_PATH.read_text(encoding="utf-8"),
                allow_network=False,
            ),
            "agy@example.com",
        )

    def test_sync_restores_from_the_mirror(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        switcher.sync()
        self._remove_live_files()
        result = switcher.sync()
        self.assertEqual(result["source"], str(paths.SSH_TOKEN_MIRROR))

    def test_sync_fresher_backup_beats_stale_file_and_is_not_clobbered(self):
        """Desktop 'agyswap add' refreshes backup without touching legacy files."""
        stale_ts = time.time() + 60
        fresh_ts = time.time() + 7200
        self.set_live_token("alice@example.com", expiry=stale_ts)
        switcher = AgySwitcher()
        switcher.add_current()
        switcher.sync()

        # Simulate desktop agy refreshing keyring and pruning SSH_TOKEN_PATH,
        # followed by 'agyswap add' on desktop, then 'agyswap sync' over SSH.
        paths.SSH_TOKEN_PATH.unlink(missing_ok=True)
        fresh = make_token("alice@example.com", expiry=fresh_ts, access="fresh-tok")
        with mock.patch.object(credentials, "read_keyring", return_value=fresh):
            switcher.add_current()

        result = switcher.sync()
        self.assertEqual(credentials.access_token(
            paths.SSH_TOKEN_PATH.read_text(encoding="utf-8")
        ), "fresh-tok")
        self.assertEqual(
            credentials.access_token(
                credentials.read_token_backup(1, "alice@example.com")
            ),
            "fresh-tok",
        )
        self.assertIn(result["source"], (str(paths.SSH_TOKEN_MIRROR), "backup:alice@example.com"))

    def test_sync_if_missing_repairs_corrupt_or_bare_file(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        paths.SSH_TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)

        paths.SSH_TOKEN_PATH.write_text("", encoding="utf-8")
        result = switcher.sync(if_missing=True)
        self.assertEqual(result["status"], "synced")
        self.assertTrue(credentials.has_wrapped_token(paths.SSH_TOKEN_PATH))

        bare = json.dumps({"access_token": "bare-a", "refresh_token": "bare-r"})
        paths.SSH_TOKEN_PATH.write_text(bare, encoding="utf-8")
        result = switcher.sync(if_missing=True)
        self.assertEqual(result["status"], "synced")
        self.assertTrue(credentials.has_wrapped_token(paths.SSH_TOKEN_PATH))

    def test_sync_updates_active_email_for_managed_account(self):
        self.set_live_token("alice@example.com", expiry=time.time() + 60)
        switcher = AgySwitcher()
        switcher.add_current()
        self.set_live_token("bob@example.com", expiry=time.time() + 120)
        switcher.add_current()
        switcher.switch("1")

        # Desktop switches keyring to bob and user runs sync; later backup fallback
        # must remember bob rather than alice.
        ring_bob = make_token("bob@example.com", expiry=time.time() + 7200)
        with mock.patch.object(credentials, "read_keyring", return_value=ring_bob):
            switcher.sync()
        self._remove_live_files()
        credentials.delete_token_mirror()

        switcher.reload()
        result = switcher.sync()
        self.assertEqual(result["source"], "backup:bob@example.com")

    def test_active_account_skips_disabled_active_email(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        self.set_live_token("bob@example.com")
        switcher.add_current()
        switcher.switch("1")
        switcher.set_disabled("1", True)
        self._remove_live_files()
        credentials.delete_token_mirror()

        result = switcher.sync()
        self.assertEqual(result["source"], "backup:bob@example.com")


class FileOnlyTest(SwitcherTestCase):
    def setUp(self):
        super().setUp()
        file_only = mock.patch.dict("os.environ", {"AGYSWAP_DISABLE_KEYRING": "1"})
        file_only.start()
        self.addCleanup(file_only.stop)
        self.sw = AgySwitcher()
        self.alice = make_token("alice@example.com", expiry=time.time() + 3600)
        self.bob = make_token("bob@example.com", expiry=time.time() + 7200)
        for token in (self.alice, self.bob):
            credentials.atomic_write(paths.SSH_TOKEN_PATH, token)
            self.sw.add_current()
        self.sw.switch("1")

    def test_primary_controls_status_and_rotation_even_if_other_file_is_newer(self):
        credentials.atomic_write(paths.TOKEN_PATH, self.bob)
        self.assertEqual(self.sw.status()["active"], "alice@example.com")
        self.sw.add_sources()
        self.assertEqual(self.sw._load_sequence().active_email, "alice@example.com")
        self.assertEqual(self.sw.switch()["active"], "bob@example.com")

    def test_primary_write_failure_leaves_registry_and_copies_unchanged(self):
        before = {path: path.read_bytes() for path in (
            paths.SSH_TOKEN_PATH, paths.TOKEN_PATH, paths.SSH_TOKEN_MIRROR, paths.SEQUENCE_FILE
        )}
        original = credentials.atomic_write

        def fail_primary(path, *args, **kwargs):
            if path == paths.SSH_TOKEN_PATH:
                raise PermissionError("shared file is unwritable")
            return original(path, *args, **kwargs)

        with mock.patch.object(credentials, "atomic_write", side_effect=fail_primary):
            with self.assertRaisesRegex(AgyError, "Could not write the primary token"):
                self.sw.switch("2")
        for path, contents in before.items():
            self.assertEqual(path.read_bytes(), contents, str(path))

    def test_reselecting_the_current_account_preserves_its_refreshed_token(self):
        refreshed = make_token("alice@example.com", expiry=time.time() + 8000, access="fresh")
        credentials.atomic_write(paths.SSH_TOKEN_PATH, refreshed)
        self.sw.switch("1")
        self.assertEqual(credentials.read_wrapped_token(paths.SSH_TOKEN_PATH), refreshed)

    def test_switch_uses_a_fresher_isolated_token(self):
        refreshed = make_token("bob@example.com", expiry=time.time() + 8000, access="fresh")
        credentials.write_profile_token(self.sw.profile_dir("2"), refreshed)
        self.sw.switch("2")
        self.assertEqual(credentials.read_wrapped_token(paths.SSH_TOKEN_PATH), refreshed)

    def test_recovery_prefers_account_identity_to_expiry_and_repairs_invalid_utf8(self):
        paths.SSH_TOKEN_PATH.write_bytes(b"\xff")
        credentials.atomic_write(paths.TOKEN_PATH, self.bob)
        credentials.write_token_mirror(self.bob)
        result = self.sw.sync(if_missing=True)
        self.assertEqual(result["email"], "alice@example.com")
        self.assertEqual(credentials.read_wrapped_token(paths.SSH_TOKEN_PATH), self.alice)

    def test_recovery_without_a_known_account_rejects_conflicting_sources(self):
        paths.SEQUENCE_FILE.unlink()
        paths.SSH_TOKEN_PATH.unlink()
        credentials.atomic_write(paths.TOKEN_PATH, self.bob)
        with self.assertRaisesRegex(AgyError, "sources disagree"):
            self.sw.sync(if_missing=True)
        self.assertFalse(paths.SSH_TOKEN_PATH.exists())

    def test_recovery_preserves_primary_created_after_final_check(self):
        paths.SSH_TOKEN_PATH.unlink()
        original = credentials.os.link

        def recreate_primary(staging, target):
            credentials.atomic_write(target, self.bob)
            original(staging, target)

        with mock.patch.object(credentials.os, "link", side_effect=recreate_primary):
            self.assertEqual(self.sw.sync(if_missing=True)["status"], "present")
        self.assertEqual(credentials.read_wrapped_token(paths.SSH_TOKEN_PATH), self.bob)
        self.assertEqual(self.sw._load_sequence().active_email, "alice@example.com")


class RemoveTest(SwitcherTestCase):
    def test_remove_drops_registry_and_backup(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        switcher.remove_account("1")
        self.assertEqual(switcher.list_accounts(), [])
        self.assertIsNone(credentials.read_token_backup(1, "alice@example.com"))

    def test_batch_remove_closes_gaps_and_preserves_switchable_backups(self):
        switcher = AgySwitcher()
        for name in ("alice", "bob", "carol", "dave"):
            self.set_live_token(f"{name}@example.com")
            switcher.add_current()
        switcher.alias("3", "work")
        switcher.set_disabled("4", True)

        removed = switcher.remove_accounts(["1", "2"])
        self.assertEqual([account.number for account in removed], [1, 2])
        switcher = AgySwitcher()
        self.assertEqual(
            [(r["number"], r["alias"], r["disabled"], r["has_token"])
             for r in switcher.list_accounts()],
            [(1, "work", False, True), (2, None, True, True)],
        )
        self.assertEqual(switcher.switch("1")["active"], "carol@example.com")
        self.assertEqual(switcher.switch("2")["active"], "dave@example.com")

        self.set_live_token("eve@example.com")
        self.assertEqual(switcher.add_current().number, 3)
        switcher.remove_account("1")
        self.assertIsNone(credentials.read_token_backup(3, "carol@example.com"))
        self.assertEqual(switcher.switch("2")["active"], "eve@example.com")

    def test_invalid_batch_keeps_all_accounts(self):
        switcher = AgySwitcher()
        self.set_live_token("alice@example.com")
        switcher.add_current()
        with self.assertRaises(AgyError):
            switcher.remove_accounts(["1", "2"])
        self.assertTrue(AgySwitcher().list_accounts()[0]["has_token"])

    def test_renumber_updates_a_legacy_registry_with_gaps(self):
        credentials.save_token_backup(4, "alice@example.com", make_token("alice@example.com"))
        switcher = AgySwitcher()
        switcher.recover_accounts()
        self.assertEqual(AgySwitcher().renumber(), 1)
        switcher = AgySwitcher()
        self.assertEqual(switcher.switch("1")["active"], "alice@example.com")
        self.assertEqual(switcher.renumber(), 0)

    def test_remove_cleans_matching_mirror_so_sync_cannot_resurrect(self):
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        switcher.sync()
        self.assertTrue(paths.SSH_TOKEN_MIRROR.exists())

        switcher.remove_account("1")
        self.assertFalse(paths.SSH_TOKEN_MIRROR.exists())
        for path in (paths.SSH_TOKEN_PATH, paths.TOKEN_PATH):
            path.unlink(missing_ok=True)
        with self.assertRaises(AgyError):
            switcher.sync()

    def test_sync_restores_backup_after_remove_renumbers_slots(self):
        """After slot #1 is removed, slot #2 becomes #1 while keeping credential_number=2."""
        self.set_live_token("alice@example.com")
        switcher = AgySwitcher()
        switcher.add_current()
        self.set_live_token("bob@example.com")
        switcher.add_current()
        switcher.sync()

        # Remove alice (#1); bob moves to slot #1 with credential_number=2.
        switcher.remove_account("1")
        for path in (paths.SSH_TOKEN_PATH, paths.TOKEN_PATH):
            path.unlink(missing_ok=True)
        credentials.delete_token_mirror()

        result = switcher.sync()
        self.assertEqual(result["source"], "backup:bob@example.com")
        self.assertEqual(result["email"], "bob@example.com")

class ProfileTest(SwitcherTestCase):
    """``agyswap run`` must isolate one account without touching the shared slot."""

    def _add(self, email, **kwargs):
        self.set_live_token(email, **kwargs)
        account = AgySwitcher().add_current()
        return account

    @staticmethod
    def _profile_token(profile):
        return Path(profile) / paths.APP_DATA_DIR_NAME / "antigravity-oauth-token"

    def test_prepare_writes_only_inside_the_profile(self):
        account = self._add("profile@example.com", expiry=time.time() + 3600)
        shared_before = paths.TOKEN_PATH.read_text(encoding="utf-8")

        info = AgySwitcher().prepare_profile(str(account.number))

        profile = Path(info["profile"])
        self.assertEqual(profile, paths.profile_gemini_dir(account.email))
        token_file = self._profile_token(profile)
        self.assertTrue(token_file.is_file())
        self.assertEqual(
            credentials.email_from_token(
                token_file.read_text(encoding="utf-8"), allow_network=False
            ),
            account.email,
        )
        self.assertEqual(paths.TOKEN_PATH.read_text(encoding="utf-8"), shared_before)
        self.assertFalse(paths.SSH_TOKEN_MIRROR.exists())

    def test_two_profiles_keep_separate_tokens(self):
        first = self._add("first@example.com", expiry=time.time() + 3600)
        second = self._add("second@example.com", expiry=time.time() + 3600)
        sw = AgySwitcher()
        first_dir = Path(sw.prepare_profile("1")["profile"])
        second_dir = Path(sw.prepare_profile("2")["profile"])

        newer_first = make_token("first@example.com", expiry=time.time() + 7200)
        newer_second = make_token("second@example.com", expiry=time.time() + 5400)
        self._profile_token(first_dir).write_text(newer_first, encoding="utf-8")
        self._profile_token(second_dir).write_text(newer_second, encoding="utf-8")

        sw.capture_profile(first.email, first_dir)
        sw.capture_profile(second.email, second_dir)

        backup_first = credentials.read_token_backup(
            first.credential_number, first.email
        )
        backup_second = credentials.read_token_backup(
            second.credential_number, second.email
        )
        self.assertEqual(
            credentials.email_from_token(backup_first, allow_network=False),
            "first@example.com",
        )
        self.assertEqual(
            credentials.email_from_token(backup_second, allow_network=False),
            "second@example.com",
        )
        self.assertGreater(
            credentials.token_expiry(backup_first), time.time() + 7000
        )
        self.assertGreater(
            credentials.token_expiry(backup_second), time.time() + 5000
        )

    def test_prepare_folds_in_a_refresh_left_by_the_previous_run(self):
        account = self._add("fresh@example.com", expiry=time.time() + 3600)
        sw = AgySwitcher()
        profile = Path(sw.prepare_profile("1")["profile"])

        refreshed = make_token("fresh@example.com", expiry=time.time() + 7200)
        self._profile_token(profile).write_text(refreshed, encoding="utf-8")

        with mock.patch.object(credentials, "write_profile_token") as rewrite:
            sw.prepare_profile("1")
        rewrite.assert_not_called()
        backup = credentials.read_token_backup(
            account.credential_number, account.email
        )
        self.assertGreater(credentials.token_expiry(backup), time.time() + 7000)

    def test_prepare_can_adopt_a_new_refresh_grant_after_relogin(self):
        account = self._add("owner@example.com", expiry=time.time() + 3600)
        sw = AgySwitcher()
        profile = Path(sw.prepare_profile("1")["profile"])
        refreshed = json.loads(make_token(account.email, expiry=time.time() + 7200))
        refreshed["token"]["refresh_token"] = "new-grant"
        credentials.save_token_backup(account.credential_number, account.email, json.dumps(refreshed))
        sw.prepare_profile("1")
        self.assertEqual(credentials.refresh_token(credentials.read_profile_token(profile)), "new-grant")

    def test_email_punctuation_cannot_make_two_accounts_share_a_profile(self):
        first = self._add("first.last@example.com")
        second = self._add("first_dot_last@example.com")
        sw = AgySwitcher()
        first_dir = Path(sw.prepare_profile(str(first.number))["profile"])
        second_dir = Path(sw.prepare_profile(str(second.number))["profile"])

        self.assertNotEqual(first_dir, second_dir)
        self.assertEqual(second_dir, paths.profile_gemini_dir(second.email.upper()))
        sw.remove_account(str(first.number))
        self.assertEqual(
            credentials.email_from_token(
                self._profile_token(second_dir).read_text(encoding="utf-8"),
                allow_network=False,
            ),
            second.email,
        )

    def test_primary_token_write_failure_prevents_profile_preparation(self):
        account = self._add("owner@example.com")
        sw = AgySwitcher()
        profile = sw.profile_dir(str(account.number))
        primary, compatibility = credentials.profile_token_paths(profile)
        original_write = credentials.atomic_write

        def fail_primary(path, *args, **kwargs):
            if path == primary:
                raise PermissionError("primary file is unwritable")
            return original_write(path, *args, **kwargs)

        with mock.patch.object(credentials, "atomic_write", side_effect=fail_primary):
            with self.assertRaisesRegex(AgyError, "Could not write the isolated token"):
                sw.prepare_profile(str(account.number))
        self.assertFalse(compatibility.exists())

    def test_capture_ignores_a_profile_token_for_another_account(self):
        account = self._add("owner@example.com", expiry=time.time() + 3600)
        sw = AgySwitcher()
        profile = Path(sw.prepare_profile("1")["profile"])

        self._profile_token(profile).write_text(
            make_token("intruder@example.com", expiry=time.time() + 7200),
            encoding="utf-8",
        )
        result = sw.capture_profile(account.email, profile)

        self.assertFalse(result["captured"])
        backup = credentials.read_token_backup(
            account.credential_number, account.email
        )
        self.assertEqual(
            credentials.email_from_token(backup, allow_network=False),
            "owner@example.com",
        )

    def test_settings_are_seeded_once_and_never_overwritten(self):
        account = self._add("settings@example.com", expiry=time.time() + 3600)
        source = paths.AGY_CLI_DIR / "settings.json"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text('{"model": "one"}', encoding="utf-8")

        sw = AgySwitcher()
        profile = Path(sw.prepare_profile(str(account.number))["profile"])
        target = profile / paths.APP_DATA_DIR_NAME / "settings.json"
        self.assertEqual(target.read_text(encoding="utf-8"), '{"model": "one"}')

        source.write_text('{"model": "two"}', encoding="utf-8")
        sw.prepare_profile(str(account.number))
        self.assertEqual(target.read_text(encoding="utf-8"), '{"model": "one"}')

    def test_remove_clears_the_token_but_keeps_profile_history(self):
        account = self._add("cleanup@example.com", expiry=time.time() + 3600)
        sw = AgySwitcher()
        profile = Path(sw.prepare_profile(str(account.number))["profile"])
        history = profile / "antigravity-cli" / "conversations" / "chat.json"
        history.parent.mkdir(parents=True, exist_ok=True)
        history.write_text("kept", encoding="utf-8")

        sw.remove_account(str(account.number))

        self.assertFalse(self._profile_token(profile).exists())
        self.assertEqual(history.read_text(encoding="utf-8"), "kept")

    def test_renumbering_does_not_move_a_profile(self):
        self._add("one@example.com", expiry=time.time() + 3600)
        self._add("two@example.com", expiry=time.time() + 3600)
        sw = AgySwitcher()
        before = Path(sw.prepare_profile("2")["profile"])

        sw.remove_account("1")

        after = Path(sw.prepare_profile("1")["profile"])
        self.assertEqual(before, after)
        self.assertEqual(
            credentials.email_from_token(
                self._profile_token(after).read_text(encoding="utf-8"),
                allow_network=False,
            ),
            "two@example.com",
        )


class LegacyIdentityTest(SwitcherTestCase):
    def test_falls_back_to_google_accounts(self):
        paths.GOOGLE_ACCOUNTS_PATH.write_text(
            json.dumps({"active": "legacy@example.com", "old": []}), encoding="utf-8"
        )
        self.assertEqual(current_email(), "legacy@example.com")


if __name__ == "__main__":
    unittest.main()
