import hashlib
import json
import os
import uuid
from functools import lru_cache
from pathlib import Path

from fastembed import TextEmbedding
from flask import Flask, jsonify, request
from langchain_core.embeddings import Embeddings
from langchain_qdrant import QdrantVectorStore
from langchain_text_splitters import RecursiveCharacterTextSplitter
from openai import OpenAIError
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse
from werkzeug.exceptions import HTTPException

from ingest import article_documents, pdf_documents
from limits import (
    INPUT_FRAMING_TOKENS, INPUT_TOKENS, PDF_BYTES, QUESTION_BODY_BYTES, QUESTION_CHARS,
    RETRIEVED_CHUNKS, SOURCE_BODY_BYTES, SOURCES_PER_WORKSPACE, SOURCE_TEXT_CHARS, URL_CHARS,
)
from model import INSTRUCTIONS, MODEL, generate_answer, model_client
from quota import quota

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = SOURCE_BODY_BYTES
COLLECTION = "rag_sources_v1"
EMBEDDING_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
COOKIE = "rag_workspace"


class LocalEmbeddings(Embeddings):
    def __init__(self):
        cache = Path(os.environ.get("RAG_DATA_DIR", "data")) / "embeddings"
        self.model = TextEmbedding(EMBEDDING_MODEL, cache_dir=str(cache), threads=2)

    def embed_documents(self, texts):
        return [vector.tolist() for vector in self.model.embed(texts)]

    def embed_query(self, text):
        return self.embed_documents([text])[0]


@lru_cache(maxsize=1)
def vector_store():
    client = QdrantClient(url=os.environ.get("QDRANT_URL", "http://127.0.0.1:6333"), timeout=10)
    if not client.collection_exists(COLLECTION):
        try:
            client.create_collection(
                COLLECTION, vectors_config=models.VectorParams(size=384, distance=models.Distance.COSINE)
            )
        except UnexpectedResponse:
            if not client.collection_exists(COLLECTION):
                raise
    return QdrantVectorStore(client, COLLECTION, LocalEmbeddings(), validate_collection_config=False)


def scope_filter(workspace, **fields):
    return models.Filter(must=[
        models.FieldCondition(key=f"metadata.{key}", match=models.MatchValue(value=value))
        for key, value in {"workspace": workspace, **fields}.items()
    ])


def workspace_id():
    try:
        return uuid.UUID(request.cookies.get(COOKIE, "")).hex
    except ValueError:
        return None


def source_details(metadata):
    return {key: metadata[key] for key in ("title", "url", "page") if key in metadata}


def error(message, status=400, **extra):
    return jsonify(error=message, **extra), status


@app.after_request
def no_cache(response):
    response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(HTTPException)
def http_error(exc):
    if exc.code == 413:
        return error("Żądanie przekracza dozwolony rozmiar.", 413)
    return error("Nieprawidłowe żądanie.", exc.code)


@app.errorhandler(Exception)
def internal_error(exc):
    app.logger.error("RAG request failed: %s", type(exc).__name__)
    return error("Usługa jest chwilowo niedostępna.", 503)


@app.get("/api/quota")
def get_quota():
    return jsonify(
        **quota()[0], model=MODEL, configured=model_client() is not None,
        limits={"questionChars": QUESTION_CHARS, "pdfBytes": PDF_BYTES,
                "sourceTextChars": SOURCE_TEXT_CHARS, "urlChars": URL_CHARS},
    )


@app.get("/api/sources")
def get_sources():
    workspace = workspace_id()
    if not workspace:
        response = jsonify(sources=[])
        response.set_cookie(
            COOKIE, uuid.uuid4().hex, max_age=365 * 86400, httponly=True,
            secure=os.environ.get("RAG_SECURE_COOKIE") == "1", samesite="Lax", path="/rag",
        )
        return response
    records, _ = vector_store().client.scroll(
        COLLECTION, scroll_filter=scope_filter(workspace, first=True),
        limit=SOURCES_PER_WORKSPACE, with_payload=True, with_vectors=False,
    )
    return jsonify(sources=[
        {"id": point.payload["metadata"]["source_id"],
         **source_details(point.payload["metadata"])}
        for point in records
    ])


