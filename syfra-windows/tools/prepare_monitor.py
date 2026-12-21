"""Materialize the reviewed AlgoMaker Factory/Monitor checkout used by this release."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

BASE = "153904aee25d9c9b676d2ec0269ebf6c6d7faff8"
PATCH_DIR = Path(__file__).resolve().parent / "patches"
PATCHES = {
    "monitor-runtime.patch": "65a967c4896603d486c41ca6e630b87984d228342bd60d7c91a0ce2ea10306f1",
    "monitor-native-io.patch": "7e5947c07479611771560e543ba5b1e605c066321d9bdd182c8e4e4f2e538b82",
    "factory-native.patch": "b200ca46a14f087226d5ebad7135228456e33aa583b8b50557933f0df3395ada",
    "sweep-timeframe-2h.patch": "b6d31810cf8f874c8b8d87bf47bc40fc05f3eefc2f3af3899ff7a83bcc0b0ce5",
}
TOP_LEVEL = ("derivative_inputs.py", "flow_capture.py", "heatmap_inputs.py", "native_entries.py",
             "research_profile.py", "strategy_rules.py", "sweep_bracket.py")


def prepare(source, output):
    source = Path(source).resolve(strict=True)
    output = Path(output).resolve()
    if output.exists():
        raise ValueError("Runtime destination already exists")
    patches = []
    for filename, sha in PATCHES.items():
        data = (PATCH_DIR / filename).read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(data).hexdigest() != sha:
            raise ValueError(f"Unexpected hash for {filename}")
        patches.append(data)
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    # Export only tracked worker Python sources, never the checkout's untracked state.
    raw = subprocess.check_output(["git", "-C", str(source), "ls-tree", "-r", "--name-only", BASE,
                                   "--", "ops", "factory", "monitor", *TOP_LEVEL], text=True, env=env).splitlines()
    files = [name for name in raw if name in TOP_LEVEL or
             (len(Path(name).parts) == 2 and Path(name).suffix == ".py" and
              Path(name).parts[0] in {"ops", "factory", "monitor"})]
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "runtime"
        stage.mkdir()
        for name in files:
            item = stage / name
            item.parent.mkdir(exist_ok=True)
            item.write_bytes(subprocess.check_output(["git", "-C", str(source), "show", f"{BASE}:{name}"], env=env))
        env["GIT_CEILING_DIRECTORIES"] = str(stage.parent)
        for patch in patches:
            subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--whitespace=error", "-"],
                           input=patch, cwd=stage, env=env, check=True)
        if output.exists() or output.is_symlink():
            raise FileExistsError(output)
        stage.rename(output)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zustmme-source", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    print(prepare(args.zustmme_source, args.out))
