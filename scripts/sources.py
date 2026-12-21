"""Public inputs only. Never copy Git history, profiles or generated deployment records."""
from __future__ import annotations

import gzip
import hashlib
import io
import ipaddress
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
from zipfile import ZipFile

PROJECTS = ("syfra", "syfra-windows", "syfra-mac", "quantinsight-lite", "zustmme")
EXCLUDED = {"syfra/configs.md", "syfra/execution/accounts.json", "syfra/execution/accounts-bybit.json",
            "syfra-mac/runtime.zip", "syfra-mac/runtime.sha256", "syfra-mac/.github/workflows/macos.yml"}
ALLOWED_TYPES = set("""
.py .ts .tsx .js .mjs .css .html .json .md .txt .sh .service .timer .patch .png .gif
.webp .ttf .svg .woff2 .command .gz .alg .yaml .ps1 .cs .in .lock .manifest .ico .swift .toml
""".split())
RESERVED = re.compile(
    r"(^|/)(?:\.git|\.state|\.aws|\.ssh|\.codex|\.agents|\.env[^/]*|\.playwright|\.venv|__pycache__|"
    r"node_modules|artifacts|releases|accounts[^/]*\.json|auth\.json|configs\.md|execution\.env|"
    r"targets\.json|backend-id\.txt|credentials?\.json|secrets?\.json|id_(?:rsa|ed25519)|"
    r"[^/]*\.(?:sqlite[^/]*|db|env|pem|key|token|pfx|crt|whl|log|pyc|kdbx))(/|$)|"
    r"deployment/evidence/[^/]+\.json$", re.I)
SECRET = re.compile(
    rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----|"
    rb"\b(?:sk-(?:proj-|ant-)?|gh[pousr]_|github_pat_|xox[bpa]-)[a-zA-Z0-9_-]{32,}|"
    rb"discord(?:app)?\.com/api/webhooks/\d{10,}/[A-Za-z0-9_-]{24,}|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|"
    rb"(?:ssh-ed25519|ssh-rsa) AAAA[A-Za-z0-9+/]{40,}|SHA256:[a-zA-Z0-9+/]{43}\b|"
    rb"(?i:https?://(?!agent:secret@example\.com/)[^/\s:@]+:[^/\s@]+@|\b(?:secret|api[_-]?(?:key|secret)|password|passwd|access[_-]?token)"
    rb"[\"']?\s*[:=]\s*[\"'][A-Za-z0-9@!#$+/_=-]{28,}[\"'])")
