# Copyright (c) 2026 Datacosmos.
# SPDX-License-Identifier: AGPL-3.0
"""The source overlay must preserve files without exhausting image layers."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from . import build_overlay


class BuildOverlayTest(unittest.TestCase):
    def test_large_source_delta_preserves_bytes_in_bounded_layers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources = {
                f"openviking/dependency_{number}.py": f"VALUE = {number}\n".encode()
                for number in range(600)
            }
            sources["openviking_cli/client.py"] = b"CLIENT = True\n"
            gateway = {
                "openviking_gateway/__init__.py": b"# gateway\n",
                "openviking_gateway/lua/capture.lua": b"return 1\n",
            }
            for name, content in {**sources, **gateway}.items():
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            (root / "openviking/unchanged.py").write_text("UNCHANGED = True\n")
            (root / "openviking/notes.md").write_text("Not a Python dependency\n")

            def inspect_build(command, *, check):
                self.assertTrue(check)
                dockerfile = Path(command[command.index("-f") + 1]).read_text()
                copies = [line for line in dockerfile.splitlines() if line.startswith("COPY ")]
                self.assertLessEqual(len(copies), 3)
                context = Path(command[-1])
                for name, content in {**sources, **gateway}.items():
                    self.assertEqual((context / "overlay" / name).read_bytes(), content)
                self.assertFalse((context / "overlay/openviking/unchanged.py").exists())
                self.assertFalse((context / "overlay/openviking/notes.md").exists())
                return subprocess.CompletedProcess(command, 0)

            changed = "\n".join([*sources, "openviking/notes.md"])
            with (
                patch.object(sys, "argv", ["build_overlay", "--source-root", str(root)]),
                patch.object(build_overlay.subprocess, "check_output", return_value=changed),
                patch.object(build_overlay.subprocess, "run", side_effect=inspect_build),
            ):
                build_overlay.main()
