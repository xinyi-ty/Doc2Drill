"""Multi-format document parsing, embedded image OCR extraction, and heading-aware chunking."""

import hashlib
import re
import uuid
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from typing import Any, Callable, Iterator, Optional

import cv2
import docx
import numpy as np
import pymupdf
from loguru import logger
from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.shapes.picture import Picture
from rapidocr_onnxruntime import RapidOCR

from doc2drill.exceptions import InvalidInputError

HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$")
IMAGE_ANCHOR_RE = re.compile(r"\[图片\s+id=(img_[a-zA-Z0-9_]+)(?:\s*\|[^\]]*)?\]")
MEANINGFUL_TEXT_RE = re.compile(r"[A-Za-z0-9\u4e00-\u9fff]")

MIN_IMAGE_EDGE_PX = 80
MIN_IMAGE_AREA_PX = 10_000
OCR_MAX_LONG_EDGE_PX = 1280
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


def has_meaningful_ocr_text(text: str) -> bool:
    """Return True when OCR output contains at least one alphanumeric or CJK character."""
    return bool(MEANINGFUL_TEXT_RE.search(text or ""))


def _has_potential_text_strokes(img_bytes: bytes) -> bool:
    """Fast ~5ms CV pre-filter rejecting flat gradients and soft blurred backgrounds without text."""
    try:
        arr = cv2.imdecode(np.frombuffer(img_bytes, np.uint8), cv2.IMREAD_GRAYSCALE)
        if arr is None or arr.size == 0:
            return False
        h, w = arr.shape[:2]
        scale = min(1.0, 480.0 / max(h, w))
        if scale < 1.0:
            arr = cv2.resize(
                arr,
                (max(1, int(w * scale)), max(1, int(h * scale))),
                interpolation=cv2.INTER_AREA,
            )
        sh, sw = arr.shape[:2]
        lap_var = float(cv2.Laplacian(arr, cv2.CV_64F).var())
        if lap_var < 20.0:
            return False
        edges = (cv2.Canny(arr, 80, 180) > 0).astype(np.float32)
        max_cell_edge = 0.0
        for row in range(4):
            y0, y1 = (row * sh) // 4, ((row + 1) * sh) // 4
            if y1 <= y0:
                continue
            for col in range(4):
                x0, x1 = (col * sw) // 4, ((col + 1) * sw) // 4
                if x1 > x0:
                    cell_density = float(edges[y0:y1, x0:x1].mean())
                    if cell_density > max_cell_edge:
                        max_cell_edge = cell_density
        return max_cell_edge >= 0.006
    except Exception as exc:
        logger.debug(f"CV text-stroke prefilter skipped due to error: {exc}")
        return True


def _resize_for_ocr(image_bytes: bytes) -> bytes:
    """Downscale oversized images to OCR_MAX_LONG_EDGE_PX for faster CPU OCR."""
    try:
        with Image.open(BytesIO(image_bytes)) as img:
            w, h = img.size
            if max(w, h) <= OCR_MAX_LONG_EDGE_PX:
                return image_bytes
            resized = img.convert("RGBA" if "A" in img.getbands() else "RGB")
            resized.thumbnail(
                (OCR_MAX_LONG_EDGE_PX, OCR_MAX_LONG_EDGE_PX),
                Image.Resampling.LANCZOS,
            )
            out = BytesIO()
            resized.save(out, format="PNG")
            return out.getvalue()
    except Exception:
        return image_bytes


def format_image_anchor(image_id: str, context_hint: str, ocr_text: str = "") -> str:
    """Build standardized markdown anchor placeholder for an extracted document image."""
    safe_hint = context_hint.replace("|", " ").replace("]", ")").strip() or "正文"
    cleaned_ocr = (ocr_text or "").strip()
    if cleaned_ocr:
        ocr_preview = cleaned_ocr[:MAX_OCR_ANCHOR_CHARS].replace("]", ")")
        if len(cleaned_ocr) > MAX_OCR_ANCHOR_CHARS:
            ocr_preview += "..."
        return f"[图片 id={image_id} | 位置={safe_hint} | 图内OCR文字={ocr_preview}]"
    return f"[图片 id={image_id} | 位置={safe_hint}]"


