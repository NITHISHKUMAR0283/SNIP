import unittest

from ac24_lab_report import _failure_results


class Ac24LabReportTests(unittest.TestCase):
    def test_failure_results_handle_asyncio_debug_output(self):
        output = (
            "test_click (test_worker.WorkerTests.test_click) ... "
            "Executing <Task finished name='Task-1'>\n"
            "ok\n"
            "test_mail (test_mail.MailTests.test_mail) ... FAIL\n"
        )

        self.assertEqual(
            _failure_results(output),
            {"test_click": "ok", "test_mail": "FAIL"},
        )


if __name__ == "__main__":
    unittest.main()
