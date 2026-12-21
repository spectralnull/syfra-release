"""Assemble the local, effective worktrees and seal a single Windows candidate."""
import ast
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib
from uuid import uuid4
from datetime import datetime, timezone
import zipfile

WIN = Path(__file__).resolve().parents[1]
SYFRA = WIN.parent / "syfra"
sys.path[:0] = [str(SYFRA), str(WIN / "tools")]
from validation.sources import QI, WORKER, digest
from validation.windows_archive import inspect_archive, product_input, valid_name
from windows_node import prepare_node, TOP, EXECUTABLE_SHA256, ARCHIVE_SHA256, archive_stream

INFO = json.loads((WIN / "release.json").read_bytes())
VERSION = INFO["version"]
OUT = WIN / "artifacts/syfra-windows" / VERSION
PROJECTS = {"syfra": SYFRA, "zustmme": WORKER, "quantinsight": QI, "syfraWindows": WIN}


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write(path, obj):
    path.write_text(json.dumps(obj, sort_keys=True, indent=2, allow_nan=False) + "\n")


def git(root, *args):
    return subprocess.check_output(["git", "--no-optional-locks", "-C", root, *args]).decode()


def snapshot(folder=None):
    projects = {}
    for key, root in PROJECTS.items():
        revision = git(root, "rev-parse", "HEAD").strip()
        status = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=normal")
        files = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
        hashes = {}
        for name in sorted(set(files.split("\0")) - {""}):
            if not product_input(key, name):
                continue
            path = root / name
            if path.is_symlink() or path.resolve() != path:
                raise ValueError("Linked source: " + name)
            if not path.exists():  # tracked deletion in the worktree
                continue
            raw = path.read_bytes()
            if re.search(rb'-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----|(?:sk-(?:proj-|ant-)?|ghp_)[a-zA-Z0-9_-]{32,}', raw):
                raise ValueError("Review possible secret: " + name)
            hashes[name] = hashlib.sha256(raw).hexdigest()
            if folder:
                dest = folder / key / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(raw)
        if not hashes or git(root, "ls-files", "--unmerged"):
            raise ValueError("Missing or conflicted inputs: " + key)
        version = revision[:12]
        if key == "syfra":
            version = json.loads((root / "package.json").read_bytes())["version"]
        elif key == "quantinsight":
            version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
        elif key == "syfraWindows":
            version = VERSION
        projects[key] = dict(revision=revision, dirty=bool(status), version=version, inputs=hashes, contentSha256=digest(hashes))
    return projects


def command(*args, cwd=WIN, env=None):
    subprocess.run(args, check=True, cwd=cwd, env=env)


def node_archive():
    cache = WIN / "artifacts/cache" / ARCHIVE_SHA256
    cache.parent.mkdir(exist_ok=True, parents=True)
    if not cache.exists():
        local = os.environ.get("SYFRA_NODE_ARCHIVE")
        with archive_stream(local) as source, TemporaryDirectory(dir=cache.parent) as work:
            temp = Path(work) / (TOP + ".zip")
            with temp.open("xb") as out:
                shutil.copyfileobj(source, out)
            if sha(temp) != ARCHIVE_SHA256:
                raise ValueError("Node archive mismatch")
            temp.replace(cache)
    return cache


