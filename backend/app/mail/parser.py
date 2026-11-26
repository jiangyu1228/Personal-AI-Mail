from dataclasses import dataclass
from datetime import UTC, datetime
import email
from email.header import decode_header
from email.message import Message
from email.utils import getaddresses, parsedate_to_datetime
import hashlib
from html.parser import HTMLParser
import re

from app.models.identity import utc_now

_REPLY_PREFIX_RE = re.compile(
    r"^(?:\s*(?:re|fw|fwd|回复|转发|答复)\s*[:：]\s*)+",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedAttachment:
    """从 MIME 邮件中分离出的单个附件数据与元数据。"""

    filename: str
    content_type: str
    payload: bytes
    size_bytes: int
    checksum_sha256: str
    is_inline: bool


@dataclass(frozen=True)
class ParsedEmail:
    """解析后的结构化邮件对象（纯文本正文 + 附件列表）。"""

    internet_message_id: str | None
    subject: str
    normalized_subject: str
    sender: str
    to_recipients: list[str]
    cc_recipients: list[str]
    body_text: str
    received_at: datetime
    content_hash: str
    attachments: list[ParsedAttachment]


class _HTMLToTextParser(HTMLParser):
    """安全剥离 script/style 标签并将 HTML 转换为可读纯文本。"""

    _BLOCK_TAGS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in {"script", "style"}:
            self._skip_depth += 1
        elif self._skip_depth == 0 and lower in self._BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in {"script", "style"} and self._skip_depth > 0:
            self._skip_depth -= 1
        elif self._skip_depth == 0 and lower in self._BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._chunks.append(data)

    def get_text(self) -> str:
        joined = "".join(self._chunks)
        lines = [line.strip() for line in joined.splitlines()]
        compact = "\n".join(line for line in lines if line)
        return compact.strip()


def html_to_plain_text(html_content: str) -> str:
    """将 HTML 邮件正文降级提取为纯文本。"""
    parser = _HTMLToTextParser()
    try:
        parser.feed(html_content)
        parser.close()
        return parser.get_text()
    except Exception:
        return re.sub(r"<[^>]+>", " ", html_content).strip()


def decode_bytes_with_fallback(raw: bytes, charset: str | None = None) -> str:
    """兼容 UTF-8 / GB18030(GBK/GB2312) / Big5 及非法编码的容错字节解码。"""
    candidates: list[str] = []
    if charset:
        norm = charset.strip().lower()
        if norm in {"gb2312", "gbk", "cp936"}:
            candidates.append("gb18030")
        elif norm not in {"unknown-8bit", "default"}:
            candidates.append(norm)

    for fallback in ("utf-8", "gb18030", "big5"):
        if fallback not in candidates:
            candidates.append(fallback)

    for enc in candidates:
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def decode_mime_header(raw_header: str | None) -> str:
    """解码 RFC 2047 邮件头，遇到未知编码或乱码字节时自动容错，不抛异常。"""
    if not raw_header:
        return ""
    try:
        parts = decode_header(str(raw_header))
    except Exception:
        return str(raw_header).strip()

    decoded_fragments: list[str] = []
    for fragment, charset in parts:
        if isinstance(fragment, bytes):
            decoded_fragments.append(decode_bytes_with_fallback(fragment, charset))
        else:
            decoded_fragments.append(str(fragment))
    return "".join(decoded_fragments).strip()


def normalize_subject(subject: str) -> str:
    """剥离多轮回复/转发前缀，生成轻量线程归并主题。"""
    cleaned = _REPLY_PREFIX_RE.sub("", subject or "").strip()
    return (cleaned or "(无主题)")[:512]


def _parse_address_list(header_values: list[str]) -> list[str]:
    results: list[str] = []
    for display_name, addr in getaddresses(header_values):
        clean_name = decode_mime_header(display_name)
        clean_addr = decode_mime_header(addr)
        if clean_name and clean_addr:
            results.append(f"{clean_name} <{clean_addr}>")
        elif clean_addr:
            results.append(clean_addr)
        elif clean_name:
            results.append(clean_name)
    return results


def _parse_received_at(
    msg: Message, fallback_received_at: datetime | None
) -> datetime:
    raw_date = msg.get("Date")
    if raw_date:
        try:
            dt = parsedate_to_datetime(str(raw_date))
            if dt.tzinfo is None:
                return dt.replace(tzinfo=UTC)
            return dt.astimezone(UTC)
        except Exception:
            pass
    if fallback_received_at is not None:
        if fallback_received_at.tzinfo is None:
            return fallback_received_at.replace(tzinfo=UTC)
        return fallback_received_at.astimezone(UTC)
    return utc_now()


def _sanitize_filename(raw_name: str | None, index: int) -> str:
    decoded = decode_mime_header(raw_name) if raw_name else ""
    cleaned = re.sub(r"[\r\n\x00/\\]+", "_", decoded).strip()
    return (cleaned or f"attachment_{index}")[:512]


def parse_raw_email(
    raw_bytes: bytes, *, fallback_received_at: datetime | None = None
) -> ParsedEmail:
    """解析原始 .eml 字节流，提取元数据、纯文本正文与附件列表。"""
    content_hash = hashlib.sha256(raw_bytes).hexdigest()
    msg = email.message_from_bytes(raw_bytes)

    raw_msg_id = decode_mime_header(msg.get("Message-ID"))
    internet_message_id = raw_msg_id[:512] if raw_msg_id else None

    subject = decode_mime_header(msg.get("Subject"))[:1000]
    normalized_subj = normalize_subject(subject)

    from_list = _parse_address_list(msg.get_all("From", []))
    sender = (from_list[0] if from_list else decode_mime_header(msg.get("From")))[:512]
    if not sender:
        sender = "(未知发件人)"

    to_recipients = _parse_address_list(msg.get_all("To", []))
    cc_recipients = _parse_address_list(msg.get_all("Cc", []))
    received_at = _parse_received_at(msg, fallback_received_at)

    plain_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[ParsedAttachment] = []
    att_index = 0

    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        if part.is_multipart():
            continue

        content_type = (part.get_content_type() or "application/octet-stream").lower()
        disposition = str(part.get("Content-Disposition") or "").lower()
        raw_filename = part.get_filename()

        is_attachment = "attachment" in disposition or bool(raw_filename)
        payload = part.get_payload(decode=True)
        if payload is None:
            raw_payload = part.get_payload()
            payload = (
                raw_payload.encode("utf-8", errors="replace")
                if isinstance(raw_payload, str)
                else b""
            )

        if not is_attachment and content_type == "text/plain":
            charset = part.get_content_charset()
            plain_parts.append(decode_bytes_with_fallback(payload, charset))
        elif not is_attachment and content_type == "text/html":
            charset = part.get_content_charset()
            html_parts.append(decode_bytes_with_fallback(payload, charset))
        else:
            if not payload and not raw_filename and "attachment" not in disposition:
                continue
            att_index += 1
            filename = _sanitize_filename(raw_filename, att_index)
            is_inline = "inline" in disposition and "attachment" not in disposition
            attachments.append(
                ParsedAttachment(
                    filename=filename,
                    content_type=content_type[:255],
                    payload=payload,
                    size_bytes=len(payload),
                    checksum_sha256=hashlib.sha256(payload).hexdigest(),
                    is_inline=is_inline,
                )
            )

    if plain_parts:
        body_text = "\n\n".join(p.strip() for p in plain_parts if p.strip())
    elif html_parts:
        body_text = "\n\n".join(
            t for t in (html_to_plain_text(h) for h in html_parts) if t
        )
    else:
        body_text = ""

    return ParsedEmail(
        internet_message_id=internet_message_id,
        subject=subject,
        normalized_subject=normalized_subj,
        sender=sender,
        to_recipients=to_recipients,
        cc_recipients=cc_recipients,
        body_text=body_text,
        received_at=received_at,
        content_hash=content_hash,
        attachments=attachments,
    )
