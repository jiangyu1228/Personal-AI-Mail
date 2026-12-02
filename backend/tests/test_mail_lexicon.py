import pytest

from app.mail.lexicon import synonym_terms


@pytest.mark.parametrize(
    ("term", "synonym"),
    [
        ("约请", "邀请"),
        ("邀请函", "邀请"),
        ("合约", "合同"),
        ("支付", "付款"),
        ("退钱", "退款"),
        ("研讨会", "专题讨论会"),
    ],
)
def test_lexicon_returns_reviewed_synset_alternatives(term: str, synonym: str) -> None:
    alternatives = synonym_terms(term)

    assert synonym in alternatives
    assert term not in alternatives
    assert 1 <= len(alternatives) <= 4


@pytest.mark.parametrize(
    ("term", "unrelated"),
    [
        ("邀请", "招待"),
        ("邀请函", "约请"),
        ("退款", "偿还"),
        ("行程", "途径"),
        ("发票", "收据"),
    ],
)
def test_lexicon_avoids_other_senses_and_transitive_matches(term: str, unrelated: str) -> None:
    assert unrelated not in synonym_terms(term)


@pytest.mark.parametrize("term", ["", "请帮我找合同", "甲乙丙", "发票%_", "running"])
def test_lexicon_only_expands_known_complete_terms(term: str) -> None:
    assert synonym_terms(term) == ()


def test_lexicon_ignores_surrounding_whitespace() -> None:
    assert synonym_terms("  合约\t") == ("合同",)
