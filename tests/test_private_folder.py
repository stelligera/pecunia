"""Tests of the private data folder rule (`pecunia.private_folder`).

Run from the repository root:  .\\.venv\\Scripts\\python.exe -B -E -s -m unittest tests.test_private_folder -v

The rule itself is a pure function on SDDL text, tested on every platform with synthetic strings. The failure paths
(unreadable access list, unknown user) are tested by fault injection: no real permission is changed, and no Deny entry
is ever used on a group the current user belongs to.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pecunia import private_folder
from pecunia.private_folder import require_private_folder, sddl_is_private
from pecunia.storage import StorageError

ME = "S-1-5-21-1111111111-2222222222-3333333333-1001"  # synthetic SID
OTHER = "S-1-5-21-1111111111-2222222222-3333333333-1004"


class SddlRuleTests(unittest.TestCase):
    def test_private_lists_are_accepted(self) -> None:
        for sddl in (
            f"O:{ME}D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;OW)",          # created with mkdir(mode=0o700)
            f"O:{ME}D:(A;OICIID;FA;;;SY)(A;OICIID;FA;;;BA)(A;OICIID;FA;;;OW)",   # inherited from a private parent
            f"O:{ME}D:AI(A;OICIID;FA;;;SY)(A;OICIID;FA;;;BA)(A;OICIID;FA;;;{ME})",
            f"O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;{ME})",   # owned by Administrators
            f"O:{ME}D:P(D;OICI;FA;;;BU)(A;OICI;FA;;;OW)",                         # a Deny entry never widens access
        ):
            with self.subTest(sddl):
                self.assertTrue(sddl_is_private(sddl, ME))

    def test_anything_else_is_refused(self) -> None:
        for label, sddl in {
            "BUILTIN\\Users read": f"O:{ME}D:AI(A;OICI;0x1200a9;;;BU)(A;OICIID;FA;;;OW)",
            "Everyone": f"O:{ME}D:(A;;FA;;;WD)",
            "Authenticated Users": f"O:{ME}D:(A;OICIID;FR;;;AU)",
            "another local account": f"O:{ME}D:(A;OICIID;0x1200a9;;;{OTHER})(A;OICIID;FA;;;{ME})",
            "only traverse for others (refused on purpose)": f"O:{ME}D:P(A;;0x100020;;;BU)(A;OICI;FA;;;OW)",
            "owned by another account": f"O:{OTHER}D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;OW)",
            "no access control (null DACL)": f"O:{ME}D:NO_ACCESS_CONTROL",
            "no DACL part": f"O:{ME}",
            "conditional entry": f"O:{ME}D:(XA;;FA;;;{ME};(WIN://SYSAPPID Contains \"x\"))",
            "object entry": f"O:{ME}D:(OA;;FA;bf967aba-0de6-11d0-a285-00aa003049e2;;{ME})",
            "unexpected text": f"O:{ME}D:P(A;OICI;FA;;;SY)garbage",
            "empty": "",
        }.items():
            with self.subTest(label):
                self.assertFalse(sddl_is_private(sddl, ME))


class FailClosedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix="pecunia-private-folder-test-"))
        self.addCleanup(self.folder.rmdir)

    def assertRefused(self, action) -> StorageError:
        with self.assertRaises(StorageError) as caught:
            action()
        self.assertEqual(caught.exception.code, "storage.io")
        self.assertIn("cannot be verified", str(caught.exception))
        return caught.exception

    @unittest.skipUnless(sys.platform == "win32", "Windows reader")
    def test_unreadable_access_list_is_refused_and_the_cause_kept(self) -> None:
        with mock.patch.object(private_folder, "_windows_owner_and_dacl_sddl", side_effect=OSError(5, "Access denied")):
            error = self.assertRefused(lambda: require_private_folder(self.folder))
        self.assertIsInstance(error.__cause__, OSError)

    @unittest.skipUnless(sys.platform == "win32", "Windows reader")
    def test_unknown_current_user_is_refused(self) -> None:
        private_folder._current_user_sid.cache_clear()
        self.addCleanup(private_folder._current_user_sid.cache_clear)
        for failure in (subprocess.CalledProcessError(1, "whoami"), subprocess.TimeoutExpired("whoami", 30),
                        FileNotFoundError(2, "no whoami")):
            with self.subTest(type(failure).__name__):
                private_folder._current_user_sid.cache_clear()
                with mock.patch.object(private_folder.subprocess, "run", side_effect=failure):
                    self.assertRefused(lambda: require_private_folder(self.folder))

    @unittest.skipUnless(sys.platform == "win32", "Windows reader")
    def test_real_private_temporary_folder_is_accepted(self) -> None:
        require_private_folder(self.folder)  # tempfile.mkdtemp uses mode 0o700: a private access list


if __name__ == "__main__":
    unittest.main()
