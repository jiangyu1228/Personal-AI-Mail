import pytest

from app.mail import semantic


@pytest.mark.parametrize(
    ("query", "mail_term"),
    [
        ("邀约", "邀请"),
        ("有人问我愿不愿意参加", "邀请"),
        ("问我有没有空去参加活动", "邀请"),
        ("有人问我能否出席", "邀请"),
        ("对方问我是否可以出席", "邀请"),
        ("asked if I could attend", "邀请"),
        ("Someone asked me whether I could join", "邀请"),
        ("Someone asked me whether I could join.", "邀请"),
        ("Someone asks if I would like to take part", "邀请"),
        ("请帮我找有关开票的邮件", "发票"),
        ("找邀约的邮件", "邀请"),
        ("找邀约邮件", "邀请"),
        ("邀约邮件", "邀请"),
        ("报价邮件", "报价"),
        ("找邀约", "邀请"),
        ("查退款", "退款"),
        ("关于发票", "发票"),
        ("expense claim", "报销"),
        ("把钱退回来", "退款"),
        ("最晚什么时候交", "截止日期"),
        ("需要交钱", "付款"),
        ("开会", "会议"),
        ("重新安排时间", "改期"),
        ("travel itinerary", "行程"),
        ("job opening", "招聘"),
        ("报价单", "报价"),
        ("工资", "薪水"),
    ],
)
def test_mail_phrases_match_the_corresponding_concept(query: str, mail_term: str) -> None:
    groups = semantic.semantic_term_groups(query)

    assert len(groups) == 1
    assert mail_term in groups[0]


@pytest.mark.parametrize(
    ("query", "required"),
    [
        ("海棠项目的邀约", ("海棠项目", "邀请")),
        ("邀请 合同", ("邀请", "合同")),
        ("邀请　合同", ("邀请", "合同")),
        ("会议改期", ("会议", "改期")),
        ("2042 年的退款", ("2042 年", "退款")),
        ("邀请 Acme North", ("邀请", "Acme North")),
        ("请找与 Orion-27 有关的会议邀请", ("Orion-27", "会议", "邀请")),
        ("找 查理 邀约", ("查理", "邀请")),
        ("找 查理 邀约 邮件", ("查理", "邀请")),
        ("找 邀约 网易邮件", ("邀请", "网易邮件")),
        ("邀约 网易邮件", ("邀请", "网易邮件")),
        ("请找与“开发有关的内容”有关的邀约", ("开发有关的内容", "邀请")),
        ("INVITE@example.org 会议", ("INVITE@example.org", "会议")),
        ("“海棠项目”的邀约", ("海棠项目", "邀请")),
        ("Find emails about the Orion-27 meeting", ("Orion-27", "会议")),
        ("Find emails about The Guardian invite", ("The Guardian", "邀请")),
    ],
)
def test_every_constraint_keeps_its_own_required_group(
    query: str, required: tuple[str, ...]
) -> None:
    groups = semantic.semantic_term_groups(query)

    assert len(groups) == len(required)
    assert all(term in group for term, group in zip(required, groups, strict=True))


@pytest.mark.parametrize(
    ("query", "qualifier"),
    [
        ("查理 邀约", "查理"),
        ("找钢网 邀约", "找钢网"),
        ("关于科技 邀约", "关于科技"),
        ("找钢网 邀约的邮件", "找钢网"),
        ("与会人员有关的邀约", "与会人员有关"),
    ],
)
def test_search_prefix_never_shortens_a_literal_qualifier(query: str, qualifier: str) -> None:
    groups = semantic.semantic_term_groups(query)

    assert len(groups) == 2
    assert groups[0] == [qualifier]
    assert "邀请" in groups[1]


@pytest.mark.parametrize(
    "query",
    [
        "不要邀请",
        "没法参加",
        "没有人问我有没有空去参加活动",
        "问我能否不出席 海棠项目 邀约",
        "假的邀请",
        "没有退款的发票",
        "非会议的邀约",
        "会议或邀约",
        "do not invite",
        "no one asked if I could attend the meeting",
        "uninvited",
        "preinvitation",
        "invitation42",
        "éinvitation",
        "INVITE@example.org",
        "INVITE_42",
        "invite.example.org",
        "会议室",
        "开会员",
        '"会议邀请',
        "产品%_.*[测试]",
        "真假",
        "ordinary Quxbeem",
        "查理",
        "找钢网",
        "关于科技",
        "   %_   ",
    ],
)
def test_opaque_or_unsupported_query_keeps_the_literal_phrase(query: str) -> None:
    assert semantic.semantic_term_groups(query) == [[query.strip()]]


def test_group_limit_keeps_the_last_constraint() -> None:
    query = "邀请 退款 会议 改期 发票 报销"

    assert semantic.semantic_term_groups(query) == [[query]]


def test_quoted_concept_keeps_exact_phrase() -> None:
    assert semantic.semantic_term_groups('"会议邀请"') == [["会议邀请"]]


def test_quoted_words_stay_literal_with_an_expanded_concept() -> None:
    groups = semantic.semantic_term_groups("「没有退款」的会议")

    assert len(groups) == 2
    assert groups[0] == ["没有退款"]
    assert "会议" in groups[1]


def test_long_query_is_not_truncated_into_an_unqualified_invitation() -> None:
    query = "邀请 " + "甲" * 210 + "限本人"

    assert semantic.semantic_term_groups(query) == [[query]]


def test_whitespace_is_an_empty_search() -> None:
    assert semantic.semantic_term_groups(" \t\n") == []
