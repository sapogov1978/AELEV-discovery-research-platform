"""Contract tests for the owner-local operator API."""

import unittest

from deep_screening.api import (
    metrics,
    model_status,
    operator_dry_run_job_ids,
    overview,
    process_command,
    surfaces,
)
from deep_screening.intake_projection import AcceptanceProjection


class ApiSnapshotTests(unittest.TestCase):
    def test_operator_dry_run_accepts_only_exact_job_ids(self) -> None:
        job_id = "deep-screening-job:" + "a" * 64
        self.assertEqual(operator_dry_run_job_ids(job_id), frozenset({job_id}))
        with self.assertRaisesRegex(ValueError, "DSS_OPERATOR_DRY_RUN_JOB_IDS_INVALID"):
            operator_dry_run_job_ids("https://www.bybit.com/")

    def test_overview_names_the_only_future_input_and_reports_no_work(self) -> None:
        value = overview()
        self.assertEqual(value["owner"], "deep-screening")
        self.assertEqual(
            value["input"]["contracts"],
            ["AdvanceScreeningSiteAccepted", "UserResearchTargetAdmittedV2"],
        )
        self.assertEqual(value["input"]["scope_mode"], "INTERNET")
        self.assertEqual(value["input"]["queue_depth"], 0)
        self.assertEqual(value["input"]["received"], 0)
        self.assertEqual(value["input"]["user_list_domains"], 0)
        self.assertEqual(value["input"]["technical_failures"], 0)
        self.assertEqual(
            value["activity"],
            {
                "completed_last_hour": 0,
                "completed_last_24_hours": 0,
                "observed_at": value["snapshot_at"],
            },
        )
        self.assertEqual(
            value["processing"],
            {
                "state": "UNAVAILABLE",
                "requested": False,
                "command_available": False,
                "blocker": "DSS_MODEL_NOT_CONFIGURED",
                "revision": 0,
            },
        )
        self.assertNotIn("processing_state", value)
        self.assertEqual(value["product_state"], "IN_PROGRESS")

    def test_overview_projects_accepted_site_from_kafka(self) -> None:
        projection = AcceptanceProjection()
        projection.apply(
            b'{"source":"urn:aelev:advance-screening","type":"com.aelev.advance-screening-site-accepted.v1","time":"2026-10-27T00:00:00Z","data":{"site_id":"sha256:one","site_url":"https://example.test/","acceptance_id":"accept-one","recorded_at":"2026-10-27T00:00:00Z","admission_basis":"OPERATOR_ACCEPT"}}'
        )
        value = overview(projection)
        self.assertEqual(value["input"]["queue_depth"], 1)
        self.assertEqual(value["input"]["received"], 1)
        self.assertEqual(
            value["input"]["items"][0]["site_url"], "https://example.test/"
        )

    def test_revocation_removes_only_matching_acceptance(self) -> None:
        projection = AcceptanceProjection()
        projection.apply(
            b'{"source":"urn:aelev:advance-screening","type":"com.aelev.advance-screening-site-accepted.v1","data":{"site_id":"sha256:one","site_url":"https://example.test/","acceptance_id":"accept-one"}}'
        )
        projection.apply(
            b'{"source":"urn:aelev:advance-screening","type":"com.aelev.advance-screening-site-acceptance-revoked.v1","data":{"site_id":"sha256:one","acceptance_id":"accept-one"}}'
        )
        self.assertEqual(projection.snapshot()["count"], 0)
        self.assertEqual(projection.snapshot()["received_count"], 1)

    def test_revocation_before_acceptance_does_not_resurrect_it(self) -> None:
        projection = AcceptanceProjection()
        projection.apply(
            b'{"source":"urn:aelev:advance-screening","type":"com.aelev.advance-screening-site-acceptance-revoked.v1","data":{"site_id":"sha256:one","acceptance_id":"accept-one"}}'
        )
        projection.apply(
            b'{"source":"urn:aelev:advance-screening","type":"com.aelev.advance-screening-site-accepted.v1","data":{"site_id":"sha256:one","site_url":"https://example.test/","acceptance_id":"accept-one"}}'
        )
        self.assertEqual(projection.snapshot()["count"], 0)

    def test_model_connector_is_visible_without_claiming_ready(self) -> None:
        value = model_status()
        self.assertEqual(value["placement"], "SEPARATE_COMPUTE_MODULE")
        self.assertEqual(value["compute_mode"], "LOCAL_RELEASE")
        self.assertEqual(value["state"], "NOT_CONFIGURED")
        self.assertEqual(value["blocker"], "DSS_MODEL_NOT_CONFIGURED")
        self.assertEqual(value["capabilities"], ["INFERENCE", "LORA_ADAPTER"])
        self.assertFalse(value["processing_active"])

    def test_surface_list_is_empty_not_synthetic(self) -> None:
        value = surfaces()
        self.assertEqual(value["items"], [])
        self.assertEqual(value["total"], 0)

    def test_metrics_report_inactive_processing(self) -> None:
        rendered = metrics()
        self.assertIn("aelev_deep_screening_processing_active 0", rendered)
        self.assertIn("aelev_deep_screening_model_ready 0", rendered)
        self.assertIn("aelev_deep_screening_queue_depth 0", rendered)
        self.assertIn("aelev_deep_screening_enrichment_pending 0", rendered)
        self.assertIn("aelev_deep_screening_surface_sections 0", rendered)
        self.assertIn("aelev_deep_screening_surface_pages 0", rendered)
        self.assertIn("aelev_deep_screening_surface_packages_total 0", rendered)

    def test_resume_is_rejected_when_model_is_not_ready(self) -> None:
        class RepositoryStub:
            def command(self, *_args: object) -> dict[str, object]:
                raise AssertionError("repository command must not be reached")

        class ConnectorStub:
            def status(self) -> dict[str, object]:
                return {"state": "STOPPED"}

        with self.assertRaisesRegex(ValueError, "DSS_MODEL_NOT_READY"):
            process_command(
                RepositoryStub(),  # type: ignore[arg-type]
                ConnectorStub(),  # type: ignore[arg-type]
                {"action": "RESUME", "expected_revision": 0},
                "operator-test",
            )


if __name__ == "__main__":
    unittest.main()
