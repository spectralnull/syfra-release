"""Materialize the two Node.js files shipped with the Windows desktop."""
from contextlib import contextmanager
import hashlib
from pathlib import Path
import shutil
from tempfile import TemporaryFile
from urllib.request import urlopen
import zipfile


# From https://nodejs.org/dist/v26.14.0/SHASUMS256.txt. The version is also
# checked against release.json so changing that file cannot change the download.
VERSION = "26.14.0"
ARCHIVE_SHA256 = "3a86e25cddbf8d669289f91130c59ba6b0d4a0f4726a5a1d85f26ea50806920c"
EXECUTABLE_SHA256 = "14c768f33959dd5678c37be4d8c31784f6821dedd3b7fe49831858d6d1345623"
TOP = f"node-v{VERSION}-win-x64"
URL = f"https://nodejs.org/dist/v{VERSION}/{TOP}.zip"
FILES = ("node.exe", "LICENSE")


@contextmanager
def archive_stream(local_archive):
    if local_archive is not None:
        with Path(local_archive).open("rb") as stream:
            yield stream
        return
    with TemporaryFile() as stream:
        with urlopen(URL, timeout=60) as response:
            shutil.copyfileobj(response, stream, 1024 * 1024)
        stream.seek(0)
        yield stream


def prepare_node(directory, version, local_archive=None):
    if version != VERSION:
        raise ValueError(f"No reviewed Windows Node.js distribution for {version}")
    with archive_stream(local_archive) as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != ARCHIVE_SHA256:
            raise ValueError("Windows Node.js ZIP does not match the pinned official SHA-256")
        stream.seek(0)
        with zipfile.ZipFile(stream) as upstream:
            directory.mkdir(parents=True, exist_ok=False)
            for name in FILES:
                # Only copy the executable and its unmodified bundled license/notices.
                with upstream.open(f"{TOP}/{name}") as src, (directory / name).open("xb") as out:
                    shutil.copyfileobj(src, out, 1024 * 1024)
    with (directory / "node.exe").open("rb") as executable:
        if hashlib.file_digest(executable, "sha256").hexdigest() != EXECUTABLE_SHA256:
            raise ValueError("Windows node.exe does not match the pinned official SHA-256")
