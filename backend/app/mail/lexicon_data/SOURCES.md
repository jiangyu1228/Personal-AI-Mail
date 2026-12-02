# 中文邮件检索词表来源

`cow_synonyms.tsv` 摘自 Open Multilingual Wordnet 数据仓库中的 Chinese Open Wordnet，版权归 Francis Bond 和 Shan Wang（2013、2014）。上游许可允许使用、复制、修改和分发，要求在所有副本及衍生版本中保留版权声明、条款和免责声明。完整许可证随词表分发。[固定版本的数据文件](https://github.com/omwn/omw-data/blob/406bf83b3c507a3d1f26e88252d5d66893fd36bf/wns/cow/wn-data-cmn.tab) · [固定版本的许可证](https://github.com/omwn/omw-data/blob/406bf83b3c507a3d1f26e88252d5d66893fd36bf/wns/cow/LICENSE)

引用 Shan Wang 和 Francis Bond，*Building the Chinese Open Wordnet (COW): Starting from Core Synsets*，第六届国际自然语言处理联合会议（2013），第 10–18 页。[上游引用信息](https://github.com/omwn/omw-data/blob/406bf83b3c507a3d1f26e88252d5d66893fd36bf/wns/cow/citation.bib)

每行保留原始同义词集 ID 和人工筛选的邮件常用词，排除了容易混淆的词义。更新或校验词表时，从固定提交取得原始 TSV 并运行以下项目脚本。生成会核对输入文件的 SHA-256 和每个选中词项的归属。

```sh
python backend/scripts/generate_mail_lexicon.py path/to/wn-data-cmn.tab
python backend/scripts/generate_mail_lexicon.py path/to/wn-data-cmn.tab --check
```
