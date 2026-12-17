from database.explain_service import (
    explain_query,
    collect_plan_nodes
)
from database.plan_analyzer import analyze_plan


def main():
    sql = """
        SELECT *
        FROM orders
        WHERE status = 'PENDING'
    """

    plan = explain_query(sql)
    nodes = collect_plan_nodes(plan)

    for node in nodes:
        indent = "  " * node["depth"]

        print(
            f'{indent}{node["node_type"]} '
            f'| Rows: {node["estimated_rows"]} '
            f'| Index: {node["index_name"]}'
        )

    analysis = analyze_plan(nodes)

    print("\nObservations:")
    for observation in analysis["observations"]:
        print("-", observation)

    print("\nWarnings:")
    for warning in analysis["warnings"]:
        print("-", warning)


if __name__ == "__main__":
    main()