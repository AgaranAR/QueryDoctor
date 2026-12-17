from pydantic import BaseModel


class QueryStat(BaseModel):

    query_id: int | None

    query_text: str | None

    calls: int

    total_exec_time: float

    mean_exec_time: float

    rows: int

    workload_pct: float