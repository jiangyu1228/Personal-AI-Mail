"""本地 AI 出站前置拦截规则匹配器（Local-First Gate）。

所有邮件在组装 Prompt 发往云端 LLM 之前必须经过本模块判定；
命中任意启用规则时直接返回拦截结果，避免敏感信息外发。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from email.utils import getaddresses, parseaddr
import re
import uuid

_ANGLE_EMAIL_RE = re.compile(r"<([^<>\s@]+@[^<>\s@]+)>")
_BARE_EMAIL_RE = re.compile(r"([^\s<>\",;:@]+@[^\s<>\",;:@]+)")


@dataclass(frozen=True)
class RuleCandidate:
    """参与本地前置拦截判定的轻量规则快照（脱离 ORM 会话，支持短事务）。"""

    id: uuid.UUID
    rule_type: str
    pattern: str
    is_enabled: bool = True
    description: str | None = None


@dataclass(frozen=True)
class RuleMatchResult:
    """拦截判定结果（严禁包含敏感正文片段）。"""

    blocked: bool
    rule_id: uuid.UUID | None = None
    rule_type: str | None = None
    description: str | None = None


def extract_sender_emails(sender: str) -> list[str]:
    """从发件人头稳健提取全部小写邮箱地址（兼容展示名含英文逗号、引号或多地址场景）。"""
    raw = (sender or "").strip()
    if not raw:
        return []

    found: list[str] = []
    seen: set[str] = set()

    def _add(addr: str) -> None:
        cleaned = addr.strip().strip("<>\"'").lower()
        if cleaned and "@" in cleaned and cleaned not in seen:
            seen.add(cleaned)
            found.append(cleaned)

    # 1. 优先提取尖括号内的标准地址（可抵御未加引号的展示名逗号，如 "Amazon.com, Inc. <a@amazon.com>"）
    for match in _ANGLE_EMAIL_RE.findall(raw):
        _add(match)

    # 2. 使用标准库 getaddresses / parseaddr 补充解析
    for _, parsed in getaddresses([raw]):
        if parsed and "@" in parsed:
            _add(parsed)
    _, single_parsed = parseaddr(raw)
    if single_parsed and "@" in single_parsed:
        _add(single_parsed)

    # 3. 兜底正则提取裸邮箱地址
    if not found:
        for match in _BARE_EMAIL_RE.findall(raw):
            _add(match)

    return found


def extract_sender_email(sender: str) -> str:
    """从 RFC 5322 发件人头提取主邮箱地址（小写）。"""
    emails = extract_sender_emails(sender)
    if emails:
        return emails[0]
    return (sender or "").strip().lower()


def extract_sender_domain(sender: str) -> str:
    """从发件人头提取主邮箱域名（小写）；无合法域名时返回空字符串。"""
    addr = extract_sender_email(sender)
    if "@" not in addr:
        return ""
    return addr.rsplit("@", 1)[1].strip().strip(">.").lower()


def evaluate_filter_rules(
    *,
    sender: str,
    subject: str,
    body_text: str,
    rules: Sequence[RuleCandidate],
    additional_keyword_texts: Sequence[str] = (),
) -> RuleMatchResult:
    """按顺序评估启用规则，附加外发文本逐字段仅参与关键词匹配。"""
    sender_raw = (sender or "").strip().lower()
    sender_emails = extract_sender_emails(sender)
    if not sender_emails and sender_raw:
        sender_emails = [sender_raw]
    sender_domains = [
        addr.rsplit("@", 1)[1].strip().strip(">.").lower()
        for addr in sender_emails
        if "@" in addr
    ]
    keyword_texts = [(subject or "").lower(), (body_text or "").lower()]
    keyword_texts.extend(text.lower() for text in additional_keyword_texts)

    for rule in rules:
        if not rule.is_enabled:
            continue
        raw_pattern = (rule.pattern or "").strip()
        if not raw_pattern:
            continue
        pat = raw_pattern.lower()

        matched = False
        if rule.rule_type == "sender_blacklist":
            if "@" in pat:
                matched = any(email_addr == pat for email_addr in sender_emails)
            else:
                matched = pat in sender_raw or any(
                    pat in email_addr for email_addr in sender_emails
                )
        elif rule.rule_type == "domain_blacklist":
            domain_pat = pat.strip().lstrip("@.").rstrip(".")
            if domain_pat and sender_domains:
                matched = any(
                    dom == domain_pat or dom.endswith(f".{domain_pat}")
                    for dom in sender_domains
                )
        elif rule.rule_type == "keyword_block":
            matched = any(pat in text for text in keyword_texts)

        if matched:
            return RuleMatchResult(
                blocked=True,
                rule_id=rule.id,
                rule_type=rule.rule_type,
                description=rule.description,
            )

    return RuleMatchResult(blocked=False)
