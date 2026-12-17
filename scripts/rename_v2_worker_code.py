"""Rename the code named after Stage 12 after what it does.

"Stage 12" was the step of the API v2 migration that built API v2's workers.
This script renames the files, modules, classes, functions, constants, rules,
scripts and workflow jobs named after it. It merges the workers' database
library, ``libs/policyengine-stage12-persistence``, into
``libs/policyengine-simulation-persistence`` as the package
``policyengine_simulation_persistence.worker_stores``, rewrites the lock files
and the generated rules documents, and writes the changelog fragment.

Whatever the programs send, read or store keeps its name: settings, secrets,
buckets, Modal apps, the names and paths of prepared files, log fields and
events, two workflow artifacts, and five exception classes.
``rename_v2_worker_code.toml`` beside this script lists every name and text
the script changes or keeps, with the reason for each one it keeps.

Run it from the root of a clean checkout, with uv first on ``PATH`` at the
release ``.uv-version`` names:

    python3 scripts/rename_v2_worker_code.py

It renames, then checks the result. ``--check`` only checks: no tracked path
names Stage 12, and every name left is one the table keeps; it lists the names
left, with their reasons. ``--strings BASE`` lists each text constant that
differs from the commit ``BASE``: every Python string but docstrings, and
every changed line of the other files but Markdown and comments.
"""

from __future__ import annotations

import argparse
import ast
import bisect
import io
import re
import shutil
import subprocess
import sys
import tokenize
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path.cwd()
TABLE_PATH = Path(__file__).with_suffix(".toml")
SCRIPT_PATHS = frozenset(
    {
        "scripts/rename_v2_worker_code.py",
        "scripts/rename_v2_worker_code.toml",
    }
)
# A name in any spelling: stage12, Stage12, STAGE12, stage-12 or stage_12,
# with the words joined to it by underscores or hyphens.
NAME_PATTERN = re.compile(
    r"(?:[A-Za-z0-9_]+-)*[A-Za-z0-9_]*(?i:stage)[-_]?12[A-Za-z0-9_]*"
    r"(?:-[A-Za-z0-9_]+)*"
)
PROSE_PATTERN = re.compile(r"(?i:stage)\s+12\b")
MASK = "ZZKEPT{index}ZZ"
MASK_PATTERN = re.compile(r"ZZKEPT(\d+)ZZ")
FRAGMENT = "changelog.d/v2-rename-worker-code.changed.md"
FRAGMENT_TEXT = (
    "Name API v2's worker modules, classes, functions, scripts, workflow jobs "
    "and rules after what they do, and move the workers' database stores into "
    "`policyengine-simulation-persistence`.\n"
)
MERGED_LIBRARY = "libs/policyengine-simulation-persistence"
MOVED_LIBRARY = "libs/policyengine-stage12-persistence"
# Deleted, but its renamed text goes into the merged library's README.
MOVED_README = f"{MOVED_LIBRARY}/README.md"
LOCKED_PROJECTS = (
    "projects/policyengine-simulation-entry",
    "projects/policyengine-simulation-executor",
)


# Each Python token's start offset, and its end offset and kind.
Contexts = tuple[list[int], list[tuple[int, str]]]


class RenameError(Exception):
    """The table and the files disagree, so the script stops."""


@dataclass(frozen=True)
class Edit:
    """One exact change to one file, made before the table's renames."""

    old: str
    new: str
    count: int = 1
    optional: bool = False


