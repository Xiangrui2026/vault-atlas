"""Cloud-only MinerU (mineru.net API v4) hot-tier extractor and deterministic Markdown cleaner.

No local MinerU weights, PyTorch, or CLI dependencies are required.
"""

import io
import json
import os
import re
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import books
import pymupdf as pdf
from core import atomic, dump

DEFAULT_BASE_URL = "https://mineru.net/api/v4"
CONFIG_FILE = ".private/mineru.json"

_ISOLATED_PAGE_NUM = re.compile(r"^\s*(?:[-–—]\s*\d+\s*[-–—]|\d{1,5}|[ivxlcdm]{1,6})\s*$", re.I)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
_IMG_MD = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
_DISPLAY_BRACKET = re.compile(r"\\\[\s*(.*?)\s*\\\]", re.S)
_INLINE_PAREN = re.compile(r"\\\(\s*(.*?)\s*\\\)", re.S)
_MULTI_BLANK = re.compile(r"\n{3,}")
_EN_HYPHEN_BREAK = re.compile(r"([A-Za-z]{2,})-\n([a-z]{2,})")
_TRAILING_SPACE = re.compile(r"[ \t]+$", re.M)


def load_config(k):
    """Read MinerU API settings from env vars first, then .private/mineru.json."""
    cfg = {}
    path = (k.home / CONFIG_FILE).resolve()
    if path.is_file():
        cfg = json.loads(path.read_text("utf-8-sig"))
    token = os.environ.get("MINERU_API_TOKEN") or cfg.get("api_token") or ""
    base_url = (os.environ.get("MINERU_BASE_URL") or cfg.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
    model = os.environ.get("MINERU_MODEL_VERSION") or cfg.get("model_version") or "vlm"
    language = cfg.get("language") or "ch"
    return {
        "api_token": token.strip(),
        "base_url": base_url,
        "model_version": model,
        "language": language,
        "config_path": str(path),
        "token_configured": bool(token.strip()),
    }


def _retry(fn, stage, attempts=3):
    last_exc = None
    for i in range(attempts):
        try:
            return fn()
        except RuntimeError:
            raise
        except Exception as exc:
            last_exc = exc
            if i + 1 < attempts:
                time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"MinerU {stage}失败: {type(last_exc).__name__}: {last_exc}") from last_exc


def _http_json(method, url, token=None, payload=None, timeout=60):
    def _call():
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"MinerU HTTP {exc.code}: {body[:400]}") from exc

    return _retry(_call, f"请求 {method} {url}")


def _http_put_bytes(url, content, timeout=120):
    import http.client
    from urllib.parse import urlsplit

    def _call():
        parts = urlsplit(url)
        conn_cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        conn = conn_cls(parts.netloc, timeout=timeout)
        try:
            conn.request("PUT", path, body=content, headers={"Content-Length": str(len(content))})
            resp = conn.getresponse()
            body = resp.read().decode("utf-8", errors="replace")
            if not 200 <= resp.status < 300:
                raise RuntimeError(f"MinerU 上传失败 HTTP {resp.status}: {body[:300]}")
        finally:
            conn.close()

    return _retry(_call, "上传 PDF")


def _http_get_bytes(url, timeout=180):
    import shutil
    import subprocess

    def _call():
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()

    try:
        return _retry(_call, "下载结果 ZIP", attempts=2)
    except Exception:
        curl = shutil.which("curl.exe") or shutil.which("curl")
        if not curl:
            raise
        proc = subprocess.run(
            [curl, "-fsSL", "--max-time", str(timeout), url],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"MinerU curl 下载结果 ZIP 失败 (rc={proc.returncode}): {err[:300]}")
        return proc.stdout


def crop_pdf_bytes(pdf_path, start_page, end_page):
    """Extract [start_page, end_page] (1-based inclusive) into a small in-memory PDF."""
    with pdf.open(pdf_path) as src:
        total = len(src)
        if not 1 <= start_page <= end_page <= total:
            raise ValueError(f"页码越界: {start_page}-{end_page} (总页数 {total})")
        with pdf.open() as dst:
            dst.insert_pdf(src, from_page=start_page - 1, to_page=end_page - 1)
            return dst.tobytes(deflate=True)


