"""Lightweight Obsidian Markdown wikilink/math linter and safe cross-note wikilink renamer."""

import os
import re
from pathlib import Path
from urllib.parse import unquote

PROTECTED_FILES = {"重要的账号密码.md"}
SCAN_DIRS = ("Notes", "Research/Papers", "Research/Cards", "Web")
FENCE_RE = re.compile(r"^```")
WIKILINK_RE = re.compile(r"(!?)\[\[([^\]\r\n]+)\]\]")


def _vault_root(k) -> Path:
    s = k.sources.get("main")
    if s and s.get("path"):
        return Path(s["path"]).resolve()
    return (k.home / "../..").resolve()


def _iter_markdown_files(vroot: Path, target_path: str | None = None) -> list[Path]:
    if target_path:
        p = Path(target_path)
        if not p.is_absolute():
            p = (vroot / p).resolve()
        if p.is_file():
            return [p]
        if p.is_dir():
            return sorted(f for f in p.rglob("*.md") if f.name not in PROTECTED_FILES)
        raise FileNotFoundError(f"未找到目标路径: {target_path}")
    files: list[Path] = []
    for rel in SCAN_DIRS:
        d = vroot / rel
        if d.is_dir():
            for f in sorted(d.rglob("*.md")):
                if f.name not in PROTECTED_FILES:
                    files.append(f)
    return files


def _build_vault_index(vroot: Path) -> tuple[set[str], set[str], set[str]]:
    """Index existing note stems, relative note paths (without .md), and attachment names/paths."""
    note_stems: set[str] = set()
    note_rels: set[str] = set()
    att_names: set[str] = set()

    skip_dirs = {".git", ".obsidian", ".agents", "Skills", ".xig", "node_modules", "__pycache__"}
    for dirpath, dirnames, filenames in os.walk(vroot):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        dp = Path(dirpath)
        for fn in filenames:
            p = dp / fn
            rel = p.relative_to(vroot).as_posix()
            if p.suffix.lower() == ".md":
                note_stems.add(p.stem.lower())
                note_rels.add(rel[:-3].lower())
                note_rels.add(rel.lower())
            else:
                att_names.add(p.name.lower())
                att_names.add(rel.lower())
    return note_stems, note_rels, att_names


def _strip_inline_code(line: str) -> str:
    return re.sub(r"`[^`]*`", "", line)


def lint_notes(k, target_path: str | None = None, limit: int = 100) -> dict:
    """Check wikilinks/attachments for broken targets and scan LaTeX math delimiters."""
    vroot = _vault_root(k)
    files = _iter_markdown_files(vroot, target_path)
    note_stems, note_rels, att_names = _build_vault_index(vroot)

    broken_links: list[dict] = []
    math_issues: list[dict] = []

    for f in files:
        rel = f.relative_to(vroot).as_posix() if f.is_relative_to(vroot) else str(f)
        lines = f.read_text(encoding="utf-8", errors="ignore").splitlines()
        in_fence = False
        in_block_math = False
        block_math_start = 0

        for idx, raw_line in enumerate(lines, 1):
            stripped = raw_line.strip()
            if FENCE_RE.match(stripped):
                in_fence = not in_fence
                continue
            if in_fence:
                continue

            clean = _strip_inline_code(raw_line)

            # 1. Wikilink & embed check
            for m in WIKILINK_RE.finditer(clean):
                is_embed = bool(m.group(1))
                inner = m.group(2).strip()
                target = inner.split("|", 1)[0].split("#", 1)[0].strip()
                if not target:
                    continue
                t_norm = unquote(target).replace("\\", "/").lower()
                t_name = Path(t_norm).name
                t_no_md = t_norm[:-3] if t_norm.endswith(".md") else t_norm
                found = (
                    t_no_md in note_stems
                    or t_no_md in note_rels
                    or t_norm in att_names
                    or t_name in att_names
                )
                if not found:
                    broken_links.append(
                        {
                            "file": rel,
                            "line": idx,
                            "embed": is_embed,
                            "target": target,
                        }
                    )

            # 2. LaTeX delimiter check ($$ block balance & inline $ parity)
            no_escaped = clean.replace(r"\$", "")
            dd_count = no_escaped.count("$$")
            if dd_count % 2 == 1:
                if not in_block_math:
                    in_block_math = True
                    block_math_start = idx
                else:
                    in_block_math = False
            elif not in_block_math:
                single_only = no_escaped.replace("$$", "")
                if single_only.count("$") % 2 == 1:
                    math_issues.append(
                        {
                            "file": rel,
                            "line": idx,
                            "kind": "unbalanced_inline_dollar",
                            "snippet": stripped[:100],
                        }
                    )

        if in_block_math:
            math_issues.append(
                {
                    "file": rel,
                    "line": block_math_start,
                    "kind": "unclosed_block_math",
                    "snippet": lines[block_math_start - 1].strip()[:100],
                }
            )

    return {
        "files_checked": len(files),
        "broken_links_total": len(broken_links),
        "math_issues_total": len(math_issues),
        "broken_links": broken_links[:limit],
        "math_issues": math_issues[:limit],
    }


