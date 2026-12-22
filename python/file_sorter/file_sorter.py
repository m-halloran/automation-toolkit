"""Rename and sort files into subfolders by rules read from a config file.

Every pattern, prefix, suffix, clean-up term and folder layout lives in the
config, not in this script, so one engine serves any folder.

A config is TOML. It can be a plain .toml file, or it can sit at the bottom of a
.bat launcher so the whole thing is one double-clickable file:

    @echo off
    python "D:\\code\\python\\file_sorter\\file_sorter.py" "%~f0" %*
    pause
    exit /b

    folder = '.'
    [[rename]]
    add_prefix = 'Scan - '

cmd stops at `exit /b` and never sees the TOML; this script reads only what comes
after that line. template.bat next to this script documents every key.

Each file goes through the rename steps in order, then the sort rule picks its
destination folder, and the file is moved once from where it is to where it ends
up. Nothing is changed until the whole plan has been built and checked for
collisions, and by default the plan is shown and a y/n answer is needed first (Enter means no).

Every run that changes anything writes a journal to D:/code/var/stash/file-sorter/,
so --undo can put every file back and remove the folders the run created.

Usage:
    python file_sorter.py "D:/Scans/sort.bat"              # run a config
    python file_sorter.py "D:/Scans/sort.bat" -n           # preview only
    python file_sorter.py "D:/Scans/sort.bat" "E:/Scans"   # same rules, other folder
    python file_sorter.py "D:/Scans/sort.bat" -y           # no y/N question
    python file_sorter.py --undo                           # revert the last run
    python file_sorter.py --list-undo                      # show journals
"""

import argparse
import fnmatch
import json
import os
import re
import sys
import tomllib
from datetime import datetime
from pathlib import Path

JOURNAL_DIR = Path("D:/code/var/stash/file-sorter")

# OS/shell metadata files that must keep their exact name to keep working.
EXCLUDED_NAMES = {"desktop.ini", "thumbs.db", "ehthumbs.db", ".ds_store"}

# Characters Windows refuses in a file or folder name.
INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_NAMES = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
                  *(f"lpt{i}" for i in range(1, 10))}

TOP_KEYS = {"folder", "recursive", "extensions", "exclude", "confirm", "on_conflict",
            "rename", "sort"}
RENAME_KINDS = {"clock", "find", "add_prefix", "strip_prefix", "add_suffix", "strip_suffix"}
RENAME_KEYS = RENAME_KINDS | {"replace", "ignore_case", "extensions"}
SORT_KEYS = {"match", "into", "unmatched", "ignore_case", "extensions", "clean"}
CLEAN_KEYS = {"remove", "replace", "title_case", "keep_upper"}

# <YYYY-MM-DD> [tokens ]<h>-<mm>-<ss> <AM|PM>. The date anchor stops it firing on an unrelated "1-2-3 AM" in a name.
CLOCK_RE = re.compile(
    r"(?P<date>\d{4}-\d{2}-\d{2}) "
    r"(?P<mid>(?:\S+ )*?)"
    r"(?P<hour>\d{1,2})-(?P<minute>[0-5]\d)-(?P<second>[0-5]\d)"
    r" (?P<meridiem>AM|PM)(?![A-Za-z0-9])"
)

QUIET = False


def say(*args, **kwargs):
    if not QUIET:
        print(*args, **kwargs)


def warn(*args, **kwargs):
    print(*args, file=sys.stderr, **kwargs)


class ConfigError(Exception):
    pass


# ------------------------------------------------------------------- config

def read_config(path: Path):
    """Return the parsed TOML from a .toml file or from below `exit /b` in a .bat."""
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() in (".bat", ".cmd"):
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if line.strip().lower() == "exit /b":
                # Blank lines in place of the launcher keep TOML error line
                # numbers matching what the editor shows.
                text = "\n" * (i + 1) + "\n".join(lines[i + 1:])
                break
        else:
            raise ConfigError(f"{path.name} has no 'exit /b' line; the config goes below it.")
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path.name}: {e}") from None


def check_keys(table, allowed, where):
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise ConfigError(f"unknown key(s) in {where}: {', '.join(unknown)} "
                          f"(allowed: {', '.join(sorted(allowed))})")


def compile_re(pattern, ignore_case, where):
    try:
        return re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    except re.error as e:
        raise ConfigError(f"bad regex in {where}: {pattern!r} ({e})") from None


