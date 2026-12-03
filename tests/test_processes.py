import unittest
from unittest import mock

import psutil

from tests import bootstrap

from agyswap import paths, processes


class SharedAgyProcessesTest(unittest.TestCase):
    def _process(self, pid, *args, owner="current", file_only=False):
        process = mock.Mock(pid=pid, info={"name": "agy.exe", "status": "running"})
        process.username.return_value = owner
        process.cmdline.return_value = ["agy", *args]
        process.environ.return_value = (
            {"AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "1"} if file_only else {}
        )
        return process

    def _scan(self, candidates):
        with mock.patch.object(psutil, "Process") as current, \
             mock.patch.object(psutil, "process_iter", return_value=iter(candidates)):
            current.return_value.username.return_value = "current"
            return processes.shared_agy_pids()

    def test_only_shared_or_unconfirmed_processes_block(self):
        profile = paths.BACKUP_ROOT / "private"
        candidates = [
            self._process(4, "acp"),
            self._process(3, f"--gemini_dir={profile}"),
            self._process(2, f"--gemini_dir={profile}", file_only=True),
            self._process(5, "acp", "--gemini-dir", str(profile), "--app-data-dir", ".",
                          file_only=True),
            self._process(6, f"--gemini-dir={paths.GEMINI_DIR}", file_only=True),
            self._process(7, "--gemini-dir", str(profile), "--app_data_dir",
                          str(paths.AGY_CLI_DIR), file_only=True),
            self._process(8, "acp", owner="another"),
            self._process(9, "--version"),
            self._process(10, "acp", "--", f"--gemini_dir={profile}", file_only=True),
        ]
        self.assertEqual(self._scan(candidates), [3, 4, 6, 7, 10])

    def test_single_dash_profile_flags_can_be_isolated(self):
        profile = paths.BACKUP_ROOT / "private"
        process = self._process(
            1, "-gemini_dir", str(profile), "-app_data_dir", ".", file_only=True
        )
        self.assertEqual(self._scan([process]), [])

    def test_explicit_cli_dir_name_blocks_isolation(self):
        profile = paths.BACKUP_ROOT / "private"
        for flag in ("--cli_dir_name=private", "-cli-dir-name"):
            with self.subTest(flag=flag):
                args = [f"--gemini_dir={profile}", flag]
                if "=" not in flag:
                    args.append("private")
                process = self._process(1, *args, file_only=True)
                self.assertEqual(self._scan([process]), [1])

    def test_profile_flags_cannot_be_confused_with_values_or_late_overrides(self):
        profile = paths.BACKUP_ROOT / "private"
        candidates = [
            self._process(1, "acp", "--agent", f"--gemini_dir={profile}", file_only=True),
            self._process(2, f"--gemini_dir={profile}", "acp", "--agent", "--",
                          f"--gemini_dir={paths.GEMINI_DIR}", file_only=True),
            self._process(3, f"--gemini_dir={profile}", "acp", "--agent", "default", file_only=True),
        ]
        self.assertEqual(self._scan(candidates), [1, 2])

    def test_inaccessible_running_agy_is_reported_and_exited_agy_is_skipped(self):
        inaccessible = self._process(1, "acp")
        inaccessible.cmdline.side_effect = psutil.AccessDenied
        exited = self._process(2, "acp")
        exited.cmdline.side_effect = psutil.NoSuchProcess(2)
        self.assertEqual(self._scan([inaccessible, exited]), [1])


class TerminatePidsTest(unittest.TestCase):
    def _process(self, pid):
        return mock.Mock(pid=pid)

    def test_terminates_and_force_kills_survivors(self):
        polite = self._process(1)
        stubborn = self._process(2)
        gone = self._process(3)
        gone.terminate.side_effect = psutil.NoSuchProcess(3)

        with mock.patch.object(psutil, "Process", side_effect=[polite, stubborn, gone]), \
             mock.patch.object(psutil, "wait_procs",
                               side_effect=[([polite], [stubborn]), ([stubborn], [])]) as wait:
            processes.terminate_pids([1, 2, 3])

        polite.terminate.assert_called_once_with()
        stubborn.terminate.assert_called_once_with()
        stubborn.kill.assert_called_once_with()
        self.assertEqual(wait.call_count, 2)
