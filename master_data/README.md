# Master Data: Freight Cost Intelligence & External Datasets

This folder stores all downloaded and processed datasets derived from the external URLs in the freight cost pipeline:

```
master_data/
├── census_zip_coordinates.csv   # Link 1: US Census Bureau Gazetteer (ZIP -> lat/lon)
├── eia_diesel_prices.csv        # Link 2: U.S. EIA weekly retail diesel benchmarks
├── master_freight_costs.csv     # Consolidated Master Dataset (all components merged)
├── transport_vehicles.csv       # Master catalog of all transport vehicles, capacities & specs
└── README.md                    # Data dictionary and guide
```

---

## 🔗 Source Links & Dataset Breakdown

| File | External Source URL | Description & Columns |
|---|---|---|
| [`census_zip_coordinates.csv`](file:///home/rohith/freight_brokers_AI_project/master_data/census_zip_coordinates.csv) | `https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2023_Gazetteer/2023_Gaz_zcta_national.zip` | US Census Bureau national ZCTA dataset. Converts raw census tab-delimited files into standardized `zip`, `city`, `state`, `lat`, `lon`, and `hub_type`. |
| [`eia_diesel_prices.csv`](file:///home/rohith/freight_brokers_AI_project/master_data/eia_diesel_prices.csv) | `https://api.eia.gov/v2/petroleum/pri/gnd/data/` | U.S. Energy Information Administration (EIA) weekly retail on-highway diesel fuel prices. Contains `period`, `region_code`, `region_name`, and `price_per_gallon`. |
| [`master_freight_costs.csv`](file:///home/rohith/freight_brokers_AI_project/master_data/master_freight_costs.csv) | **Consolidated Master Engine** | Merges all sources to compute `effective_mpg`, `fuel_cost`, `driver_cost_total`, `carrier_cost_est`, `customer_price_est`, and `rate_per_mile`. |
| [`transport_vehicles.csv`](file:///home/rohith/FreightProject/freight_brokers_AI_project/master_data/transport_vehicles.csv) | **Transport Vehicle Master** | Master catalog of all demo/production transport vehicles (`DRY_VAN`, `REEFER`, `FLATBED`, `STEP_DECK`, `CONESTOGA`, `POWER_ONLY`, `BOX_TRUCK`, `SPRINTER_VAN`, `HOTSHOT`, `TANKER`, `HEAVY_HAUL`, `LOWBOY`, `INTERMODAL_CONTAINER`, `AUTO_CARRIER`, `DUMP_TRUCK`) with aliases, payload limits, dimensions, MPG, and surcharges. |

Runtime routing does not use saved lane distances. The freight cost dataset remains available for cost and pricing benchmarks.

---

## 🚀 How to Run the Downloader Script

To re-download from all links, refresh data, and generate/update the CSV files in `master_data/`:

```bash
# 1. Download and convert all datasets into CSV files
python3 download_and_build_master_data.py

# 2. Provide your EIA API key for live weekly diesel updates
EIA_API_KEY=your_eia_key python3 download_and_build_master_data.py

# 3. Download and automatically sync into PostgreSQL master_data table
python3 download_and_build_master_data.py --sync-db
```