def clean_markdown(raw_md, image_map=None):
    """Deterministically normalize MinerU Markdown & LaTeX for clean hot-tier storage.

    Returns (cleaned_text, stats_dict).
    """
    image_map = image_map or {}
    text = raw_md.replace("\r\n", "\n").replace("\r", "\n")
    stats = {
        "comments_removed": 0,
        "page_nums_removed": 0,
        "display_math_normalized": 0,
        "inline_math_normalized": 0,
        "hyphens_joined": 0,
        "images_rewritten": 0,
    }

    # Remove HTML comments / hidden markers.
    text, n = _HTML_COMMENT.subn("", text)
    stats["comments_removed"] = n

    # Normalize \[ ... \] -> $$ ... $$ on standalone lines.
    def _rep_display(m):
        stats["display_math_normalized"] += 1
        inner = m.group(1).strip()
        return f"\n\n$$\n{inner}\n$$\n\n"

    text = _DISPLAY_BRACKET.sub(_rep_display, text)

    # Normalize \( ... \) -> $ ... $.
    def _rep_inline(m):
        stats["inline_math_normalized"] += 1
        inner = m.group(1).strip()
        return f"${inner}$"

    text = _INLINE_PAREN.sub(_rep_inline, text)

    # Join broken English words across line wraps (skip math/code blocks).
    text, n = _EN_HYPHEN_BREAK.subn(r"\1\2", text)
    stats["hyphens_joined"] = n

    # Rewrite image references to normalized relative asset paths.
    def _rep_img(m):
        alt, ref = m.group(1).strip(), m.group(2).strip()
        name = Path(ref.split("?", 1)[0]).name
        if ref in image_map:
            stats["images_rewritten"] += 1
            return f"![{alt}]({image_map[ref]})"
        if name in image_map:
            stats["images_rewritten"] += 1
            return f"![{alt}]({image_map[name]})"
        return m.group(0)

    text = _IMG_MD.sub(_rep_img, text)

    # Drop isolated page numbers at the very top/bottom of a page or surrounded by blank lines.
    lines = text.split("\n")
    cleaned = []
    for i, line in enumerate(lines):
        prev_blank = i == 0 or not lines[i - 1].strip()
        next_blank = i == len(lines) - 1 or not lines[i + 1].strip()
        if prev_blank and next_blank and _ISOLATED_PAGE_NUM.fullmatch(line):
            stats["page_nums_removed"] += 1
            continue
        cleaned.append(line)
    text = "\n".join(cleaned)

    text = _TRAILING_SPACE.sub("", text)
    text = _MULTI_BLANK.sub("\n\n", text).strip()
    return text, stats


def _split_from_content_list(content_list, page_count):
    """Build per-page Markdown strings from MinerU content_list.json when available."""
    buckets = {i: [] for i in range(page_count)}
    for item in content_list:
        idx = int(item.get("page_idx", 0))
        if idx not in buckets:
            continue
        kind = item.get("type", "text")
        if kind == "text":
            txt = str(item.get("text", "")).strip()
            if not txt:
                continue
            level = int(item.get("text_level") or 0)
            if 1 <= level <= 6 and not txt.startswith("#"):
                txt = "#" * level + " " + txt
            buckets[idx].append(txt)
        elif kind == "equation":
            eq = str(item.get("text", "")).strip()
            if eq:
                if eq.startswith("$$") and eq.endswith("$$"):
                    buckets[idx].append(eq)
                else:
                    buckets[idx].append(f"$$\n{eq}\n$$")
        elif kind == "table":
            cap = " ".join(str(x).strip() for x in item.get("table_caption", []) if str(x).strip())
            body = str(item.get("table_body", "")).strip()
            parts = [p for p in (cap, body) if p]
            if parts:
                buckets[idx].append("\n\n".join(parts))
        elif kind == "image":
            img_path = str(item.get("img_path", "")).strip()
            cap = " ".join(str(x).strip() for x in item.get("image_caption", []) if str(x).strip())
            if img_path:
                buckets[idx].append(f"![{cap}]({img_path})")
        elif kind in ("header", "footer", "page_number"):
            # Intentionally drop running headers/footers/page numbers for clean storage.
            continue
    return {i: "\n\n".join(v).strip() for i, v in buckets.items()}


