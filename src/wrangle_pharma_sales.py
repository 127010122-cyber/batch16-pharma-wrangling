
"""
+----------------------------------------------------------+
|             PHARMA SALES DATA WRANGLING                  |
+----------------------------------------------------------+
| Project   : Multi-Source Pharma Sales Data Wrangling     |
| Batch     : 16                                           |
| Language  : Python                                       |
| Database  : PostgreSQL                                   |
+----------------------------------------------------------+
| OBJECTIVE:                                               |
| Clean, validate, and integrate multi-source pharma      |
| sales data, apply business rules, calculate revenue,    |
| and generate reliable sales and territory summaries.   |
+----------------------------------------------------------+
| INPUT: ERP Orders, Drug Pricing, Field Sales Adjustments |
| PROCESS: Read, Clean, Validate, Join, Calculate, Store   |
| OUTPUT: Sales, Quarantine, Territory Summary             |
+----------------------------------------------------------+

PSEUDOCODE
START
1. Import libraries and read configuration.
2. Initialize logging and connect to database.
3. Read three CSV files.
4. Clean data and remove duplicates.
5. Validate orders and quarantine invalid records.
6. Join orders with pricing and adjustments.
7. Apply rebate and status overrides.
8. Calculate revenue and revenue tiers.
9. Generate territory performance summary.
10. Save all results into database.
END
"""

# 1. IMPORT LIBRARIES
import logging
import configparser
from pathlib import Path
import pandas as pd
from sqlalchemy import create_engine, URL, text

# 2. READ CONFIGURATION
ROOT = Path(__file__).resolve().parent.parent
config = configparser.ConfigParser()
config.read(ROOT / "config/settings.ini")

rules = config["business_rules"]
paths = config["paths"]

MAX_REBATE = float(rules["max_allowed_rebate_pct"])
COLD_FEE = float(rules["cold_chain_surcharge_per_vial"])
PLATINUM = float(rules["platinum_order_threshold"])
GOLD = float(rules["gold_order_threshold"])
DATA = ROOT / paths["incoming_dir"]

# 3. INITIALIZE LOGGING
log = ROOT / paths["log_file"]
log.parent.mkdir(parents=True, exist_ok=True)

logger = logging.getLogger()
logger.setLevel(logging.INFO)
logger.handlers.clear()

file_handler = logging.FileHandler(
    log, mode="a", encoding="utf-8"
)
file_handler.setLevel(logging.INFO)

console_handler = logging.StreamHandler()
console_handler.setLevel(logging.INFO)

formatter = logging.Formatter(
    "%(asctime)s - %(levelname)s - %(message)s"
)

file_handler.setFormatter(formatter)
console_handler.setFormatter(formatter)

logger.addHandler(file_handler)
logger.addHandler(console_handler)

logging.info("PHARMA SALES DATA WRANGLING STARTED")
logging.info("Logging initialized successfully")
logging.info("Log file location: %s", log.resolve())


# 4. CONNECT TO DATABASE
def connect_database():
    db = config["database"]

    url = URL.create(
        "postgresql+psycopg2",
        username=db["user"],
        password=db["password"],
        host=db["host"],
        port=int(db["port"]),
        database=db["dbname"]
    )

    engine = create_engine(url)
    logging.info("Database engine created successfully")

    sql = (ROOT / paths["sql_init_file"]).read_text()

    with engine.begin() as conn:
        for statement in sql.split(";"):
            if statement.strip():
                conn.execute(text(statement))

    logging.info("Database connection established")
    logging.info("Output tables initialized successfully")

    return engine

# 5. READ INPUT FILES
def read_data():
    logging.info("Reading incoming CSV files")

    erp = pd.read_csv(DATA / "erp_pharmacy_orders.csv")
    pricing = pd.read_csv(DATA / "drug_pricing_master.csv")
    adjustments = pd.read_csv(DATA / "field_sales_adjustments.csv")

    logging.info("ERP orders loaded: %s records", len(erp))
    logging.info("Drug pricing master loaded: %s records", len(pricing))
    logging.info("Field sales adjustments loaded: %s records",
                 len(adjustments))

    return erp, pricing, adjustments

