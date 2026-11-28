"""Windows file-only setup: status detection, ``agyswap setup``, hints."""

import unittest
from argparse import Namespace
from io import StringIO
from unittest import mock

from tests import bootstrap  # noqa: F401 - isolate paths before importing agyswap

from agyswap import cli, winenv  # noqa: E402

A = "AGY_CLI_FORCE_FILE_TOKEN_STORAGE"
B = "AGYSWAP_DISABLE_KEYRING"


class FakeRegistry:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def read(self, name):
        return self.values.get(name)

    def write(self, name, value):
        self.values[name] = value


class EnvStatusTest(unittest.TestCase):
    def run_status(self, registry, environ=None):
        with mock.patch.object(winenv, "read_user_env", registry.read), mock.patch.dict(
            "os.environ", environ or {}
        ):
            for name in (A, B):
                if name not in (environ or {}):
                    import os

                    os.environ.pop(name, None)
            return winenv.env_status()

    def test_missing(self):
        self.assertEqual(
            self.run_status(FakeRegistry()), {A: "missing", B: "missing"}
        )

    def test_pending_when_only_registry_has_it(self):
        self.assertEqual(
            self.run_status(FakeRegistry({A: "1", B: "1"})),
            {A: "pending", B: "pending"},
        )

    def test_ok_when_process_has_it(self):
        self.assertEqual(
            self.run_status(FakeRegistry(), {A: "1", B: "true"}),
            {A: "ok", B: "ok"},
        )

    def test_zero_is_not_enabled(self):
        self.assertEqual(self.run_status(FakeRegistry({A: "0"}))[A], "missing")

    def test_apply_writes_only_missing(self):
        registry = FakeRegistry({A: "1"})
        with mock.patch.object(winenv, "read_user_env", registry.read), mock.patch.object(
            winenv, "set_user_env", registry.write
        ), mock.patch.dict("os.environ", {}):
            import os

            os.environ.pop(A, None)
            os.environ.pop(B, None)
            written = winenv.apply()
        self.assertEqual(written, [B])
        self.assertEqual(registry.values, {A: "1", B: "1"})

    def test_needs_setup_false_off_windows(self):
        with mock.patch.object(winenv, "IS_WINDOWS", False):
            self.assertFalse(winenv.needs_setup())

    def test_needs_setup_false_when_pending(self):
        registry = FakeRegistry({A: "1", B: "1"})
        with mock.patch.object(winenv, "IS_WINDOWS", True), mock.patch.object(
            winenv, "read_user_env", registry.read
        ), mock.patch.dict("os.environ", {}):
            import os

            os.environ.pop(A, None)
            os.environ.pop(B, None)
            self.assertFalse(winenv.needs_setup())


class SetupCommandTest(unittest.TestCase):
    def run_setup(self, registry, *, yes, answer="", windows=True, wincred=False):
        out = StringIO()
        with mock.patch.object(winenv, "IS_WINDOWS", windows), mock.patch.object(
            winenv, "read_user_env", registry.read
        ), mock.patch.object(winenv, "set_user_env", registry.write), mock.patch.object(
            winenv, "wincred_has_token", return_value=wincred
        ), mock.patch.dict("os.environ", {}), mock.patch(
            "builtins.input", return_value=answer
        ), mock.patch.object(
            cli, "console", cli.Console(file=out, width=200, force_terminal=False)
        ):
            import os

            os.environ.pop(A, None)
            os.environ.pop(B, None)
            cli.cmd_setup(mock.Mock(), Namespace(yes=yes))
        return out.getvalue()

    def test_non_windows_changes_nothing(self):
        registry = FakeRegistry()
        text = self.run_setup(registry, yes=True, windows=False)
        self.assertEqual(registry.values, {})
        self.assertIn("only needs this on Windows", text)

    def test_yes_sets_both_variables(self):
        registry = FakeRegistry()
        text = self.run_setup(registry, yes=True)
        self.assertEqual(registry.values, {A: "1", B: "1"})
        self.assertIn("Restart", text)

    def test_declined_changes_nothing(self):
        registry = FakeRegistry()
        self.run_setup(registry, yes=False, answer="n")
        self.assertEqual(registry.values, {})

    def test_confirmed_prompt_sets_variables(self):
        registry = FakeRegistry()
        self.run_setup(registry, yes=False, answer="y")
        self.assertEqual(registry.values, {A: "1", B: "1"})

    def test_already_configured(self):
        registry = FakeRegistry({A: "1", B: "1"})
        text = self.run_setup(registry, yes=True)
        self.assertIn("Already configured", text)

    def test_wincred_token_without_file_warns_to_sync(self):
        registry = FakeRegistry({A: "1", B: "1"})
        with mock.patch.object(cli.credentials, "has_wrapped_token", return_value=False):
            text = self.run_setup(registry, yes=True, wincred=True)
        self.assertIn("agyswap sync", text)


class HintTest(unittest.TestCase):
    def test_hint_shown_on_windows_when_missing(self):
        out = StringIO()
        with mock.patch.object(winenv, "needs_setup", return_value=True), mock.patch.object(
            cli, "console", cli.Console(file=out, width=200, force_terminal=False)
        ):
            cli._file_only_hint()
        self.assertIn("agyswap setup", out.getvalue())

    def test_hint_silent_otherwise(self):
        out = StringIO()
        with mock.patch.object(winenv, "needs_setup", return_value=False), mock.patch.object(
            cli, "console", cli.Console(file=out, width=200, force_terminal=False)
        ):
            cli._file_only_hint()
        self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
