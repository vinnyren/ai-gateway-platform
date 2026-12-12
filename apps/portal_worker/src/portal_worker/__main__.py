import asyncio
import logging

logger = logging.getLogger("portal_worker")


async def run() -> None:
    # TODO(P1)：结算消费者（Valkey Streams 消费组）与定时任务
    logger.info("portal_worker started (skeleton)")


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())


if __name__ == "__main__":
    main()