def update_document_image_anchors(
    content_text: str,
    ocr_by_image_id: dict[str, Optional[str]],
    hints_by_image_id: Optional[dict[str, str]] = None,
) -> str:
    """Update anchors with background OCR results or remove empty-OCR image placeholders."""
    hints = hints_by_image_id or {}

    def _replace_match(match: re.Match[str]) -> str:
        img_id = match.group(1)
        if img_id not in ocr_by_image_id:
            return match.group(0)
        ocr_val = ocr_by_image_id[img_id]
        if ocr_val is None or not has_meaningful_ocr_text(ocr_val):
            return ""
        hint = hints.get(img_id, "")
        if not hint:
            pos_m = re.search(r"位置=([^|\]]+)", match.group(0))
            hint = pos_m.group(1).strip() if pos_m else "正文"
        return format_image_anchor(img_id, hint, ocr_val)

    updated = IMAGE_ANCHOR_RE.sub(_replace_match, content_text)
    return _normalize_text(updated)


def extract_text_from_image(image_bytes: bytes) -> str:
    """Run lightweight local OCR on a downscaled image copy and return normalized text."""
    try:
        ocr_input = _resize_for_ocr(image_bytes)
        result, _ = _get_ocr_engine()(ocr_input)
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
    run_ocr: bool,
    ocr_fn: Callable[[bytes], str],
) -> Optional[str]:
    """Filter, deduplicate, optionally OCR, and register an embedded image."""
    normalized = _normalize_and_filter_image(raw_img_bytes)
    if normalized is None:
        return None
    norm_bytes, mime_type, width, height = normalized
    digest = hashlib.sha1(norm_bytes).hexdigest()
    if digest in seen_hashes:
        return None
    seen_hashes.add(digest)

    if not _has_potential_text_strokes(norm_bytes):
        return None

    ocr_text = ""
    if run_ocr:
        ocr_text = (ocr_fn(norm_bytes) or "").strip()[:MAX_OCR_STORE_CHARS]
        if not has_meaningful_ocr_text(ocr_text):
            return None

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
    return format_image_anchor(image_id, context_hint, ocr_text)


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
    raw_bytes: bytes, *, run_ocr: bool, ocr_fn: Callable[[bytes], str]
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
                    run_ocr=run_ocr,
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
    run_ocr: bool,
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
        try:
            rel_part = related_parts.get(r_id)
            blob = getattr(rel_part, "blob", None) if rel_part is not None else None
        except Exception:
            continue
        if not blob:
            continue
        anchor = _register_extracted_image(
            blob,
            context_hint=context_hint,
            images=images,
            seen_hashes=seen_hashes,
            run_ocr=run_ocr,
            ocr_fn=ocr_fn,
        )
        if anchor:
            anchors.append(anchor)
    return anchors


