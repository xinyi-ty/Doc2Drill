"""Multi-format document parsing and heading-aware chunking."""

import re
from dataclasses import dataclass
from io import BytesIO

import docx
import pymupdf
from pptx import Presentation

from doc2drill.exceptions import InvalidInputError

HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$")


@dataclass(frozen=True)
class DocumentChunkData:
    """Single parsed and chunked slice of a document."""

    chunk_index: int
    heading_path: str
    content_text: str
    char_count: int


def _normalize_text(text: str) -> str:
    """Collapse excessive blank lines while preserving markdown structure."""
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").splitlines()]
    cleaned: list[str] = []
    blank_run = 0
    for line in lines:
        if not line.strip():
            blank_run += 1
            if blank_run <= 2:
                cleaned.append("")
        else:
            blank_run = 0
            cleaned.append(line)
    return "\n".join(cleaned).strip()


def _parse_pdf(raw_bytes: bytes) -> str:
    parts: list[str] = []
    with pymupdf.open(stream=raw_bytes, filetype="pdf") as doc:
        for page_idx, page in enumerate(doc, start=1):
            text = page.get_text("text").strip()
            if text:
                parts.append(f"## Page {page_idx}\n{text}")
    return _normalize_text("\n\n".join(parts))


def _parse_docx(raw_bytes: bytes) -> str:
    document = docx.Document(BytesIO(raw_bytes))
    parts: list[str] = []
    for para in document.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style_name = (para.style.name or "").lower() if para.style else ""
        if "heading 1" in style_name or style_name == "title":
            parts.append(f"# {text}")
        elif "heading 2" in style_name:
            parts.append(f"## {text}")
        elif "heading 3" in style_name:
            parts.append(f"### {text}")
        else:
            parts.append(text)

    for table in document.tables:
        rows_md: list[str] = []
        for r_idx, row in enumerate(table.rows):
            cells = [c.text.strip().replace("\n", " ") for c in row.cells]
            rows_md.append("| " + " | ".join(cells) + " |")
            if r_idx == 0:
                rows_md.append("| " + " | ".join("---" for _ in cells) + " |")
        if rows_md:
            parts.append("\n".join(rows_md))

    return _normalize_text("\n\n".join(parts))


def _parse_pptx(raw_bytes: bytes) -> str:
    prs = Presentation(BytesIO(raw_bytes))
    parts: list[str] = []
    for idx, slide in enumerate(prs.slides, start=1):
        title_text = ""
        body_lines: list[str] = []
        if slide.shapes.title and slide.shapes.title.text:
            title_text = slide.shapes.title.text.strip()
        for shape in slide.shapes:
            if not getattr(shape, "has_text_frame", False):
                continue
            if slide.shapes.title and shape == slide.shapes.title:
                continue
            text = shape.text_frame.text.strip()
            if text:
                body_lines.append(text)
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                body_lines.append(f"[备注] {notes}")
        header = f"## Slide {idx}: {title_text}" if title_text else f"## Slide {idx}"
        if body_lines:
            parts.append(f"{header}\n" + "\n".join(body_lines))
        elif title_text:
            parts.append(header)
    return _normalize_text("\n\n".join(parts))


def parse_document(filename: str, raw_bytes: bytes) -> str:
    """Extract normalized plain/markdown text from txt, md, pdf, docx, or pptx."""
    lower = filename.lower()
    if lower.endswith((".txt", ".md")):
        try:
            return _normalize_text(raw_bytes.decode("utf-8-sig"))
        except UnicodeDecodeError as exc:
            raise InvalidInputError(f"文件 {filename} 编码需为 UTF-8") from exc
    try:
        if lower.endswith(".pdf"):
            return _parse_pdf(raw_bytes)
        if lower.endswith(".docx"):
            return _parse_docx(raw_bytes)
        if lower.endswith(".pptx"):
            return _parse_pptx(raw_bytes)
    except Exception as exc:
        raise InvalidInputError(f"解析文件 {filename} 失败，请确认文件格式有效且未损坏") from exc
    raise InvalidInputError(f"不支持的文件格式: {filename}")


def chunk_document(
    text: str, chunk_size: int = 4000, overlap: int = 300
) -> list[DocumentChunkData]:
    """Split text into heading-aware chunks within chunk_size."""
    if not text.strip():
        return []

    sections: list[tuple[str, str]] = []
    heading_stack: list[tuple[int, str]] = []
    current_lines: list[str] = []

    for line in text.splitlines():
        m = HEADING_RE.match(line.strip())
        if m:
            if current_lines:
                path = " > ".join(h for _, h in heading_stack)
                sections.append((path, "\n".join(current_lines).strip()))
                current_lines = []
            level = len(m.group(1))
            title = m.group(2).strip()
            heading_stack = [(lv, h) for lv, h in heading_stack if lv < level]
            heading_stack.append((level, title))
            current_lines.append(line)
        else:
            current_lines.append(line)

    if current_lines:
        path = " > ".join(h for _, h in heading_stack)
        sections.append((path, "\n".join(current_lines).strip()))

    chunks: list[DocumentChunkData] = []
    buffer_text = ""
    buffer_path = ""

    def _flush_buffer() -> None:
        nonlocal buffer_text, buffer_path
        cleaned = buffer_text.strip()
        if cleaned:
            chunks.append(
                DocumentChunkData(
                    chunk_index=len(chunks),
                    heading_path=buffer_path,
                    content_text=cleaned,
                    char_count=len(cleaned),
                )
            )
        buffer_text = ""
        buffer_path = ""

    for path, sec_text in sections:
        if not sec_text:
            continue
        if len(sec_text) > chunk_size:
            _flush_buffer()
            start = 0
            step = max(1, chunk_size - overlap)
            while start < len(sec_text):
                piece = sec_text[start : start + chunk_size].strip()
                if piece:
                    chunks.append(
                        DocumentChunkData(
                            chunk_index=len(chunks),
                            heading_path=path,
                            content_text=piece,
                            char_count=len(piece),
                        )
                    )
                if start + chunk_size >= len(sec_text):
                    break
                start += step
        elif len(buffer_text) + len(sec_text) + 2 <= chunk_size:
            if not buffer_text:
                buffer_path = path
            elif path and path not in buffer_path:
                buffer_path = f"{buffer_path} | {path}"
            buffer_text = f"{buffer_text}\n\n{sec_text}" if buffer_text else sec_text
        else:
            _flush_buffer()
            buffer_path = path
            buffer_text = sec_text

    _flush_buffer()
    return chunks