def assemble(src, stage, env):
    common = src / "syfra"
    host = src / "syfraWindows"
    deploy = host / "deployment"
    # No Vite .env files, HOME credentials, or dist from a developer checkout.
    (common / "node_modules").symlink_to(SYFRA / "node_modules", target_is_directory=True)
    lock = json.loads((common / "package-lock.json").read_bytes())["packages"]
    for name in ("vite", "typescript", "react", "react-dom", "react-icons", "esbuild", "@vitejs/plugin-react", "vitest"):
        module = "node_modules/" + name
        if json.loads((common / module / "package.json").read_bytes())["version"] != lock[module]["version"]:
            raise ValueError("npm ci required in syfra: " + name)
    from adapt import change
    shutil.copyfile(deploy/"BingxAccount.tsx",common/"src/execution/BingxAccount.tsx")
    settings = common/"src/execution/ExecutionSettings.tsx"
    change(settings, "import { BybitAccountForm, UpdateBybitCredentials } from './BybitAccountForm'",
           "import { BybitAccountForm, UpdateBybitCredentials } from './BybitAccountForm'\nimport { BingxAccount } from './BingxAccount'")
    change(settings, '''        e.status?.live && <BybitAccountForm execution={e} />''',
           '''        e.status?.live && ('windowsBingx' in e.status.live ? <p className="account-message">A execução Bybit não está habilitada neste servidor.</p> : <BybitAccountForm execution={e} />)''')
    change(settings, '''        <p className="account-message">
          Register an account alias and its credential references in the execution host’s
          accounts.json to connect here.
        </p>''', '''        null''')
    change(settings, "{e.view.venue === 'bingx' && !a && (", "{e.view.venue === 'bingx' && (")
    change(settings, "Catalog environment","Ambiente de cadastro BingX")
    change(settings, "      {a && (", """      {e.view.venue === 'bingx' && e.status?.live && 'windowsBingx' in e.status.live && <BingxAccount key={'register-'+catalogEnvironment} execution={e} environment={catalogEnvironment} />}
      {a && (""")
    change(settings, "disabled={e.busy}\n            onClick={() => e.select(v)}",
           "disabled={e.busy || (v === 'bybit' && Boolean(e.status?.live && 'windowsBingx' in e.status.live))}\n            onClick={() => e.select(v)}")
    bridge = common/"src/execution/bridge.ts"
    change(bridge, "function workerJson(", "export function workerJson(")
    change(bridge, "async function readJsonBody(", "export async function readJsonBody(")
    change(bridge, "class RequestError extends Error", "export class RequestError extends Error")
    change(common/"src/research/ResearchSettings.tsx", "{!authenticated && <p>Faça login no",
           r"""{!authenticated && provider === 'codex' && <p>No Windows, abra <code>C:\ProgramData\Syfra\Conectar Codex.lnk</code> pelo RDP. Entre com o ChatGPT e reabra Settings.</p>}
        {!authenticated && provider !== 'codex' && <p>Faça login no""")
    change(common/"src/research/ResearchSettings.tsx",
           "{provider === 'codex' ? 'SYFRA_RESEARCH_CODEX_API_KEY' : 'SYFRA_RESEARCH_CLAUDE_API_KEY'}",
           "SYFRA_RESEARCH_CLAUDE_API_KEY")
    command("npm", "run", "build", cwd=common, env=env)
    command("node", "node_modules/vitest/vitest.mjs", "run", "--pool=threads", "--dir", "src", cwd=common, env=env)
    bundle = stage / "bundle"
    shutil.copytree(common / "dist", bundle / "dist")
    command("node", deploy / "compile.mjs", common, deploy / "service/server.mjs", bundle / "server.mjs", env=env)
    shutil.copyfile(common / "THIRD_PARTY_NOTICES.md", stage / "THIRD_PARTY_NOTICES.md")
    for name in ("LICENSE", "engine", "release.json", "deployment/service", "deployment/windows", "deployment/requirements.lock"):
        target = stage / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if (host / name).is_dir():
            shutil.copytree(host / name, target)
        else:
            shutil.copyfile(host / name, target)
    runtime = stage / "runtime"
    for key in ("syfra", "quantinsight", "zustmme"):
        for path in (src / key).rglob("*"):
            name = path.relative_to(src / key)
            if not path.is_file() or not product_input(key, name.as_posix()):
                continue
            if key == "syfra" and name.parts[0] not in {"LICENSE", "research", "execution", "diagnostics", "validation"}:
                continue
            dest = runtime / key / name
            dest.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(path, dest)
    from adapt import adapt
    adapt(stage, host)
    for path in stage.rglob("*.py"):
        ast.parse(path.read_bytes(), str(path), feature_version=(3, 11))
    prepare_node(runtime / "node", INFO["nodeVersion"], node_archive())
    if INFO["windowsNodeExecutableSha256"] != EXECUTABLE_SHA256:
        raise ValueError("Wrong Node pin")
    command(sys.executable, "-B", "-m", "unittest", "discover", "-s", "deployment/tests", env=env)
    for proof in ("check_recovery.py", "check_bingx.py", "check_contracts.py"):
        command(sys.executable, "-I", "-B", stage/"deployment/service"/proof, env=env)
    command("node", "--test", "deployment/tests/server.test.mjs", env={**env, "TEST_STAGE": str(stage)})
    return {k: v["version"] for k, v in lock.items() if k and "version" in v}