@dataclass
class Table:
    """The names and texts the script changes or keeps."""

    names: dict[str, str]
    python_names: dict[str, str]
    kept: dict[str, str]
    keyword_names: frozenset[str]
    kept_text: list[str]
    replacements: list[tuple[str, str]]
    prose: list[tuple[re.Pattern[str], str]]
    moves: list[tuple[str, str]]
    deleted: frozenset[str]
    edits: dict[str, list[Edit]]
    excluded: list[str]
    readme_section: str
    pyyaml_from: str
    created: dict[str, str]

    @classmethod
    def load(cls, path: Path) -> Table:
        """Read the table from ``path``."""
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        edits: dict[str, list[Edit]] = {}
        for entry in data["edits"]:
            edits.setdefault(entry["file"], []).append(
                Edit(
                    old=entry["old"],
                    new=entry["new"],
                    count=entry.get("count", 1),
                    optional=entry.get("optional", False),
                )
            )
        kept = {
            name: reason
            for reason, kept_names in data["kept"].items()
            for name in kept_names
        }
        return cls(
            names=data["names"],
            python_names=data["python_names"],
            kept=kept,
            keyword_names=frozenset(data["keyword_names"]),
            kept_text=[entry["text"] for entry in data["kept_text"]],
            replacements=[(entry["old"], entry["new"]) for entry in data["replace"]],
            prose=[
                (re.compile(entry["pattern"]), entry["new"]) for entry in data["prose"]
            ],
            moves=[(entry["old"], entry["new"]) for entry in data["moves"]],
            deleted=frozenset(data["deleted"]),
            edits=edits,
            excluded=data["excluded"],
            readme_section=data["readme_section"],
            pyyaml_from=data["pyyaml_from"],
            created={entry["path"]: entry["text"] for entry in data["created"]},
        )

    def check_outputs(self) -> None:
        """Refuse a table whose new names would themselves be renamed again."""
        outputs = [
            *self.names.values(),
            *self.python_names.values(),
            *(new for _, new in self.replacements),
            *(new for _, new in self.prose),
            *(new for _, new in self.moves),
        ]
        named = [
            output
            for output in outputs
            if NAME_PATTERN.search(output) or PROSE_PATTERN.search(output)
        ]
        if named:
            msg = f"new names still name Stage 12: {named}"
            raise RenameError(msg)
        both = set(self.kept) & (set(self.names) | set(self.python_names))
        if both:
            msg = f"names both kept and renamed: {sorted(both)}"
            raise RenameError(msg)


@dataclass
class Finding:
    """A name the table neither renames nor keeps, or a name it keeps."""

    path: str
    line: int
    name: str
    context: str


@dataclass
class Result:
    """What the renaming of one file's text produced."""

    text: str
    unknown: list[Finding] = field(default_factory=list)
    kept: list[Finding] = field(default_factory=list)


def glob_pattern(glob: str) -> re.Pattern[str]:
    """Return a pattern matching the paths ``glob`` names: ``**`` spans folders."""
    pieces = re.split(r"(\*\*/|\*\*|\*)", glob)
    wildcards = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*"}
    return re.compile(
        "".join(wildcards.get(piece, re.escape(piece)) for piece in pieces)
    )


def is_excluded(table: Table, path: str) -> bool:
    """Whether the script leaves ``path`` as it is."""
    return path in SCRIPT_PATHS or any(
        glob_pattern(glob).fullmatch(path) for glob in table.excluded
    )


