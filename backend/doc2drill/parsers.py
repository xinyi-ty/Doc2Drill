"""Multi-format document parsing, embedded image OCR extraction, and heading-aware chunking."""

import hashlib
import re
import uuid
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from typing import Any, Callable, Iterator, Optional

import docx
import pymupdf
from loguru import logger
from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from rapidocr_onnxruntime import RapidOCR

from doc2drill.exceptions import InvalidInputError

HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$")
IMAGE_ANCHOR_RE = re.compile(r"\[图片\s+id=(img_[a-zA-Z0-9_]+)(?:\s*\|[^\]]*)?\]")

MIN_IMAGE_EDGE_PX = 80
MIN_IMAGE_AREA_PX = 10_000
MAX_OCR_ANCHOR_CHARS = 600
MAX_OCR_STORE_CHARS = 2000

DOCX_NS = {
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}


@dataclass(frozen=True)
class ExtractedImage:
    """Single embedded image extracted from a document with lightweight OCR context."""

    image_id: str
    image_index: int
    mime_type: str
    width: int
    height: int
    ocr_text: str
    context_hint: str
    image_bytes: bytes


@dataclass(frozen=True)
class ParsedDocumentResult:
    """Parsed markdown text together with extracted embedded images."""

    text: str
    images: list[ExtractedImage]


@dataclass(frozen=True)
class DocumentChunkData:
    """Single parsed and chunked slice of a document."""

    chunk_index: int
    heading_path: str
    content_text: str
    char_count: int


@lru_cache(maxsize=1)
def _get_ocr_engine() -> RapidOCR:
    """Lazily initialize the local CPU RapidOCR singleton."""
    return RapidOCR()


def extract_text_from_image(image_bytes: bytes) -> str:
    """Run lightweight local OCR on an image and return normalized text."""
    try:
        result, _ = _get_ocr_engine()(image_bytes)
    except Exception as exc:
        logger.warning(f"RapidOCR failed on extracted image: {exc}")
        return ""
    if not result:
        return ""
    lines = [
        str(item[1]).strip()
        for item in result
        if isinstance(item, (list, tuple)) and len(item) >= 2 and str(item[1]).strip()
    ]
    joined = re.sub(r"\s+", " ", " ".join(lines)).strip()
    return joined[:MAX_OCR_STORE_CHARS]


def extract_image_ids_from_text(text: str) -> list[str]:
    """Return unique image IDs referenced by anchor placeholders in text, preserving order."""
    seen: set[str] = set()
    ordered: list[str] = []
    for match in IMAGE_ANCHOR_RE.finditer(text or ""):
        img_id = match.group(1)
        if img_id not in seen:
            seen.add(img_id)
            ordered.append(img_id)
    return ordered


def _normalize_and_filter_image(
    raw_img_bytes: bytes,
) -> Optional[tuple[bytes, str, int, int]]:
    """Validate image dimensions, skip tiny icons, and normalize to PNG/JPEG bytes."""
    if not raw_img_bytes:
        return None
    try:
        with Image.open(BytesIO(raw_img_bytes)) as img:
            width, height = img.size
            if (
                width < MIN_IMAGE_EDGE_PX
                or height < MIN_IMAGE_EDGE_PX
                or (width * height) < MIN_IMAGE_AREA_PX
            ):
                return None
            fmt = (img.format or "").upper()
            if fmt == "PNG" and img.mode in ("RGB", "RGBA", "L"):
                return raw_img_bytes, "image/png", width, height
            if fmt == "JPEG" and img.mode in ("RGB", "L"):
                return raw_img_bytes, "image/jpeg", width, height
            converted = img.convert("RGBA" if "A" in img.getbands() else "RGB")
            out = BytesIO()
            converted.save(out, format="PNG")
            return out.getvalue(), "image/png", width, height
    except Exception as exc:
        logger.debug(f"Skipping unsupported/corrupt embedded image: {exc}")
        return None


