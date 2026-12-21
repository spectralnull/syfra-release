"""Offline checks for the inline links and ATX headings used in Syfra's public docs."""
import re
from unittest import TestCase
from urllib.parse import unquote, urlsplit

from validation.sources import ROOT, owner, registry, safe


def scan(text):
    anchors, links = set(), []
    fence = None
    for number, line in enumerate(text.splitlines(), 1):
        if fence:
            if line.strip().startswith(fence):
                fence = None
            continue
        if start := re.match(r"^ {0,3}(`{3,}|~{3,})", line):
            fence = start[1]
            continue
        if heading := re.match(r"^#{1,6}\s+(.+)", line):
            slug = re.sub(r"[^\w -]", "", heading[1].strip().lower()).replace(" ", "-")
            key, count = slug, 0
            while key in anchors:
                count += 1
                key = f"{slug}-{count}"
            anchors.add(key)
        prose = re.sub(r"`[^`]*`", "", line)
        for href in re.findall(r"\]\(([^)\s]+)\)", prose):
            url = urlsplit(href.strip("<>"))
            if url.scheme not in ("https", "http", "mailto"):
                links.append((number, unquote(url.path), unquote(url.fragment)))
    return anchors, links


class Documentation(TestCase):
    def test_public_links_and_index(self):
        docs = ROOT / "docs"
        index = docs / "README.md"
        components = registry()
        files = {p for p in docs.rglob("*") if p.is_file() and safe(p.relative_to(ROOT).as_posix())}
        pages = {ROOT / "README.md", ROOT / "AGENTS.md", index} | {p for p in files if p.suffix == ".md"}
        for path in files:
            self.assertEqual(path, path.resolve(), path)
            self.assertIsNotNone(owner(path.relative_to(ROOT).as_posix(), components), path)
        content = {p: scan(p.read_text(encoding="utf-8")) for p in pages}
        indexed = {index}
        for source, (_, links) in content.items():
            for line, name, fragment in links:
                with self.subTest(page=str(source.relative_to(ROOT)), line=line, target=name, anchor=fragment):
                    target = (source.parent / name).resolve() if name else source
                    self.assertTrue(target.is_relative_to(ROOT))
                    self.assertTrue(safe(target.relative_to(ROOT).as_posix()))
                    self.assertTrue(target.exists(), target)
                    if fragment and target.suffix == ".md":
                        self.assertIn(fragment, content[target][0])
                    if source == index:
                        indexed.add(target)
        self.assertFalse(files - indexed, f"Fora do índice de documentação: {sorted(files - indexed)}")

    def test_fragments_and_examples(self):
        anchors, links = scan("""# Execução → BingX
## Execução → BingX
[local](#execu%C3%A7%C3%A3o--bingx) ![foto](../foto.png)
[externo](https://example.org) `[exemplo](ausente.md)`
```sh
# Comentário
[exemplo](ausente.md)
```""")
        self.assertEqual(anchors, {"execução--bingx", "execução--bingx-1"})
        self.assertEqual(links, [(3, "", "execução--bingx"), (3, "../foto.png", "")])
