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


def pdf_documents(upload):
    raw = upload.read(PDF_BYTES + 1)
    if len(raw) > PDF_BYTES:
        raise ValueError(f"PDF może mieć maksymalnie {PDF_BYTES / (1024 * 1024):g} MB.")
    if not raw.startswith(b"%PDF-"):
        raise ValueError("Wybierz prawidłowy plik PDF.")
    try:
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted or len(reader.pages) > PDF_PAGES:
            raise ValueError(f"PDF musi być odblokowany i mieć maksymalnie {PDF_PAGES} stron.")
        title = re.split(r"[/\\]", upload.filename)[-1][:200]
        documents = []
        size = 0
        for number, page in enumerate(reader.pages, 1):
            content = (page.extract_text() or "").strip()
            size += len(content)
            if size > SOURCE_TEXT_CHARS:
                raise ValueError(f"PDF może zawierać maksymalnie {SOURCE_TEXT_CHARS} znaków tekstu.")
            if content:
                documents.append(Document(page_content=content, metadata={"title": title, "page": number}))
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Nie udało się odczytać tego pliku PDF.") from exc
    if not documents:
        raise ValueError("PDF nie zawiera tekstu do odczytania. Skany wymagają OCR.")
    return documents


def public_endpoint(url):
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
        raise ValueError("Podaj publiczny adres HTTP lub HTTPS.")
    port = 443 if parsed.scheme == "https" else 80
    if parsed.port not in (None, port):
        raise ValueError("Podaj adres na standardowym porcie HTTP lub HTTPS.")
    host = parsed.hostname.encode("idna").decode("ascii").rstrip(".")
    addresses = [
        item[4][0] for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ]
    for address in addresses:
        ip = ipaddress.ip_address(address)
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            raise ValueError("Adres musi prowadzić do publicznego serwera.")
    return parsed, host, port, addresses[0]


def fetch_article(url):
    deadline = time.monotonic() + 15
    for _ in range(5):
        parsed, host, port, address = public_endpoint(url)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("Przekroczono czas pobierania artykułu.")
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
                headers={"Host": f"[{host}]" if ":" in host else host, "Accept-Encoding": "identity"},
            )
            if response.status in (301, 302, 303, 307, 308) and response.headers.get("Location"):
                url = urljoin(url, response.headers["Location"])
                if len(url) > URL_CHARS:
                    raise ValueError("Adres przekierowania jest zbyt długi.")
                continue
            content_type = response.headers.get("Content-Type", "").split(";")[0].lower()
            if response.status != 200 or content_type not in ("text/html", "application/xhtml+xml"):
                raise ValueError("Podany adres nie zwrócił strony HTML.")
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise ValueError("Serwer zwrócił nieobsługiwane kodowanie.")
            body = bytearray()
            for chunk in response.stream(8192, decode_content=False):
                body.extend(chunk)
                if len(body) > ARTICLE_HTML_BYTES or time.monotonic() > deadline:
                    raise ValueError("Artykuł jest zbyt duży lub pobiera się zbyt długo.")
            return url, bytes(body)
        finally:
            pool.close()
    raise ValueError("Artykuł przekierowuje zbyt wiele razy.")


def article_documents(url):
    try:
        final_url, html = fetch_article(url)
        article = trafilatura.bare_extraction(html, url=final_url, include_comments=False)
    except (OSError, UnicodeError, urllib3.exceptions.HTTPError) as exc:
        raise ValueError("Nie udało się pobrać artykułu z tego adresu.") from exc
    if not article or not article.text or not article.text.strip():
        raise ValueError("Nie udało się wyodrębnić treści artykułu.")
    if len(article.text) > SOURCE_TEXT_CHARS:
        raise ValueError(f"Artykuł może zawierać maksymalnie {SOURCE_TEXT_CHARS} znaków tekstu.")
    return [Document(
        page_content=article.text,
        metadata={"title": (article.title or urlsplit(final_url).hostname)[:200], "url": final_url},
    )]
