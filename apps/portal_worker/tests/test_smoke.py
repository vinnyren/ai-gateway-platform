from portal_worker.__main__ import run


async def test_run_completes() -> None:
    await run()
