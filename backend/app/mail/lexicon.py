from collections import defaultdict
from functools import cache
from importlib.resources import files

_MAX_ALTERNATIVES = 4


@cache
def _synonym_index() -> dict[str, tuple[str, ...]]:
    """加载随包分发的词表，只连接同一行中经过审核的词。"""
    resource = files("app.mail").joinpath("lexicon_data", "cow_synonyms.tsv")
    candidates: dict[str, set[str]] = defaultdict(set)
    for row in resource.read_text(encoding="utf-8").splitlines():
        if not row or row.startswith("#"):
            continue
        _, *terms = row.split("\t")
        for term in terms:
            candidates[term].update(other for other in terms if other != term)

    return {
        term: tuple(sorted(alternatives)[:_MAX_ALTERNATIVES])
        for term, alternatives in candidates.items()
    }


def synonym_terms(term: str) -> tuple[str, ...]:
    """离线查找完整词项的直接同义词，返回最多四个去重候选。"""
    return _synonym_index().get(term.strip(), ())
