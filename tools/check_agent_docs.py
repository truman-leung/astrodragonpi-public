#!/usr/bin/env python3
"""Check that the agent guide, skills and document metadata are complete and point at real files.

Prints one line per problem and exits 1 if there are any.  Stdlib only."""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENTS_MAX_BYTES = 8000          # loaded into every session, so it stays small
SKILL_MAX_WORDS = 500
REFERENCE_MAX_BYTES = 12000      # docs/agents/: one topic each, read whole
REFERENCE_MAX_LINE = 2000        # a longer paragraph cannot be searched or read in part
STATUSES = {"current", "historical", "superseded"}
DOC_KEYS = ("title", "status", "summary", "read_when")
# Served to the phone or rendered as a page: front matter would show up in the text.
GENERATED = {"toolkit/platform_controller/forecast_cache/"}      # ignored by git, made on first use
NO_METADATA = {"docs/README.md", "docs/webapp-guide.md", "docs/design/ui-mockups/README.md"}
PATH = re.compile(r"`((?:pi|mac|docs|tests|tools|toolkit)/[\w./*-]+|[A-Z_]+\.md)`")


def front_matter(text):
    match = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not match:
        return None
    pairs = (line.split(":", 1) for line in match[1].splitlines() if ":" in line)
    return {key.strip(): value.strip().strip('"') for key, value in pairs}


def missing_paths(text):
    for name in sorted(set(PATH.findall(text))):
        found = any(ROOT.glob(name)) if "*" in name else (ROOT / name).exists()
        if not found:
            yield name


def main():
    problems = []
    guide = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    size = len(guide.encode())
    if size > AGENTS_MAX_BYTES:
        problems.append(f"AGENTS.md: {size} bytes, over {AGENTS_MAX_BYTES}; move detail to docs/agents/")
    problems += [f"AGENTS.md: missing path {p}" for p in missing_paths(guide)]
    listed = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT,
                            capture_output=True, text=True, check=True).stdout.splitlines()
    for name in (p for p in listed if p.endswith("/AGENTS.md") and (ROOT / p).exists()):
        text = (ROOT / name).read_text(encoding="utf-8")
        if len(text.encode()) > AGENTS_MAX_BYTES:
            problems.append(f"{name}: {len(text.encode())} bytes, over {AGENTS_MAX_BYTES}; "
                            "move detail to docs/agents/")
        if f"`{name}`" not in guide:
            problems.append(f"{name}: not listed in AGENTS.md")
        problems += [f"{name}: missing path {p}" for p in missing_paths(text)]

    skills = sorted((ROOT / ".claude/skills").glob("*/SKILL.md"))
    for path in skills:
        name, text = path.parent.name, path.read_text(encoding="utf-8")
        meta = front_matter(text) or {}
        if meta.get("name") != name:
            problems.append(f"skill {name}: name in metadata is {meta.get('name')!r}")
        if not meta.get("description", "").startswith("Use when"):
            problems.append(f"skill {name}: description must start with 'Use when'")
        if len(meta.get("description", "")) > 500:
            problems.append(f"skill {name}: description is over 500 characters")
        if len(text.split()) > SKILL_MAX_WORDS:
            problems.append(f"skill {name}: {len(text.split())} words, over {SKILL_MAX_WORDS}")
        if f"`{name}`" not in guide:
            problems.append(f"skill {name}: not listed in AGENTS.md")
        problems += [f"skill {name}: missing path {p}" for p in missing_paths(text)]
    names = {path.parent.name for path in skills}
    for name in set(re.findall(r"^\|[^|]*\| `([a-z-]+)` \|", guide, re.M)) - names:
        problems.append(f"AGENTS.md: lists skill {name}, which does not exist")

    index = (ROOT / "docs/README.md").read_text(encoding="utf-8")
    docs = [p for p in listed if p.startswith("docs/") and p.endswith(".md") and (ROOT / p).exists()]
    for doc in docs:
        if doc in NO_METADATA:
            continue
        text = (ROOT / doc).read_text(encoding="utf-8")
        meta = front_matter(text) or {}
        if doc.startswith("docs/agents/"):
            if len(text.encode()) > REFERENCE_MAX_BYTES:
                problems.append(f"{doc}: {len(text.encode())} bytes, over {REFERENCE_MAX_BYTES}; split it by topic")
            problems += [f"{doc}:{n}: {len(line)} characters in one paragraph, over {REFERENCE_MAX_LINE}"
                         for n, line in enumerate(text.splitlines(), 1) if len(line) > REFERENCE_MAX_LINE]
            # Bare names here are files described beside their folder, so only full paths are checked.
            problems += [f"{doc}: missing path {p}" for p in missing_paths(text)
                         if "/" in p and p not in GENERATED]
        problems += [f"{doc}: metadata lacks {key}" for key in DOC_KEYS if not meta.get(key)]
        if meta.get("status") and meta["status"] not in STATUSES:
            problems.append(f"{doc}: unknown status {meta['status']!r}")
        if f"`{doc}`" not in index:
            problems.append(f"{doc}: not listed in docs/README.md")

    if (ROOT / "docs/webapp-guide.md").read_bytes() != (ROOT / "pi/app/help.md").read_bytes():
        problems.append("docs/webapp-guide.md and pi/app/help.md differ")

    print("\n".join(problems) or f"ok: {len(skills)} skills, {len(docs)} documents, AGENTS.md {size} bytes")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
