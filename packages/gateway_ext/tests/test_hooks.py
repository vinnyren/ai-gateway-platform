from gateway_ext.hooks import GatewayHooks, proxy_handler_instance


async def test_pre_call_hook_passes_data_through() -> None:
    data = {"model": "m", "messages": []}
    assert await proxy_handler_instance.async_pre_call_hook(None, None, data, "completion") is data


def test_instance_type() -> None:
    assert isinstance(proxy_handler_instance, GatewayHooks)