def _parse_docx_with_images(
    raw_bytes: bytes, *, run_ocr: bool, ocr_fn: Callable[[bytes], str]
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
            run_ocr=run_ocr,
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
                        run_ocr=run_ocr,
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


def _safe_shape_type(shape: Any) -> Any:
    """Safely read python-pptx shape_type (BaseShape subclasses can raise NotImplementedError)."""
    try:
        return shape.shape_type
    except (AttributeError, NotImplementedError, ValueError, KeyError):
        return None


def _safe_shape_area(shape: Any) -> int:
    """Safely compute shape bounding box area in EMU^2."""
    try:
        return int(shape.width or 0) * int(shape.height or 0)
    except (AttributeError, NotImplementedError, ValueError, TypeError):
        return 0


def _safe_shape_image_blob(shape: Any) -> Optional[bytes]:
    """Safely extract embedded picture bytes; skips linked/broken/media shapes without throwing."""
    try:
        shape_type = _safe_shape_type(shape)
        if shape_type != MSO_SHAPE_TYPE.PICTURE and not isinstance(shape, Picture):
            return None
        img_obj = shape.image
        blob = getattr(img_obj, "blob", None) if img_obj is not None else None
        return bytes(blob) if isinstance(blob, (bytes, bytearray)) and blob else None
    except (AttributeError, NotImplementedError, ValueError, KeyError):
        return None


def _iter_slide_shapes(shapes: Any) -> Iterator[Any]:
    for shape in shapes:
        if _safe_shape_type(shape) == MSO_SHAPE_TYPE.GROUP:
            try:
                yield from _iter_slide_shapes(shape.shapes)
            except (AttributeError, NotImplementedError, ValueError):
                continue
        else:
            yield shape


def _parse_pptx_with_images(
    raw_bytes: bytes, *, run_ocr: bool, ocr_fn: Callable[[bytes], str]
) -> ParsedDocumentResult:
    prs = Presentation(BytesIO(raw_bytes))
    slide_area = int(prs.slide_width or 0) * int(prs.slide_height or 0)
    parts: list[str] = []
    images: list[ExtractedImage] = []
    seen_hashes: set[str] = set()

    for idx, slide in enumerate(prs.slides, start=1):
        title_shape: Any = None
        title_text = ""
        try:
            title_shape = slide.shapes.title
            if title_shape is not None and getattr(title_shape, "has_text_frame", False):
                title_text = (title_shape.text or "").strip()
        except Exception:
            title_shape = None
            title_text = ""

        body_lines: list[str] = []
        context_hint = f"Slide {idx}: {title_text}" if title_text else f"Slide {idx}"

        slide_shapes = list(_iter_slide_shapes(slide.shapes))
        text_chars = 0
        for shape in slide_shapes:
            try:
                if getattr(shape, "has_text_frame", False):
                    if not (title_shape is not None and shape == title_shape):
                        text = (shape.text_frame.text or "").strip()
                        if text:
                            text_chars += len(text)
                            body_lines.append(text)
                elif getattr(shape, "has_table", False):
                    table_rows: list[str] = []
                    for r_idx, row in enumerate(shape.table.rows):
                        cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                        row_str = "| " + " | ".join(cells) + " |"
                        table_rows.append(row_str)
                        text_chars += sum(len(c) for c in cells)
                        if r_idx == 0:
                            table_rows.append("| " + " | ".join("---" for _ in cells) + " |")
                    if table_rows:
                        body_lines.append("\n".join(table_rows))
            except Exception as exc:
                logger.debug(f"Skipping unreadable PPTX text/table shape on slide {idx}: {exc}")

        for shape in slide_shapes:
            blob = _safe_shape_image_blob(shape)
            if not blob:
                continue
            # Skip full-slide decorative background pictures when the slide already has native body text.
            shape_area = _safe_shape_area(shape)
            if (
                slide_area > 0
                and (shape_area / slide_area) >= 0.85
                and text_chars >= 30
            ):
                continue
            anchor = _register_extracted_image(
                blob,
                context_hint=context_hint,
                images=images,
                seen_hashes=seen_hashes,
                run_ocr=run_ocr,
                ocr_fn=ocr_fn,
            )
            if anchor:
                body_lines.append(anchor)

        try:
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                notes = (slide.notes_slide.notes_text_frame.text or "").strip()
                if notes:
                    body_lines.append(f"[备注] {notes}")
        except Exception as exc:
            logger.debug(f"Skipping unreadable PPTX notes on slide {idx}: {exc}")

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
    run_ocr: bool = True,
    ocr_fn: Optional[Callable[[bytes], str]] = None,
) -> ParsedDocumentResult:
    """Extract normalized markdown text and embedded images from txt, md, pdf, docx, or pptx."""
    lower = filename.lower()
    if lower.endswith((".txt", ".md")):
        try:
            return ParsedDocumentResult(
                text=_normalize_text(raw_bytes.decode("utf-8-sig")),
                images=[],
            )
        except UnicodeDecodeError as exc:
            raise InvalidInputError(f"文件 {filename} 编码需为 UTF-8") from exc

    if raw_bytes.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1") and lower.endswith(
        (".docx", ".pptx")
    ):
        raise InvalidInputError(
            f"文件 {filename} 为旧版二进制 Office（.ppt/.doc）或已加密保护的文件，请先在 PowerPoint/Word 中另存为未加密的 .pptx/.docx"
        )

    active_ocr = ocr_fn or extract_text_from_image
    try:
        if lower.endswith(".pdf"):
            return _parse_pdf_with_images(raw_bytes, run_ocr=run_ocr, ocr_fn=active_ocr)
        if lower.endswith(".docx"):
            return _parse_docx_with_images(raw_bytes, run_ocr=run_ocr, ocr_fn=active_ocr)
        if lower.endswith(".pptx"):
            return _parse_pptx_with_images(raw_bytes, run_ocr=run_ocr, ocr_fn=active_ocr)
    except Exception as exc:
        logger.exception(f"Failed to parse document {filename}: {exc}")
        raise InvalidInputError(
            f"解析文件 {filename} 失败（{type(exc).__name__}），请确认文件格式有效且未加密或损坏"
        ) from exc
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
