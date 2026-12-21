"""Single verification process. Only the parent knows the history directory."""
import json
import os
from pathlib import Path
import resource
import sys


def main():
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    from validation import checks  # noqa: F401
    from validation.core import CHECKS
    from validation.experiment import Unsupported

    job = json.load(sys.stdin)
    check, fn = CHECKS[job["check"]]
    resource.setrlimit(resource.RLIMIT_CPU, (check.seconds, check.seconds + 1))
    resource.setrlimit(resource.RLIMIT_FSIZE, (32 << 20, 32 << 20))
    # V8 and esbuild reserve large virtual regions. The Node heap is limited separately.
    address = (24 if "vitest" in check.requires else 2) << 30
    resource.setrlimit(resource.RLIMIT_AS, (address, address))
    if "motorPython" in check.requires:
        from validation.sources import QI, WORKER, EXTRA
        sys.path.insert(0, str(QI / "src"))
        sys.path.extend(map(str, [WORKER, WORKER / "factory",
                                  *Path(sys.executable).parent.parent.glob("lib/python*/site-packages"), EXTRA]))
    allowed_zip = job["context"].get("archive") if "archive" in check.requires else None
    if "sweepArchive" in check.requires:
        from validation.sweep_archive import permitted
    if check.id == "selection-intelligence":
        from validation.selection_checks import permitted as study_input
    if check.id in {"family-discovery", "opportunity-paths"}:
        from validation.family_checks import permitted as family_input
    if check.id == "opportunity-paths":
        from validation.event_market import minute_allowed

    def offline(event, args):
        if "motorPython" in check.requires and event in {
                "os.remove", "os.rename", "os.link", "os.symlink", "os.chmod", "os.rmdir", "os.mkdir"}:
            count = 2 if event in {"os.rename", "os.link", "os.symlink"} else 1
            for value in args[:count]:
                path = Path(os.fsdecode(value)).resolve()
                if not path.is_relative_to(Path.cwd()) and not (event == "os.mkdir" and path.is_dir()):
                    raise PermissionError("write")
        if event in ("socket.connect", "socket.bind", "socket.getaddrinfo", "os.system", "os.exec"):
            raise PermissionError("offline")
        if event == "subprocess.Popen":
            if not (("vitest" in check.requires and args[0] == "node") or
                    ("archive" in check.requires and args[0] == "git")):
                raise PermissionError("process")
        if event == "open" and isinstance(args[0], (str, bytes)):
            file = Path(os.fsdecode(args[0])).resolve()
            if file.is_relative_to(Path.cwd()):
                return
            if file.name.startswith(".env") or file.name in {"configs.md", "accounts.json", "control.token"}:
                raise PermissionError("private")
            historical = "sweepArchive" in check.requires and permitted(file)
            historical = historical or (check.id == "selection-intelligence" and study_input(file))
            historical = historical or (check.id in {"family-discovery", "opportunity-paths"} and family_input(file))
            historical = historical or (check.id == "opportunity-paths" and minute_allowed(file))
            if (".state" in file.parts and str(file) != allowed_zip and not historical) or ".aws" in file.parts:
                raise PermissionError("state")
            if args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT) and not file.is_relative_to(Path.cwd()):
                if file != Path(os.devnull):
                    raise PermissionError("write")
    sys.addaudithook(offline)
    try:
        data = fn(job["change"], job["context"])
        status = data.pop("status", "pass")
        if status not in {"pass", "fail", "pending"} or not set(check.outputs) <= data.keys():
            raise ValueError("invalid output")
        result = dict(status=status, data=data)
    except Unsupported as exc:
        result = dict(status="pending", reason=str(exc))
    except checks.Inconsistent as exc:
        result = dict(status="fail", reason=str(exc))
    except ModuleNotFoundError as exc:
        result = dict(status="pending", reason="dependência ausente: " + str(exc.name))
    except Exception as exc:
        # Never persist error bodies, environment, paths or arbitrary subprocess output.
        result = dict(status="fail", reason=type(exc).__name__)
    print(json.dumps(result, allow_nan=False, default=str))


if __name__ == "__main__":
    main()
