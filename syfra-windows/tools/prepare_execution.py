"""Prepare the pinned Syfra execution sources for isolated Windows qualification."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
import tempfile


PATCHES = Path(__file__).resolve().parent / "patches"
PACKAGES = ("execution", "research", "diagnostics")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def python_source(name):
    path = PurePosixPath(name)
    return (len(path.parts) >= 2 and path.parts[0] in PACKAGES and path.suffix == ".py"
            and all(re.fullmatch(r"[A-Za-z0-9_.-]+", part) and part not in (".", "..") for part in path.parts))


def prepare(source, output):
    source = Path(source).resolve(strict=True)
    output = Path(output).absolute()
    if output.exists() or output.is_symlink():
        raise ValueError("O destino precisa ser um novo diretório.")
    meta = json.loads((PATCHES / "execution.json").read_text(encoding="utf-8"))
    revision = meta["baseRevision"]
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Revisão base inválida.")
    patch = (PATCHES / "execution.patch").read_bytes().replace(b"\r\n", b"\n")
    if digest(patch) != meta["patchSha256"]:
        raise ValueError("Hash inválido para execution.patch.")
    outputs = meta["outputsSha256"]
    if not outputs or not all(python_source(name) for name in outputs):
        raise ValueError("Inventário de arquivos do executor inválido.")

    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    # Read only tracked Python blobs from the named commit; ignore working-tree files and state.
    archive = subprocess.check_output(["git", "archive", "--format=tar", revision, "--", *PACKAGES],
                                      cwd=source, env=env)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".syfra-build-") as temp:
        work = Path(temp) / "tree"
        work.mkdir()
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            for item in tar:
                if not python_source(item.name):
                    continue
                if not item.isfile():
                    raise ValueError(f"Arquivo irregular no checkout: {item.name}")
                target = work / item.name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(tar.extractfile(item).read())
        # A build directory may itself live under another Git working tree.
        env["GIT_CEILING_DIRECTORIES"] = str(work.parent)
        subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--whitespace=error", "-"],
                       input=patch, cwd=work, check=True, env=env)
        for name, expected in outputs.items():
            if digest((work / name).read_bytes()) != expected:
                raise ValueError(f"Arquivo preparado diverge do manifesto: {name}")
        # Publish the three prepared packages together on the same filesystem.
        if output.exists() or output.is_symlink():
            raise FileExistsError(output)
        work.rename(output)
    return revision, len(outputs)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--syfra-source", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    arguments = cli.parse_args()
    rev, count = prepare(arguments.syfra_source, arguments.out)
    print(f"Fontes {rev}, {count} arquivos do overlay verificados em {arguments.out}")
