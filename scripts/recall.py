"""Ask the local cloud provider to read PDF placeholders, without pinning or writing them."""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from core import HOME, clean_path, config, sha
from books import cloud_only


def pending():
    sources = {s["id"]: s for s in config(HOME)["sources"] if s.get("enabled", True)}
    manifest = json.loads((HOME / "inventory.json").read_text("utf8"))
    for uid, r in manifest["entries"].items():
        if (r["source"] in sources and r["kind"] == "pdf" and r.get("state") == "online_only"
                and r.get("path", "").lower().endswith(".pdf")):
            path = clean_path(sources[r["source"]]["path"], r["path"])
            yield uid, path


def read(item):
    uid, path = item
    try:
        sha(path)
        return uid, "still_placeholder" if cloud_only(path.stat()) else "ready"
    except OSError as exc:
        return uid, f"{type(exc).__name__} {getattr(exc, 'winerror', exc.errno)}"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    files = list(pending())
    print(json.dumps({"files": len(files), "bytes": sum(p.stat().st_size for _, p in files)}), flush=True)
    if args.apply:
        with ThreadPoolExecutor(max_workers=2) as pool:
            for uid, result in pool.map(read, files):
                print(result, uid, flush=True)
