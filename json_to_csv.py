
import json
import csv
from pathlib import Path

INPUT_FILE = Path("state.json")
OUTPUT_FILE = Path("influencers.csv")


def json_to_csv():
    with INPUT_FILE.open("r", encoding="utf-8") as file:
        data = json.load(file)

    results = data.get("results", [])

    if isinstance(results, dict):
        # Handle results stored as a dictionary
        rows = []
        for username, details in results.items():
            if isinstance(details, dict):
                rows.append({"username": username, **details})
            else:
                rows.append({
                    "username": username,
                    "data": details
                })

    elif isinstance(results, list):
        rows = []

        for item in results:
            if isinstance(item, dict):
                rows.append(item)
            elif isinstance(item, str):
                rows.append({"username": item})
            else:
                rows.append({"data": json.dumps(item, ensure_ascii=False)})

    else:
        raise ValueError(
            f"Unexpected results format: {type(results).__name__}"
        )

    if not rows:
        print("No results found.")
        return

    # Create columns from all records
    fieldnames = list(dict.fromkeys(
        key for row in rows for key in row.keys()
    ))

    with OUTPUT_FILE.open(
        "w", newline="", encoding="utf-8-sig"
    ) as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    print(f"Exported {len(rows)} records to {OUTPUT_FILE.resolve()}")
    print(f"CSV columns: {fieldnames}")


if __name__ == "__main__":
    json_to_csv()
