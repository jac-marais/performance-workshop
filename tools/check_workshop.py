#!/usr/bin/env python3
"""Run portable integrity and privacy checks for the performance workshop."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote


ROOT = Path(__file__).resolve().parents[1]
WORKING_DIRS = {
    ".git",
    "local",
    "runs",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".cache",
    "cache",
}
REFERENCE_DEFINITION = re.compile(
    r"(?m)^[ \t]{0,3}\[([^\]]+)\]:[ \t]*(<[^>]+>|\S+)"
)
HTML_TARGET = re.compile(r"(?i)\b(?:href|src)[ \t]*=[ \t]*(['\"])(.*?)\1")
LOCAL_MACHINE_PATH = re.compile(
    r"(?:/" r"Users/|/" r"home/|/private/" r"var/|/var/" r"folders/|~" r"/|"
    r"\b[A-Za-z]:[\\/](?:Users|Documents|Desktop|Temp)[\\/])"
)
PLACEHOLDER = re.compile(r"(?:PROJECT" r"_NAME|REPLACE" r"_WITH_|\bTBD" r"_PLACEHOLDER\b)")
SECRET_OR_CLOUD_ID = re.compile(
    r"(?:"
    r"\b(?:AK" r"IA|AS" r"IA)[0-9A-Z]{16}\b|"
    r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?" r"PRIVATE KEY-----|"
    r"\b(?:gh" r"p_|gh" r"o_|github_" r"pat_|xox" r"[baprs]-)[A-Za-z0-9_-]{16,}\b|"
    r"\barn:aws:[a-z0-9-]+:[a-z0-9-]*:\d{12}:[^\s'\"`]+|"
    r"\b(?:i|vpc|subnet|sg|ami)-[0-9a-f]{8,17}\b"
    r")"
)


def is_working_output(path: Path, root: Path | None = None) -> bool:
    check_path = path
    if root is not None:
        try:
            check_path = path.relative_to(root)
        except ValueError:
            check_path = path
    return any(part in WORKING_DIRS for part in check_path.parts)


def is_within_root(path: Path, root: Path | None = None) -> bool:
    base = (root or ROOT).resolve()
    try:
        path.resolve().relative_to(base)
    except ValueError:
        return False
    return True


def git_committable_paths(root: Path) -> list[Path] | None:
    """Return tracked and untracked-not-ignored paths when root is a Git repo.

    Tracked paths are never filtered by WORKING_DIRS so an accidental
    `git add -f local/...` is still caught.
    """
    if not (root / ".git").exists():
        return None
    tracked_res = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-c", "-z"],
        check=False,
        capture_output=True,
    )
    others_res = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-o", "--exclude-standard", "-z"],
        check=False,
        capture_output=True,
    )
    if tracked_res.returncode != 0 or others_res.returncode != 0:
        return None
    paths: list[Path] = []
    for raw_name in tracked_res.stdout.decode("utf-8", errors="surrogateescape").split("\0"):
        if not raw_name:
            continue
        candidate = root / raw_name
        if candidate.is_symlink() or candidate.exists():
            paths.append(candidate)
    for raw_name in others_res.stdout.decode("utf-8", errors="surrogateescape").split("\0"):
        if not raw_name:
            continue
        candidate = root / raw_name
        if is_working_output(candidate, root):
            continue
        if candidate.is_symlink() or candidate.exists():
            paths.append(candidate)
    return sorted(set(paths))


def iter_candidate_paths(root: Path) -> list[Path]:
    git_paths = git_committable_paths(root)
    if git_paths is not None:
        return git_paths

    paths: list[Path] = []
    for directory, directories, files in os.walk(root, followlinks=False):
        current = Path(directory)
        directories[:] = [
            name for name in directories if not is_working_output(current / name, root)
        ]
        for name in files:
            path = current / name
            if not is_working_output(path, root):
                paths.append(path)
        for name in directories:
            path = current / name
            if path.is_symlink():
                paths.append(path)
    return sorted(paths)


def read_portable_text(path: Path) -> str | None:
    if path.is_symlink() or not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def git_tracked_paths(root: Path) -> set[Path]:
    if not (root / ".git").exists():
        return set()
    result = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        check=False,
        capture_output=True,
    )
    if result.returncode:
        return set()
    paths = {Path(name) for name in result.stdout.decode("utf-8").split("\0") if name}
    return {path for path in paths if (root / path).exists() or (root / path).is_symlink()}


def load_privacy_terms(terms_path: Path) -> list[str]:
    terms: list[str] = []
    for raw_line in terms_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        terms.append(line)
    return terms


def compile_privacy_patterns(terms: list[str]) -> list[re.Pattern[str]]:
    patterns: list[re.Pattern[str]] = []
    for term in terms:
        # Match longer terms (>=6 chars) and explicit prefix/path/multi-word terms as substrings
        # to catch camelCase/concatenated leaks while avoiding short-acronym false positives.
        if len(term) >= 6 or term.endswith("-") or "/" in term or any(ch.isspace() for ch in term):
            patterns.append(re.compile(re.escape(term), re.IGNORECASE))
        else:
            patterns.append(
                re.compile(
                    rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])",
                    re.IGNORECASE,
                )
            )
    return patterns


def privacy_match_lines(text: str, patterns: list[re.Pattern[str]]) -> list[int]:
    if not patterns:
        return []
    matched_lines: list[int] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        if any(pattern.search(line) for pattern in patterns):
            matched_lines.append(line_no)
    return matched_lines


def check_privacy_terms(
    errors: list[str],
    root: Path | None = None,
    *,
    terms_path: Path | None = None,
    require_terms: bool = False,
    candidates: list[Path] | None = None,
    notices: list[str] | None = None,
) -> tuple[list[re.Pattern[str]] | None, dict[Path, str]]:
    candidate_root = root or ROOT
    resolved_terms = terms_path or (candidate_root / "local" / "privacy-terms.txt")
    redacted_labels: dict[Path, str] = {}
    if not resolved_terms.is_file():
        if require_terms:
            errors.append(f"missing privacy terms file: {resolved_terms}")
        elif notices is not None:
            notices.append(f"privacy-terms scan skipped: file not found ({resolved_terms})")
        return None, redacted_labels

    try:
        terms = load_privacy_terms(resolved_terms)
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"unreadable privacy terms file: {resolved_terms}: {exc}")
        return None, redacted_labels

    patterns = compile_privacy_patterns(terms)
    if not patterns:
        if require_terms:
            errors.append(f"privacy terms file contains zero active terms: {resolved_terms}")
        return patterns, redacted_labels

    scan_paths = candidates if candidates is not None else iter_candidate_paths(candidate_root)
    resolved_terms_abs = resolved_terms.resolve()
    for index, path in enumerate(scan_paths, start=1):
        relative = path.relative_to(candidate_root)
        if path.exists() and path.resolve() == resolved_terms_abs:
            continue
        label = relative.as_posix()
        if privacy_match_lines(label, patterns):
            label = f"candidate #{index}"
            redacted_labels[relative] = label
            errors.append(f"path-name privacy match: {label}")
        if path.is_symlink() or not path.is_file():
            continue
        text = read_portable_text(path)
        if text is None:
            continue
        for line_no in privacy_match_lines(text, patterns):
            errors.append(f"privacy term match: {label}:{line_no}")
    return patterns, redacted_labels


def redact_error_paths(errors: list[str], redacted_labels: dict[Path, str]) -> list[str]:
    if not redacted_labels:
        return errors
    ordered = sorted(
        ((rel.as_posix(), label) for rel, label in redacted_labels.items()),
        key=lambda item: len(item[0]),
        reverse=True,
    )
    return [
        _replace_many(err, ordered)
        for err in errors
    ]


def _replace_many(text: str, replacements: list[tuple[str, str]]) -> str:
    updated = text
    for raw_rel, label in replacements:
        if raw_rel in updated:
            updated = updated.replace(raw_rel, label)
    return updated


def redact_privacy_terms(
    errors: list[str], patterns: list[re.Pattern[str]] | None
) -> list[str]:
    if not patterns:
        return errors
    sanitized: list[str] = []
    for err in errors:
        updated = err
        for pattern in patterns:
            updated = pattern.sub("[redacted]", updated)
        sanitized.append(updated)
    return sanitized


def check_external_text(
    errors: list[str],
    text_path: Path,
    patterns: list[re.Pattern[str]] | None,
) -> None:
    if not text_path.is_file():
        errors.append(f"scan-text file not found: {text_path}")
        return
    try:
        text = text_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"unreadable scan-text file: {text_path}: {exc}")
        return

    for line_no, line in enumerate(text.splitlines(), start=1):
        if LOCAL_MACHINE_PATH.search(line):
            errors.append(f"machine-local path in text: {text_path}:{line_no}")
        if SECRET_OR_CLOUD_ID.search(line):
            errors.append(f"secret or cloud resource ID in text: {text_path}:{line_no}")
    if patterns:
        for line_no in privacy_match_lines(text, patterns):
            errors.append(f"privacy term match: {text_path}:{line_no}")


def check_git_commits(
    errors: list[str],
    root: Path,
    rev_range: str,
    patterns: list[re.Pattern[str]] | None,
) -> None:
    if not (root / ".git").exists():
        errors.append(f"cannot scan git commits: not a git repository ({root})")
        return
    res = subprocess.run(
        ["git", "-C", str(root), "log", rev_range, "--format=%H%x00%B%x1e"],
        check=False,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        errors.append(f"git log failed for range {rev_range!r}: {res.stderr.strip()}")
        return
    for record in res.stdout.split("\x1e"):
        record = record.strip()
        if not record or "\x00" not in record:
            continue
        sha, body = record.split("\x00", 1)
        short_sha = sha[:12]
        if LOCAL_MACHINE_PATH.search(body):
            errors.append(f"machine-local path in commit message: {short_sha}")
        if SECRET_OR_CLOUD_ID.search(body):
            errors.append(f"secret or cloud resource ID in commit message: {short_sha}")
        if patterns and privacy_match_lines(body, patterns):
            errors.append(f"privacy term match in commit message: {short_sha}")


def check_release_safeguards(
    errors: list[str],
    root: Path | None = None,
    tracked_paths: set[Path] | None = None,
    candidates: list[Path] | None = None,
    notices: list[str] | None = None,
) -> None:
    candidate_root = root or ROOT
    scan_paths = candidates if candidates is not None else iter_candidate_paths(candidate_root)
    tracked = tracked_paths if tracked_paths is not None else git_tracked_paths(candidate_root)

    for path in scan_paths:
        relative = path.relative_to(candidate_root)
        if path.is_symlink():
            target = os.readlink(path)
            if os.path.isabs(target):
                errors.append(f"absolute symlink in candidate tree: {relative}")
            elif not is_within_root(path, candidate_root):
                errors.append(f"symlink outside candidate tree: {relative}")
            continue

        text = read_portable_text(path)
        if text is None:
            if path.is_file() and notices is not None:
                notices.append(f"non-UTF-8 file skipped by text scanner: {relative}")
            continue
        if LOCAL_MACHINE_PATH.search(text):
            errors.append(f"machine-local path in portable text: {relative}")
        if PLACEHOLDER.search(text):
            errors.append(f"unresolved template placeholder: {relative}")
        if SECRET_OR_CLOUD_ID.search(text):
            errors.append(f"secret or cloud resource ID in portable text: {relative}")

    for relative in sorted(tracked):
        if relative.parts[:1] in {("local",), ("runs",)}:
            errors.append(f"tracked private working directory file: {relative}")


def destination(value: str) -> str:
    value = value.strip()
    if value.startswith("<") and ">" in value:
        return value[1 : value.index(">")]
    escaped = False
    for index, character in enumerate(value):
        if escaped:
            escaped = False
            continue
        if character == "\\":
            escaped = True
            continue
        if character.isspace():
            return value[:index]
    return value


def markdown_targets(text: str) -> list[str]:
    targets: list[str] = []
    cursor = 0
    while True:
        start = text.find("](", cursor)
        if start < 0:
            break
        index = start + 2
        content_start = index
        depth = 1
        escaped = False
        while index < len(text):
            character = text[index]
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == "(":
                depth += 1
            elif character == ")":
                depth -= 1
                if depth == 0:
                    targets.append(destination(text[content_start:index]))
                    index += 1
                    break
            index += 1
        cursor = max(index, start + 2)

    targets.extend(destination(match.group(2)) for match in REFERENCE_DEFINITION.finditer(text))
    targets.extend(match.group(2).strip() for match in HTML_TARGET.finditer(text))
    return targets


def check_json(
    errors: list[str], root: Path | None = None, candidates: list[Path] | None = None
) -> None:
    candidate_root = root or ROOT
    scan_paths = candidates if candidates is not None else iter_candidate_paths(candidate_root)
    for path in scan_paths:
        if path.suffix != ".json" or path.is_symlink() or not path.is_file():
            continue
        if not is_within_root(path, candidate_root):
            errors.append(f"out-of-workshop JSON file: {path.relative_to(candidate_root)}")
            continue
        try:
            json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            errors.append(f"invalid JSON: {path.relative_to(candidate_root)}: {exc}")


def check_markdown(
    errors: list[str], root: Path | None = None, candidates: list[Path] | None = None
) -> None:
    candidate_root = root or ROOT
    scan_paths = candidates if candidates is not None else iter_candidate_paths(candidate_root)
    for path in scan_paths:
        if path.suffix != ".md" or path.is_symlink() or not path.is_file():
            continue
        if not is_within_root(path, candidate_root):
            errors.append(f"out-of-workshop Markdown file: {path.relative_to(candidate_root)}")
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"unreadable Markdown: {path.relative_to(candidate_root)}: {exc}")
            continue

        for target in markdown_targets(text):
            target = target.strip()
            if not target or target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            target = target.split("#", 1)[0].strip("<>")
            if not target:
                continue
            linked = (path.parent / unquote(target)).resolve()
            if not is_within_root(linked, candidate_root):
                errors.append(
                    f"out-of-workshop local link: {path.relative_to(candidate_root)} -> {target}"
                )
                continue
            if not linked.exists():
                errors.append(
                    f"broken local link: {path.relative_to(candidate_root)} -> {target}"
                )


def check_harness_discoverability(errors: list[str], root: Path | None = None) -> None:
    candidate_root = root or ROOT
    skills = candidate_root / ".agents" / "skills"
    if not skills.is_dir():
        errors.append("no .agents/skills directory: nothing is mounted")
        return

    mounted = sorted(p.name for p in skills.iterdir() if (p / "SKILL.md").is_file())
    if not mounted:
        errors.append("no skill under .agents/skills has a SKILL.md")

    claude_skills = candidate_root / ".claude" / "skills"
    if not claude_skills.exists():
        errors.append(
            "missing .claude/skills symlink: link with `ln -s ../.agents/skills .claude/skills`"
        )
    elif claude_skills.resolve() != skills.resolve():
        errors.append(".claude/skills does not resolve to .agents/skills")

    agents_md = candidate_root / "AGENTS.md"
    claude_md = candidate_root / "CLAUDE.md"
    if not agents_md.is_file():
        errors.append("missing AGENTS.md")
    elif not claude_md.exists():
        errors.append("missing CLAUDE.md symlink: link with `ln -s AGENTS.md CLAUDE.md`")
    elif claude_md.resolve() != agents_md.resolve():
        errors.append("CLAUDE.md does not resolve to AGENTS.md")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=ROOT,
        help="Workshop root directory (defaults to repo root).",
    )
    parser.add_argument(
        "--privacy-terms",
        type=Path,
        default=None,
        help="Path to local privacy-terms.txt (defaults to <root>/local/privacy-terms.txt).",
    )
    parser.add_argument(
        "--require-privacy-terms",
        action="store_true",
        help="Fail if the privacy terms file does not exist.",
    )
    parser.add_argument(
        "--scan-text",
        type=Path,
        action="append",
        default=[],
        help="Additional text file (commit msg or PR body) to scan for privacy terms and local paths.",
    )
    parser.add_argument(
        "--scan-git-commits",
        nargs="?",
        const="HEAD",
        default=None,
        metavar="RANGE",
        help="Scan git commit messages in RANGE (defaults to HEAD when flag is given without a range).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    target_root = args.root.resolve()
    errors: list[str] = []
    notices: list[str] = []
    candidates = iter_candidate_paths(target_root)
    check_harness_discoverability(errors, root=target_root)
    patterns, redacted_labels = check_privacy_terms(
        errors,
        root=target_root,
        terms_path=args.privacy_terms,
        require_terms=args.require_privacy_terms,
        candidates=candidates,
        notices=notices,
    )
    check_release_safeguards(errors, root=target_root, candidates=candidates, notices=notices)
    for text_path in args.scan_text:
        check_external_text(errors, text_path, patterns)
    if args.scan_git_commits is not None:
        check_git_commits(errors, target_root, args.scan_git_commits, patterns)
    check_json(errors, root=target_root, candidates=candidates)
    check_markdown(errors, root=target_root, candidates=candidates)
    errors = redact_privacy_terms(redact_error_paths(errors, redacted_labels), patterns)

    for notice in notices:
        print(notice, file=sys.stderr)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    print("workshop integrity checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
