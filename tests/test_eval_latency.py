import json
import unittest
from unittest.mock import MagicMock, patch

import requests

from eval.latency import summarize, turn


def row(ttft, total, error=None):
    return {"retrieval_ms": 100, "ttft_ms": ttft, "total_ms": total, "error": error}


class SummarizeTest(unittest.TestCase):
    def test_median_and_max(self):
        s = summarize([row(1000, 5000), row(3000, 9000), row(2000, 7000)])
        self.assertEqual((s["ttft_p50_ms"], s["ttft_max_ms"], s["total_p50_ms"], s["errors"]), (2000, 3000, 7000, 0))

    def test_failed_turn_counts_as_error_and_never_as_a_fast_one(self):
        s = summarize([row(2000, 7000), row(None, 50), row(10, 20, "turno terminou em erro")])
        self.assertEqual((s["errors"], s["ttft_p50_ms"], s["total_p50_ms"]), (2, 2000, 7000))

    def test_all_failed_has_no_latency(self):
        self.assertEqual(summarize([row(None, 50)]), {"turns": 1, "errors": 1})


class TurnTest(unittest.TestCase):
    def run_turn(self, *events):
        resp = MagicMock()
        resp.__enter__.return_value.iter_lines.return_value = [f"data: {json.dumps(e)}" for e in events]
        with patch("eval.latency.requests.post", return_value=resp):
            return turn("http://x", "q", "hybrid")

    def test_only_a_finished_generation_is_ok(self):
        meta, token, done = {"type": "meta", "stats": {}}, {"type": "token", "delta": "a"}, {"type": "done"}
        self.assertIsNone(self.run_turn(meta, token, done)["error"])
        self.assertEqual(self.run_turn(meta, token)["error"], "stream interrompido")
        canned = {"type": "meta", "stats": {"mode": "refused_no_evidence"}}
        with patch("eval.latency.requests.post", side_effect=requests.ConnectionError):
            self.assertEqual(turn("http://x", "q", "hybrid")["error"], "transporte: ConnectionError")
        self.assertIn("sem geração", self.run_turn(canned, token, done)["error"])


if __name__ == "__main__":
    unittest.main()
