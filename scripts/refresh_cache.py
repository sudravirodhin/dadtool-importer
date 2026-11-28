#!/usr/bin/env python3
"""Regenerate .cache/codebase_index.md from dadtool/*.py, scripts/*.py, and diagnose.py."""

from __future__ import annotations

import argparse
import ast
import collections
import datetime
import fnmatch
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = REPO_ROOT / ".cache" / "codebase_index.md"

SHARED_HELPER_FILES = (
    "dadtool/paths.py",
    "dadtool/meta.py",
    "dadtool/gamestate.py",
    "dadtool/backup.py",
    "dadtool/cache.py",
    "dadtool/overrides.py",
    "dadtool/sources.py",
    "dadtool/snapshot.py",
    "dadtool/lrc_common.py",
)

TRIVIAL_SYMBOLS = {
    "main", "log", "init", "setup", "run", "get", "set", "parse", "write", "save",
}

SUBPROCESS_CALLS = {"subprocess.run", "subprocess.Popen"}
NETWORK_EXACT = {"acoustid.match", "syncedlyrics.search"}
NETWORK_TERMINAL = {"urlopen"}
WRITE_EXACT = {"shutil.rmtree", "shutil.copytree", "os.replace"}
WRITE_TERMINAL = {"write_meta", "backup_saved", "_write_no_bom", "write_bytes"}
GUARD_TERMINAL = {"is_game_running", "refuse_if_running", "preflight"}


def load_ignore_globs(root: Path) -> list[str]:
    ignore_file = root / ".ignore"
    if not ignore_file.is_file():
        return []
    globs: list[str] = []
    for raw in ignore_file.read_text(encoding="utf-8", errors="replace").splitlines():
        s = raw.strip().rstrip("/")
        if s and not s.startswith("#"):
            globs.append(s)
    return globs


def is_excluded(rel: str, globs: list[str]) -> bool:
    name = Path(rel).name
    for g in globs:
        if fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(name, g) or rel.startswith(g + "/"):
            return True
    return False


def collect_target_files(root: Path, ignores: list[str]) -> list[Path]:
    candidates: list[Path] = []
    dadtool_dir = root / "dadtool"
    if dadtool_dir.is_dir():
        candidates.extend(sorted(dadtool_dir.glob("*.py")))
    scripts_dir = root / "scripts"
    if scripts_dir.is_dir():
        for p in sorted(scripts_dir.glob("*.py")):
            if p.name != "refresh_cache.py":
                candidates.append(p)
    diag = root / "diagnose.py"
    if diag.is_file():
        candidates.append(diag)

    out: list[Path] = []
    for p in candidates:
        if "__pycache__" in p.parts:
            continue
        rel = p.relative_to(root).as_posix()
        if not is_excluded(rel, ignores):
            out.append(p)
    return sorted(out, key=lambda p: p.relative_to(root).as_posix())


def _dotted_name(node: ast.AST) -> str | None:
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return None


def _compress_lines(lines: list[int]) -> str:
    if not lines:
        return ""
    s = sorted(set(lines))
    out: list[str] = []
    start = prev = s[0]
    for n in s[1:]:
        if n == prev + 1:
            prev = n
        else:
            out.append(f"{start}-{prev}" if start != prev else str(start))
            start = prev = n
    out.append(f"{start}-{prev}" if start != prev else str(start))
    return ",".join(out)


def _group_calls(items: list[tuple[str, int, str]]) -> str:
    by_file: dict[str, dict[str, list[int]]] = collections.defaultdict(
        lambda: collections.defaultdict(list)
    )
    for base, lineno, tag in items:
        by_file[base][tag].append(lineno)
    parts: list[str] = []
    for base, tags in by_file.items():
        tag_str = ", ".join(f"{tag}:{_compress_lines(ls)}" for tag, ls in tags.items())
        parts.append(f"`{base}`[{tag_str}]")
    return "; ".join(parts)


