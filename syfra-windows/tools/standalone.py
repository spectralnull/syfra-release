"""Attach a verified Windows distribution to its own x64 GUI launcher."""
import argparse
import hashlib
from pathlib import Path
import os
import shutil
import struct
import tempfile
import zipfile

MAGIC = b"SYFRA_PORTABLE_1"
TRAILER = struct.Struct("<32sQ16s")
MAX_PAYLOAD = 512 * 1024 * 1024
MAX_CORE = 4 * 1024 * 1024


def pe_end(stream):
    """End of the unsigned PE section data produced by build_desktop.py."""
    def at(offset, count):
        stream.seek(offset)
        data = stream.read(count)
        if len(data) != count:
            raise ValueError("Truncated launcher")
        return data
    if at(0, 2) != b"MZ":
        raise ValueError("Expected a Windows launcher")
    pe, = struct.unpack("<I", at(60, 4))
    header = at(pe, 24)
    signature, machine, sections = struct.unpack_from("<4sHH", header)
    optional, = struct.unpack_from("<H", header, 20)
    if signature != b"PE\0\0" or machine != 0x8664 or not 1 <= sections <= 96:
        raise ValueError("Expected an x64 PE launcher")
    off = pe + 24 + optional
    end = max(sum(struct.unpack_from("<II", at(off + 40 * i, 40), 16)) for i in range(sections))
    if not off <= end <= MAX_CORE:
        raise ValueError("Invalid launcher section bounds")
    return end


def core_bytes(exe):
    """Return just the launcher, rejecting an incomplete/corrupt prior portable image."""
    with Path(exe).open("rb") as stream:
        end = pe_end(stream)
        size = stream.seek(0, os.SEEK_END)
        if size != end:
            if size <= end + TRAILER.size or size > end + MAX_PAYLOAD + TRAILER.size:
                raise ValueError("Invalid portable image length")
            stream.seek(-TRAILER.size, os.SEEK_END)
            expected, length, magic = TRAILER.unpack(stream.read(TRAILER.size))
            if magic != MAGIC or length != size - end - TRAILER.size:
                raise ValueError("Unrecognized or truncated portable overlay")
            stream.seek(end)
            sha = hashlib.sha256()
            remaining = length
            while remaining:
                chunk = stream.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise ValueError("Truncated portable distribution")
                sha.update(chunk)
                remaining -= len(chunk)
            if sha.digest() != expected:
                raise ValueError("The portable distribution checksum does not match")
        stream.seek(0)
        return stream.read(end)


def pack(core_exe, release_zip, destination):
    core = core_bytes(core_exe)
    destination = Path(destination)
    release_zip = Path(release_zip)
    if release_zip.resolve() == destination.resolve():
        raise ValueError("The distribution ZIP and executable must have different paths")
    with release_zip.open("rb") as source:
        source.seek(0, os.SEEK_END)
        length = source.tell()
        if not 0 < length <= MAX_PAYLOAD:
            raise ValueError("Invalid release ZIP size")
        with zipfile.ZipFile(source) as archive:
            names = archive.namelist()
            if len(names) != len(set(n.casefold() for n in names)):
                raise ValueError("Duplicate release entries")
            for name in ("MANIFEST.sha256", "runtime/node/node.exe", "bundle/dist/index.html",
                         "bundle/bridges.mjs", "terminal/desktop-terminal.mjs"):
                if name not in names:
                    raise ValueError("Missing portable companion: " + name)
            if archive.getinfo("syfra.exe").file_size != len(core) or archive.read("syfra.exe") != core:
                raise ValueError("The ZIP must contain the matching core syfra.exe")
        source.seek(0)
        digest = hashlib.file_digest(source, "sha256").digest()
        source.seek(0)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as output:
                temp = Path(output.name)
                output.write(core)
                shutil.copyfileobj(source, output, 1024 * 1024)
                output.write(TRAILER.pack(digest, length, MAGIC))
            temp.chmod(0o644)
            temp.replace(destination)
        finally:
            if temp:
                temp.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core", required=True, type=Path)
    parser.add_argument("--zip", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    pack(args.core, args.zip, args.out)
