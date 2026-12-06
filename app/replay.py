import argparse
import asyncio

from app.db import AsyncSessionLocal
from app.services.replay import replay_failed_job


async def _run(failed_job_id: int, organization_id: int | None) -> None:
    async with AsyncSessionLocal() as db:
        result = await replay_failed_job(db, failed_job_id=failed_job_id, organization_id=organization_id)
        print(result.model_dump_json())


def main() -> None:
    parser = argparse.ArgumentParser(description="Replay a dead-lettered failed job via outbox.")
    parser.add_argument("--failed-job-id", type=int, required=True)
    parser.add_argument("--organization-id", type=int, default=None)
    args = parser.parse_args()
    asyncio.run(_run(args.failed_job_id, args.organization_id))


if __name__ == "__main__":
    main()