def _register_extracted_image(
    raw_img_bytes: bytes,
    *,
    context_hint: str,
    images: list[ExtractedImage],
    seen_hashes: set[str],
    ocr_fn: Callable[[bytes], str],
) -> Optional[str]:
    """Filter, deduplicate, OCR, and register an embedded image, returning its markdown anchor."""
    normalized = _normalize_and_filter_image(raw_img_bytes)
    if normalized is None:
        return None
    norm_bytes, mime_type, width, height = normalized
    digest = hashlib.sha1(norm_bytes).hexdigest()
    if digest in seen_hashes:
        return None
    seen_hashes.add(digest)

    ocr_text = (ocr_fn(norm_bytes) or "").strip()[:MAX_OCR_STORE_CHARS]
    image_id = f"img_{uuid.uuid4().hex[:10]}"
    images.append(
        ExtractedImage(
            image_id=image_id,
            image_index=len(images),
            mime_type=mime_type,
            width=width,
            height=height,
            ocr_text=ocr_text,
            context_hint=context_hint,
            image_bytes=norm_bytes,
        )
    )
    safe_hint = context_hint.replace("|", " ").replace("]", ")").strip() or "正文"
    if ocr_text:
        ocr_preview = ocr_text[:MAX_OCR_ANCHOR_CHARS].replace("]", ")")
        if len(ocr_text) > MAX_OCR_ANCHOR_CHARS:
            ocr_preview += "..."
        return f"[图片 id={image_id} | 位置={safe_hint} | 图内OCR文字={ocr_preview}]"
    return f"[图片 id={image_id} | 位置={safe_hint}]"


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


def _parse_pdf_with_images(
    raw_bytes: bytes, ocr_fn: Callable[[bytes], str]
) -> ParsedDocumentResult:
    parts: list[str] = []
    images: list[ExtractedImage] = []
    seen_hashes: set[str] = set()
    with pymupdf.open(stream=raw_bytes, filetype="pdf") as doc:
        for page_idx, page in enumerate(doc, start=1):
            page_chunks: list[str] = []
            text = page.get_text("text").strip()
            if text:
                page_chunks.append(text)
            for img_info in page.get_images(full=True):
                xref = img_info[0]
                try:
                    extracted = doc.extract_image(xref)
                except Exception:
                    continue
                raw_img = extracted.get("image") if extracted else None
                if not raw_img:
                    continue
                anchor = _register_extracted_image(
                    raw_img,
                    context_hint=f"Page {page_idx}",
                    images=images,
                    seen_hashes=seen_hashes,
                    ocr_fn=ocr_fn,
                )
                if anchor:
                    page_chunks.append(anchor)
            if page_chunks:
                parts.append(f"## Page {page_idx}\n" + "\n".join(page_chunks))
    return ParsedDocumentResult(
        text=_normalize_text("\n\n".join(parts)),
        images=images,
    )


def _extract_docx_element_anchors(
    element: object,
    part: object,
    *,
    context_hint: str,
    images: list[ExtractedImage],
    seen_hashes: set[str],
    ocr_fn: Callable[[bytes], str],
) -> list[str]:
    anchors: list[str] = []
    xpath_fn = getattr(element, "xpath", None)
    related_parts = getattr(part, "related_parts", None)
    if xpath_fn is None or not related_parts:
        return anchors
    for blip in xpath_fn(".//a:blip"):
        r_id = blip.get(f"{{{DOCX_NS['r']}}}embed")
        if not r_id:
            continue
        rel_part = related_parts.get(r_id)
        blob = getattr(rel_part, "blob", None) if rel_part is not None else None
        if not blob:
            continue
        anchor = _register_extracted_image(
            blob,
            context_hint=context_hint,
            images=images,
            seen_hashes=seen_hashes,
            ocr_fn=ocr_fn,
        )
        if anchor:
            anchors.append(anchor)
    return anchors


def _parse_docx_with_images(
    raw_bytes: bytes, ocr_fn: Callable[[bytes], str]
) -> ParsedDocumentResult:
    document = docx.Document(BytesIO(raw_bytes))
    parts: list[str] = []
    images: list[ExtractedImage] = []
    seen_hashes: set[str] = set()
    current_heading = "正文"

    for para in document.paragraphs:
        text = para.text.strip()
        style_name = (para.style.name or "").lower() if para.style else ""
        if text:
            if "heading 1" in style_name or style_name == "title":
                current_heading = text
                parts.append(f"# {text}")
            elif "heading 2" in style_name:
                current_heading = text
                parts.append(f"## {text}")
            elif "heading 3" in style_name:
                current_heading = text
                parts.append(f"### {text}")
            else:
                parts.append(text)
        anchors = _extract_docx_element_anchors(
            para._element,
            para.part,
            context_hint=current_heading,
            images=images,
            seen_hashes=seen_hashes,
            ocr_fn=ocr_fn,
        )
        parts.extend(anchors)

    for table in document.tables:
        rows_md: list[str] = []
        table_anchors: list[str] = []
        for r_idx, row in enumerate(table.rows):
            cells = [c.text.strip().replace("\n", " ") for c in row.cells]
            rows_md.append("| " + " | ".join(cells) + " |")
            if r_idx == 0:
                rows_md.append("| " + " | ".join("---" for _ in cells) + " |")
            for cell in row.cells:
                table_anchors.extend(
                    _extract_docx_element_anchors(
                        cell._element,
                        document.part,
                        context_hint=f"{current_heading} 表格",
                        images=images,
                        seen_hashes=seen_hashes,
                        ocr_fn=ocr_fn,
                    )
                )
        if rows_md:
            parts.append("\n".join(rows_md))
        parts.extend(table_anchors)

    return ParsedDocumentResult(
        text=_normalize_text("\n\n".join(parts)),
        images=images,
    )


