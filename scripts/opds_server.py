#!/usr/bin/env python3
"""
OPDS 1.2 Acquisition Feed Server for KOReader (Kindle, Kobo, Android).
Serves EPUBs from Hearo output and dropped ebooks/PDFs from ~/Documents/Kindle.
"""

import argparse
import datetime
import hmac
import html
import mimetypes
import os
import re
import sys
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_PORT = 8088
DEFAULT_HOST = "127.0.0.1"
MAX_FEED_ITEMS = 200

EXTENSION_MIMES = {
    ".epub": "application/epub+zip",
    ".pdf": "application/pdf",
    ".cbz": "application/vnd.comicbook+zip",
    ".fb2": "application/x-fictionbook+xml",
    ".mobi": "application/x-mobipocket-ebook",
    ".azw3": "application/vnd.amazon.ebook",
}

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUTPUT_DIR = os.path.join(PROJECT_DIR, "output")
DEFAULT_INBOX_DIR = os.path.expanduser("~/Documents/Kindle")


def load_auth_token():
    p = os.path.expanduser("~/.config/kindle-remote/token")
    if os.path.exists(p):
        try:
            tok = open(p, encoding="utf-8").read().strip()
            if tok:
                return tok
        except Exception:
            pass
    env_tok = os.environ.get("OPDS_AUTH_TOKEN", "").strip()
    if env_tok:
        return env_tok
    raise RuntimeError("Missing or empty auth token in ~/.config/kindle-remote/token")


AUTH_TOKEN = load_auth_token()

# In-memory EPUB metadata cache keyed by (file_path, mtime_ns, size)
METADATA_CACHE = {}

_TOKEN_LOG_RE = re.compile(r"([?&](?:token|key)=)[^&\s\"]+", re.IGNORECASE)


def format_size(num_bytes):
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def safe_ascii_filename(filename):
    root, ext = os.path.splitext(filename)
    ascii_root = unicodedata.normalize("NFKD", root).encode("ascii", "ignore").decode("ascii")
    ascii_root = re.sub(r"[^A-Za-z0-9._ -]+", "_", ascii_root).strip(" .") or "ebook"
    ascii_ext = re.sub(r"[^A-Za-z0-9.]+", "", ext.lower())
    return f"{ascii_root[:120]}{ascii_ext}"


def make_content_disposition(filename):
    ascii_name = safe_ascii_filename(filename)
    utf8_name = urllib.parse.quote(filename, safe="")
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{utf8_name}'


def is_contained_regular_file(root_real, full_path):
    try:
        file_real = os.path.realpath(full_path)
    except OSError:
        return False
    if not file_real.startswith(root_real + os.sep):
        return False
    return os.path.isfile(file_real)


