Recorded provider responses for the Under Scope tests (`tests/test_verify.py`,
`tests/integration/test_verify_api.py`). Shapes follow each vendor's documented
response format; identifiers and URLs are made up. No test reaches a real
provider: every outbound call is replaced by a fake serving one of these files,
and any other network access raises.