def _iter_slide_shapes(shapes: Any) -> Iterator[Any]:
    for shape in shapes:
        if getattr(shape, "shape_type", None) == MSO_SHAPE_TYPE.GROUP:
            yield from _iter_slide_shapes(shape.shapes)
        else:
            yield shape


def _parse_pptx_with_images(
    raw_bytes: bytes, ocr_fn: Callable[[bytes], str]
) -> ParsedDocumentResult:
    prs = Presentation(BytesIO(raw_bytes))
    parts: list[str] = []
    images: list[ExtractedImage] = []
    seen_hashes: set[str] = set()

    for idx, slide in enumerate(prs.slides, start=1):
        title_text = ""
        body_lines: list[str] = []
        if slide.shapes.title and slide.shapes.title.text:
            title_text = slide.shapes.title.text.strip()
        context_hint = f"Slide {idx}: {title_text}" if title_text else f"Slide {idx}"

        for shape in _iter_slide_shapes(slide.shapes):
            if getattr(shape, "has_text_frame", False):
                if not (slide.shapes.title and shape == slide.shapes.title):
                    text = shape.text_frame.text.strip()
                    if text:
                        body_lines.append(text)
            if getattr(shape, "shape_type", None) == MSO_SHAPE_TYPE.PICTURE:
                img_obj = getattr(shape, "image", None)
                blob = getattr(img_obj, "blob", None) if img_obj is not None else None
                if blob:
                    anchor = _register_extracted_image(
                        blob,
                        context_hint=context_hint,
                        images=images,
                        seen_hashes=seen_hashes,
                        ocr_fn=ocr_fn,
                    )
                    if anchor:
                        body_lines.append(anchor)

        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                body_lines.append(f"[备注] {notes}")
        header = f"## {context_hint}"
        if body_lines:
            parts.append(f"{header}\n" + "\n".join(body_lines))
        elif title_text:
            parts.append(header)

    return ParsedDocumentResult(
        text=_normalize_text("\n\n".join(parts)),
        images=images,
    )


def parse_document_with_images(
    filename: str,
    raw_bytes: bytes,
    *,
    ocr_fn: Optional[Callable[[bytes], str]] = None,
) -> ParsedDocumentResult:
    """Extract normalized markdown text and embedded OCR-indexed images from txt, md, pdf, docx, or pptx."""
    lower = filename.lower()
    if lower.endswith((".txt", ".md")):
        try:
            return ParsedDocumentResult(
                text=_normalize_text(raw_bytes.decode("utf-8-sig")),
                images=[],
            )
        except UnicodeDecodeError as exc:
            raise InvalidInputError(f"文件 {filename} 编码需为 UTF-8") from exc

    active_ocr = ocr_fn or extract_text_from_image
    try:
        if lower.endswith(".pdf"):
            return _parse_pdf_with_images(raw_bytes, active_ocr)
        if lower.endswith(".docx"):
            return _parse_docx_with_images(raw_bytes, active_ocr)
        if lower.endswith(".pptx"):
            return _parse_pptx_with_images(raw_bytes, active_ocr)
    except Exception as exc:
        raise InvalidInputError(f"解析文件 {filename} 失败，请确认文件格式有效且未损坏") from exc
    raise InvalidInputError(f"不支持的文件格式: {filename}")


def parse_document(filename: str, raw_bytes: bytes) -> str:
    """Extract normalized plain/markdown text from txt, md, pdf, docx, or pptx."""
    return parse_document_with_images(filename, raw_bytes).text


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