def build():
    with TemporaryDirectory(prefix="stage-", dir=OUT.parent) as work:
        work = Path(work)
        src, stage = work / "src", work / "payload"
        sources = snapshot(src)
        env = dict(PATH=os.environ["PATH"], HOME=str(work), TMPDIR=str(work), LANG="C.UTF-8", CI="1",
                   PYTHONDONTWRITEBYTECODE="1", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
        modules = assemble(src, stage, env)
        now = datetime.now(timezone.utc)
        rid = now.strftime("%Y%m%d%H%M%S") + "-" + uuid4().hex[:12]
        index = stage/"bundle/dist/index.html"
        html = index.read_text()
        html, count = re.subn(r"<title>[^<]*</title>",
            f'<title>Syfra Windows {VERSION}</title>\n    <meta name="syfra-release" content="{rid}">', html)
        if count != 1:
            raise ValueError("Cannot identify the Windows UI build")
        index.write_text(html)
        files = {p.relative_to(stage).as_posix(): sha(p) for p in sorted(stage.rglob("*")) if p.is_file()}
        manifest = dict(product=INFO["name"], version=VERSION, stateSchema=INFO["stateSchema"], releaseId=rid,
                        platform="win-x64", builtAtUtc=now.isoformat(), sources=sources, files=files,
                        backendSha256=digest({k:v for k,v in files.items() if not k.startswith("bundle/dist/")}),
                        runtime=dict(python="3.11 x64 (venv)", node=INFO["nodeVersion"], algomaker=INFO["engineVersion"],
                                     engineSha256=INFO["engineSha256"], lockSha256=files["deployment/requirements.lock"]),
                        toolchain=dict(node=subprocess.check_output(["node","-v"],text=True).strip(), python=sys.version.split()[0]),
                        npm=modules)
        write(stage / "manifest.json", manifest)
        name = f"syfra-windows-{VERSION}-{rid}.zip"
        archive = work / name
        with zipfile.ZipFile(archive, "x", zipfile.ZIP_DEFLATED, compresslevel=5) as z:
            for key in [*files, "manifest.json"]:
                if not valid_name(key) or (stage/key).is_symlink():
                    raise ValueError("Invalid member: " + key)
                z.write(stage/key, key)
        if inspect_archive(archive) != manifest:
            raise ValueError("Archive differs from staged release")
        result = subprocess.check_output([sys.executable,"-B","-m","validation","run","--archive",archive,"--json","--fresh"],
                                         cwd=SYFRA, text=True)
        evidence = json.loads(result)
        if snapshot() != sources:
            raise ValueError("Sources changed during build. Run build-windows.sh again.")
        checksum = sha(archive)
        report = dict(authorization="none", releaseId=rid, sha256=checksum, tests=["typecheck","vite","vitest","windows","recovery","contracts","zip"],
                      validation=evidence, windows="pending native installation", economicEvidence=None)
        write(work / "validation-report.json", report)
        (work / "SHA256SUMS").write_text(f"{checksum}  {name}\n")
        record = OUT / "reports" / rid
        record.mkdir(parents=True)
        for item in (stage/"manifest.json", work/"validation-report.json", work/"SHA256SUMS"):
            shutil.copyfile(item, record/item.name)
        archive.rename(OUT/name)
        (stage / "manifest.json").replace(OUT/"manifest.json")
        (work/"validation-report.json").replace(OUT/"validation-report.json")
        (work/"SHA256SUMS").replace(OUT/"SHA256SUMS")
        print(OUT/name, checksum)


def verify():
    manifest = json.loads((OUT / "manifest.json").read_bytes())
    rid = manifest["releaseId"]
    if not re.fullmatch("[0-9]{14}-[a-f0-9]{12}", rid):
        raise ValueError("Wrong release ID")
    archive = OUT / f"syfra-windows-{VERSION}-{rid}.zip"
    checksum = sha(archive)
    report = json.loads((OUT / "validation-report.json").read_bytes())
    evidence = report["validation"]
    if (evidence["verdict"]["technical"] != "pass" or evidence["verdict"]["authorization"] != "none"
            or not any(r["check"] == "distribution" and r["status"] == "pass"
                       and r["data"]["manifest"] == digest(manifest) for r in evidence["results"])):
        raise ValueError("Missing release evidence")
    if (report["releaseId"] != rid or report["sha256"] != checksum or report["authorization"] != "none"
            or (OUT/"SHA256SUMS").read_text() != f"{checksum}  {archive.name}\n"):
        raise ValueError("Release not validated or changed after build")
    current = snapshot()
    changed = [k for k in current if current[k] != manifest["sources"][k]]
    if changed:
        raise ValueError("Fontes alteradas: " + ", ".join(changed) + ". Execute ./deployment/build-windows.sh")
    if inspect_archive(archive) != manifest:
        raise ValueError("Manifest mismatch")
    print(archive, rid, checksum, manifest["files"]["deployment/windows/deploy.ps1"], sep="\n")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    with (OUT/".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        {"build":build,"verify":verify}[sys.argv[1]]()
