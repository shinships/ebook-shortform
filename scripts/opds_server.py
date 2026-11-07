#!/usr/bin/env python3
"""
OPDS 1.2 Acquisition Feed Server for Hearo (ebook-shortform).
Serves EPUB ebooks directly to KOReader (Kindle, Kobo, Android) over local Wi-Fi.
"""

import os
import sys
import argparse
import datetime
import html
import mimetypes
import urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler
import zipfile
import xml.etree.ElementTree as ET

# Default settings
DEFAULT_PORT = 8088
DEFAULT_HOST = "127.0.0.1"

def load_auth_token():
    p = os.path.expanduser("~/.config/kindle-remote/token")
    if os.path.exists(p):
        try:
            tok = open(p).read().strip()
            if tok:
                return tok
        except Exception:
            pass
    raise RuntimeError("Missing or empty auth token in ~/.config/kindle-remote/token")

AUTH_TOKEN = load_auth_token()
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_OUTPUT_DIR = os.path.join(PROJECT_DIR, "output")

# In-memory metadata cache keyed by (file_path, mtime)
METADATA_CACHE = {}


def extract_epub_metadata(file_path):
    """
    Extract title, author, description, and cover from an EPUB file.
    Cached by mtime.
    """
    mtime = os.path.getmtime(file_path)
    cache_key = (file_path, mtime)
    if cache_key in METADATA_CACHE:
        return METADATA_CACHE[cache_key]

    meta = {
        "title": os.path.splitext(os.path.basename(file_path))[0].replace("_", " "),
        "author": "Hearo Shortform",
        "summary": "Ebook tóm tắt / dịch thuật từ Hearo",
        "cover_path": None,
        "updated": datetime.datetime.fromtimestamp(mtime, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "filesize": os.path.getsize(file_path)
    }

    try:
        with zipfile.ZipFile(file_path, 'r') as z:
            # 1. Parse container.xml to find OPF path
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

            # Namespaces
            ns = {
                "dc": "http://purl.org/dc/elements/1.1/",
                "opf": "http://www.idpf.org/2007/opf"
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

            # Find cover image
            # Try meta name="cover"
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
    except Exception as e:
        # Graceful fallback to default file metadata
        pass

    METADATA_CACHE[cache_key] = meta
    return meta


class OPDSRequestHandler(BaseHTTPRequestHandler):
    output_dir = DEFAULT_OUTPUT_DIR

    def do_HEAD(self):
        # Handle HEAD requests identically to GET but without sending body
        self.do_GET(head_only=True)

    def do_GET(self, head_only=False):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/")
        if not path:
            path = "/"

        # Kiểm tra token nếu truy cập qua tên miền công khai (Cloudflare Tunnel)
        host_hdr = self.headers.get("Host", "").lower()
        is_local = "192.168." in host_hdr or "localhost" in host_hdr or "127.0.0.1" in host_hdr or not host_hdr
        qs = urllib.parse.parse_qs(parsed.query or "")
        token = qs.get("token", [""])[0] or qs.get("key", [""])[0]
        if not is_local and token != AUTH_TOKEN:
            self.send_response(403)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            if not head_only:
                self.wfile.write(b"403 Forbidden: Invalid or missing token")
            return

        if path in ("/", "/opds", "/opds/catalog.xml"):
            self.handle_opds_feed(head_only=head_only, token=token)
        elif path.startswith("/download/"):
            filename = urllib.parse.unquote(path[len("/download/"):])
            self.handle_download(filename, head_only=head_only)
        elif path.startswith("/cover/"):
            filename = urllib.parse.unquote(path[len("/cover/"):])
            self.handle_cover(filename, head_only=head_only)
        else:
            self.send_error(404, "Not Found")

    def handle_opds_feed(self, head_only=False, token=""):
        books = []
        if os.path.exists(self.output_dir):
            for fname in sorted(os.listdir(self.output_dir)):
                full_path = os.path.join(self.output_dir, fname)
                # Skip symlinks and non-epub files
                if os.path.islink(full_path):
                    continue
                if not fname.lower().endswith(".epub"):
                    continue
                if not os.path.isfile(full_path):
                    continue

                meta = extract_epub_metadata(full_path)
                books.append((fname, meta))

        now_str = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        host_header = self.headers.get("Host", f"localhost:{DEFAULT_PORT}")
        token_param = f"?token={urllib.parse.quote(token)}" if token else ""

        xml_lines = [
            '<?xml version="1.0" encoding="utf-8"?>',
            '<feed xmlns="http://www.w3.org/2005/Atom"',
            '      xmlns:dc="http://purl.org/dc/elements/1.1/"',
            '      xmlns:opds="http://opds-spec.org/2010/catalog">',
            f'  <id>urn:hearo:opds:catalog</id>',
            f'  <title>Hearo Ebook Library</title>',
            f'  <updated>{now_str}</updated>',
            f'  <author><name>Hearo Shortform</name></author>',
            f'  <link rel="self" href="/opds{token_param}" type="application/atom+xml;profile=opds-catalog;kind=acquisition"/>',
            f'  <link rel="start" href="/opds{token_param}" type="application/atom+xml;profile=opds-catalog;kind=acquisition"/>',
        ]

        for fname, meta in books:
            encoded_fname = urllib.parse.quote(fname)
            entry_id = f"urn:hearo:epub:{encoded_fname}"
            title_escaped = html.escape(meta["title"])
            author_escaped = html.escape(meta["author"])
            summary_escaped = html.escape(meta["summary"][:300])
            filesize = meta["filesize"]

            xml_lines.append('  <entry>')
            xml_lines.append(f'    <title>{title_escaped}</title>')
            xml_lines.append(f'    <id>{entry_id}</id>')
            xml_lines.append(f'    <updated>{meta["updated"]}</updated>')
            xml_lines.append(f'    <author><name>{author_escaped}</name></author>')
            xml_lines.append(f'    <summary>{summary_escaped}</summary>')
            xml_lines.append(f'    <link rel="http://opds-spec.org/acquisition"')
            xml_lines.append(f'          href="/download/{encoded_fname}{token_param}"')
            xml_lines.append(f'          type="application/epub+zip"')
            xml_lines.append(f'          length="{filesize}"/>')

            if meta.get("cover_path"):
                xml_lines.append(f'    <link rel="http://opds-spec.org/image"')
                xml_lines.append(f'          href="/cover/{encoded_fname}{token_param}"')
                mime = mimetypes.guess_type(meta["cover_path"])[0] or "image/jpeg"
                xml_lines.append(f'          type="{mime}"/>')

            xml_lines.append('  </entry>')

        xml_lines.append('</feed>')
        body = "\n".join(xml_lines).encode("utf-8")

        self.send_response(200)
        self.send_header("Content-Type", "application/atom+xml;profile=opds-catalog;kind=acquisition; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def handle_download(self, filename, head_only=False):
        # Security sanitization
        safe_fname = os.path.basename(filename)
        full_path = os.path.join(self.output_dir, safe_fname)

        if not safe_fname.lower().endswith(".epub") or not os.path.isfile(full_path) or os.path.islink(full_path):
            self.send_error(404, "File Not Found")
            return

        filesize = os.path.getsize(full_path)
        self.send_response(200)
        self.send_header("Content-Type", "application/epub+zip")
        self.send_header("Content-Length", str(filesize))
        self.send_header("Content-Disposition", f'attachment; filename="{safe_fname}"')
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

        if not head_only:
            with open(full_path, "rb") as f:
                while chunk := f.read(65536):
                    self.wfile.write(chunk)

    def handle_cover(self, filename, head_only=False):
        safe_fname = os.path.basename(filename)
        full_path = os.path.join(self.output_dir, safe_fname)

        if not safe_fname.lower().endswith(".epub") or not os.path.isfile(full_path) or os.path.islink(full_path):
            self.send_error(404, "File Not Found")
            return

        meta = extract_epub_metadata(full_path)
        cover_path = meta.get("cover_path")
        if not cover_path:
            self.send_error(404, "No Cover Image")
            return

        try:
            with zipfile.ZipFile(full_path, 'r') as z:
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
        # Minimal logging to stdout
        sys.stdout.write(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] {self.address_string()} - {format % args}\n")
        sys.stdout.flush()


def main():
    parser = argparse.ArgumentParser(description="Hearo OPDS Acquisition Server for KOReader")
    parser.add_argument("--dir", default=DEFAULT_OUTPUT_DIR, help=f"Directory holding .epub files (default: {DEFAULT_OUTPUT_DIR})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Port to listen on (default: {DEFAULT_PORT})")
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"Host address to bind (default: {DEFAULT_HOST})")

    args = parser.parse_args()

    if not os.path.isdir(args.dir):
        print(f"Warning: directory '{args.dir}' does not exist yet. Creating it...")
        os.makedirs(args.dir, exist_ok=True)

    OPDSRequestHandler.output_dir = os.path.abspath(args.dir)

    server = HTTPServer((args.host, args.port), OPDSRequestHandler)
    print(f" Hearo OPDS Server running at http://{args.host}:{args.port}/opds")
    print(f" Serving EPUBs from: {OPDSRequestHandler.output_dir}")
    print(f" KOReader Catalog URL: http://<LAN_IP>:{args.port}/opds")
    print("Press Ctrl+C to stop.")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server...")
        server.server_close()


if __name__ == "__main__":
    main()
