import re
from collections.abc import Iterator

from app.mail.lexicon import synonym_terms

_MAX_QUERY_LENGTH = 200
_MAX_GROUPS = 5
_MAX_GROUP_TERMS = 10
_GROUP_SEPARATORS = " \t\r\n\u3000,，、"
_HAN_PAIR = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]{2}")
_QUOTED = re.compile(r'"[^"\r\n]+"|“[^”\r\n]+”|「[^」\r\n]+」|『[^』\r\n]+』')
_QUOTE_MARK = re.compile(r'["“”「」『』]')
_INVITATION_QUESTION = (
    r"(?:有人|别人|对方)?(?:问我|询问我)"
    r"(?:愿不愿意|是否愿意|愿意不愿意|能否|能不能|是否可以|可不可以|有没有空|是否有空)"
    r"(?:去|来)?(?:参加|出席|参与)(?:活动)?"
    r"|(?:someone\s+)?(?:asked|asks)(?:\s+me)?\s+(?:if|whether)\s+i\s+"
    r"(?:can|could|would\s+like\s+to|would\s+be\s+able\s+to)\s+(?:attend|join|take\s+part)"
)
_UNSUPPORTED = re.compile(
    r"没有|没人|没法|没能|并非|假的|假冒|伪造|拒绝|排除|除外|或"
    r"|不(?:要|想|愿|需|是|必|能|可|会|再|参|出|邀|退|付|批|同意|了|起)"
    r"|非(?:正式|邀请|会议|合同|发票|付款|退款)|无(?:需|法|意|邀请|退款|报销|会议)"
    r"|未(?:收到|问|支付|付款|退款|报销|批准|发送|参加|出席|通过|邀请)"
    r"|\b(?:no|not|never|without|except|excluding|either|or|fake|forged|false)\b"
    r"|\b(?:can|couldn|don|doesn|didn|won|wouldn|isn|aren|haven|hasn|hadn)['’]t\b"
    r"|\||\s/\s",
    re.IGNORECASE,
)
_ZH_REQUEST = re.compile(
    r"^(?P<polite>请\s*(?:帮我\s*)?|帮我\s*)?"
    r"(?:查找|搜索|找|查)(?P<softener>一下)?(?P<separator>\s+)?"
)
_ZH_MAIL_ENDING = re.compile(r"\s*(?:有关|相关)?的\s*(?:电子)?邮件$")
_ZH_MAIL_NOUN = re.compile(r"(?:电子)?邮件$")
_ZH_ABOUT = re.compile(r"^(?:关于|有关)(?P<separator>\s+)?")
_ZH_RELATED = re.compile(r'^(?:与|和|跟)(?:\s+|(?="))(.+?)\s*(?:有关|相关)的\s*(.+)$')
_EN_REQUEST = re.compile(
    r"^(?:(?:can|could)\s+you\s+|please\s+)?(?:find|search\s+for|show\s+me|look\s+for)\s+"
    r"(?:(?:all|any|some|the|an?)\s+)?(?:e-?mails?|messages?)\s+"
    r"(?:about|regarding|related\s+to|concerning)\s+(?:(?-i:the)\s+)?",
    re.IGNORECASE,
)

_CONCEPT_EXPRESSIONS = {
    "邀请": ("邀约", "邀请信", "invitation", "invitations", "invite", "invites"),
    "合同": ("contract", "contracts"),
    "发票": ("开票", "开具发票", "invoice", "invoices"),
    "报销": ("费用报销", "reimbursement", "expense claim", "expense claims", "expense reimbursement"),
    "退款": ("退还款项", "refund", "refunds", "money back"),
    "截止日期": ("截止时间", "deadline", "deadlines", "due date"),
    "付款": ("缴费", "交钱", "payment", "payments", "make a payment"),
    "会议": ("开会", "meeting", "meetings"),
    "改期": ("改时间", "改约", "reschedule", "rescheduled", "rescheduling"),
    "行程": ("行程单", "itinerary", "travel itinerary", "travel schedule"),
    "招聘": ("job opening", "job openings", "recruiting", "recruitment", "job vacancy"),
}
_CONCEPT_TERMS = {
    concept: (concept, *expressions, *synonym_terms(concept))
    for concept, expressions in _CONCEPT_EXPRESSIONS.items()
}
_ALIASES = {
    variant: concept for concept, expressions in _CONCEPT_TERMS.items() for variant in expressions
}
_ALIASES.update({
    "把钱退回来": "退款",
    "最晚什么时候交": "截止日期",
    "需要交钱": "付款",
    "重新安排时间": "改期",
})
_ALIAS_PATTERN = "|".join(
    re.escape(alias).replace(r"\ ", r"\s+") for alias in sorted(_ALIASES, key=len, reverse=True)
)
_MATCH_TERM = re.compile(
    rf"(?P<quoted>{_QUOTED.pattern})|(?P<question>{_INVITATION_QUESTION})|(?P<alias>{_ALIAS_PATTERN})",
    re.ASCII | re.IGNORECASE,
)


def _related_segments(text: str) -> tuple[str, ...] | None:
    """仅拆分有分隔标记的关系句式，并保留引号内部的原文。"""
    masked = _QUOTED.sub(lambda match: '"' + "x" * (len(match[0]) - 2) + '"', text)
    related = _ZH_RELATED.fullmatch(masked)
    if related:
        return tuple(text[related.start(group) : related.end(group)].strip() for group in (1, 2))
    return None