IP = re.compile(rb"(?<![\w.])(?:[1-9]\d{0,2}\.){3}\d{1,3}(?![\w.])")
SAMPLE_NETS = tuple(map(ipaddress.ip_network, ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")))
REMOTE = re.compile(r"https://github\.com/spectralnull/(syfra-windows|syfra-mac|syfra|zustmme|quantinsight-lite)"
                    r"(?:(/blob/main/|/tree/main/)([^)\s#]+))?(?=[)#\s]|$)", re.I)


def git(root, *args):
    return subprocess.check_output(["git", "--no-optional-locks", "-C", root, *args])


def sha(data):
    return hashlib.sha256(data).hexdigest()


def path_check(name):
    parts = name.split("/")
    if (not name or "\\" in name or ":" in name or any(ord(c) < 32 for c in name)
            or any(p in ("", ".", "..") or p.endswith((" ", ".")) for p in parts)
            or (RESERVED.search(name) and name != "syfra/execution/accounts.example.json")):
        raise ValueError(f"Caminho privado ou inválido: {name!r}")


def scan(name, data, deny=(), depth=0):
    path_check(name)
    if depth > 3:
        raise ValueError("Arquivo aninhado em excesso")
    if name.endswith(".zip"):
        with ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if (len(members) > 6000 or sum(m.file_size for m in members) > 384 << 20
                    or len({m.filename.casefold() for m in members}) != len(members)):
                raise ValueError(f"ZIP inválido: {name}")
            for entry in members:
                if stat.S_ISLNK(entry.external_attr >> 16):
                    raise ValueError("Link em ZIP")
                scan(entry.filename, archive.read(entry), deny, depth + 1)
        return
    if name.endswith(".gz"):
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            data = stream.read((48 << 20) + 1)
        if len(data) > 48 << 20:
            raise ValueError(f"Fixture grande demais: {name}")
    if name.endswith(".exe"):
        # The existing Windows archive verifier pins the official Node binary.
        if name != "runtime/node/node.exe" or sha(data) != "14c768f33959dd5678c37be4d8c31784f6821dedd3b7fe49831858d6d1345623":
            raise ValueError(f"Binário sem origem aprovada: {name}")
        return
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        data = data.decode("utf-16").encode()
    if deny:
        text = name.lower().encode() + b"\n" + data.lower()
        if any(marker in text for marker in deny):
            raise ValueError(f"Referência local proibida em {name}")
    if b"\x00" in data[:8192] and Path(name).suffix in {".png", ".gif", ".webp", ".ico", ".ttf", ".woff2"}:
        return
    if SECRET.search(data):
        raise ValueError(f"Revisar possível credencial em {name}")
    if name != "runtime/node/LICENSE":
        for candidate in IP.findall(data):
            try:
                addr = ipaddress.IPv4Address(candidate.decode())
            except ValueError:
                continue
            if not addr.is_loopback and not any(addr in net for net in SAMPLE_NETS):
                raise ValueError(f"Revisar endereço de rede em {name}")


def public_link(match):
    repo, kind, target = match.groups()
    base = "https://github.com/spectralnull/syfra-release"
    if target == ".github/workflows/macos.yml":
        return base + "/blob/main/" + target
    return base + (kind or "/tree/main/") + repo + ("/" + target if target else "")


def source_paths(root):
    if git(root, "ls-files", "--unmerged"):
        raise ValueError(f"Conflitos em {root.name}")
    names = set(git(root, "ls-files", "-z", "--cached").decode().split("\0")) - {""}
    new = set(git(root, "ls-files", "-z", "--others", "--exclude-standard").decode().split("\0")) - {""}
    if root.name == "syfra" and "scripts/publish-release.sh" in new:
        names.add("scripts/publish-release.sh")
        new.remove("scripts/publish-release.sh")
    if new:
        raise ValueError(f"Revise os arquivos novos de {root.name} com git status antes de sincronizar")
    return names


def collect(workspace, deny=()):
    result = {}
    for project in PROJECTS:
        repo = workspace / project
        if repo.is_symlink() or Path(git(repo, "rev-parse", "--show-toplevel").decode().strip()) != repo:
            raise ValueError(f"Origem inválida: {project}")
        for rel in sorted(source_paths(repo)):
            name = project + "/" + rel
            if name in EXCLUDED:
                continue
            path_check(name)
            p = repo / rel
            if p.resolve() != p or p.is_symlink():
                raise ValueError(f"Link simbólico: {name}")
            if not p.exists():
                continue
            if (not p.is_file() or (p.suffix.lower() not in ALLOWED_TYPES
                    and p.name not in (".gitignore", ".gitattributes", "LICENSE") and rel != "bin/syfra")
                    or any(part.startswith(".") and part not in (".gitignore", ".gitattributes")
                           for part in PurePosixPath(rel).parts)):
                raise ValueError(f"Revise o tipo de arquivo antes de exportar: {name}")
            data = p.read_bytes()
            if name.endswith(".md"):
                data = REMOTE.sub(public_link, data.decode()).encode()
            scan(name, data, deny)
            result[name] = (data, 0o755 if p.stat().st_mode & 0o111 else 0o644)
    for file in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        result[file] = result["syfra/" + file]
    for proj in PROJECTS:
        if result[proj + "/LICENSE"] != result["LICENSE"]:
            raise ValueError(f"Confira a licença de {proj}")
    for key in ("quantinsight-lite/NOTICE.md", "quantinsight-lite/LICENSES/MPL-2.0.txt",
                "quantinsight-lite/src/quantinsight/indicators/market_structure_shift/engine.py",
                "zustmme/NOTICE.md", "syfra/bin/syfra", "syfra-mac/Instalar.command",
                "syfra-windows/deployment/build-windows.sh"):
        if key not in result:
            raise ValueError(f"Componente incompleto: {key}")
    if len({n.casefold() for n in result}) != len(result):
        raise ValueError("Colisão de nomes em plataforma sem distinção de caixa")
    return result
