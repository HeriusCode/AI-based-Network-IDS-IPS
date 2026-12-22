import csv
import tempfile
import unittest
from pathlib import Path

from app.services.detection_pipeline import DetectionCsvWorker


class _FakeAiClient:
    def __init__(self) -> None:
        self.seen: list[int] = []

    def detect(self, records: list[dict]) -> dict:
        self.seen.extend(int(record["Row ID"]) for record in records)
        return {
            "model_version": "test-model",
            "predictions": [
                {"label": "BENIGN", "attack_score": 0.01, "risk_level": "LOW"}
                for _record in records
            ],
        }

    def classify_attack(self, records: list[dict]) -> dict:
        return {"predictions": []}


class DetectionCsvWorkerTests(unittest.TestCase):
    def _write_csv(self, directory: str, row_count: int) -> Path:
        path = Path(directory) / "flows.csv"
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=["Row ID", "Value"])
            writer.writeheader()
            for index in range(row_count):
                writer.writerow({"Row ID": index, "Value": index * 2})
        return path

    def test_large_csv_is_sampled_evenly_across_complete_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            client = _FakeAiClient()
            worker = DetectionCsvWorker(
                self._write_csv(directory, 100), client, batch_size=4, max_rows=10
            )

            result = worker._run_pipeline()

        self.assertEqual(client.seen, [5, 15, 25, 35, 45, 55, 65, 75, 85, 95])
        self.assertEqual(result["total"], 10)
        self.assertEqual(result["source_total_rows"], 100)
        self.assertEqual(result["sampling_method"], "uniform")
        self.assertTrue(result["limited"])

    def test_small_csv_analyses_every_row(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            client = _FakeAiClient()
            worker = DetectionCsvWorker(
                self._write_csv(directory, 3), client, batch_size=2, max_rows=10
            )

            result = worker._run_pipeline()

        self.assertEqual(client.seen, [0, 1, 2])
        self.assertEqual(result["source_total_rows"], 3)
        self.assertEqual(result["sampling_method"], "all")
        self.assertFalse(result["limited"])

    def test_empty_csv_records_are_not_counted_or_sent_to_ai(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = self._write_csv(directory, 3)
            with path.open("a", newline="", encoding="utf-8") as handle:
                handle.write(",\n,\n")
            client = _FakeAiClient()
            worker = DetectionCsvWorker(path, client, batch_size=2, max_rows=10)

            result = worker._run_pipeline()

        self.assertEqual(client.seen, [0, 1, 2])
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["source_total_rows"], 3)


if __name__ == "__main__":
    unittest.main()
