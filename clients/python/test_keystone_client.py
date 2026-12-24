import io
from contextlib import redirect_stdout
import unittest
from xml.etree import ElementTree
from unittest.mock import patch
from urllib.error import HTTPError

from keystone_client.client import KeystoneClient
from keystone_client.edi_builder import EdiBuilder
from keystone_client.models import HealthStatus, ParseResult
from simulator.load_generator import main as simulator_main


class ParseErrorTests(unittest.TestCase):
    def test_invalid_success_body_returns_a_failed_parse(self):
        for body in (b"<html>Maintenance</html>", b"[]", b"null", b"\xff"):
            with self.subTest(body=body):
                stream = io.BytesIO(body)
                with patch("keystone_client.client.urllib.request.urlopen", return_value=stream):
                    result = KeystoneClient().parse_document("x12", "ISA")
                self.assertFalse(result.success)
                self.assertEqual(result.ast, {})
                self.assertEqual(result.errors, ["Expected a JSON parse result object from Keystone"])
                self.assertTrue(stream.closed)

    def test_malformed_result_fields_are_not_treated_as_success(self):
        for body in (b'{"success":"false"}', b'{"success":1}', b'{"success":true,"ast":[]}',
                     b'{"success":true,"errors":"missing"}', b'{"success":true,"warnings":[1]}',
                     b'{"success":true,"ast":null}'):
            with self.subTest(body=body):
                with patch("keystone_client.client.urllib.request.urlopen", return_value=io.BytesIO(body)):
                    result = KeystoneClient().parse_document("x12", "ISA")
                self.assertIs(result.success, False)
                self.assertEqual(result.ast, {})
                self.assertEqual(result.errors, ["Expected a JSON parse result object from Keystone"])

    def test_gateway_structured_diagnostics_are_preserved(self):
        body = b'{"success":false,"ast":{},"errors":[{"message":"Bad segment","code":"BAD_SEGMENT","line":3}],"warnings":[{"message":"Check count","code":"COUNT"}]}'
        with patch("keystone_client.client.urllib.request.urlopen", return_value=io.BytesIO(body)):
            result = KeystoneClient().parse_document("x12", "ISA")
        self.assertFalse(result.success)
        self.assertEqual(result.errors, [{"message": "Bad segment", "code": "BAD_SEGMENT", "line": 3}])
        self.assertEqual(result.warnings, [{"message": "Check count", "code": "COUNT"}])

    def test_valid_success_body_preserves_parse_result(self):
        stream = io.BytesIO(b'{"success":true,"ast":{"segments":1},"warnings":["notice"]}')
        with patch("keystone_client.client.urllib.request.urlopen", return_value=stream):
            result = KeystoneClient().parse_document("x12", "ISA")
        self.assertTrue(result.success)
        self.assertEqual(result.ast, {"segments": 1})
        self.assertEqual(result.warnings, ["notice"])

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


class SimulatorTests(unittest.TestCase):
    def test_cli_dispatches_every_requested_transmission(self):
        for workers, requests in ((4, 2), (3, 5), (2, 4)):
            with self.subTest(workers=workers, requests=requests):
                output = io.StringIO()
                argv = ["keystone-simulator", "-c", str(workers), "-n", str(requests)]
                with patch("sys.argv", argv), redirect_stdout(output), \
                     patch.object(KeystoneClient, "check_health", return_value=HealthStatus("UP", "test")), \
                     patch.object(KeystoneClient, "parse_document", return_value=ParseResult(True)) as sent:
                    simulator_main()
                self.assertEqual(sent.call_count, requests)
                self.assertIn(f"{requests} / {requests} (100.0%)", output.getvalue())


class EdiBuilderTests(unittest.TestCase):
    def test_x12_control_number_is_zero_padded_in_both_fixed_width_fields(self):
        payload = EdiBuilder.build_x12_850(control_num="42")
        header, *_, trailer = payload.splitlines()
        self.assertEqual(len(header.encode("ascii")), 106)
        self.assertEqual(header.split("*")[13], "000000042")
        self.assertEqual(trailer, "IEA*1*000000042~")

    def test_x12_rejects_oversized_fixed_width_elements(self):
        for kwargs in ({"sender_id": "S" * 16}, {"receiver_id": "R" * 16},
                       {"control_num": "1234567890"}, {"control_num": "A1"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                EdiBuilder.build_x12_850(**kwargs)


    def test_x12_builder_rejects_invalid_purchase_order_fields(self):
        for kwargs in ({"po_number":""}, {"po_number":"A*B"}, {"po_number":"A~B"},
                       {"po_number":"A\nB"}, {"po_number":"A>B"}, {"item_qty":True},
                       {"item_qty":0}, {"item_qty":-1}, {"item_qty":1.5},
                       {"unit_price":float("nan")}, {"unit_price":float("inf")},
                       {"unit_price":-0.01}, {"unit_price":True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                EdiBuilder.build_x12_850(**kwargs)
        payload=EdiBuilder.build_x12_850(po_number="PO-42",item_qty=1,unit_price=0.0)
        self.assertIn("BEG*00*SA*PO-42",payload)
        self.assertIn("PO1*1*1*EA*0.00",payload)

    def test_iso20022_rejects_nonfinite_currency_amounts(self):
        for amount in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(amount=amount), self.assertRaisesRegex(ValueError, "finite"):
                EdiBuilder.build_iso20022_pain001(amount=amount)

    def test_iso20022_formats_the_same_decimal_in_control_sum_and_transfer(self):
        root = ElementTree.fromstring(EdiBuilder.build_iso20022_pain001(amount=12.5))
        ns = {"n": "urn:iso:std:iso:20022:tech:xsd:pain.001.001.09"}
        self.assertEqual(root.findtext(".//n:CtrlSum", namespaces=ns), "12.50")
        self.assertEqual(root.findtext(".//n:InstdAmt", namespaces=ns), "12.50")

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
