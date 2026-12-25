import argparse
import json
from data_pipeline.config import config

def download_and_inspect(dataset_name: str = None, split: str = "train", limit: int = 5):
    """
    Downloads a dataset from Hugging Face and displays schema & sample records.
    """
    dataset_name = dataset_name or config.DEFAULT_CARRIER_DATASET
    print(f"\n=======================================================")
    print(f"📥 Loading Hugging Face Dataset: {dataset_name} (split='{split}')")
    print(f"=======================================================\n")

    try:
        from datasets import load_dataset
        dataset = load_dataset(dataset_name, split=split)
    except ImportError:
        print("❌ 'datasets' library is not installed. Run: pip install datasets")
        return None
    except Exception as e:
        print(f"⚠️ Could not load remote dataset from Hugging Face: {e}")
        print("Tip: Check internet connectivity or try testing with synthetic samples.")
        return None

    print(f"✅ Successfully loaded dataset: {dataset_name}")
    print(f"📊 Total Rows: {len(dataset):,}")
    print(f"📋 Columns ({len(dataset.column_names)}):")
    for col in dataset.column_names:
        print(f"   - {col}")

    print(f"\n🔍 Preview of first {limit} records:")
    for idx, row in enumerate(dataset.select(range(min(limit, len(dataset))))):
        print(f"\n--- [Record #{idx + 1}] ---")
        print(json.dumps(row, indent=2, default=str))

    return dataset

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Download & inspect Hugging Face freight dataset")
    parser.add_argument("--dataset", type=str, default=config.DEFAULT_CARRIER_DATASET, help="Hugging Face repo id")
    parser.add_argument("--split", type=str, default="train", help="Dataset split (train, test, etc.)")
    parser.add_argument("--limit", type=int, default=5, help="Number of preview records to show")
    args = parser.parse_args()

    download_and_inspect(dataset_name=args.dataset, split=args.split, limit=args.limit)
