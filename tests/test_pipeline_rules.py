from app.models.text import normalize, redact


def test_normalize_keeps_it_department_word():
    assert "itsupport" in normalize("I need IT to look at my laptop")


def test_redaction():
    out, kinds = redact("my email is a.b@example.com and phone 050 123 4567")
    assert "[EMAIL]" in out and "email" in kinds