def rename_wikilink(k, old_target: str, new_target: str, apply: bool = False) -> dict:
    """Safely preview or apply cross-note Obsidian wikilink target rename (preserves #anchor and |alias)."""
    old_clean = old_target.strip().replace("\\", "/")
    new_clean = new_target.strip().replace("\\", "/")
    if not old_clean or not new_clean or old_clean == new_clean:
        raise ValueError("旧目标与新目标必须非空且不同")

    vroot = _vault_root(k)
    files = _iter_markdown_files(vroot, None)
    # Also scan Reflections/ if present so reflection backlinks never break
    refl_dir = vroot / "Reflections"
    if refl_dir.is_dir():
        files.extend(sorted(f for f in refl_dir.rglob("*.md") if f.name not in PROTECTED_FILES))

    old_low = old_clean.lower()
    old_no_md = old_low[:-3] if old_low.endswith(".md") else old_low

    matches: list[dict] = []
    modified_files: list[str] = []

    for f in files:
        if f.name in PROTECTED_FILES:
            continue
        rel = f.relative_to(vroot).as_posix()
        orig_text = f.read_text(encoding="utf-8", errors="ignore")
        lines = orig_text.splitlines(keepends=True)
        in_fence = False
        file_changed = False
        new_lines: list[str] = []

        for idx, raw_line in enumerate(lines, 1):
            if FENCE_RE.match(raw_line.strip()):
                in_fence = not in_fence
                new_lines.append(raw_line)
                continue
            if in_fence:
                new_lines.append(raw_line)
                continue

            def _sub(m: re.Match) -> str:
                nonlocal file_changed
                bang = m.group(1)
                inner = m.group(2)
                # Split alias
                if "|" in inner:
                    head, alias = inner.split("|", 1)
                    alias_part = "|" + alias
                else:
                    head, alias_part = inner, ""
                # Split anchor
                if "#" in head:
                    target_part, anchor = head.split("#", 1)
                    anchor_part = "#" + anchor
                else:
                    target_part, anchor_part = head, ""
                t_norm = target_part.strip().replace("\\", "/").lower()
                t_no_md = t_norm[:-3] if t_norm.endswith(".md") else t_norm
                if t_no_md == old_no_md:
                    replacement = f"{bang}[[{new_clean}{anchor_part}{alias_part}]]"
                    matches.append(
                        {
                            "file": rel,
                            "line": idx,
                            "before": m.group(0),
                            "after": replacement,
                        }
                    )
                    file_changed = True
                    return replacement
                return m.group(0)

            updated_line = WIKILINK_RE.sub(_sub, raw_line)
            new_lines.append(updated_line)

        if file_changed:
            modified_files.append(rel)
            if apply:
                f.write_text("".join(new_lines), encoding="utf-8")

    return {
        "mode": "apply" if apply else "dry_run",
        "old_target": old_clean,
        "new_target": new_clean,
        "files_scanned": len(files),
        "affected_files": len(modified_files),
        "replacements": len(matches),
        "files": modified_files,
        "preview": matches[:40],
    }