# 6. CLEAN AND STANDARDIZE DATA
def clean_data(erp, pricing, adjustments):
    logging.info("Data cleaning started")

    for df in [erp, pricing, adjustments]:
        for col in df.select_dtypes(include="object"):
            df[col] = df[col].str.strip()

    for col in ["order_id", "hcp_id", "hcp_name",
                "territory", "drug_code", "erp_status"]:
        erp[col] = erp[col].str.upper()

    pricing["drug_code"] = pricing["drug_code"].str.upper()
    adjustments["order_id"] = adjustments["order_id"].str.upper()
    adjustments["override_status"] = (
        adjustments["override_status"].str.upper()
    )

    erp["raw_vials_qty"] = erp["vials_qty"]
    erp["vials_qty"] = pd.to_numeric(
        erp["vials_qty"], errors="coerce"
    )
    erp["erp_rebate_pct"] = pd.to_numeric(
        erp["erp_rebate_pct"], errors="coerce"
    )
    adjustments["override_rebate_pct"] = pd.to_numeric(
        adjustments["override_rebate_pct"], errors="coerce"
    )

    pricing["requires_cold_chain"] = (
        pricing["requires_cold_chain"].astype(str).str.lower()
        .map({"true": True, "false": False}).fillna(False)
    )

    before = len(erp)
    erp = erp.drop_duplicates("order_id", keep="last")

    logging.info("Text standardization completed")
    logging.info("Numeric and Boolean conversions completed")
    logging.info("Duplicate orders removed: %s", before - len(erp))
    logging.info("Unique ERP orders remaining: %s", len(erp))

    return erp, pricing, adjustments

# 7. VALIDATE ORDERS
def validate_orders(erp, pricing):
    logging.info("Order validation started")

    df = erp.merge(
        pricing[["drug_code"]],
        on="drug_code",
        how="left",
        indicator=True
    )

    df["rejection_reason"] = ""

    checks = [
        (
            df["hcp_id"].isna() | (df["hcp_id"] == ""),
            "Missing mandatory HCP ID"
        ),
        (
            df["vials_qty"].isna() | (df["vials_qty"] <= 0),
            "Invalid non-positive vial quantity"
        ),
        (
            df["_merge"] == "left_only",
            "Unknown or missing drug code"
        )
    ]

    for condition, reason in checks:
        df.loc[
            (df["rejection_reason"] == "") & condition,
            "rejection_reason"
        ] = reason

    rejected = df[df["rejection_reason"] != ""]
    valid = df[df["rejection_reason"] == ""].copy()

    quarantine = rejected[
        ["order_id", "hcp_id", "drug_code",
         "raw_vials_qty", "rejection_reason"]
    ].rename(columns={
        "order_id": "raw_order_id",
        "hcp_id": "raw_hcp_id",
        "drug_code": "raw_drug_code"
    })

    quarantine["raw_vials_qty"] = (
        quarantine["raw_vials_qty"].astype(str)
    )
    valid["vials_qty"] = valid["vials_qty"].astype(int)

    logging.info("Order validation completed")
    logging.info("Valid orders: %s", len(valid))
    logging.info("Rejected orders: %s", len(quarantine))

    for reason, count in quarantine["rejection_reason"].value_counts().items():
        logging.info("Rejected due to '%s': %s", reason, count)

    return valid.drop(
        columns=["_merge", "rejection_reason"]
    ), quarantine

