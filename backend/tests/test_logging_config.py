import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import llm_client
from core import logging as app_logging


def _record(msg="hello", exc_info=None):
    record = logging.LogRecord("t", logging.INFO, __file__, 1, msg, None, exc_info)
    app_logging._ContextFilter().filter(record)
    return record


class ContextIdTests(unittest.TestCase):
    def test_ids_default_to_dash_and_are_stamped_on_records(self):
        record = _record()
        self.assertEqual((record.request_id, record.run_id, record.job_id), ("-", "-", "-"))

    def test_job_id_is_set_and_reset(self):
        token = app_logging.set_job_id("job-1")
        try:
            self.assertEqual(_record().job_id, "job-1")
        finally:
            app_logging.reset_job_id(token)
        self.assertEqual(_record().job_id, "-")


class JsonFormatterTests(unittest.TestCase):
    def test_unset_ids_are_omitted_and_set_ones_kept(self):
        token = app_logging.set_run_id("run-9")
        try:
            payload = json.loads(app_logging.JsonFormatter().format(_record("done")))
        finally:
            app_logging.reset_run_id(token)
        self.assertEqual(payload["message"], "done")
        self.assertEqual(payload["run_id"], "run-9")
        self.assertNotIn("request_id", payload)
        self.assertNotIn("job_id", payload)

    def test_exception_is_included(self):
        try:
            raise ValueError("boom")
        except ValueError:
            import sys
            payload = json.loads(app_logging.JsonFormatter().format(_record("x", sys.exc_info())))
        self.assertIn("ValueError: boom", payload["exception"])


class BuildConfigTests(unittest.TestCase):
    def test_default_is_console_only_and_noisy_loggers_are_pinned(self):
        with mock.patch.object(app_logging, "LOG_FILE", ""), mock.patch.object(app_logging, "LOG_FORMAT", "text"):
            config = app_logging._build_config()
        self.assertEqual(list(config["handlers"]), ["console"])
        self.assertEqual(config["loggers"]["urllib3"]["level"], "WARNING")
        self.assertEqual(config["handlers"]["console"]["formatter"], "default")

    def test_log_file_adds_a_rotating_handler_and_json_switches_formatter(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "app.log"
            with mock.patch.object(app_logging, "LOG_FILE", str(path)), \
                    mock.patch.object(app_logging, "LOG_FORMAT", "json"):
                config = app_logging._build_config()
            self.assertTrue(path.parent.is_dir())
            self.assertEqual(config["handlers"]["file"]["class"], "logging.handlers.RotatingFileHandler")
            self.assertEqual(config["handlers"]["file"]["formatter"], "json")
            self.assertEqual(config["root"]["handlers"], ["console", "file"])


class LlmCallLoggingTests(unittest.TestCase):
    def test_fast_call_logs_debug_with_tokens_and_no_prompt_text(self):
        body = {"model": "m1", "messages": [{"role": "user", "content": "SECRET-DOCUMENT-TEXT"}]}
        payload = {"usage": {"prompt_tokens": 12, "completion_tokens": 3}}
        with self.assertLogs("llm_client", level="DEBUG") as logs:
            llm_client._log_call(body, llm_client.time.monotonic(), 60, payload=payload)
        self.assertEqual(logs.records[0].levelno, logging.DEBUG)
        text = logs.output[0]
        self.assertIn("model=m1", text)
        self.assertIn("tokens_in=12 tokens_out=3", text)
        self.assertNotIn("SECRET-DOCUMENT-TEXT", text)

    def test_call_over_half_the_timeout_warns(self):
        with self.assertLogs("llm_client", level="DEBUG") as logs:
            llm_client._log_call({"model": "m1"}, llm_client.time.monotonic() - 40, 60)
        self.assertEqual(logs.records[0].levelno, logging.WARNING)
        self.assertIn("slow", logs.output[0])


if __name__ == "__main__":
    unittest.main()
