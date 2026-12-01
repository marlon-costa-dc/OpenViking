"""Build a release image with the gateway and changed package sources and data."""

import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ref", default="v0.5.2", help="release tag of the base image")
    parser.add_argument("--base", help="base image; defaults to the --base-ref release image")
    parser.add_argument("--tag", default="ovgw-e2e:local")
    parser.add_argument("--source-root", type=Path, default=Path(__file__).resolve().parents[3])
    args = parser.parse_args()
    args.base = args.base or f"ghcr.io/volcengine/openviking:{args.base_ref}"
    root = args.source_root.resolve()
    changes = subprocess.check_output(
        [
            "git",
            "diff",
            "--name-status",
            "-z",
            "--no-renames",
            args.base_ref,
            "--",
            "openviking",
            "openviking_cli",
            "openviking_gateway",
        ],
        cwd=root,
        text=True,
    ).split("\0")
    files, deleted = [], []
    for status, name in zip(changes[:-1:2], changes[1::2], strict=True):
        path = Path(name)
        native_directory = path.parts[:2] in (("openviking", "bin"), ("openviking", "lib"))
        native_extension = path.suffix in {".so", ".dylib", ".dll", ".exe", ".pyd"}
        if native_directory or native_extension:
            raise ValueError(f"Source overlay cannot rebuild native artifact: {name}")
        if status not in {"A", "M", "D", "T"}:
            raise ValueError(f"Unsupported source change: {status} {name}")
        if status in {"D", "T"}:
            deleted.append(name)
        if status != "D":
            files.append(name)
    site = "/app/.venv/lib/python3.13/site-packages/"
    lines = [f"FROM {args.base}"]
    if deleted:
        lines.append(
            "RUN "
            + json.dumps(
                [
                    "python",
                    "-I",
                    "-c",
                    "import sys; from pathlib import Path; "
                    "[(Path(sys.argv[1]) / name).unlink(missing_ok=True) for name in sys.argv[2:]]",
                    site,
                    *deleted,
                ]
            )
        )
    lines.append(f"COPY openviking_gateway/ {site}openviking_gateway/")
    for package in ("openviking", "openviking_cli"):
        if any(name.startswith(package + "/") for name in files):
            lines.append(f"COPY {package}/ {site}{package}/")
    lines.append(
        'RUN python -I -c "import redis; from openviking_gateway.config import GatewayConfig; '
        "assert 'storage' in GatewayConfig.model_fields; "
        "from pathlib import Path; import openviking_gateway; "
        "assert list((Path(openviking_gateway.__file__).parent / 'lua').glob('*.lua'))\""
    )
    with tempfile.TemporaryDirectory(prefix="ovgw-overlay-") as directory:
        context = Path(directory)
        overlay = context / "overlay"
        shutil.copytree(root / "openviking_gateway", overlay / "openviking_gateway")
        for name in files:
            if not name.startswith("openviking_gateway/"):
                target = overlay / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(root / name, target, follow_symlinks=False)
        dockerignore = root / ".dockerignore"
        if dockerignore.is_file():
            shutil.copy2(dockerignore, overlay / ".dockerignore")
        dockerfile = context / "Dockerfile"
        dockerfile.write_text("\n".join(lines) + "\n")
        subprocess.run(
            [
                "docker",
                "build",
                "--platform",
                "linux/amd64",
                "-t",
                args.tag,
                "-f",
                str(dockerfile),
                str(overlay),
            ],
            check=True,
        )


if __name__ == "__main__":
    main()
