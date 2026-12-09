import importlib
import importlib.util
import threading
import time
import unittest


@unittest.skipUnless(importlib.util.find_spec("jsonschema"), "Requires MCP validation dependency")
class MCPValidationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec("mcp_validation"), "Isolated schema validator is missing")
        self.validate = importlib.import_module("mcp_validation").validate_arguments

    async def test_valid_and_invalid_data(self):
        schema = {"type": "object", "properties": {"n": {"type": "integer", "multipleOf": 5}},
                  "required": ["n"], "additionalProperties": False}
        self.assertTrue(await self.validate(schema, {"n": 10}, threading.Event()))
        self.assertFalse(await self.validate(schema, {"n": 3}, threading.Event()))

    async def test_pathological_pattern_is_killed_at_deadline(self):
        schema = {"type": "string", "pattern": "^(a+)+$"}
        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            await self.validate(schema, "a" * 100 + "!", threading.Event(), timeout=2)
        self.assertLess(time.monotonic() - started, 5)

    async def test_stop_prevents_validation_process(self):
        stop = threading.Event()
        stop.set()
        with self.assertRaises(InterruptedError):
            await self.validate({"type": "string"}, "x", stop)

    async def test_external_reference_never_fetches(self):
        schema = {"$ref": "http://127.0.0.1:1/must-not-fetch"}
        self.assertFalse(await self.validate(schema, {}, threading.Event()))


if __name__ == "__main__":
    unittest.main()
