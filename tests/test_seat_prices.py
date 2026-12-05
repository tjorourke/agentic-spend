import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir))
os.environ.setdefault("AGENTIC_SPEND_DATA_DIR", tempfile.mkdtemp(prefix="agentic-spend-test-"))

import seat_prices  # noqa: E402


class SeatPriceKeyTests(unittest.TestCase):
    def test_pipe_in_account_key_is_accepted(self):
        key = "grok-bot:google-oauth2|user_01KHHG4A8KXQ7M4XYFSPREVH6R"
        account, entry = seat_prices.validate_body(
            {"accountUuid": key, "amount": 20, "currency": "GBP"}
        )
        self.assertEqual(account, key)
        self.assertEqual(entry["amount"], 20)
        self.assertEqual(entry["currency"], "GBP")
        with self.assertRaises(ValueError):
            seat_prices.validate_body({"accountUuid": "grok-bot:../x", "amount": 20, "currency": "GBP"})


if __name__ == "__main__":
    unittest.main()