@app.post("/api/sources")
def add_source():
    workspace = workspace_id()
    if not workspace:
        return error("Odśwież stronę, aby rozpocząć sesję.")
    upload = request.files.get("pdf")
    url = request.form.get("url", "").strip()
    if bool(upload) == bool(url) or len(url) > URL_CHARS:
        return error("Wybierz jeden PDF albo podaj adres artykułu.")
    try:
        documents = pdf_documents(upload) if upload else article_documents(url)
    except ValueError as exc:
        return error(str(exc))
    store = vector_store()
    digest = hashlib.sha256(json.dumps(
        [(doc.page_content, doc.metadata.get("url")) for doc in documents], ensure_ascii=False
    ).encode()).hexdigest()
    source_id = uuid.uuid5(uuid.UUID(workspace), digest).hex
    existing = store.client.count(COLLECTION, count_filter=scope_filter(workspace, source_id=source_id))
    if existing.count:
        return jsonify(message="To źródło jest już w zestawie.")
    count = store.client.count(COLLECTION, count_filter=scope_filter(workspace, first=True))
    if count.count >= SOURCES_PER_WORKSPACE:
        return error(f"Zestaw może zawierać maksymalnie {SOURCES_PER_WORKSPACE} źródeł.", 409)
    chunks = RecursiveCharacterTextSplitter(chunk_size=500, chunk_overlap=80).split_documents(documents)
    for index, chunk in enumerate(chunks):
        chunk.metadata.update(workspace=workspace, source_id=source_id, first=index == 0)
    ids = [str(uuid.uuid5(uuid.UUID(source_id), str(index))) for index in range(len(chunks))]
    store.add_documents(chunks, ids=ids, batch_size=len(chunks))
    return jsonify(message="Dodano źródło."), 201


def build_prompt(question, documents):
    prefix = f"Pytanie: {question}\nFragmenty źródeł (JSON):\n"
    budget = INPUT_TOKENS - INPUT_FRAMING_TOKENS - len(INSTRUCTIONS.encode("utf-8"))
    fragments = []
    sources = []
    for doc in documents:
        source = {"number": len(sources) + 1, **source_details(doc.metadata)}
        fragment = {"number": source["number"], "text": doc.page_content}
        candidate = prefix + json.dumps([*fragments, fragment], ensure_ascii=False)
        # One byte per token is a conservative bound for byte-level BPE.
        if len(candidate.encode("utf-8")) <= budget:
            fragments.append(fragment)
            sources.append(source)
    return prefix + json.dumps(fragments, ensure_ascii=False), sources


@app.post("/api/ask")
def ask():
    request.max_content_length = QUESTION_BODY_BYTES
    payload = request.get_json(silent=True)
    question = payload.get("question") if isinstance(payload, dict) else None
    if not isinstance(question, str) or not question.strip():
        return error("Wpisz pytanie.")
    try:
        question_size = len(question.encode("utf-16-le")) // 2
    except UnicodeEncodeError:
        return error("Pytanie zawiera nieprawidłowe znaki.")
    if question_size > QUESTION_CHARS:
        return error(f"Pytanie może mieć maksymalnie {QUESTION_CHARS} znaków.", 413)
    client = model_client()
    if client is None:
        return error("Na serwerze brakuje klucza API modelu.", 503)
    workspace = workspace_id()
    if not workspace:
        return error("Dodaj PDF lub artykuł przed wysłaniem pytania.")
    if not quota()[0]["remaining"]:
        return error("Dzienny limit został wykorzystany. Odnowi się o północy.", 429)
    question = question.strip()
    docs = vector_store().similarity_search(question, k=RETRIEVED_CHUNKS, filter=scope_filter(workspace))
    if not docs:
        return error("Dodaj PDF lub artykuł przed wysłaniem pytania.")
    prompt, sources = build_prompt(question, docs)
    if not sources:
        return error("Pytanie i fragmenty źródeł przekraczają limit wejścia modelu.", 413)
    usage, accepted = quota(reserve=True)
    if not accepted:
        return error("Dzienny limit został wykorzystany. Odnowi się o północy.", 429, **usage)
    try:
        answer = generate_answer(client, prompt)
    except OpenAIError as exc:
        app.logger.warning("Model request failed (%s, HTTP %s)", type(exc).__name__, getattr(exc, "status_code", None))
        return error("Model nie zwrócił odpowiedzi. Spróbuj ponownie później.", 502, **usage)
    if not answer:
        return error("Model zwrócił pustą odpowiedź.", 502, **usage)
    return jsonify(answer=answer, sources=sources, **usage)