def ext_set(value, where):
    if value is None:
        return None
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{where} must be a list of extensions like ['.mp4', '.mkv']")
    return {("." + v.lstrip(".")).lower() for v in value} or None


def build_rules(cfg, config_path: Path):
    """Validate the raw TOML and turn it into ready-to-use rules."""
    check_keys(cfg, TOP_KEYS, "the top level")

    folders = cfg.get("folder", ".")
    if isinstance(folders, str):
        folders = [folders]
    base = config_path.parent
    roots = [(base / f).resolve() if not Path(f).is_absolute() else Path(f).resolve()
             for f in folders]

    on_conflict = cfg.get("on_conflict", "skip")
    if on_conflict not in ("skip", "number"):
        raise ConfigError("on_conflict must be 'skip' or 'number'")

    rules = {
        "roots": roots,
        "recursive": bool(cfg.get("recursive", False)),
        "extensions": ext_set(cfg.get("extensions"), "extensions"),
        "exclude": [p.lower() for p in cfg.get("exclude", [])],
        "confirm": bool(cfg.get("confirm", True)),
        "on_conflict": on_conflict,
        "rename": [],
        "sort": None,
    }

    steps = cfg.get("rename", [])
    if isinstance(steps, dict):
        steps = [steps]
    for n, step in enumerate(steps, 1):
        where = f"rename step {n}"
        check_keys(step, RENAME_KEYS, where)
        kinds = RENAME_KINDS & set(step)
        if len(kinds) != 1:
            raise ConfigError(f"{where} needs exactly one of: {', '.join(sorted(RENAME_KINDS))}")
        kind = kinds.pop()
        rule = {"kind": kind, "extensions": ext_set(step.get("extensions"), f"{where} extensions")}
        if kind == "clock":
            if step["clock"] != "12h-to-24h":
                raise ConfigError(f"{where}: the only clock conversion is '12h-to-24h'")
        elif kind == "find":
            if "replace" not in step:
                raise ConfigError(f"{where}: 'find' needs a 'replace' (use '' to delete the match)")
            rule["re"] = compile_re(step["find"], step.get("ignore_case", False), where)
            rule["replace"] = step["replace"]
        else:
            rule["text"] = step[kind]
        rules["rename"].append(rule)

    sort = cfg.get("sort")
    if sort is not None:
        check_keys(sort, SORT_KEYS, "[sort]")
        if "match" not in sort or "into" not in sort:
            raise ConfigError("[sort] needs both 'match' and 'into'")
        clean = sort.get("clean", {})
        check_keys(clean, CLEAN_KEYS, "[sort.clean]")
        pairs = []
        for pair in clean.get("replace", []):
            if not (isinstance(pair, list) and len(pair) == 2):
                raise ConfigError("[sort.clean] replace entries are ['pattern', 'with'] pairs")
            pairs.append((compile_re(pair[0], False, "[sort.clean] replace"), pair[1]))
        rules["sort"] = {
            "re": compile_re(sort["match"], sort.get("ignore_case", False), "[sort] match"),
            "into": sort["into"],
            "unmatched": sort.get("unmatched", ""),
            "extensions": ext_set(sort.get("extensions"), "[sort] extensions"),
            "remove": clean.get("remove", []),
            "replace": pairs,
            "title_case": bool(clean.get("title_case", False)),
            "keep_upper": {w.upper() for w in clean.get("keep_upper", [])},
        }
    return rules


# ------------------------------------------------------------------- naming

def to_24h(hour: int, meridiem: str):
    """Return the 24-hour hour, or None for a reading no clock produces."""
    if hour > 23 or hour == 0:
        return None
    if hour > 12:
        return hour  # already 24-hour; the marker is stray
    if meridiem == "AM":
        return 0 if hour == 12 else hour
    return 12 if hour == 12 else hour + 12


def clock_24h(stem: str):
    matches = list(CLOCK_RE.finditer(stem))
    if len(matches) != 1:
        return stem  # none, or ambiguous
    m = matches[0]
    hour = to_24h(int(m.group("hour")), m.group("meridiem"))
    if hour is None:
        return stem
    span = f"{m.group('date')} {m.group('mid')}{hour:02d}-{m.group('minute')}-{m.group('second')}"
    return stem[: m.start()] + span + stem[m.end():]


def applies(rule, ext):
    return rule["extensions"] is None or ext.lower() in rule["extensions"]


