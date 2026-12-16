# Keystone Python client

Use the SDK to query a running Keystone gateway and submit documents for parsing.
The simulator generates synthetic X12, EDIFACT, HL7, and ISO 20022 traffic for a
gateway you control.

From the repository root:

```sh
python -m pip install ./clients/python
keystone-simulator --help
```

The SDK and the simulator are clients only; neither starts a Keystone server.