def tracked_files(*, include_untracked: bool = False) -> list[str]:
    """Return the repository's files, relative to its root.

    With ``include_untracked``, the files of the working tree as it stands:
    new files git doesn't track yet count, deleted ones don't.
    """
    command = ["git", "ls-files", "-z"]
    if include_untracked:
        command += ["--cached", "--others", "--exclude-standard"]
    output = subprocess.run(
        command, cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout
    paths = {path for path in output.split("\0") if path}
    if include_untracked:
        paths = {path for path in paths if (ROOT / path).is_file()}
    return sorted(paths)


def rename_tokens(text: str, renames: dict[str, str]) -> str:
    """Rename every whole name in ``text`` that ``renames`` lists."""
    return NAME_PATTERN.sub(
        lambda match: renames.get(match.group(0), match.group(0)), text
    )


def new_path(table: Table, path: str) -> str | None:
    """Return the path ``path`` moves to, or None when the script deletes it."""
    if path in table.deleted:
        return None
    for old, new in table.moves:
        if path == old or path.startswith(old + "/"):
            return new + path[len(old) :]
    moved = path
    for old, new in table.replacements:
        moved = moved.replace(old, new)
    return rename_tokens(moved, table.names)


def python_contexts(text: str) -> Contexts:
    """Return each Python token's start offset, and its end offset and kind."""
    line_starts = [0]
    for line in text.splitlines(keepends=True):
        line_starts.append(line_starts[-1] + len(line))
    starts: list[int] = []
    spans: list[tuple[int, str]] = []
    kinds = {
        tokenize.NAME: "name",
        tokenize.STRING: "string",
        tokenize.COMMENT: "comment",
    }
    # Python 3.12 and later read an f-string's text as its own tokens.
    fstring_middle = getattr(tokenize, "FSTRING_MIDDLE", None)
    if fstring_middle is not None:
        kinds[fstring_middle] = "string"
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type not in kinds:
            continue
        start = line_starts[token.start[0] - 1] + token.start[1]
        end = line_starts[token.end[0] - 1] + token.end[1]
        starts.append(start)
        spans.append((end, kinds[token.type]))
    return starts, spans


def context_at(contexts: Contexts | None, offset: int) -> str:
    """Return the kind of the Python token at ``offset``, or "text"."""
    if contexts is None:
        return "text"
    starts, spans = contexts
    index = bisect.bisect_right(starts, offset) - 1
    if index < 0 or offset >= spans[index][0]:
        return "other"
    return spans[index][1]


def is_keyword_argument(text: str, end: int) -> bool:
    """Whether the name ending at ``end`` is a keyword argument's name."""
    rest = text[end:].lstrip(" ")
    return rest.startswith("=") and not rest.startswith("==")


def mask(table: Table, text: str) -> tuple[str, list[str]]:
    """Hide the kept texts from the renames, returning what was hidden."""
    hidden: list[str] = []

    def hide(match: re.Match[str]) -> str:
        hidden.append(match.group(0))
        return MASK.format(index=len(hidden) - 1)

    if not table.kept_text:
        return text, hidden
    pattern = "|".join(
        re.escape(kept) for kept in sorted(table.kept_text, key=len, reverse=True)
    )
    return re.sub(pattern, hide, text), hidden


def unmask(text: str, hidden: list[str]) -> str:
    """Put the kept texts back."""
    return MASK_PATTERN.sub(lambda match: hidden[int(match.group(1))], text)


def line_of(text: str, offset: int) -> int:
    """Return the 1-based line number of ``offset`` in ``text``."""
    return text.count("\n", 0, offset) + 1


def python_contexts_of(path: str, text: str) -> Contexts | None:
    """Return the token kinds of a Python file's ``text``; None for other files."""
    if not path.endswith(".py"):
        return None
    try:
        return python_contexts(text)
    except (tokenize.TokenError, SyntaxError) as error:
        msg = f"{path}: cannot read its Python tokens: {error}"
        raise RenameError(msg) from error


def replacement_for(
    table: Table, match: re.Match[str], context: str
) -> tuple[str, str]:
    """Return a name's replacement, and whether the table renamed or kept it.

    The second item is "renamed", "kept" or "unknown".
    """
    name = match.group(0)
    keyword = (
        context == "name"
        and name in table.keyword_names
        and is_keyword_argument(match.string, match.end())
    )
    if name in table.kept or keyword:
        return name, "kept"
    if name in table.names:
        return table.names[name], "renamed"
    if name in table.python_names:
        if context == "name":
            return table.python_names[name], "renamed"
        return name, "kept"
    return name, "unknown"


def rename_text(table: Table, path: str, text: str) -> Result:
    """Rename the names and texts the table lists in one file's ``text``."""
    masked, hidden = mask(table, text)
    for old, new in table.replacements:
        masked = masked.replace(old, new)
    for pattern, new in table.prose:
        masked = pattern.sub(new, masked)
    contexts = python_contexts_of(path, masked)
    result = Result(text="")
    pieces: list[str] = []
    position = 0
    for match in NAME_PATTERN.finditer(masked):
        context = context_at(contexts, match.start())
        replacement, outcome = replacement_for(table, match, context)
        finding = Finding(
            path, line_of(masked, match.start()), match.group(0), context
        )
        if outcome == "kept":
            result.kept.append(finding)
        elif outcome == "unknown":
            result.unknown.append(finding)
        pieces += [masked[position : match.start()], replacement]
        position = match.end()
    pieces.append(masked[position:])
    renamed = "".join(pieces)
    result.unknown += [
        Finding(path, line_of(renamed, prose.start()), prose.group(0), "prose")
        for prose in PROSE_PATTERN.finditer(renamed)
    ]
    result.text = unmask(renamed, hidden)
    return result


def apply_edits(table: Table, path: str, text: str) -> str:
    """Make the table's exact changes to ``path``."""
    for edit in table.edits.get(path, []):
        found = text.count(edit.old)
        if found != edit.count:
            if edit.optional and found == 0:
                continue
            msg = f"{path}: expected {edit.count} of {edit.old!r}, found {found}"
            raise RenameError(msg)
        text = text.replace(edit.old, edit.new)
    return text


def check_edit_files(table: Table, files: list[str]) -> None:
    """Refuse an edit of a file that isn't there, unless it is optional."""
    present = set(files)
    missing = [
        path
        for path, edits in table.edits.items()
        if path not in present and not all(edit.optional for edit in edits)
    ]
    if missing:
        msg = f"edits name files that are not tracked: {missing}"
        raise RenameError(msg)


def run(command: list[str], *, cwd: Path = ROOT) -> str:
    """Run ``command``, failing on a non-zero exit, and return its output."""
    completed = subprocess.run(
        command, cwd=cwd, capture_output=True, text=True, check=False
    )
    if completed.returncode != 0:
        msg = f"{' '.join(command)} failed:\n{completed.stdout}{completed.stderr}"
        raise RenameError(msg)
    return completed.stdout


def ruff_command() -> list[str]:
    """Return the command of the ruff release CI's lint job installs."""
    workflow = (ROOT / ".github/workflows/pr.yml").read_text(encoding="utf-8")
    version = re.search(r"uv tool install ruff==([0-9.]+)", workflow)
    if version is None:
        msg = "pr.yml names no ruff release"
        raise RenameError(msg)
    return ["uv", "tool", "run", f"ruff@{version.group(1)}"]


def require_uv_release() -> None:
    """Refuse a uv release other than the one ``.uv-version`` names."""
    wanted = (ROOT / ".uv-version").read_text(encoding="utf-8").strip()
    found = run(["uv", "--version"]).split()[1]
    if found != wanted:
        msg = f"uv {found} is first on PATH; the lock files need uv {wanted}"
        raise RenameError(msg)


def unformatted(paths: list[str]) -> set[str]:
    """Return the Python files among ``paths`` that ruff would reformat."""
    if not paths:
        return set()
    completed = subprocess.run(
        [*ruff_command(), "format", "--check", *paths],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return {
        line.removeprefix("Would reformat: ").strip()
        for line in completed.stdout.splitlines()
        if line.startswith("Would reformat: ")
    }


def merged_readme(table: Table, moved_readme: str, readme: str) -> str:
    """Add the moved library's README to the merged one, before its tests."""
    body = moved_readme.split("\n", 1)[1].strip("\n")
    body = body.replace("\n## Tests\n", "\n### Tests of the worker stores\n")
    section = f"## {table.readme_section}\n\n{body}\n\n"
    marker = "\n## Tests\n"
    if readme.count(marker) != 1:
        msg = f"{MERGED_LIBRARY}/README.md has no single Tests section"
        raise RenameError(msg)
    before, after = readme.split(marker)
    return f"{before}\n{section}## Tests\n{after}"


def locked_version(lock: str, package: str) -> str:
    """Return the version of ``package`` in the uv lock file text ``lock``."""
    for entry in tomllib.loads(lock)["package"]:
        if entry["name"] == package:
            return entry["version"]
    msg = f"the lock file has no {package}"
    raise RenameError(msg)


def write_locks(table: Table, moved_lock: str, merged_lock: str) -> None:
    """Lock the merged library on the moved one's versions, then the projects."""
    library = ROOT / MERGED_LIBRARY
    (library / "uv.lock").write_text(moved_lock, encoding="utf-8")
    run(["uv", "lock"], cwd=library)
    version = locked_version(merged_lock, table.pyyaml_from)
    run(
        ["uv", "lock", "--upgrade-package", f"{table.pyyaml_from}=={version}"],
        cwd=library,
    )
    for project in LOCKED_PROJECTS:
        run(["uv", "lock"], cwd=ROOT / project)


def planned_changes(
    table: Table, files: list[str]
) -> tuple[dict[str, str | None], dict[str, str]]:
    """Return where each changed file moves, None if deleted, and its new text."""
    moves: dict[str, str | None] = {}
    texts: dict[str, str] = {}
    unknown: list[Finding] = []
    for path in files:
        if is_excluded(table, path):
            continue
        destination = new_path(table, path)
        text = (ROOT / path).read_text(encoding="utf-8")
        renamed = text
        if destination is not None or path == MOVED_README:
            result = rename_text(table, path, apply_edits(table, path, text))
            unknown += result.unknown
            renamed = result.text
        if destination != path or renamed != text:
            moves[path] = destination
            texts[path] = renamed
    if unknown:
        raise RenameError(describe_unknown(unknown))
    targets = [destination for destination in moves.values() if destination]
    clashes = [
        target
        for target, count in Counter(targets).items()
        if count > 1 or (target not in moves and (ROOT / target).exists())
    ]
    if clashes:
        msg = f"two files would have one path: {clashes}"
        raise RenameError(msg)
    return moves, texts


def write_changes(
    table: Table, moves: dict[str, str | None], texts: dict[str, str]
) -> None:
    """Delete and write the changed files, and merge the moved README.

    Each file keeps its mode, so a script stays executable.
    """
    modes = {path: (ROOT / path).stat().st_mode for path in moves}
    for path in moves:
        (ROOT / path).unlink()
    for path, destination in moves.items():
        if destination is not None:
            target = ROOT / destination
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(texts[path], encoding="utf-8")
            target.chmod(modes[path])
    readme = ROOT / MERGED_LIBRARY / "README.md"
    readme.write_text(
        merged_readme(table, texts[MOVED_README], readme.read_text(encoding="utf-8")),
        encoding="utf-8",
    )
    shutil.rmtree(ROOT / MOVED_LIBRARY, ignore_errors=True)
    for path, text in table.created.items():
        if (ROOT / path).exists():
            msg = f"{path} exists already"
            raise RenameError(msg)
        (ROOT / path).write_text(text, encoding="utf-8")


def tidy_python(python_files: list[str], formatted: list[str]) -> None:
    """Sort the changed files' imports and ``__all__``, and format ``formatted``.

    Only files that were formatted before are formatted again, so no file
    changes beyond its renames.
    """
    if python_files:
        run(
            [
                *ruff_command(),
                "check",
                "--select",
                "I001,RUF022",
                "--fix",
                *python_files,
            ]
        )
    if formatted:
        run([*ruff_command(), "format", *formatted])


def rename(table: Table) -> list[str]:
    """Rename the repository's files and texts, and return the changed paths."""
    if run(["git", "status", "--porcelain"]).strip():
        msg = "the checkout has changes; run the script on a clean checkout"
        raise RenameError(msg)
    require_uv_release()
    files = tracked_files()
    check_edit_files(table, files)
    moves, texts = planned_changes(table, files)
    python_moves = {
        path: destination
        for path, destination in moves.items()
        if destination is not None and path.endswith(".py")
    }
    needs_formatting = unformatted(list(python_moves))
    moved_lock = (ROOT / MOVED_LIBRARY / "uv.lock").read_text(encoding="utf-8")
    merged_lock = (ROOT / MERGED_LIBRARY / "uv.lock").read_text(encoding="utf-8")
    write_changes(table, moves, texts)
    tidy_python(
        list(python_moves.values()),
        [
            destination
            for path, destination in python_moves.items()
            if path not in needs_formatting
        ],
    )
    write_locks(table, moved_lock, merged_lock)
    run([sys.executable, "-m", "scripts.rules", "render"])
    (ROOT / FRAGMENT).write_text(FRAGMENT_TEXT, encoding="utf-8")
    return sorted({*(target for target in moves.values() if target), *table.created})


def describe_unknown(findings: list[Finding]) -> str:
    """Describe the names the table neither renames nor keeps."""
    lines = ["the table neither renames nor keeps these names:"]
    lines += [
        f"  {finding.path}:{finding.line}: {finding.name} ({finding.context})"
        for finding in findings
    ]
    return "\n".join(lines)


def check(table: Table) -> int:
    """Check that nothing named after Stage 12 is left but what the table keeps."""
    files = tracked_files(include_untracked=True)
    named_paths = [
        path
        for path in files
        if not is_excluded(table, path)
        and (NAME_PATTERN.search(path) or PROSE_PATTERN.search(path))
    ]
    kept_paths = [
        path
        for path in named_paths
        if not PROSE_PATTERN.search(path)
        and all(match.group(0) in table.kept for match in NAME_PATTERN.finditer(path))
    ]
    named_paths = [path for path in named_paths if path not in kept_paths]
    unknown: list[Finding] = []
    kept: Counter[tuple[str, str]] = Counter()
    unrenamed: list[str] = []
    for path in files:
        if is_excluded(table, path) or not (ROOT / path).is_file():
            continue
        text = (ROOT / path).read_text(encoding="utf-8")
        result = rename_text(table, path, text)
        unknown += result.unknown
        if result.text != text:
            unrenamed.append(path)
        for finding in result.kept:
            reason = table.kept.get(finding.name) or (
                "a log field passed as a keyword"
                if finding.name in table.keyword_names
                else "a setting's name, in text"
            )
            kept[finding.name, reason] += 1
    print("Names left, with their reasons and how often they appear:")
    for (name, reason), count in sorted(kept.items()):
        print(f"  {name} ({count}): {reason}")
    if kept_paths:
        print("Paths left, each named only with names the table keeps:")
        print("\n".join(f"  {path}" for path in kept_paths))
    failed = False
    if named_paths:
        failed = True
        print(f"{len(named_paths)} paths still name Stage 12:")
        print("\n".join(f"  {path}" for path in named_paths))
    if unrenamed:
        failed = True
        print("These files still hold names the table renames:")
        print("\n".join(f"  {path}" for path in unrenamed))
    if unknown:
        failed = True
        print(describe_unknown(unknown))
    print("check failed" if failed else "check passed")
    return 1 if failed else 0


def string_constants(text: str) -> Counter[str]:
    """Return the Python string constants in ``text``, but docstrings."""
    tree = ast.parse(text)
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node,
            ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
        ):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                docstrings.add(id(body[0].value))
    return Counter(
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    )


def value_lines(path: str, text: str) -> Counter[str]:
    """Return the lines of a file that aren't comments or blank."""
    if path.endswith((".md", ".lock")):
        return Counter()
    return Counter(
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    )


def report_strings(table: Table, base: str) -> int:
    """List each text constant that differs between ``base`` and the checkout."""
    listing = run(["git", "ls-tree", "-r", "--name-only", "-z", base])
    for path in sorted(filter(None, listing.split("\0"))):
        if is_excluded(table, path):
            continue
        destination = new_path(table, path)
        if destination is None or not (ROOT / destination).is_file():
            continue
        old = run(["git", "show", f"{base}:{path}"])
        new = (ROOT / destination).read_text(encoding="utf-8")
        if old == new:
            continue
        if path.endswith(".py"):
            before, after = string_constants(old), string_constants(new)
        else:
            before, after = value_lines(path, old), value_lines(path, new)
        removed, added = before - after, after - before
        if not removed and not added:
            continue
        print(f"{path} -> {destination}")
        for value in sorted(removed.elements()):
            print(f"  - {value!r}")
        for value in sorted(added.elements()):
            print(f"  + {value!r}")
    return 0


def main() -> int:
    """Rename, check, or list the changed text constants."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true", help="only check")
    parser.add_argument("--strings", metavar="BASE", help="list changed texts")
    arguments = parser.parse_args()
    table = Table.load(TABLE_PATH)
    try:
        table.check_outputs()
        if arguments.strings:
            return report_strings(table, arguments.strings)
        if not arguments.check:
            changed = rename(table)
            print(f"renamed or changed {len(changed)} files")
        return check(table)
    except RenameError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