def _extract_zip_artifacts(zip_bytes, start_page, end_page):
    """Read raw full.md, optional content_list.json, and images from a MinerU result ZIP."""
    raw_md = ""
    content_list = None
    content_list_name = None
    images = {}
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        names = zf.namelist()
        md_candidates = [n for n in names if n.lower().endswith(".md") and not n.endswith("/")]
        if md_candidates:
            # Prefer full.md if present.
            md_candidates.sort(key=lambda n: (0 if Path(n).name.lower() == "full.md" else 1, len(n)))
            raw_md = zf.read(md_candidates[0]).decode("utf-8", errors="replace")
        cl_candidates = [n for n in names if n.lower().endswith("content_list.json")]
        if cl_candidates:
            content_list_name = cl_candidates[0]
            try:
                parsed = json.loads(zf.read(cl_candidates[0]).decode("utf-8", errors="replace"))
                if isinstance(parsed, list):
                    content_list = parsed
            except json.JSONDecodeError:
                content_list = None
        for name in names:
            if name.endswith("/"):
                continue
            low = name.lower()
            if "/images/" in low or low.startswith("images/"):
                if low.endswith((".png", ".jpg", ".jpeg", ".webp", ".svg")):
                    images[name] = zf.read(name)

    page_count = end_page - start_page + 1
    if content_list is not None:
        split = _split_from_content_list(content_list, page_count)
        # If content_list yields text for single page or all pages, use it; otherwise fallback.
        if any(split.values()):
            if page_count == 1 and not split.get(0) and raw_md.strip():
                split[0] = raw_md
            return raw_md, content_list, content_list_name, images, split
    if page_count == 1:
        return raw_md, content_list, content_list_name, images, {0: raw_md}
    # Multi-page ZIP without content_list.json: store full text on start page so nothing is lost.
    return raw_md, content_list, content_list_name, images, {0: raw_md}


def submit_and_fetch(pdf_bytes, file_name, cfg, poll_interval=3.0, timeout=300):
    """Upload cropped PDF bytes to MinerU cloud API v4 and return result ZIP bytes."""
    if not cfg["token_configured"]:
        raise ValueError(
            "未配置 MINERU_API_TOKEN。请设置环境变量 MINERU_API_TOKEN，"
            f"或在 {cfg['config_path']} 中填入 {{\"api_token\": \"...\"}}。"
        )
    token = cfg["api_token"]
    base = cfg["base_url"]
    submit_payload = {
        "files": [{"name": file_name, "data_id": Path(file_name).stem}],
        "model_version": cfg["model_version"],
        "enable_formula": True,
        "enable_table": True,
        "language": cfg["language"],
    }
    res = _http_json("POST", f"{base}/file-urls/batch", token=token, payload=submit_payload)
    if res.get("code") != 0:
        raise RuntimeError(f"MinerU 创建任务失败: {res.get('msg') or dump(res)}")
    data = res.get("data") or {}
    batch_id = data.get("batch_id")
    urls = data.get("file_urls") or []
    if not batch_id or not urls:
        raise RuntimeError(f"MinerU 响应缺少 batch_id 或上传地址: {dump(res)}")

    _http_put_bytes(urls[0], pdf_bytes)

    deadline = time.time() + timeout
    while time.time() < deadline:
        poll = _http_json("GET", f"{base}/extract-results/batch/{batch_id}", token=token)
        if poll.get("code") != 0:
            raise RuntimeError(f"MinerU 查询结果失败: {poll.get('msg') or dump(poll)}")
        results = (poll.get("data") or {}).get("extract_result") or []
        if results:
            item = results[0]
            state = item.get("state")
            if state == "done":
                zip_url = item.get("full_zip_url")
                if not zip_url:
                    raise RuntimeError(f"MinerU 完成但缺少 full_zip_url: {dump(item)}")
                return _http_get_bytes(zip_url), {"batch_id": batch_id, "model_version": cfg["model_version"]}
            if state == "failed":
                raise RuntimeError(f"MinerU 解析失败: {item.get('err_msg') or dump(item)}")
        time.sleep(poll_interval)
    raise TimeoutError(f"MinerU 解析超时 (batch_id={batch_id})")


