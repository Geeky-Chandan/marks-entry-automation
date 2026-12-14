"""Validate the extension and build a Chrome Web Store zip.

    python extension/scripts/package.py                 # validate + zip
    python extension/scripts/package.py --bump patch    # 2.1.0 -> 2.1.1, then zip
    python extension/scripts/package.py --check         # validate only

Writes extension/dist/marks-assistant-<version>.zip. Tests, browser
profiles, this scripts folder, caches and earlier builds are left out.
Exits non-zero (and writes nothing) if the manifest is invalid.
"""
import argparse
import json
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "manifest.json"
DIST = ROOT / "dist"

EXCLUDED_DIRS = {"scripts", "dist", "__pycache__", "node_modules", ".git"}
EXCLUDED_PATTERNS = [
    re.compile(r"^test_.*\.py$"),
    re.compile(r".*\.pyc$"),
    re.compile(r"^\..*"),            # .chrome-profile, .DS_Store, editor files
    re.compile(r".*\.(log|tmp|zip)$"),
]
KNOWN_PERMISSIONS = {
    "storage", "scripting", "activeTab", "tabs", "sidePanel", "alarms", "notifications",
}
VERSION = re.compile(r"^\d+(\.\d+){0,3}$")


def referenced_files(manifest):
    """Every file the manifest points at."""
    files = []
    background = manifest.get("background", {})
    if background.get("service_worker"):
        files.append(background["service_worker"])
    for script in manifest.get("content_scripts", []):
        files += script.get("js", []) + script.get("css", [])
    action = manifest.get("action", {})
    if action.get("default_popup"):
        files.append(action["default_popup"])
    files += list(action.get("default_icon", {}).values())
    files += list(manifest.get("icons", {}).values())
    if manifest.get("side_panel", {}).get("default_path"):
        files.append(manifest["side_panel"]["default_path"])
    if manifest.get("options_ui", {}).get("page"):
        files.append(manifest["options_ui"]["page"])
    return files


def module_imports(path, seen):
    """Files reachable from an ES module through static `import` statements."""
    if path in seen or not path.exists():
        return
    seen.add(path)
    for spec in re.findall(r"""^\s*import\s+(?:[^'"]*?from\s+)?['"](\.{1,2}/[^'"]+)['"]""",
                           path.read_text(encoding="utf-8"), flags=re.M):
        module_imports((path.parent / spec).resolve(), seen)


def validate(manifest):
    problems = []
    for key in ("manifest_version", "name", "version", "description"):
        if key not in manifest:
            problems.append(f"missing '{key}'")
    if manifest.get("manifest_version") != 3:
        problems.append("manifest_version must be 3")
    if not VERSION.match(str(manifest.get("version", ""))):
        problems.append(f"version '{manifest.get('version')}' is not 1-4 dot-separated integers")
    if len(manifest.get("description", "")) > 132:
        problems.append("description is longer than 132 characters")
    unknown = set(manifest.get("permissions", [])) - KNOWN_PERMISSIONS
    if unknown:
        problems.append(f"permissions not explained in README: {sorted(unknown)}")
    for rel in referenced_files(manifest):
        if not (ROOT / rel).is_file():
            problems.append(f"referenced file missing: {rel}")

    worker = manifest.get("background", {}).get("service_worker")
    if worker:
        graph = set()
        module_imports((ROOT / worker).resolve(), graph)
        for module in graph:
            if not module.is_file():
                problems.append(f"service worker imports a missing file: {module.relative_to(ROOT)}")

    commands = manifest.get("commands", {})
    for name, command in commands.items():
        if not command.get("description") and not name.startswith("_"):
            problems.append(f"command '{name}' has no description")
    return problems


def bump(version, part):
    numbers = [int(n) for n in version.split(".")] + [0, 0]
    major, minor, patch = numbers[:3]
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def included(path):
    rel = path.relative_to(ROOT)
    if any(part in EXCLUDED_DIRS or part.startswith(".") for part in rel.parts[:-1]):
        return False
    return not any(p.match(rel.name) for p in EXCLUDED_PATTERNS)


def build(version):
    DIST.mkdir(exist_ok=True)
    target = DIST / f"marks-assistant-{version}.zip"
    files = sorted(p for p in ROOT.rglob("*") if p.is_file() and included(p))
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, path.relative_to(ROOT).as_posix())
    return target, files


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bump", choices=["patch", "minor"], help="increase the manifest version first")
    parser.add_argument("--check", action="store_true", help="validate only, do not build")
    args = parser.parse_args()

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    problems = validate(manifest)
    if problems:
        print("manifest.json is not valid:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print(f"manifest.json OK ({manifest['name']} {manifest['version']})")
    if args.check:
        return 0

    if args.bump:
        manifest["version"] = bump(manifest["version"], args.bump)
        MANIFEST.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"version bumped to {manifest['version']}")

    target, files = build(manifest["version"])
    size = target.stat().st_size / 1024
    print(f"wrote {target.relative_to(ROOT.parent)} ({len(files)} files, {size:.0f} KiB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
