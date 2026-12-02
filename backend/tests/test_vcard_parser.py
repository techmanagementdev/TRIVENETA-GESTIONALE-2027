from app.utils.vcard_parser import parse_vcard_file, vcard_to_dataframe_format


def test_parse_iphone_vcard_export_fields():
    text = """BEGIN:VCARD
VERSION:3.0
PRODID:-//Apple Inc.//iOS 17.0//EN
N:Doe;John;;;
FN:John Doe
item1.TEL;type=pref;type=CELL:+39 333 123 4567
item1.X-ABLabel:iPhone
EMAIL;type=INTERNET;type=HOME:john@example.com
ADR;type=HOME:;;Via Roma\\, 1;Milano;MI;20100;Italia
NOTE:Line one\\nLine two
END:VCARD
"""

    contacts = parse_vcard_file(text)

    assert contacts == [
        {
            "first_name": "John",
            "last_name": "Doe",
            "full_name": "John Doe",
            "phone": "+39 333 123 4567",
            "email": "john@example.com",
            "address": "Via Roma, 1 Milano MI 20100 Italia",
            "notes": "Line one\nLine two",
        }
    ]


def test_parse_folded_and_quoted_printable_values():
    text = """BEGIN:VCARD
VERSION:3.0
FN;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:Mario=20Rossi
TEL;TYPE=CELL:+39 340 000 0000
NOTE:This is a very long note that is folded
 across multiple vCard lines
END:VCARD
"""

    contacts = parse_vcard_file(text)

    assert contacts[0]["first_name"] == "Mario"
    assert contacts[0]["last_name"] == "Rossi"
    assert contacts[0]["phone"] == "+39 340 000 0000"
    assert contacts[0]["notes"] == "This is a very long note that is foldedacross multiple vCard lines"


def test_vcard_dataframe_format_has_stable_columns():
    contacts = parse_vcard_file(
        """BEGIN:VCARD
VERSION:3.0
FN:Jane Doe
TEL:+1 555 0100
END:VCARD
"""
    )

    columns, rows = vcard_to_dataframe_format(contacts)

    assert columns == ["first_name", "last_name", "full_name", "phone", "email", "address", "notes"]
    assert rows == [
        {
            "first_name": "Jane",
            "last_name": "Doe",
            "full_name": "Jane Doe",
            "phone": "+1 555 0100",
            "email": "",
            "address": "",
            "notes": "",
        }
    ]
