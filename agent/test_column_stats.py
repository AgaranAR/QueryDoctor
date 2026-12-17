
from database.column_stats import get_column_stats


def main():
    stats = get_column_stats("orders", "status")

    for key, value in stats.items():
        print(f"{key}: {value}")


if __name__ == "__main__":
    main()