def scan_python_file(path: Path, root: Path) -> dict:
    rel = path.relative_to(root).as_posix()
    base = path.name
    text = path.read_text(encoding="utf-8", errors="replace")
    loc = len(text.splitlines())
    size_bytes = path.stat().st_size
    tree = ast.parse(text, filename=str(path))

    deps: list[str] = []

    def add_dep(mod: str) -> None:
        clean = mod.strip(".")
        if clean and clean != "dadtool" and clean not in deps:
            deps.append(clean)

    public_exports: list[tuple[str, int]] = []
    dup_symbols: list[tuple[str, int]] = []
    cli_cmds: list[tuple[str, int]] = []

    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "dadtool":
                    continue
                if alias.name.startswith("dadtool."):
                    add_dep(alias.name.split(".", 1)[1].split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level > 0:
                if mod:
                    add_dep(mod.split(".", 1)[0])
                else:
                    for alias in node.names:
                        if alias.name != "*":
                            add_dep(alias.name)
            elif mod == "dadtool":
                for alias in node.names:
                    if alias.name != "*":
                        add_dep(alias.name)
            elif mod.startswith("dadtool."):
                add_dep(mod.split(".", 1)[1].split(".", 1)[0])
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = node.name
            ln = node.lineno
            if not name.startswith("_"):
                public_exports.append((name, ln))
            if not (name.startswith("__") and name.endswith("__")):
                dup_symbols.append((name, ln))
            if rel == "dadtool/cli.py" and name.startswith("cmd_"):
                cli_cmds.append((name, ln))

    subprocess_hits: list[tuple[str, int, str]] = []
    network_hits: list[tuple[str, int, str]] = []
    write_hits: list[tuple[str, int, str]] = []
    guard_hits: list[tuple[str, int, str]] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        dotted = _dotted_name(node.func)
        if not dotted:
            if isinstance(node.func, ast.Attribute):
                term = node.func.attr
                if term in WRITE_TERMINAL:
                    write_hits.append((base, node.lineno, term))
            continue
        term = dotted.rsplit(".", 1)[-1]
        if dotted in SUBPROCESS_CALLS:
            subprocess_hits.append((base, node.lineno, dotted))
        elif dotted in NETWORK_EXACT or term in NETWORK_TERMINAL:
            tag = dotted if dotted in NETWORK_EXACT else term
            network_hits.append((base, node.lineno, tag))
        elif dotted in WRITE_EXACT or term in WRITE_TERMINAL:
            tag = dotted if dotted in WRITE_EXACT else term
            write_hits.append((base, node.lineno, tag))
        elif term in GUARD_TERMINAL:
            guard_hits.append((base, node.lineno, term))

    return {
        "rel": rel,
        "loc": loc,
        "bytes": size_bytes,
        "deps": deps,
        "exports": public_exports,
        "dup_symbols": dup_symbols,
        "cli_cmds": cli_cmds,
        "subprocess": subprocess_hits,
        "network": network_hits,
        "writes": write_hits,
        "guards": guard_hits,
    }


def _fmt_exports(exports: list[tuple[str, int]], limit: int) -> str:
    if not exports:
        return "-"
    shown = [f"`{name}:{ln}`" for name, ln in exports[:limit]]
    s = ", ".join(shown)
    if len(exports) > limit:
        s += f" *(+{len(exports) - limit})*"
    return s


def render_markdown(records: list[dict], max_syms: int, max_dups: int, include_cli: bool) -> str:
    total_loc = sum(r["loc"] for r in records)
    total_bytes = sum(r["bytes"] for r in records)
    now_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    by_rel = {r["rel"]: r for r in records}

    lines: list[str] = [
        "# dadtool Codebase Index (Auto-Generated)",
        "",
        (
            f"Updated: {now_utc} | {len(records)} `.py` files | "
            f"{total_loc:,}L / {total_bytes:,}B (~{total_bytes // 4:,} tok) | "
            "Refresh: `python scripts/refresh_cache.py`"
        ),
        "",
        "## 1. Shared Helpers & Canonical Utilities",
    ]

    for rel in SHARED_HELPER_FILES:
        rec = by_rel.get(rel)
        if not rec:
            continue
        lines.append(f"- `{rel}` ({rec['loc']}L): {_fmt_exports(rec['exports'], max_syms)}")

    dup_map: dict[str, list[tuple[str, int]]] = collections.defaultdict(list)
    for rec in records:
        for sym, ln in rec["dup_symbols"]:
            if len(sym) >= 4 and sym.lower() not in TRIVIAL_SYMBOLS:
                dup_map[sym].append((rec["rel"], ln))

    dups = [
        (len({r for r, _ in locs}), sym, locs)
        for sym, locs in dup_map.items()
        if len({r for r, _ in locs}) >= 2
    ]
    dups.sort(key=lambda x: (-x[0], x[1].lower()))

    lines.extend(["", "## 2. Duplicate Symbol Radar (Consolidation Candidates)"])
    if not dups:
        lines.append("- *(none)*")
    else:
        for cnt, sym, locs in dups[:max_dups]:
            loc_str = ", ".join(f"`{r}:{ln}`" for r, ln in locs[:4])
            if len(locs) > 4:
                loc_str += f" (+{len(locs) - 4})"
            lines.append(f"- `{sym}` ({cnt}x): {loc_str}")

    lines.extend([
        "",
        "## 3. Module Map",
        "",
        "| Module | L | Deps | Exports (`sym:Line`) |",
        "|---|---:|---|---|",
    ])
    for rec in records:
        deps = ",".join(rec["deps"]) or "-"
        exps = ",".join(f"{n}:{ln}" for n, ln in rec["exports"][:max_syms]) or "-"
        if len(rec["exports"]) > max_syms:
            exps += f" (+{len(rec['exports']) - max_syms})"
        lines.append(f"|`{rec['rel']}`|{rec['loc']}|{deps}|{exps}|")

    cli_rec = by_rel.get("dadtool/cli.py")
    sub_hits = [x for r in records for x in r["subprocess"]]
    net_hits = [x for r in records for x in r["network"]]
    wrt_hits = [x for r in records for x in r["writes"]]
    grd_hits = [x for r in records for x in r["guards"]]

    lines.extend(["", "## 4. CLI Commands & Runtime Boundaries"])
    if include_cli and cli_rec and cli_rec["cli_cmds"]:
        cmd_str = ", ".join(f"`{n}:{ln}`" for n, ln in cli_rec["cli_cmds"])
        lines.append(f"- **CLI (`dadtool/cli.py`)**: {cmd_str}")
    lines.append("- **Subprocess**: " + (_group_calls(sub_hits) or "none"))
    lines.append("- **Network**: " + (_group_calls(net_hits) or "none"))
    lines.append("- **Writes/Deletes**: " + (_group_calls(wrt_hits) or "none"))
    lines.append("- **Game Guards**: " + (_group_calls(grd_hits) or "none"))

    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="Regenerate .cache/codebase_index.md.")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="Output markdown path")
    ap.add_argument("--max-bytes", type=int, default=8000, help="Target byte cap")
    args = ap.parse_args()

    out_path = Path(args.out).resolve()
    ignores = load_ignore_globs(REPO_ROOT)
    files = collect_target_files(REPO_ROOT, ignores)
    records = [scan_python_file(p, REPO_ROOT) for p in files]

    md = ""
    attempts = (
        (16, 15, True),
        (10, 12, True),
        (7, 10, True),
        (5, 8, True),
        (3, 6, True),
        (3, 6, False),
    )
    for cap_syms, cap_dups, inc_cli in attempts:
        md = render_markdown(records, cap_syms, cap_dups, inc_cli)
        if len(md.encode("utf-8")) <= args.max_bytes:
            break

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(md.encode("utf-8"))
    b = out_path.stat().st_size
    print(f"Wrote {out_path} ({b} B / ~{(b + 3) // 4} tok, {len(records)} modules)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
