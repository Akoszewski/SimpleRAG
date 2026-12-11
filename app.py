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
from openai import OpenAIError
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse
from werkzeug.exceptions import HTTPException

from chunking import split_source
from ingest import article_documents, pdf_documents
from limits import (
    CHUNK_OVERLAP, CHUNK_SIZE, DEFAULT_SPLIT_METHOD, INPUT_FRAMING_TOKENS, INPUT_TOKENS,
    MAX_OVERLAP_DIVISOR, PDF_BYTES, PREVIEW_CHUNKS, QUESTION_BODY_BYTES, QUESTION_CHARS,
    RETRIEVED_CHUNKS, SOURCE_BODY_BYTES, SOURCES_PER_WORKSPACE, SOURCE_TEXT_CHARS, SPLIT_METHODS, URL_CHARS,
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
        return error("The request is too large.", 413)
    return error("Invalid request.", exc.code)


@app.errorhandler(Exception)
def internal_error(exc):
    app.logger.error("RAG request failed: %s", type(exc).__name__)
    return error("The service is temporarily unavailable.", 503)


@app.get("/api/quota")
def get_quota():
    return jsonify(
        **quota()[0], model=MODEL, configured=model_client() is not None,
        chunking={"chunkSize": CHUNK_SIZE, "chunkOverlap": CHUNK_OVERLAP,
                  "maxOverlapDivisor": MAX_OVERLAP_DIVISOR,
                  "splitMethods": SPLIT_METHODS, "defaultSplitMethod": DEFAULT_SPLIT_METHOD},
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
        return error("Refresh the page to start a session.")
    upload = request.files.get("pdf")
    url = request.form.get("url", "").strip()
    if bool(upload) == bool(url) or len(url) > URL_CHARS:
        return error("Choose one PDF or enter an article URL.")
    method = request.form.get("splitMethod", DEFAULT_SPLIT_METHOD)
    if method not in SPLIT_METHODS:
        return error("Choose a supported split method.")
    action = request.form.get("action", "add")
    if action not in ("add", "preview"):
        return error("Choose a supported source action.")
    try:
        chunk_size = int(request.form.get("chunkSize", CHUNK_SIZE["default"]))
        chunk_overlap = int(request.form.get("chunkOverlap", CHUNK_OVERLAP["default"]))
    except ValueError:
        return error("Chunk size and overlap must be whole numbers.")
    if not CHUNK_SIZE["min"] <= chunk_size <= CHUNK_SIZE["max"]:
        return error(f"Chunk size must be {CHUNK_SIZE['min']}–{CHUNK_SIZE['max']} characters.")
    max_overlap = min(CHUNK_OVERLAP["max"], chunk_size // MAX_OVERLAP_DIVISOR)
    if not CHUNK_OVERLAP["min"] <= chunk_overlap <= max_overlap:
        return error(f"Overlap must be {CHUNK_OVERLAP['min']}–{max_overlap} characters for this chunk size.")
    try:
        documents = pdf_documents(upload) if upload else article_documents(url)
    except ValueError as exc:
        return error(str(exc))
    if action == "preview":
        chunks = split_source(documents, chunk_size, chunk_overlap, method)
        examples = []
        for chunk in chunks[:PREVIEW_CHUNKS]:
            overlap = chunk.metadata["overlap_chars"]
            examples.append({
                "overlap": chunk.page_content[:overlap], "text": chunk.page_content[overlap:],
                "page": chunk.metadata.get("page"),
            })
        return jsonify(count=len(chunks), examples=examples, truncated=bool(documents[0].metadata.get("truncated")))
    store = vector_store()
    digest = hashlib.sha256(json.dumps(
        [(doc.page_content, doc.metadata.get("url")) for doc in documents], ensure_ascii=False
    ).encode()).hexdigest()
    source_id = uuid.uuid5(uuid.UUID(workspace), digest).hex
    existing = store.client.count(COLLECTION, count_filter=scope_filter(workspace, source_id=source_id))
    if existing.count:
        return jsonify(message="This source has already been added.")
    count = store.client.count(COLLECTION, count_filter=scope_filter(workspace, first=True))
    if count.count >= SOURCES_PER_WORKSPACE:
        return error(f"You can add up to {SOURCES_PER_WORKSPACE} sources.", 409)
    chunks = split_source(documents, chunk_size, chunk_overlap, method)
    for index, chunk in enumerate(chunks):
        chunk.metadata.update(workspace=workspace, source_id=source_id, first=index == 0)
    ids = [str(uuid.uuid5(uuid.UUID(source_id), str(index))) for index in range(len(chunks))]
    store.add_documents(chunks, ids=ids, batch_size=len(chunks))
    if documents[0].metadata.get("truncated"):
        return jsonify(message=f"Article added. Only the first {SOURCE_TEXT_CHARS:,} characters were indexed."), 201
    return jsonify(message="Source added."), 201


@app.delete("/api/sources/<source_id>")
def delete_source(source_id):
    workspace = workspace_id()
    if not workspace:
        return error("Refresh the page to start a session.")
    try:
        source_id = uuid.UUID(source_id).hex
    except ValueError:
        return error("Invalid source ID.")
    vector_store().client.delete(
        COLLECTION,
        points_selector=scope_filter(workspace, source_id=source_id),
        wait=True,
    )
    return "", 204


def build_prompt(question, scored_documents):
    prefix = f"Question: {question}\nSource excerpts (JSON):\n"
    budget = INPUT_TOKENS - INPUT_FRAMING_TOKENS - len(INSTRUCTIONS.encode("utf-8"))
    fragments = []
    sources = []
    for doc, score in scored_documents:
        source = {"number": len(sources) + 1, "score": score, **source_details(doc.metadata)}
        fragment = {"number": source["number"], "text": doc.page_content}
        candidate = prefix + json.dumps([*fragments, fragment], ensure_ascii=False)
        # One byte per token is a conservative bound for byte-level BPE.
        if len(candidate.encode("utf-8")) <= budget:
            fragments.append(fragment)
            sources.append({**source, "text": doc.page_content})
    return prefix + json.dumps(fragments, ensure_ascii=False), sources


@app.post("/api/ask")
def ask():
    request.max_content_length = QUESTION_BODY_BYTES
    payload = request.get_json(silent=True)
    question = payload.get("question") if isinstance(payload, dict) else None
    if not isinstance(question, str) or not question.strip():
        return error("Enter a question.")
    try:
        question_size = len(question.encode("utf-16-le")) // 2
    except UnicodeEncodeError:
        return error("The question contains invalid characters.")
    if question_size > QUESTION_CHARS:
        return error(f"The question must be {QUESTION_CHARS} characters or fewer.", 413)
    client = model_client()
    if client is None:
        return error("The model API key is missing on the server.", 503)
    workspace = workspace_id()
    if not workspace:
        return error("Add a PDF or article before asking a question.")
    if not quota()[0]["remaining"]:
        return error("The daily quota has been used up. It resets at midnight (Warsaw time).", 429)
    question = question.strip()
    docs = vector_store().similarity_search_with_score(question, k=RETRIEVED_CHUNKS, filter=scope_filter(workspace))
    if not docs:
        return error("Add a PDF or article before asking a question.")
    prompt, sources = build_prompt(question, docs)
    if not sources:
        return error("The question and source excerpts exceed the model's input limit.", 413)
    usage, accepted = quota(reserve=True)
    if not accepted:
        return error("The daily quota has been used up. It resets at midnight (Warsaw time).", 429, **usage)
    try:
        answer = generate_answer(client, prompt)
    except OpenAIError as exc:
        app.logger.warning("Model request failed (%s, HTTP %s)", type(exc).__name__, getattr(exc, "status_code", None))
        return error("The model did not return an answer. Try again later.", 502, **usage)
    if not answer:
        return error("The model returned an empty answer.", 502, **usage)
    return jsonify(answer=answer, sources=sources, **usage)
