from tinynotice import Account, Notice

ADA = Account("Ada", "token-1")


def test_a_field_is_replaced_by_its_value():
    assert Notice("Hello {account}, {count} new").render(account=ADA, count=3) == "Hello Ada, 3 new"


def test_a_format_spec_applies_to_the_value():
    assert Notice("{total:.2f} due").render(total=9.5) == "9.50 due"


def test_doubled_braces_are_literal():
    assert Notice("{{account}}").render(account=ADA) == "{account}"


def test_fields_are_listed_in_order():
    assert Notice("{b} and {a}").fields() == ["b", "a"]


def test_html_is_escaped():
    assert Notice("{name} & co").render_html(name="<Ada>") == "<p>&lt;Ada&gt; &amp; co</p>"