def _is_known_expression(text: str) -> bool:
    """检查短语是否可被完整识别，紧接的未知文字可能是专名的一部分。"""
    if synonym_terms(text):
        return True
    cursor = 0
    for match in _term_matches(text):
        if match.start() != cursor:
            return False
        cursor = match.end()
    return bool(text) and cursor == len(text)


def _unwrap_zh_about(text: str) -> str:
    """分隔或完整概念足以确认“关于”和“有关”是句式的一部分。"""
    about = _ZH_ABOUT.match(text)
    if about:
        target = text[about.end():]
        if about["separator"] or _QUOTED.match(target) or _is_known_expression(target):
            return target
    return text


def _zh_request_subject(text: str) -> str:
    """仅在存在分隔或完整检索概念时，去除请求末尾的邮件通名。"""
    mail_noun = _ZH_MAIL_NOUN.search(text)
    if mail_noun:
        prefix = text[:mail_noun.start()]
        subject = _unwrap_zh_about(prefix.rstrip())
        if prefix[-1:].isspace() or _is_known_expression(subject):
            return subject
    return _unwrap_zh_about(text)


def _search_segments(query: str) -> tuple[str, ...]:
    """提取明确的检索句式，词首无法确认的文字随限定词一起保留。"""
    text = query.rstrip("。？！.?!").rstrip()
    text, has_mail_ending = _ZH_MAIL_ENDING.subn("", text, count=1)
    text = _EN_REQUEST.sub("", text, count=1)
    request = _ZH_REQUEST.match(text)
    if request:
        target = text[request.end():]
        related = _related_segments(target)
        if related:
            qualifier, subject = related
            return qualifier, _zh_request_subject(subject)
        subject = _zh_request_subject(target)
        if (
            request["separator"]
            or request["softener"]
            or (request["polite"] and has_mail_ending)
            or _QUOTED.match(target)
            or _is_known_expression(subject)
        ):
            return (subject,)
    return _related_segments(text) or (_zh_request_subject(text),)


def _is_term_boundary(text: str, offset: int, direction: int) -> bool:
    """仅接受显式间隔和两侧都有内容的中文领属连接词。"""
    if offset < 0 or offset >= len(text):
        return True
    if text[offset] in _GROUP_SEPARATORS:
        return True
    neighbor = offset + direction
    return text[offset] == "的" and 0 <= neighbor < len(text)


def _is_complete_run(text: str, matches: list[re.Match[str]]) -> bool:
    """连续概念只按完整的汉字组合切分，避免命中地址、标识和外语单词片段。"""
    if not (
        _is_term_boundary(text, matches[0].start() - 1, -1)
        and _is_term_boundary(text, matches[-1].end(), 1)
    ):
        return False
    return all(
        "quoted" in (left.lastgroup, right.lastgroup)
        or _HAN_PAIR.fullmatch(text[left.end() - 1 : right.start() + 1])
        for left, right in zip(matches, matches[1:])
    )


def _term_matches(text: str) -> Iterator[re.Match[str]]:
    """按顺序返回可独立解释的引号短语、问句和概念。"""
    run: list[re.Match[str]] = []
    for match in _MATCH_TERM.finditer(text):
        if run and run[-1].end() != match.start():
            if _is_complete_run(text, run):
                yield from run
            run.clear()
        run.append(match)
    if run and _is_complete_run(text, run):
        yield from run


def _extract_groups(text: str, matches: list[re.Match[str]]) -> Iterator[list[str]]:
    """把识别出的概念和原样保留的限定短语都作为必需条件。"""
    cursor = 0
    for match in matches:
        literal = text[cursor:match.start()]
        if cursor:
            literal = literal.removeprefix("的")
        literal = literal.removesuffix("的").strip(_GROUP_SEPARATORS)
        if literal:
            yield [literal]
        exact = match[0]
        if match.lastgroup == "quoted":
            yield [exact[1:-1]]
        else:
            concept = (
                "邀请"
                if match.lastgroup == "question"
                else _ALIASES[" ".join(exact.lower().split())]
            )
            yield list(dict.fromkeys((exact, *_CONCEPT_TERMS[concept])))[:_MAX_GROUP_TERMS]
        cursor = match.end()
    literal = text[cursor:]
    if cursor:
        literal = literal.removeprefix("的")
    literal = literal.strip(_GROUP_SEPARATORS)
    if literal:
        yield [literal]


def semantic_term_groups(query: str) -> list[list[str]]:
    """本地解析邮件检索语句，组间须同时满足，组内任选其一。

    超长、超出组数上限或含未解释否定和选择语义的查询保留原文。
    """
    query = query.strip()
    if not query:
        return []
    if len(query) > _MAX_QUERY_LENGTH:
        return [[query]]

    groups: list[list[str]] = []
    matched = False
    for text in _search_segments(query):
        matches = list(_term_matches(text))
        remaining = text
        for match in reversed(matches):
            if match.lastgroup in ("quoted", "question"):
                remaining = remaining[:match.start()] + " " + remaining[match.end():]
        if _UNSUPPORTED.search(remaining) or _QUOTE_MARK.search(remaining):
            return [[query]]
        if matches:
            matched = True
            groups.extend(_extract_groups(text, matches))
        elif text:
            alternatives = synonym_terms(text)
            matched = matched or bool(alternatives)
            groups.append([text, *alternatives])
    return groups if matched and len(groups) <= _MAX_GROUPS else [[query]]