def run_mineru(
    k,
    uid,
    start_page,
    end_page=None,
    model_version=None,
    language=None,
    pin=False,
    import_zip=None,
    dry_run=False,
):
    """Run cloud MinerU (or import a mineru.net result ZIP) for 1–5 pages and commit as hot."""
    end_page = end_page or start_page
    if not 1 <= start_page <= end_page:
        raise ValueError("页码必须为正整数且 start <= end")
    if end_page - start_page >= 5:
        raise ValueError("热层单次最多处理 5 页，避免长任务浪费")

    n, pdf_path = books.book(k, uid)
    if end_page > n["pdf_end"]:
        raise ValueError(f"页码越界: {end_page} > {n['pdf_end']}")

    # Refuse to overwrite already verified pages before calling the cloud API.
    for p in range(start_page, end_page + 1):
        old = k.one(
            "SELECT cache_status FROM page_cache WHERE book_uid=? AND pdf_page=? AND cache_status!='stale'",
            uid,
            p,
        )
        if old and old["cache_status"] == "verified":
            raise ValueError(f"第 {p} 页已处于 verified 状态，禁止用 MinerU 覆盖")

    cfg = load_config(k)
    if model_version:
        cfg["model_version"] = model_version
    if language:
        cfg["language"] = language

    if dry_run:
        return {
            "dry_run": True,
            "book_uid": uid,
            "pages": [start_page, end_page],
            "pdf_sha256": n["content_hash"],
            "base_url": cfg["base_url"],
            "model_version": cfg["model_version"],
            "language": cfg["language"],
            "token_configured": cfg["token_configured"],
            "config_path": cfg["config_path"],
            "import_zip": str(import_zip) if import_zip else None,
        }

    # Ensure 150 dpi reference PNGs exist so the LLM can inspect and verify immediately.
    rendered = books.render(k, uid, start_page, end_page, dpi=150)

    if import_zip:
        zip_bytes = Path(import_zip).read_bytes()
        job_meta = {"source": "import_zip", "file": str(import_zip)}
    else:
        pdf_bytes = crop_pdf_bytes(pdf_path, start_page, end_page)
        clip_name = f"p{start_page:04}-p{end_page:04}.pdf"
        zip_bytes, job_meta = submit_and_fetch(pdf_bytes, clip_name, cfg)
        job_meta["source"] = "mineru_cloud"

    raw_md, content_list, content_list_name, images, per_page = _extract_zip_artifacts(
        zip_bytes, start_page, end_page
    )

    book_dir = books.folder(uid, n["content_hash"])
    tag = f"p{start_page:04}" if start_page == end_page else f"p{start_page:04}-{end_page:04}"
    raw_dir = f"{book_dir}/mineru_raw/{tag}"
    if raw_md:
        k.stage(f"{raw_dir}/full.md", raw_md.encode("utf-8"))
    if content_list is not None:
        k.stage(f"{raw_dir}/content_list.json", dump(content_list).encode("utf-8"))

    # Build candidate rewrite map first, then only archive images actually referenced in cleaned Markdown.
    candidate_map = {}
    asset_lookup = {}
    for orig_name, img_bytes in sorted(images.items()):
        fname = Path(orig_name).name
        rel_asset = f"assets/{tag}_{fname}"
        candidate_map[orig_name] = rel_asset
        candidate_map[fname] = rel_asset
        candidate_map[f"images/{fname}"] = rel_asset
        asset_lookup[rel_asset] = img_bytes

    referenced_assets = set()
    staged_pages = []
    for idx, p in enumerate(range(start_page, end_page + 1)):
        raw_page_md = (per_page.get(idx) or "").strip()
        if not raw_page_md:
            continue
        cleaned_md, stats = clean_markdown(raw_page_md, image_map=candidate_map)
        if not cleaned_md:
            continue
        for _, ref in _IMG_MD.findall(cleaned_md):
            if ref in asset_lookup:
                referenced_assets.add(ref)
        staged_pages.append((idx, p, cleaned_md, stats))

    saved_assets = []
    for rel_asset in sorted(referenced_assets):
        k.stage(f"{book_dir}/{rel_asset}", asset_lookup[rel_asset])
        saved_assets.append(str(k.output(f"{book_dir}/{rel_asset}")))

    committed = []
    for idx, p, cleaned_md, stats in staged_pages:
        payload = {
            "sha": n["content_hash"],
            "dpi": 150,
            "md": cleaned_md,
            "status": "mineru",
            "pin": pin,
            "mineru": {
                **job_meta,
                "raw_dir": raw_dir,
                "content_list_source": content_list_name,
                "cleaning": stats,
                "assets_count": len(saved_assets),
                "skipped_unreferenced_images": len(asset_lookup) - len(saved_assets),
            },
        }
        res = books.commit(k, uid, p, payload)
        png_info = rendered[idx]
        committed.append(
            {
                **res,
                "pdf_page": p,
                "png": png_info["png"],
                "cleaning": stats,
            }
        )

    if not committed:
        raise RuntimeError("MinerU 返回内容为空，未写入任何热层缓存页")

    return {
        "action": "inspect_png_then_verify",
        "book_uid": uid,
        "pages": committed,
        "assets": saved_assets,
        "raw_dir": str(k.output(raw_dir)),
        "job": job_meta,
    }


def save_token(k, token, base_url=None, model_version=None, language=None):
    """Helper to persist MinerU cloud API settings in .private/mineru.json."""
    path = (k.home / CONFIG_FILE).resolve()
    existing = json.loads(path.read_text("utf-8-sig")) if path.is_file() else {}
    existing["api_token"] = token.strip()
    if base_url:
        existing["base_url"] = base_url.rstrip("/")
    if model_version:
        existing["model_version"] = model_version
    if language:
        existing["language"] = language
    atomic(path, json.dumps(existing, ensure_ascii=False, indent=2).encode("utf-8"))
    return {"saved": True, "config_path": str(path)}