# 8. TRANSFORM DATA AND CALCULATE REVENUE
def transform_data(valid, pricing, adjustments):
    logging.info("Data transformation started")

    df = valid.merge(pricing, on="drug_code", how="left")
    df = df.merge(adjustments, on="order_id", how="left")

    df["applied_rebate_pct"] = (
        df["override_rebate_pct"]
        .fillna(df["erp_rebate_pct"])
        .fillna(0)
        .clip(lower=0, upper=MAX_REBATE)
    )

    df["order_status"] = (
        df["override_status"]
        .fillna(df["erp_status"])
        .str.upper()
    )

    before = len(df)
    df = df[df["order_status"] != "CANCELLED"].copy()

    logging.info("Status and rebate overrides applied")
    logging.info("Cancelled orders removed: %s", before - len(df))

    dates = df["order_date"].astype(str).str.strip()

    df["order_date"] = pd.to_datetime(
        dates, format="%Y-%m-%d", errors="coerce"
    )

    missing = df["order_date"].isna()

    df.loc[missing, "order_date"] = pd.to_datetime(
        dates[missing], format="%d/%m/%Y", errors="coerce"
    )

    if df["order_date"].isna().any():
        raise ValueError("Invalid order date found")

    df["order_date"] = df["order_date"].dt.date

    df["gross_amount"] = (
        df["vials_qty"] * df["wac_unit_price"]
    ).round(2)

    df["rebate_amount"] = (
        df["gross_amount"] * df["applied_rebate_pct"] / 100
    ).round(2)

    df["cold_chain_fee"] = (
        df["vials_qty"] * COLD_FEE * df["requires_cold_chain"]
    ).round(2)

    df["final_net_revenue"] = (
        df["gross_amount"]
        - df["rebate_amount"]
        + df["cold_chain_fee"]
    ).round(2)

    df["revenue_tier"] = "STANDARD"
    df.loc[df["final_net_revenue"] >= GOLD, "revenue_tier"] = "GOLD"
    df.loc[
        df["final_net_revenue"] >= PLATINUM,
        "revenue_tier"
    ] = "PLATINUM"

    logging.info("Order dates standardized")
    logging.info("Revenue calculations completed")
    logging.info("Revenue tiers assigned successfully")
    logging.info("Final valid sales records: %s", len(df))

    columns = [
        "order_id", "hcp_id", "hcp_name", "territory", "drug_code",
        "brand_name", "therapeutic_area", "requires_cold_chain",
        "vials_qty", "wac_unit_price", "applied_rebate_pct",
        "gross_amount", "rebate_amount", "cold_chain_fee",
        "final_net_revenue", "order_date", "order_status", "revenue_tier"
    ]

    return df[columns]

# 9. CREATE TERRITORY SUMMARY
def create_summary(df):
    logging.info("Territory summary generation started")

    df = df.copy()
    df["cold_vials"] = df["vials_qty"].where(
        df["requires_cold_chain"], 0
    )

    summary = df.groupby("territory").agg(
        total_valid_orders=("order_id", "count"),
        delivered_orders=(
            "order_status",
            lambda x: (x == "DELIVERED").sum()
        ),
        total_vials_sold=("vials_qty", "sum"),
        cold_chain_vials=("cold_vials", "sum"),
        total_net_revenue=("final_net_revenue", "sum"),
        avg_order_revenue=("final_net_revenue", "mean")
    ).reset_index()

    summary["total_net_revenue"] = (
        summary["total_net_revenue"].round(2)
    )
    summary["avg_order_revenue"] = (
        summary["avg_order_revenue"].round(2)
    )

    logging.info("Territory performance summary generated")
    logging.info("Number of territories: %s", len(summary))

    return summary

# 10. SAVE RESULTS TO DATABASE
def save_data(engine, sales, quarantine, summary):
    logging.info("Database storage started")

    tables = [
        "wrangled_specialty_sales",
        "quarantine_rejected_orders",
        "territory_performance_summary"
    ]

    datasets = [sales, quarantine, summary]

    with engine.begin() as conn:
        for table in tables:
            conn.execute(text(f"DELETE FROM {table}"))
            logging.info("Existing records cleared from %s", table)

        for table, data in zip(tables, datasets):
            data.to_sql(
                table,
                con=conn,
                if_exists="append",
                index=False
            )
            logging.info(
                "%s updated successfully: %s records",
                table, len(data)
            )

    logging.info("All 3 output tables saved successfully")
    logging.info("Database transaction completed")

# 11. RUN MAIN PROGRAM
def main():
    engine = None

    try:
        logging.info("Main program execution started")

        engine = connect_database()

        erp, pricing, adjustments = read_data()

        erp, pricing, adjustments = clean_data(
            erp, pricing, adjustments
        )

        valid, quarantine = validate_orders(erp, pricing)

        sales = transform_data(
            valid, pricing, adjustments
        )

        summary = create_summary(sales)

        save_data(engine, sales, quarantine, summary)

        logging.info("FINAL PROCESSING SUMMARY")
        logging.info("Valid sales records: %s", len(sales))
        logging.info("Rejected orders: %s", len(quarantine))
        logging.info("Territories summarized: %s", len(summary))
        logging.info(
            "PHARMA SALES DATA WRANGLING COMPLETED SUCCESSFULLY"
        )

    except Exception:
        logging.exception("PHARMA SALES DATA WRANGLING FAILED")
        raise

    finally:
        if engine is not None:
            engine.dispose()
            logging.info("Database connection closed")


if __name__ == "__main__":
    main()
