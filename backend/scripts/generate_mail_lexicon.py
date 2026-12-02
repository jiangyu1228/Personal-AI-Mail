"""由固定版本的 Chinese Open Wordnet 生成邮件检索采用的词表。"""

from argparse import ArgumentParser
from collections import defaultdict
from hashlib import sha256
from pathlib import Path

_SOURCE_SHA256 = "379fd2e41d3e1395f9f27cf23a39c6181849ffb4020c14a07ed2a4d4dd651122"
_OUTPUT_PATH = Path(__file__).resolve().parents[1] / "app/mail/lexicon_data/cow_synonyms.tsv"
_REVIEWED_GROUPS = (
    ("00301192-n", "班机", "航班"),
    ("00832778-v", "告知", "通知"),
    ("00892413-n", "专题讨论会", "研讨会"),
    ("02251743-v", "付款", "支付"),
    ("02284951-v", "退款", "退钱"),
    ("02384686-v", "约请", "邀请"),
    ("02409412-v", "雇佣", "雇用"),
    ("02498320-v", "预约", "预订"),
    ("02642814-v", "延期", "推迟"),
    ("06474122-n", "调查表", "问卷"),
    ("06520944-n", "合同", "合约"),
    ("06549661-n", "执照", "许可证"),
    ("06756267-n", "报价", "报价单"),
    ("07186148-n", "邀请", "邀请函"),
    ("08616311-n", "旅程", "行程"),
    ("13279262-n", "工资", "薪水", "薪金"),
    ("13324826-n", "邮费", "邮资"),
    ("15180082-n", "截止日期", "最后期限"),
)


def _render_lexicon(source: bytes) -> str:
    """校验固定版本与词项归属，保留审核过的词及其上游同义词集 ID。"""
    if sha256(source).hexdigest() != _SOURCE_SHA256:
        raise ValueError("原始词表的 SHA-256 与固定版本不一致。")

    source_groups: dict[str, set[str]] = defaultdict(set)
    for row in source.decode("utf-8").splitlines():
        fields = row.split("\t", 2)
        if len(fields) == 3 and fields[1] == "cmn:lemma":
            synset, _, term = fields
            source_groups[synset].add(term)

    rows = ["# Chinese Open Wordnet (2013, 2014), Francis Bond and Shan Wang. See COW-LICENSE.txt."]
    for synset, *terms in _REVIEWED_GROUPS:
        if not source_groups[synset].issuperset(terms):
            raise ValueError(f"审核词项与上游同义词集不一致：{synset}")
        rows.append("\t".join([synset, *terms]))
    return "\n".join(rows) + "\n"


def main() -> None:
    """从本地原始词表生成资源，或验证现有资源与生成结果匹配。"""
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="固定提交中的原始 wn-data-cmn.tab")
    parser.add_argument("--check", action="store_true", help="比较生成结果与当前文件")
    args = parser.parse_args()

    try:
        content = _render_lexicon(args.source.read_bytes())
        if args.check:
            if _OUTPUT_PATH.read_text(encoding="utf-8") != content:
                parser.exit(1, "当前词表与生成结果不一致。\n")
        else:
            _OUTPUT_PATH.write_text(content, encoding="utf-8", newline="\n")
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
