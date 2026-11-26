from email.header import Header
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import hashlib

from app.mail.parser import parse_raw_email


def test_parse_gbk_multipart_email_with_chinese_attachment() -> None:
    msg = MIMEMultipart()
    msg["Message-ID"] = "<msg-001@qq.com>"
    msg["Subject"] = Header("回复: Re: 11月项目进度报表", "gbk").encode()
    msg["From"] = f"{Header('张三', 'gbk').encode()} <zhangsan@qq.com>"
    msg["To"] = "owner@qq.com, teammate@qq.com"
    msg["Date"] = "Wed, 25 Nov 2026 20:30:00 +0800"

    body_part = MIMEText("你好，请查收附件中的中文报表！", "plain", "gbk")
    msg.attach(body_part)

    att_bytes = "姓名,分数\n李四,98\n".encode("utf-8")
    att_part = MIMEApplication(att_bytes)
    encoded_filename = Header("测试成绩单_2026.csv", "gbk").encode()
    att_part.add_header(
        "Content-Disposition", f'attachment; filename="{encoded_filename}"'
    )
    msg.attach(att_part)

    raw_bytes = msg.as_bytes()
    parsed = parse_raw_email(raw_bytes)

    assert parsed.internet_message_id == "<msg-001@qq.com>"
    assert parsed.subject == "回复: Re: 11月项目进度报表"
    assert parsed.normalized_subject == "11月项目进度报表"
    assert "张三" in parsed.sender
    assert "zhangsan@qq.com" in parsed.sender
    assert len(parsed.to_recipients) == 2
    assert "你好，请查收附件中的中文报表！" in parsed.body_text
    assert parsed.received_at.utcoffset().total_seconds() == 0
    assert parsed.received_at.hour == 12  # 20:30 +08:00 -> 12:30 UTC

    assert len(parsed.attachments) == 1
    att = parsed.attachments[0]
    assert att.filename == "测试成绩单_2026.csv"
    assert att.payload == att_bytes
    assert att.size_bytes == len(att_bytes)
    assert att.checksum_sha256 == hashlib.sha256(att_bytes).hexdigest()


def test_parse_html_only_email_and_corrupted_bytes_fallback() -> None:
    html_raw = (
        b"Subject: HTML Notice\r\n"
        b"From: notice@bank.example.com\r\n"
        b"Content-Type: text/html; charset=unknown-8bit\r\n\r\n"
        b"<html><head><style>.hide{display:none}</style><script>alert(1)</script></head>"
        b"<body><h1>Monthly Bill</h1><p>Amount: 128.00 CNY</p>\xff\xfe</body></html>"
    )
    parsed = parse_raw_email(html_raw)
    assert parsed.subject == "HTML Notice"
    assert "Monthly Bill" in parsed.body_text
    assert "Amount: 128.00 CNY" in parsed.body_text
    assert "alert(1)" not in parsed.body_text
    assert ".hide" not in parsed.body_text
