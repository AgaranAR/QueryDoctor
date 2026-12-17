
from database.index_stats import get_index_stats


def main():
    indexes = get_index_stats("orders")

    for index in indexes:
        print("-" * 50)

        for key, value in index.items():
            print(f"{key}: {value}")


if __name__ == "__main__":
    main()
