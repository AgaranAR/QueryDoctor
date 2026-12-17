from typing import Any


def analyze_plan(nodes: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Inspect flattened execution-plan nodes and produce factual observations and warnings."""
    observations: list[str] = []
    warnings: list[str] = []

    for node in nodes:
        node_type = node.get("node_type") or "Unknown"
        est_rows = node.get("estimated_rows")
        actual_rows = node.get("actual_rows")
        index_name = node.get("index_name")
        relation = node.get("relation")
        join_type = node.get("join_type")
        node_filter = node.get("filter")
        rows_removed = node.get("rows_removed_by_filter")
        buffers = node.get("buffers") or {}

        # 1. Sequential scans
        if node_type == "Seq Scan":
            observations.append(f"Sequential scan detected on {relation}")
            total_cost = node.get("total_cost") or 0
            if node_filter and (total_cost >= 100 or (est_rows is not None and est_rows >= 1000)):
                warnings.append(
                    f"Seq Scan on '{relation}' with filter ({node_filter}) has total_cost={total_cost} "
                    f"(output estimate={est_rows} rows); full table scan may benefit from an index."
                )

        # 2. Index scans
        if node_type in ("Index Scan", "Index Only Scan", "Bitmap Index Scan"):
            observations.append(f"{node_type} detected: {index_name}")
        elif node_type == "Bitmap Heap Scan":
            observations.append(f"Bitmap Heap Scan on {relation}")

        # 3. Join operations
        if node_type in ("Nested Loop", "Hash Join", "Merge Join"):
            join_label = f"{join_type} {node_type}" if join_type else node_type
            observations.append(f"{join_label} join detected")

        # 4. Sort / Aggregate / Hash operations
        if node_type in ("Sort", "Aggregate", "HashAggregate", "Hash"):
            observations.append(f"{node_type} operator present (total_cost={node.get('total_cost')})")

        # 5. Estimated vs actual row checks (only when EXPLAIN ANALYZE ran)
        if est_rows is not None and actual_rows is not None:
            observations.append(
                f"{node_type} rows: estimated={est_rows}, actual={actual_rows} (loops={node.get('actual_loops')})"
            )
            est_safe = max(float(est_rows), 1.0)
            act_safe = max(float(actual_rows), 1.0)
            ratio = max(est_safe / act_safe, act_safe / est_safe)
            if ratio >= 10.0:
                warnings.append(
                    f"Row estimation mismatch on {node_type} ({relation or 'node'}): "
                    f"estimated {est_rows} vs actual {actual_rows}. Statistics may be stale or skewed."
                )
        elif est_rows is not None:
            observations.append(f"{node_type} estimates {est_rows} rows")

        # 6. High filter discard warning
        if rows_removed is not None and actual_rows is not None and rows_removed > max(actual_rows * 5, 1000):
            warnings.append(
                f"{node_type} on '{relation}' discarded {rows_removed} rows via post-scan filter "
                f"to return {actual_rows} rows."
            )

        # 7. Temp disk spill warning
        temp_written = buffers.get("temp_written_blocks") or 0
        if temp_written > 0:
            warnings.append(
                f"{node_type} spilled {temp_written} temp blocks to disk (work_mem pressure)."
            )

    return {
        "observations": observations,
        "warnings": warnings,
    }
