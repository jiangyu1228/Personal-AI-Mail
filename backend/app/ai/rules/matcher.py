"""本地 AI 出站前置拦截规则匹配器（Local-First Gate）。

所有邮件在组装 Prompt 发往云端 LLM 之前必须经过本模块判定；
命中任意启用规则时直接返回拦截结果，避免敏感信息外发。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from email.utils import parseaddr
import uuid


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


def extract_sender_email(sender: str) -> str:
    """从 RFC 5322 发件人头（如 'Name <user@example.com>'）提取小写邮箱地址。"""
    _, parsed_addr = parseaddr(sender or "")
    cleaned = parsed_addr.strip().lower()
    if cleaned:
        return cleaned
    return (sender or "").strip().lower()


def extract_sender_domain(sender: str) -> str:
    """从发件人头提取邮箱域名（小写）；无合法域名时返回空字符串。"""
    addr = extract_sender_email(sender)
    if "@" not in addr:
        return ""
    return addr.rsplit("@", 1)[1].strip().strip(">").lower()


def evaluate_filter_rules(
    *,
    sender: str,
    subject: str,
    body_text: str,
    rules: Sequence[RuleCandidate],
) -> RuleMatchResult:
    """按顺序评估启用的拦截规则，命中首条规则即返回 blocked=True。"""
    sender_raw = (sender or "").strip().lower()
    sender_email = extract_sender_email(sender)
    sender_domain = extract_sender_domain(sender)
    subject_lower = (subject or "").lower()
    body_lower = (body_text or "").lower()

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
                matched = sender_email == pat
            else:
                matched = pat in sender_raw or pat in sender_email
        elif rule.rule_type == "domain_blacklist":
            domain_pat = pat.lstrip("@.")
            if domain_pat and sender_domain:
                matched = sender_domain == domain_pat or sender_domain.endswith(
                    f".{domain_pat}"
                )
        elif rule.rule_type == "keyword_block":
            matched = pat in subject_lower or pat in body_lower

        if matched:
            return RuleMatchResult(
                blocked=True,
                rule_id=rule.id,
                rule_type=rule.rule_type,
                description=rule.description,
            )

    return RuleMatchResult(blocked=False)
