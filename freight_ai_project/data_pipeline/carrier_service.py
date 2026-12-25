import psycopg2
from psycopg2.extras import RealDictCursor
from data_pipeline.config import config

class CarrierService:
    @staticmethod
    def match_carriers_for_rfq(
        origin_state: str = None,
        destination_state: str = None,
        equipment_type: str = None,
        commodity: str = None,
        limit: int = 10
    ) -> list:
        """
        Matches vetted motor carriers from the PostgreSQL carriers table
        based on the RFQ requirements (state lane, equipment type, cargo capability).
        """
        params = config.get_psycopg_params()
        try:
            conn = psycopg2.connect(**params)
        except Exception as e:
            print(f"⚠️ Could not connect to PostgreSQL for carrier matching: {e}")
            return []

        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                conditions = ["carrier_status = 'ACTIVE'"]
                query_params = []

                # Filter by origin state (carriers based in pickup state or destination)
                if origin_state and destination_state:
                    conditions.append("(state = %s OR state = %s)")
                    query_params.extend([origin_state.upper(), destination_state.upper()])
                elif origin_state:
                    conditions.append("state = %s")
                    query_params.append(origin_state.upper())

                # Filter by equipment type inside JSONB equipment_types array
                if equipment_type:
                    # Matches e.g. "Reefer" inside ["Reefer", "Dry Van"]
                    conditions.append("equipment_types::text ILIKE %s")
                    query_params.append(f"%{equipment_type}%")

                where_clause = " AND ".join(conditions)
                query = f"""
                SELECT 
                    dot_number,
                    mc_number,
                    legal_name,
                    dba_name,
                    city,
                    state,
                    phone,
                    email,
                    truck_count,
                    driver_count,
                    equipment_types,
                    cargo_types,
                    safety_rating
                FROM carriers
                WHERE {where_clause}
                ORDER BY truck_count DESC, legal_name ASC
                LIMIT %s;
                """
                query_params.append(limit)

                cur.execute(query, query_params)
                carriers = cur.fetchall()
                return [dict(c) for c in carriers]
        finally:
            conn.close()

if __name__ == "__main__":
    import json
    print("Testing carrier matching for Reefer load in TX/IL:")
    matches = CarrierService.match_carriers_for_rfq(
        origin_state="IL",
        destination_state="TX",
        equipment_type="Reefer",
        limit=5
    )
    print(f"Found {len(matches)} matching carriers:")
    print(json.dumps(matches, indent=2, default=str))
