# Copyright (c) 2026 Datacosmos.
# SPDX-License-Identifier: AGPL-3.0
"""The source overlay must preserve files without exhausting image layers."""

import json
import shutil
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
            sources["openviking/prompts/templates/summary.yaml"] = b"prompt: current\n"
            gateway = {
                "openviking_gateway/__init__.py": b"# gateway\n",
                "openviking_gateway/lua/capture.lua": b"return 1\n",
            }
            for name, content in {**sources, **gateway}.items():
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
            (root / "openviking/unchanged.py").write_text("UNCHANGED = True\n")
            dockerignore = b"__pycache__\n*.py[cod]\n*.log\nopenviking/local.tmp\n"
            (root / ".dockerignore").write_bytes(dockerignore)

            def inspect_build(command, *, check):
                self.assertTrue(check)
                dockerfile = Path(command[command.index("-f") + 1]).read_text()
                copies = [line for line in dockerfile.splitlines() if line.startswith("COPY ")]
                self.assertLessEqual(len(copies), 3)
                context = Path(command[-1])
                for name, content in {**sources, **gateway}.items():
                    self.assertEqual((context / name).read_bytes(), content)
                self.assertFalse((context / "openviking/unchanged.py").exists())
                self.assertEqual((context / ".dockerignore").read_bytes(), dockerignore)
                return subprocess.CompletedProcess(command, 0)

            changed = "".join(f"M\0{name}\0" for name in sources)
            with (
                patch.object(sys, "argv", ["build_overlay", "--source-root", str(root)]),
                patch.object(build_overlay.subprocess, "check_output", return_value=changed),
                patch.object(build_overlay.subprocess, "run", side_effect=inspect_build),
            ):
                build_overlay.main()

    def test_git_delta_applies_assets_deletions_and_cross_package_rename(self):
        run = subprocess.run
        with tempfile.TemporaryDirectory() as directory:
            root, installed = Path(directory) / "source", Path(directory) / "installed"
            root.mkdir()
            assets = {
                "openviking/prompts/templates/summary.yaml": b"prompt: old\n",
                "openviking/parse/parsers/code/ast/assets/parsers.ghproxy.json": b"{}\n",
                "openviking/scheduling/expiry/lua/cleanup.lua": b"return 0\n",
                "openviking/service/sql/schema.sql": b"SELECT 0;\n",
            }
            removed = [
                "openviking/removed file\nname.py",
                "openviking/old_name.py",
                "openviking_gateway/deleted.py",
            ]
            original = {
                **assets,
                **dict.fromkeys(removed, b"VALUE = 'original'\n"),
                "openviking/unchanged.py": b"KEEP = True\n",
                "openviking_gateway/__init__.py": b"# gateway\n",
            }
            for name, content in original.items():
                for base in (root, installed):
                    target = base / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(content)
            native = installed / "openviking/native.abi3.so"
            native.write_bytes(b"release native extension")
            run(["git", "init", "-q", str(root)], check=True)
            run(["git", "add", "."], cwd=root, check=True)
            run(
                [
                    "git",
                    "-c",
                    "user.name=Overlay Test",
                    "-c",
                    "user.email=overlay@example.invalid",
                    "commit",
                    "-qm",
                    "base",
                ],
                cwd=root,
                check=True,
            )
            for name in assets:
                (root / name).write_bytes(b"changed " + assets[name])
            renamed = root / "openviking_cli/new_name.py"
            renamed.parent.mkdir()
            (root / removed[1]).rename(renamed)
            (root / removed[0]).unlink()
            (root / removed[2]).unlink()
            added = "openviking/system_assets/new file\nname.json"
            (root / added).parent.mkdir(parents=True)
            (root / added).write_bytes(b'{"current": true}\n')
            run(["git", "add", "-A"], cwd=root, check=True)

            def build(command, **kwargs):
                if command[0] != "docker":
                    return run(command, **kwargs)
                self.assertTrue(kwargs["check"])
                context = Path(command[-1])
                dockerfile = Path(command[command.index("-f") + 1]).read_text()
                for line in dockerfile.splitlines():
                    if line.startswith("RUN ["):
                        arguments = json.loads(line[4:])
                        self.assertEqual(arguments[:3], ["python", "-I", "-c"])
                        self.assertCountEqual(arguments[5:], removed)
                        arguments[0], arguments[4] = sys.executable, str(installed)
                        run(arguments, check=True)
                    elif line.startswith("COPY "):
                        package = line.split()[1].rstrip("/")
                        shutil.copytree(context / package, installed / package, dirs_exist_ok=True)
                return subprocess.CompletedProcess(command, 0)

            with (
                patch.object(
                    sys,
                    "argv",
                    ["build_overlay", "--source-root", str(root), "--base-ref", "HEAD"],
                ),
                patch.object(build_overlay.subprocess, "run", side_effect=build),
            ):
                build_overlay.main()
            for name in removed:
                self.assertFalse((installed / name).exists(), name)
            for name, content in assets.items():
                self.assertEqual((installed / name).read_bytes(), b"changed " + content)
            self.assertEqual((installed / added).read_bytes(), (root / added).read_bytes())
            self.assertEqual(
                (installed / "openviking_cli/new_name.py").read_bytes(), original[removed[1]]
            )
            self.assertEqual((installed / "openviking/unchanged.py").read_bytes(), b"KEEP = True\n")
            self.assertEqual(native.read_bytes(), b"release native extension")

    def test_native_artifact_change_requires_a_full_build(self):
        with (
            patch.object(sys, "argv", ["build_overlay"]),
            patch.object(
                build_overlay.subprocess,
                "check_output",
                return_value="M\0openviking/lib/ragfs_python.so\0",
            ),
            self.assertRaisesRegex(ValueError, "cannot rebuild native artifact"),
        ):
            build_overlay.main()
