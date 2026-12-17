import io
import unittest
from xml.etree import ElementTree
from unittest.mock import patch
from urllib.error import HTTPError

from keystone_client.client import KeystoneClient
from keystone_client.edi_builder import EdiBuilder


class ParseErrorTests(unittest.TestCase):
    def test_proxy_error_without_a_json_envelope_returns_a_failed_parse(self):
        for body in (b"<html>Bad Gateway</html>", b"[]", b""):
            with self.subTest(body=body):
                stream = io.BytesIO(body)
                error = HTTPError("http://localhost/api/v1/parse", 502, "Bad Gateway", None, stream)
                with patch("keystone_client.client.urllib.request.urlopen", side_effect=error):
                    result = KeystoneClient().parse_document("x12", "ISA")
                self.assertFalse(result.success)
                self.assertEqual(result.ast, {})
                self.assertEqual(result.errors, ["HTTP Error 502: Bad Gateway"])
                self.assertTrue(stream.closed)

    def test_gateway_json_error_is_preserved_and_closed(self):
        stream = io.BytesIO(b'{"error":"Missing interchange header"}')
        error = HTTPError("http://localhost/api/v1/parse", 400, "Bad Request", None, stream)
        with patch("keystone_client.client.urllib.request.urlopen", side_effect=error):
            result = KeystoneClient().parse_document("x12", "")
        self.assertEqual(result.errors, ["Missing interchange header"])
        self.assertTrue(stream.closed)


class EdiBuilderTests(unittest.TestCase):
    def test_iso20022_keeps_company_names_and_ids_as_xml_text(self):
        payload = EdiBuilder.build_iso20022_pain001(
            msg_id="R&D batch", debtor_name="A & B Logistics",
            creditor_name="Müller & Sons",
        )
        root = ElementTree.fromstring(payload)
        ns = {"n": "urn:iso:std:iso:20022:tech:xsd:pain.001.001.09"}
        self.assertEqual(root.findtext(".//n:MsgId", namespaces=ns), "R&D batch")
        self.assertEqual(root.findtext(".//n:Dbtr/n:Nm", namespaces=ns), "A & B Logistics")
        self.assertEqual(root.findtext(".//n:Cdtr/n:Nm", namespaces=ns), "Müller & Sons")

    def test_edifact_order_counts_header_and_trailer_in_message_total(self):
        segments = EdiBuilder.build_edifact_orders().splitlines()
        header = next(i for i, line in enumerate(segments) if line.startswith("UNH+"))
        trailer = next(i for i, line in enumerate(segments) if line.startswith("UNT+"))
        _, count, reference = segments[trailer].rstrip("'").split("+")
        self.assertEqual(int(count), trailer - header + 1)
        self.assertEqual(reference, segments[header].split("+")[1])
        self.assertTrue(segments[0].startswith("UNB+"))
        self.assertTrue(segments[-1].startswith("UNZ+"))


if __name__ == "__main__":
    unittest.main()