def extract_book_metadata(file_path, source_key, ext, mtime, filesize):
    stem = os.path.splitext(os.path.basename(file_path))[0].replace("_", " ").strip() or os.path.basename(file_path)
    updated = datetime.datetime.fromtimestamp(mtime, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    default_author = "Hearo Shortform" if source_key == "hearo" else f"{ext.lstrip('.').upper()} · {format_size(filesize)}"
    default_summary = (
        "Ebook tóm tắt / dịch thuật từ Hearo"
        if source_key == "hearo"
        else f"Tài liệu {ext.lstrip('.').upper()} ({format_size(filesize)}) từ Kindle Inbox"
    )

    meta = {
        "title": stem,
        "author": default_author,
        "summary": default_summary,
        "cover_path": None,
        "updated": updated,
        "mtime": mtime,
        "filesize": filesize,
        "mime": EXTENSION_MIMES[ext],
    }

    if ext != ".epub":
        return meta

    cache_key = (file_path, mtime, filesize)
    if cache_key in METADATA_CACHE:
        return METADATA_CACHE[cache_key]

    try:
        with zipfile.ZipFile(file_path, "r") as z:
            container_xml = z.read("META-INF/container.xml")
            root = ET.fromstring(container_xml)
            opf_elem = root.find(".//{urn:oasis:names:tc:opendocument:xmlns:container}rootfile")
            if opf_elem is None or "full-path" not in opf_elem.attrib:
                METADATA_CACHE[cache_key] = meta
                return meta

            opf_path = opf_elem.attrib["full-path"]
            opf_dir = os.path.dirname(opf_path)
            opf_data = z.read(opf_path)
            opf_root = ET.fromstring(opf_data)

            ns = {
                "dc": "http://purl.org/dc/elements/1.1/",
                "opf": "http://www.idpf.org/2007/opf",
            }

            title_elem = opf_root.find(".//dc:title", ns)
            if title_elem is not None and title_elem.text:
                meta["title"] = title_elem.text.strip()

            creator_elem = opf_root.find(".//dc:creator", ns)
            if creator_elem is not None and creator_elem.text:
                meta["author"] = creator_elem.text.strip()

            desc_elem = opf_root.find(".//dc:description", ns)
            if desc_elem is not None and desc_elem.text:
                meta["summary"] = desc_elem.text.strip()

            cover_id = None
            for meta_item in opf_root.findall(".//opf:meta", ns):
                if meta_item.attrib.get("name") == "cover":
                    cover_id = meta_item.attrib.get("content")
                    break

            if cover_id:
                manifest_item = opf_root.find(f".//opf:item[@id='{cover_id}']", ns)
                if manifest_item is not None and "href" in manifest_item.attrib:
                    href = manifest_item.attrib["href"]
                    full_cover_path = os.path.normpath(os.path.join(opf_dir, href)) if opf_dir else href
                    meta["cover_path"] = full_cover_path
    except Exception:
        pass

    METADATA_CACHE[cache_key] = meta
    return meta


def scan_books(sources):
    books = []
    # Quét "hearo" trước để sách đồng bộ sang inbox (~/Documents/Kindle) luôn giữ source_key="hearo" và không bị trùng
    ordered_sources = sorted(sources, key=lambda s: 0 if s[0] == "hearo" else 1)
    seen_paths: set[str] = set()
    seen_names: set[str] = set()
    for source_key, root_dir, allowed_exts in ordered_sources:
        if not os.path.isdir(root_dir):
            continue
        root_real = os.path.realpath(root_dir)
        try:
            with os.scandir(root_dir) as it:
                for entry in it:
                    name = entry.name
                    if name.startswith("."):
                        continue
                    if entry.is_symlink():
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    ext = os.path.splitext(name)[1].lower()
                    if ext not in allowed_exts:
                        continue
                    if not is_contained_regular_file(root_real, entry.path):
                        continue
                    real_entry_path = os.path.realpath(entry.path)
                    norm_name = unicodedata.normalize("NFC", name).casefold()
                    if real_entry_path in seen_paths or norm_name in seen_names:
                        continue
                    seen_paths.add(real_entry_path)
                    seen_names.add(norm_name)
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    meta = extract_book_metadata(entry.path, source_key, ext, st.st_mtime, st.st_size)
                    books.append((source_key, name, meta))
        except OSError:
            continue

    books.sort(key=lambda item: (item[2]["mtime"], item[1]), reverse=True)
    return books[:MAX_FEED_ITEMS]


def find_book_file(sources, source_key, filename):
    if not filename or filename.startswith(".") or filename in (".", ".."):
        return None
    if "/" in filename or "\\" in filename or "\x00" in filename:
        return None

    for key, root_dir, allowed_exts in sources:
        if key != source_key or not os.path.isdir(root_dir):
            continue
        root_real = os.path.realpath(root_dir)
        try:
            with os.scandir(root_dir) as it:
                for entry in it:
                    if entry.name != filename:
                        continue
                    if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                        return None
                    ext = os.path.splitext(entry.name)[1].lower()
                    if ext not in allowed_exts:
                        return None
                    if not is_contained_regular_file(root_real, entry.path):
                        return None
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        return None
                    return entry.path, ext, EXTENSION_MIMES[ext], st.st_mtime, st.st_size
        except OSError:
            return None
    return None


class ThreadingOPDSServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class OPDSRequestHandler(BaseHTTPRequestHandler):
    sources = [
        ("inbox", DEFAULT_INBOX_DIR, set(EXTENSION_MIMES.keys())),
        ("hearo", DEFAULT_OUTPUT_DIR, {".epub"}),
    ]

    def do_HEAD(self):
        self.do_GET(head_only=True)

    def do_GET(self, head_only=False):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        qs = urllib.parse.parse_qs(parsed.query or "")
        token = qs.get("token", [""])[0] or qs.get("key", [""])[0]
        if not (token and hmac.compare_digest(token, AUTH_TOKEN)):
            self.send_response(403)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            if not head_only:
                self.wfile.write(b"403 Forbidden: Invalid or missing token")
            return

        if path in ("/", "/opds", "/opds/catalog.xml"):
            self.handle_opds_feed(head_only=head_only, token=token)
        elif path.startswith("/download/"):
            source_key, filename = self._parse_item_route(path[len("/download/"):])
            self.handle_download(source_key, filename, head_only=head_only)
        elif path.startswith("/cover/"):
            source_key, filename = self._parse_item_route(path[len("/cover/"):])
            self.handle_cover(source_key, filename, head_only=head_only)
        else:
            self.send_error(404, "Not Found")

    @staticmethod
    def _parse_item_route(raw_tail):
        if "/" in raw_tail:
            source_key, encoded_fname = raw_tail.split("/", 1)
        else:
            source_key, encoded_fname = "hearo", raw_tail
        return source_key, urllib.parse.unquote(encoded_fname)

    def handle_opds_feed(self, head_only=False, token=""):
        books = scan_books(self.sources)
        now_str = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        token_param = f"?token={urllib.parse.quote(token, safe='')}" if token else ""

        xml_lines = [
            '<?xml version="1.0" encoding="utf-8"?>',
            '<feed xmlns="http://www.w3.org/2005/Atom"',
            '      xmlns:dc="http://purl.org/dc/elements/1.1/"',
            '      xmlns:opds="http://opds-spec.org/2010/catalog">',
            "  <id>urn:hearo:opds:catalog</id>",
            "  <title>Kindle &amp; Hearo Library</title>",
            f"  <updated>{now_str}</updated>",
            "  <author><name>Kindle OPDS</name></author>",
            f'  <link rel="self" href="/opds{token_param}" type="application/atom+xml;profile=opds-catalog;kind=acquisition"/>',
            f'  <link rel="start" href="/opds{token_param}" type="application/atom+xml;profile=opds-catalog;kind=acquisition"/>',
        ]

        for source_key, fname, meta in books:
            encoded_fname = urllib.parse.quote(fname, safe="")
            entry_id = f"urn:kindle:opds:{source_key}:{encoded_fname}"
            title_escaped = html.escape(meta["title"])
            author_escaped = html.escape(meta["author"])
            summary_escaped = html.escape(meta["summary"][:300])
            filesize = meta["filesize"]
            mime_type = meta["mime"]

            xml_lines.append("  <entry>")
            xml_lines.append(f"    <title>{title_escaped}</title>")
            xml_lines.append(f"    <id>{entry_id}</id>")
            xml_lines.append(f'    <updated>{meta["updated"]}</updated>')
            xml_lines.append(f"    <author><name>{author_escaped}</name></author>")
            xml_lines.append(f"    <summary>{summary_escaped}</summary>")
            xml_lines.append('    <link rel="http://opds-spec.org/acquisition"')
            xml_lines.append(f'          href="/download/{source_key}/{encoded_fname}{token_param}"')
            xml_lines.append(f'          type="{mime_type}"')
            xml_lines.append(f'          length="{filesize}"/>')

            if meta.get("cover_path"):
                xml_lines.append('    <link rel="http://opds-spec.org/image"')
                xml_lines.append(f'          href="/cover/{source_key}/{encoded_fname}{token_param}"')
                cover_mime = mimetypes.guess_type(meta["cover_path"])[0] or "image/jpeg"
                xml_lines.append(f'          type="{cover_mime}"/>')

            xml_lines.append("  </entry>")

        xml_lines.append("</feed>")
        body = "\n".join(xml_lines).encode("utf-8")

        self.send_response(200)
        self.send_header("Content-Type", "application/atom+xml;profile=opds-catalog;kind=acquisition; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def handle_download(self, source_key, filename, head_only=False):
        found = find_book_file(self.sources, source_key, filename)
        if not found:
            self.send_error(404, "File Not Found")
            return

        full_path, _ext, mime_type, _mtime, filesize = found
        self.send_response(200)
        self.send_header("Content-Type", mime_type)
        self.send_header("Content-Length", str(filesize))
        self.send_header("Content-Disposition", make_content_disposition(filename))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

        if not head_only:
            with open(full_path, "rb") as f:
                while chunk := f.read(65536):
                    self.wfile.write(chunk)

    def handle_cover(self, source_key, filename, head_only=False):
        found = find_book_file(self.sources, source_key, filename)
        if not found:
            self.send_error(404, "File Not Found")
            return

        full_path, ext, _mime_type, mtime, filesize = found
        if ext != ".epub":
            self.send_error(404, "No Cover Image")
            return

        meta = extract_book_metadata(full_path, source_key, ext, mtime, filesize)
        cover_path = meta.get("cover_path")
        if not cover_path:
            self.send_error(404, "No Cover Image")
            return

        try:
            with zipfile.ZipFile(full_path, "r") as z:
                cover_bytes = z.read(cover_path)
                mime = mimetypes.guess_type(cover_path)[0] or "image/jpeg"
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(cover_bytes)))
                self.end_headers()
                if not head_only:
                    self.wfile.write(cover_bytes)
        except Exception:
            self.send_error(404, "Could not load cover")

    def log_message(self, format, *args):
        msg = _TOKEN_LOG_RE.sub(r"\1REDACTED", format % args)
        sys.stdout.write(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {self.address_string()} - {msg}\n")
        sys.stdout.flush()


def main():
    parser = argparse.ArgumentParser(description="OPDS Acquisition Server for KOReader")
    parser.add_argument("--dir", default=DEFAULT_OUTPUT_DIR, help=f"Hearo EPUB directory (default: {DEFAULT_OUTPUT_DIR})")
    parser.add_argument("--inbox", default=DEFAULT_INBOX_DIR, help=f"Drop folder for EPUB/PDF/etc. (default: {DEFAULT_INBOX_DIR})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Port to listen on (default: {DEFAULT_PORT})")
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"Host address to bind (default: {DEFAULT_HOST})")

    args = parser.parse_args()

    os.makedirs(args.dir, exist_ok=True)
    os.makedirs(args.inbox, exist_ok=True)

    OPDSRequestHandler.sources = [
        ("inbox", os.path.abspath(args.inbox), set(EXTENSION_MIMES.keys())),
        ("hearo", os.path.abspath(args.dir), {".epub"}),
    ]

    server = ThreadingOPDSServer((args.host, args.port), OPDSRequestHandler)
    print(f"Kindle OPDS Server running at http://{args.host}:{args.port}/opds")
    print(f"Serving Inbox (EPUB/PDF): {os.path.abspath(args.inbox)}")
    print(f"Serving Hearo EPUBs: {os.path.abspath(args.dir)}")
    print("Press Ctrl+C to stop.")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server...")
        server.server_close()


if __name__ == "__main__":
    main()