def apply_renames(stem: str, ext: str, steps):
    """Run each rename step on the stem. Prefix/suffix steps are idempotent, so
    re-running a config over files it already handled changes nothing."""
    for step in steps:
        if not applies(step, ext):
            continue
        kind = step["kind"]
        if kind == "clock":
            stem = clock_24h(stem)
        elif kind == "find":
            stem = step["re"].sub(step["replace"], stem)
        elif kind == "add_prefix" and not stem.startswith(step["text"]):
            stem = step["text"] + stem
        elif kind == "strip_prefix" and stem.startswith(step["text"]):
            stem = stem[len(step["text"]):]
        elif kind == "add_suffix" and not stem.endswith(step["text"]):
            stem = stem + step["text"]
        elif kind == "strip_suffix" and step["text"] and stem.endswith(step["text"]):
            stem = stem[: -len(step["text"])]
    return stem.strip()


def title_case(text: str, keep_upper):
    def word(w):
        if w.upper() in keep_upper:
            return w.upper()
        # Capitalise each run of letters, keeping apostrophes inside a word, so
        # "today's" -> "Today's" rather than str.title()'s "Today'S".
        return re.sub(r"[^\W\d_]+(?:'[^\W\d_]+)*", lambda m: m.group(0).capitalize(), w)
    return " ".join(word(w) for w in text.split(" "))


def clean_value(value: str, sort):
    for term in sort["remove"]:
        value = value.replace(term, "")
    for pattern, repl in sort["replace"]:
        value = pattern.sub(repl, value)
    if sort["title_case"]:
        value = title_case(value, sort["keep_upper"])
    return re.sub(r"\s+", " ", value).strip()


def safe_part(part: str):
    part = INVALID_CHARS.sub("_", part).strip().rstrip(".").strip()
    if part.lower() in RESERVED_NAMES:
        part += "_"
    return part


def sort_folder(src: Path, stem: str, ext: str, root: Path, sort):
    """Return the destination folder for a file, or None to leave it where it is."""
    if not applies(sort, ext):
        return None
    m = sort["re"].search(stem)
    if not m:
        if not sort["unmatched"]:
            return None
        return root.joinpath(*[safe_part(p) for p in sort["unmatched"].split("/") if p.strip()])

    named = {k: clean_value(v, sort) for k, v in m.groupdict().items() if v is not None}
    positional = [clean_value(v or "", sort) for v in m.groups()]
    named.setdefault("ext", ext.lstrip(".").lower())
    named.setdefault("modified", datetime.fromtimestamp(src.stat().st_mtime))
    try:
        rel = sort["into"].format(*positional, **named)
    except (KeyError, IndexError) as e:
        raise ConfigError(f"[sort] into uses {e}, which the match pattern does not capture. "
                          f"Available: {', '.join(sorted(named))}") from None
    parts = [safe_part(p) for p in rel.replace("\\", "/").split("/")]
    parts = [p for p in parts if p]
    return root.joinpath(*parts) if parts else None


# ------------------------------------------------------------------ planning

def collect_files(root: Path, rules, skip: set):
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if not (here / d).is_symlink())
        if not rules["recursive"]:
            dirnames[:] = []
        for name in sorted(filenames):
            path = here / name
            low = name.lower()
            if low in EXCLUDED_NAMES or str(path).casefold() in skip:
                continue
            if rules["extensions"] and os.path.splitext(low)[1] not in rules["extensions"]:
                continue
            if any(fnmatch.fnmatch(low, pat) for pat in rules["exclude"]):
                continue
            if path.is_symlink() or not path.is_file():
                continue
            files.append(path)
    return files


def numbered(dst: Path, taken: set):
    stem, ext = os.path.splitext(dst.name)
    n = 1
    while True:
        candidate = dst.with_name(f"{stem}_{n}{ext}")
        if not candidate.exists() and str(candidate).casefold() not in taken:
            return candidate
        n += 1


def order_moves(moves):
    """Run a move only once nothing still waiting occupies its destination, so
    A->B, B->C runs B->C first. A true cycle can't be ordered and is returned."""
    pending, ordered = list(moves), []
    while pending:
        occupied = {str(s).casefold() for s, _ in pending}
        ready = [mv for mv in pending if str(mv[1]).casefold() not in occupied
                 or str(mv[1]).casefold() == str(mv[0]).casefold()]
        if not ready:
            return ordered, pending
        ordered.extend(ready)
        pending = [mv for mv in pending if mv not in ready]
    return ordered, []


