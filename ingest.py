import io
import ipaddress
import re
import socket
import time
from urllib.parse import quote, urljoin, urlsplit

import trafilatura
import urllib3
from langchain_core.documents import Document
from pypdf import PdfReader

from limits import ARTICLE_HTML_BYTES, PDF_BYTES, PDF_PAGES, SOURCE_TEXT_CHARS, URL_CHARS

ARTICLE_USER_AGENT = "SimpleRAGBot/1.0 (https://aksolutions.com.pl/rag/)"


def pdf_documents(upload):
    raw = upload.read(PDF_BYTES + 1)
    if len(raw) > PDF_BYTES:
        raise ValueError(f"The PDF must be {PDF_BYTES / (1024 * 1024):g} MB or smaller.")
    if not raw.startswith(b"%PDF-"):
        raise ValueError("Choose a valid PDF file.")
    try:
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted or len(reader.pages) > PDF_PAGES:
            raise ValueError(f"The PDF must be unlocked and have at most {PDF_PAGES} pages.")
        title = re.split(r"[/\\]", upload.filename)[-1][:200]
        documents = []
        size = 0
        for number, page in enumerate(reader.pages, 1):
            content = (page.extract_text() or "").strip()
            size += len(content)
            if size > SOURCE_TEXT_CHARS:
                raise ValueError(f"The PDF can contain up to {SOURCE_TEXT_CHARS} characters of text.")
            if content:
                documents.append(Document(page_content=content, metadata={"title": title, "page": number}))
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Could not read the PDF.") from exc
    if not documents:
        raise ValueError("The PDF contains no readable text. Scanned pages require OCR.")
    return documents


def public_endpoint(url):
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
        raise ValueError("Enter a public HTTP or HTTPS URL.")
    port = 443 if parsed.scheme == "https" else 80
    if parsed.port not in (None, port):
        raise ValueError("Use the standard HTTP or HTTPS port.")
    host = parsed.hostname.encode("idna").decode("ascii").rstrip(".")
    addresses = [
        item[4][0] for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ]
    for address in addresses:
        ip = ipaddress.ip_address(address)
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            raise ValueError("The URL must point to a public server.")
    return parsed, host, port, addresses[0]


def fetch_article(url):
    deadline = time.monotonic() + 15
    for _ in range(5):
        parsed, host, port, address = public_endpoint(url)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("The article download timed out.")
        pool_options = {
            "port": port,
            "timeout": urllib3.Timeout(connect=min(4, remaining), read=min(5, remaining)),
            "retries": False,
        }
        if parsed.scheme == "https":
            pool = urllib3.HTTPSConnectionPool(address, server_hostname=host, assert_hostname=host, **pool_options)
        else:
            pool = urllib3.HTTPConnectionPool(address, **pool_options)
        path = quote(parsed.path or "/", safe="/%:@!$&'()*+,;=")
        if parsed.query:
            path += "?" + quote(parsed.query, safe="/%?:@!$&'()*+,;=")
        try:
            response = pool.request(
                "GET", path, redirect=False, preload_content=False,
                headers={
                    "Host": f"[{host}]" if ":" in host else host,
                    "User-Agent": ARTICLE_USER_AGENT,
                    "Accept": "text/html, application/xhtml+xml",
                    "Accept-Encoding": "identity",
                },
            )
            if response.status in (301, 302, 303, 307, 308) and response.headers.get("Location"):
                url = urljoin(url, response.headers["Location"])
                if len(url) > URL_CHARS:
                    raise ValueError("The redirect URL is too long.")
                continue
            if response.status != 200:
                raise ValueError(f"The website returned HTTP {response.status} while fetching the article.")
            content_type = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if content_type not in ("text/html", "application/xhtml+xml"):
                raise ValueError("The URL did not return an HTML page.")
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise ValueError("The server returned an unsupported encoding.")
            body = bytearray()
            for chunk in response.stream(8192, decode_content=False):
                body.extend(chunk)
                if len(body) > ARTICLE_HTML_BYTES or time.monotonic() > deadline:
                    raise ValueError("The article is too large or takes too long to download.")
            return url, bytes(body)
        finally:
            pool.close()
    raise ValueError("The article URL redirected too many times.")


def article_documents(url):
    try:
        final_url, html = fetch_article(url)
        article = trafilatura.bare_extraction(html, url=final_url, include_comments=False)
    except (OSError, UnicodeError, urllib3.exceptions.HTTPError) as exc:
        raise ValueError("Could not download the article from this URL.") from exc
    if not article or not article.text or not article.text.strip():
        raise ValueError("Could not extract the article text.")
    if len(article.text) > SOURCE_TEXT_CHARS:
        raise ValueError(f"The article can contain up to {SOURCE_TEXT_CHARS} characters of text.")
    return [Document(
        page_content=article.text,
        metadata={"title": (article.title or urlsplit(final_url).hostname)[:200], "url": final_url},
    )]
