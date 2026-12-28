"""Build distributable zip archives for the a4kNewsgroups Seren provider package."""
import json
import os
import zipfile

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
INCLUDE_DIRS = ("providers", "providerModules", "providerMedia")
INCLUDE_FILES = ("meta.json", "LICENSE.md", "README.md")
EXCLUDE_DIRS = {"__pycache__", ".pytest_cache", ".git", ".github", "tests", "dist", "build"}
EXCLUDE_EXTS = (".pyc", ".pyo")


def _iter_package_files():
    for filename in INCLUDE_FILES:
        full_path = os.path.join(ROOT_DIR, filename)
        if os.path.isfile(full_path):
            yield full_path, filename

    for top_dir in INCLUDE_DIRS:
        base_dir = os.path.join(ROOT_DIR, top_dir)
        if not os.path.isdir(base_dir):
            continue
        for root, dirs, files in os.walk(base_dir):
            dirs[:] = sorted(d for d in dirs if d not in EXCLUDE_DIRS)
            for filename in sorted(files):
                if filename.endswith(EXCLUDE_EXTS):
                    continue
                full_path = os.path.join(root, filename)
                rel_path = os.path.relpath(full_path, ROOT_DIR).replace(os.sep, "/")
                yield full_path, rel_path


def build_zip(output_dir=None):
    """Build versioned and unversioned provider zip files in output_dir."""
    with open(os.path.join(ROOT_DIR, "meta.json"), encoding="utf-8") as meta_file:
        meta = json.load(meta_file)

    pack_name = meta["name"]
    version = meta["version"]
    out_dir = output_dir or os.path.join(ROOT_DIR, "dist")
    os.makedirs(out_dir, exist_ok=True)

    targets = (
        os.path.join(out_dir, f"{pack_name}-{version}.zip"),
        os.path.join(out_dir, f"{pack_name}.zip"),
    )

    files = list(_iter_package_files())
    root_prefix = f"{pack_name}/"

    for zip_path in targets:
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            # Seren's ZipManager uses the first archive entry ending with '/' as _root_directory.
            zf.writestr(zipfile.ZipInfo(root_prefix), "")
            created_dirs = {root_prefix}
            for full_path, rel_path in files:
                parts = rel_path.split("/")[:-1]
                cur = root_prefix
                for part in parts:
                    cur += f"{part}/"
                    if cur not in created_dirs:
                        zf.writestr(zipfile.ZipInfo(cur), "")
                        created_dirs.add(cur)
                zf.write(full_path, f"{prefix}{rel_path}" if (prefix := root_prefix) else rel_path)

    return targets


if __name__ == "__main__":
    built = build_zip()
    for path in built:
        print(f"Built {path}")