def build_plan(root: Path, rules, skip: set):
    """Return (moves, skipped): moves is an ordered list of (src, dst)."""
    candidates, skipped = [], []
    for src in collect_files(root, rules, skip):
        stem, ext = os.path.splitext(src.name)
        new_stem = apply_renames(stem, ext, rules["rename"])
        if not new_stem:
            skipped.append((src, "renaming would leave an empty name"))
            continue
        folder = src.parent
        if rules["sort"]:
            folder = sort_folder(src, new_stem, ext, root, rules["sort"]) or src.parent
        dst = folder / (new_stem + ext)
        if str(dst) != str(src):
            candidates.append((src, dst))

    movers = {str(s).casefold() for s, _ in candidates}
    by_dst = {}
    for src, dst in candidates:
        by_dst.setdefault(str(dst).casefold(), []).append(src)

    taken, moves = set(), []
    for src, dst in candidates:
        key = str(dst).casefold()
        self_case_change = key == str(src).casefold()
        clash = key in taken or (dst.exists() and key not in movers and not self_case_change)
        if rules["on_conflict"] == "skip" and len(by_dst[key]) > 1:
            # Picking which of two files keeps the name would be a guess.
            clash = True
        if clash:
            if rules["on_conflict"] == "skip":
                skipped.append((src, f"'{dst.name}' is already taken there"))
                continue
            dst = numbered(dst, taken | movers)
            key = str(dst).casefold()
        taken.add(key)
        moves.append((src, dst))

    ordered, cycle = order_moves(moves)
    skipped += [(s, "rename cycle; cannot be ordered safely") for s, _ in cycle]
    return ordered, skipped


def show(path: Path, root: Path):
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


# ------------------------------------------------------------------- journal

def write_journal(config_path, moves, created):
    JOURNAL_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    path = JOURNAL_DIR / f"sort_{stamp}.json"
    path.write_text(json.dumps({
        "timestamp": stamp,
        "config": str(config_path),
        "moves": [{"from": str(s), "to": str(d)} for s, d in moves],
        "created_dirs": [str(d) for d in created],
    }, indent=2), encoding="utf-8")
    return path


def journals():
    return sorted(JOURNAL_DIR.glob("sort_*.json"), reverse=True) if JOURNAL_DIR.is_dir() else []


def do_list_undo():
    found = journals()
    if not found:
        say(f"No undo journals in {JOURNAL_DIR}")
        return
    say(f"\nUndo journals in {JOURNAL_DIR} (newest first):\n")
    for path in found:
        data = json.loads(path.read_text(encoding="utf-8"))
        say(f"  {path.name}  -  {len(data['moves'])} file(s), from {data.get('config', '?')}")
    say("\nUndo the newest with --undo, or a specific one with --undo <name>.")


def ask(question: str, assume_yes: bool):
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        warn("No console to answer y/n in; re-run with -y to apply without asking.")
        return False
    return input(f"\n{question} [y/N] ").strip().lower() in ("y", "yes")


def do_undo(which: str, dry_run: bool, assume_yes: bool):
    if which == "latest":
        found = journals()
        if not found:
            sys.exit(f"Nothing to undo: no journals in {JOURNAL_DIR}")
        path = found[0]
    else:
        path = Path(which) if Path(which).is_file() else JOURNAL_DIR / which
        if not path.is_file():
            sys.exit(f"Journal not found: {which}")

    data = json.loads(path.read_text(encoding="utf-8"))
    moves = [(Path(m["to"]), Path(m["from"])) for m in reversed(data["moves"])]
    say(f"\nUNDO {path.name}  (run of {data.get('config', '?')})\n")
    for cur, orig in moves:
        say(f"  {cur}  ->  {orig.name}")
    if dry_run:
        say("\nDry run: nothing changed.")
        return
    if not ask(f"Put {len(moves)} file(s) back?", assume_yes):
        say("Cancelled. Nothing changed.")
        return

    done = failed = 0
    for cur, orig in moves:
        if not cur.exists() or (orig.exists() and str(orig).casefold() != str(cur).casefold()):
            warn(f"  SKIP {cur.name}  ({'gone' if not cur.exists() else 'original name taken'})")
            failed += 1
            continue
        try:
            orig.parent.mkdir(parents=True, exist_ok=True)
            cur.rename(orig)
            done += 1
        except OSError as e:
            warn(f"  FAIL {cur.name}: {e}")
            failed += 1
    # Deepest first; rmdir refuses a folder that isn't empty, so anything put
    # there since the run is left alone.
    for d in sorted((Path(p) for p in data.get("created_dirs", [])), key=lambda p: -len(p.parts)):
        try:
            d.rmdir()
        except OSError:
            pass
    say(f"\n{done} file(s) put back, {failed} could not be.")
    if failed == 0:
        path.rename(path.with_suffix(".json.undone"))


