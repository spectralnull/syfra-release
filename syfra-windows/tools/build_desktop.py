"""Build or verify the versioned Windows GUI executable without a running trading runtime."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile

from standalone import core_bytes

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ("Launcher.cs", "OperatorSettings.cs", "OperatorSettingsForm.cs", "PaperCampaign.cs", "PortablePackage.cs")
ASSETS = ("syfra.ico", "app.manifest")
REFERENCES = ("mscorlib", "System", "System.Core", "System.Drawing", "System.Windows.Forms", "System.Security",
              "System.Web.Extensions", "System.Web", "System.Xml", "System.IO.Compression", "System.IO.Compression.FileSystem")


def input_stamp():
    digest = hashlib.sha256()
    for name in (*SOURCES, *ASSETS):
        data = (ROOT / "desktop" / name).read_bytes()
        digest.update(name.encode() + b"\0" + (data if name.endswith(".ico") else data.replace(b"\r\n", b"\n")))
    version = json.loads((ROOT / "preview.json").read_bytes())["version"]
    digest.update(version.encode())
    return ("syfra-desktop-inputs-v1:" + digest.hexdigest() + "\n").encode("ascii")


def inspect_executable(executable):
    data = core_bytes(executable)
    pe = struct.unpack_from("<I", data, 0x3c)[0]
    if data[:2] != b"MZ" or data[pe:pe+4] != b"PE\0\0":
        raise ValueError("Expected a Windows PE executable")
    machine, sections = struct.unpack_from("<HH", data, pe+4)
    opt = pe+24
    if machine != 0x8664 or struct.unpack_from("<H", data, opt)[0] != 0x20b:
        raise ValueError("Expected a Windows x64 PE32+ executable")
    if struct.unpack_from("<H", data, opt+68)[0] != 2:
        raise ValueError("Expected Windows graphical subsystem")
    resource_rva, size = struct.unpack_from("<II", data, opt+112+8*2)
    cli_rva, cli_size = struct.unpack_from("<II", data, opt+112+8*14)
    if not all((resource_rva, size, cli_rva, cli_size)):
        raise ValueError("Missing Win32 resources or CLR header")
    first_section = opt+struct.unpack_from("<H", data, pe+20)[0]
    for index in range(sections):
        vs, va, raw_size, pointer = struct.unpack_from("<IIII", data, first_section+40*index+8)
        if va <= resource_rva < va+max(vs, raw_size):
            root = pointer + resource_rva - va
            named, ids = struct.unpack_from("<HH", data, root+12)
            types = {struct.unpack_from("<I", data, root+16+8*i)[0] for i in range(named+ids)}
            if not {3,14,24} <= types:
                raise ValueError("Missing icon, group icon or application manifest")
            break
    else:
        raise ValueError("Invalid PE resource directory")
    if input_stamp() not in data:
        raise ValueError("The packaged syfra.exe is stale; rebuild with tools/build_desktop.py")
    icon = (ROOT / "desktop" / "syfra.ico").read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", icon)
    if (reserved, kind) != (0,1) or count < 5:
        raise ValueError("Expected a multi-resolution icon")
    for n in range(count):
        length, position = struct.unpack_from("<II", icon, 6+16*n+8)
        if length == 0 or position+length > len(icon) or icon[position:position+length] not in data:
            raise ValueError("Embedded icon differs from the Silver Serpent asset")
    with executable.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def find_compiler():
    # Pin the canonical Roslyn toolchain for repeatable distribution builds.
    sdks = subprocess.check_output(["dotnet", "--list-sdks"], text=True)
    for line in sdks.splitlines():
        match = re.fullmatch(r"8\.0\.134 \[(.+)\]", line)
        if match:
            return Path(match[1]) / "8.0.134" / "Roslyn/bincore/csc.dll"
    raise ValueError("Install .NET SDK 8.0.134 or specify --compiler with a Roslyn csc.dll")


def compile_desktop(output, references, compiler):
    if references is None:
        default = Path(os.environ.get("ProgramFiles(x86)", "")) / "Reference Assemblies/Microsoft/Framework/.NETFramework/v4.7.2"
        references = Path(os.environ.get("SYFRA_NETFX_REFS", str(default)))
    refs = [references.resolve(strict=True) / (name+".dll") for name in REFERENCES]
    for ref in refs:
        if not ref.is_file():
            raise ValueError("Missing .NET Framework 4.7.2 reference assembly: " + str(ref))
    csc = compiler or find_compiler()
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        build = Path(tmp)
        exe = build/"syfra.exe"
        (build/"stamp").write_bytes(input_stamp())
        # Keep input encodings and compiler paths stable across checkouts.
        for name in (*SOURCES, *ASSETS):
            data = (ROOT/"desktop"/name).read_bytes()
            (build/name).write_bytes(data if name.endswith(".ico") else data.replace(b"\r\n",b"\n"))
        command = ["dotnet", str(csc.resolve(strict=True)), "/nologo", "/noconfig", "/nostdlib+", "/target:winexe",
                   "/platform:x64", "/deterministic+", "/optimize+", "/debug-", "/utf8output", "/codepage:65001",
                   "/langversion:5", "/win32icon:syfra.ico", "/win32manifest:app.manifest",
                   "/resource:stamp,syfra.desktop.inputs", "/out:syfra.exe", "/pathmap:"+str(build)+"=/syfra/desktop",
                   *("/reference:"+str(ref) for ref in refs), *SOURCES]
        subprocess.run(command, cwd=build, check=True)
        inspect_executable(exe)
        exe.replace(output)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--reference-dir", type=Path, help="Directory with the v4.7.2 reference assemblies")
    cli.add_argument("--compiler", type=Path, help="Roslyn csc.dll to invoke via dotnet")
    cli.add_argument("--output", type=Path, default=ROOT/"syfra.exe")
    cli.add_argument("--check", action="store_true", help="Verify the embedded input stamp, icon, PE headers and manifest")
    args = cli.parse_args()
    output = args.output.resolve()
    if not args.check:
        compile_desktop(output, args.reference_dir, args.compiler)
    print(f"{output.name}: PE32+ x64 GUI, CLR and Silver Serpent icon verified\nSHA-256 {inspect_executable(output)}")


if __name__ == "__main__":
    main()
