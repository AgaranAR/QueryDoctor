from database.table_stats import get_table_stats


def main():
    stats = get_table_stats("orders")

    for key, value in stats.items():
        print(f"{key}: {value}")


if __name__ == "__main__":
    main()