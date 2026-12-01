"""Unit tests for candidate-score math independent of database/model runtime."""

import unittest

from app.services.candidate_intelligence import combine_probabilities, smoothed_probability
from app.services.forecasting import ForecastEstimate


class TestCandidateIntelligenceMath(unittest.TestCase):
    def test_smoothed_probability_uses_prior_for_sparse_evidence(self):
        result = smoothed_probability(
            positive_count=1,
            sample_size=1,
            base_rate=0.5,
            prior_strength=20,
        )
        self.assertAlmostEqual(result, 11 / 21, places=6)

    def test_smoothed_probability_returns_base_rate_without_evidence(self):
        self.assertEqual(
            smoothed_probability(
                positive_count=0,
                sample_size=0,
                base_rate=0.5,
                prior_strength=20,
            ),
            0.5,
        )

    def test_experimental_blend_is_bounded_weighted_average(self):
        self.assertEqual(combine_probabilities(0.6, 0.8, 0.25), 0.65)

    def test_quantile_interval_produces_direction_feature(self):
        estimate = ForecastEstimate(
            horizon_trading_days=5,
            predicted_return_pct=1.2,
            q10_return_pct=-2.0,
            q50_return_pct=1.0,
            q90_return_pct=4.0,
        )
        self.assertIsNotNone(estimate.direction_probability)
        self.assertGreater(estimate.direction_probability, 0.5)

    def test_missing_quantiles_do_not_claim_probability(self):
        estimate = ForecastEstimate(horizon_trading_days=5, predicted_return_pct=1.2)
        self.assertIsNone(estimate.direction_probability)


if __name__ == "__main__":
    unittest.main()
