class TerrainAnalysisService:
    """Expose only persisted lane terrain summaries; do not fabricate segment data."""

    @staticmethod
    def analyze(master_cost: dict | None) -> dict:
        if not master_cost:
            return {
                "terrain_breakdown": None,
                "elevation_gain_ft": None,
                "elevation_loss_ft": None,
                "average_gradient_percent": None,
                "maximum_gradient_percent": None,
                "terrain_adjustment": None,
                "status": "UNAVAILABLE",
                "source": None,
            }
        climb = master_cost.get("total_climb_ft")
        return {
            "terrain_breakdown": None,
            "elevation_gain_ft": float(climb) if climb not in (None, "") else None,
            "elevation_loss_ft": None,
            "average_gradient_percent": None,
            "maximum_gradient_percent": None,
            "terrain_adjustment": None,
            "classification": master_cost.get("terrain_classification"),
            "status": "SUMMARY_ONLY",
            "source": "master_data/master_freight_costs.csv",
        }