# ---------------------------------------------------------------------- main

def run(config_path: Path, targets, args):
    rules = build_rules(read_config(config_path), config_path)
    if targets:
        rules["roots"] = [Path(t.strip().strip('"')).resolve() for t in targets]
    missing = [r for r in rules["roots"] if not r.is_dir()]
    if missing:
        raise ConfigError("not a folder: " + ", ".join(str(r) for r in missing))

    skip = {str(config_path.resolve()).casefold()}
    plans = []
    for root in rules["roots"]:
        moves, skipped = build_plan(root, rules, skip)
        plans.append((root, moves, skipped))
        scope = "with subfolders" if rules["recursive"] else "this folder only"
        say(f"\n{root}  ({scope})\n")
        for src, dst in moves:
            say(f"  {show(src, root)}  ->  {show(dst, root)}")
        if not moves:
            say("  nothing to change")
        if skipped and (args.verbose or len(skipped) <= 10):
            say()
            for src, why in skipped:
                say(f"  SKIP {show(src, root)}  ({why})")
        elif skipped:
            say(f"\n  {len(skipped)} file(s) skipped; -v lists them.")

    total = sum(len(m) for _, m, _ in plans)
    if total == 0:
        say("\nNothing to do.")
        return 0
    if args.dry_run:
        say(f"\nDry run: {total} file(s) would change. Nothing changed.")
        return 0
    if rules["confirm"] and not ask(f"Apply these {total} change(s)?", args.yes):
        say("Cancelled. Nothing changed.")
        return 0

    completed, created, failed = [], [], 0
    try:
        for root, moves, _ in plans:
            for src, dst in moves:
                case_only = str(src).casefold() == str(dst).casefold()
                if dst.exists() and not case_only:
                    warn(f"  FAIL {src.name}: '{dst}' appeared since planning")
                    failed += 1
                    continue
                new_dirs, d = [], dst.parent
                while not d.exists():
                    new_dirs.append(d)
                    d = d.parent
                try:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    created.extend(new_dirs)
                    src.rename(dst)
                    completed.append((src, dst))
                except OSError as e:
                    warn(f"  FAIL {src.name}: {e}")
                    failed += 1
    finally:
        if completed:
            journal = write_journal(config_path, completed, created)
            say(f"\n{len(completed)} file(s) changed, {failed} failed.")
            say(f"Undo journal: {journal}")
    return 1 if failed else 0


def main():
    parser = argparse.ArgumentParser(description="Rename and sort files by rules in a config file.")
    parser.add_argument("config", nargs="?", help="A .bat launcher with the config below 'exit /b', or a .toml file.")
    parser.add_argument("targets", nargs="*", metavar="DIR",
                        help="Folders to use instead of the config's 'folder' (what dropping folders on the .bat passes).")
    parser.add_argument("-n", "--dry-run", action="store_true", help="Show the plan and change nothing.")
    parser.add_argument("-y", "--yes", action="store_true", help="Apply without the y/N question.")
    parser.add_argument("-v", "--verbose", action="store_true", help="List every skipped file and why.")
    parser.add_argument("-q", "--quiet", action="store_true", help="Print only problems. Implies nothing about -y.")
    parser.add_argument("--undo", nargs="?", const="latest", metavar="JOURNAL",
                        help="Reverse a previous run (default: the most recent).")
    parser.add_argument("--list-undo", action="store_true", help="List the undo journals.")
    args = parser.parse_args()

    global QUIET
    QUIET = args.quiet

    if args.list_undo:
        do_list_undo()
        return
    if args.undo:
        do_undo(args.undo, args.dry_run, args.yes)
        return
    if not args.config:
        parser.error("a config file is required (or use --undo / --list-undo)")

    try:
        sys.exit(run(Path(args.config), args.targets, args))
    except ConfigError as e:
        warn(f"Config problem: {e}")
        sys.exit(2)


if __name__ == "__main__":
    main()
