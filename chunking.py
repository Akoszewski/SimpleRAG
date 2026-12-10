from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter


def fixed_windows(document, size, overlap):
    text = document.page_content
    for start in range(0, max(1, len(text) - overlap), size - overlap):
        yield Document(page_content=text[start:start + size], metadata={
            **document.metadata, "start_index": start,
        })


def split_source(documents, size, overlap, method):
    splitter_options = {"chunk_size": size, "chunk_overlap": overlap, "add_start_index": True}
    if method == "sentences":
        splitter_options.update(
            separators=[r"(?<=[.!?…])\s+", r"\n+", r"\s+", ""], is_separator_regex=True,
        )
    splitter = None if method == "fixed" else RecursiveCharacterTextSplitter(**splitter_options)
    chunks = []
    for document in documents:
        previous_end = 0
        parts = fixed_windows(document, size, overlap) if splitter is None else splitter.split_documents([document])
        for part in parts:
            start = part.metadata.pop("start_index")
            part.metadata["overlap_chars"] = (
                min(overlap, len(part.page_content), max(0, previous_end - start)) if start >= 0 else 0
            )
            previous_end = start + len(part.page_content) if start >= 0 else 0
            chunks.append(part)
    return chunks
